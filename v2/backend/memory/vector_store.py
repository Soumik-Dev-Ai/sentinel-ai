"""Incremental, durable FAISS + SQLite + Turso vector store (T34, T36, T37, T38, T39)."""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
import weakref
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from backend import config

faiss: Any
try:
    import faiss
except ImportError:  # pragma: no cover - import-time fallback only
    faiss = None

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+|[^\sA-Za-z0-9_]")
_EMBED_DIM = getattr(config, "MEMORY_EMBED_DIM", 256)
_EMBED_VERSION = "v1"
_MEMORIES_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT 'local',
    project_id TEXT NOT NULL DEFAULT 'default',
    eval_arm TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    goal TEXT NOT NULL,
    summary TEXT NOT NULL,
    error_signature TEXT,
    strategy TEXT,
    success INTEGER NOT NULL DEFAULT 1,
    provenance TEXT NOT NULL DEFAULT 'live',
    verification_status TEXT NOT NULL DEFAULT 'unverified',
    embedder TEXT NOT NULL DEFAULT 'local_hash',
    dim INTEGER NOT NULL DEFAULT {_EMBED_DIM},
    embed_version TEXT NOT NULL DEFAULT 'v1',
    schema_version INTEGER NOT NULL DEFAULT 2,
    created_ts REAL NOT NULL,
    updated_ts REAL NOT NULL DEFAULT 0.0,
    expires_at REAL,
    deleted INTEGER NOT NULL DEFAULT 0,
    metadata TEXT NOT NULL DEFAULT '{{}}',
    vector_blob BLOB,
    embedding F32_BLOB({_EMBED_DIM})
)
"""
_LOCAL_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_memories_kind ON memories(kind)",
    "CREATE INDEX IF NOT EXISTS idx_memories_scope "
    "ON memories(owner_id, project_id, eval_arm, kind, deleted, created_ts)",
    "CREATE INDEX IF NOT EXISTS idx_memories_content "
    "ON memories(content_hash, owner_id, project_id, eval_arm, kind)",
)
_OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_outbox (
    op_id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    op TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_ts REAL NOT NULL,
    last_error TEXT NOT NULL DEFAULT ''
)
"""


class DimensionMismatchError(ValueError):
    """Raised before mutating indexes/storage when embedding shapes do not match."""


def _hash_token(token: str) -> int:
    h = hashlib.blake2b(token.lower().encode("utf-8"), digest_size=4)
    return int.from_bytes(h.digest(), "big")


def _local_embed(text: str, dim: int = _EMBED_DIM) -> np.ndarray:
    """Deterministic locally-computed unit-normalized hash embedding."""
    tokens = _TOKEN_RE.findall(text)
    vec = np.zeros(dim, dtype=np.float32)
    for tok in tokens:
        vec[_hash_token(tok) % dim] += 1.0
    for a, b in zip(tokens, tokens[1:], strict=False):
        vec[_hash_token(f"{a} {b}") % dim] += 0.4
    norm = float(np.linalg.norm(vec))
    return vec if norm == 0.0 else (vec / norm).astype(np.float32)


def validate_vectors(
    mat: np.ndarray,
    expected_dim: int,
    expected_rows: int | None = None,
) -> np.ndarray:
    """Validate finite 2D float32 shape and L2-normalize before index/DB mutation (T36)."""
    arr = np.asarray(mat, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    if arr.ndim != 2 or arr.shape[1] != expected_dim:
        actual = arr.shape[1] if arr.ndim == 2 else arr.shape
        raise DimensionMismatchError(
            f"Embedding dimension mismatch: expected {expected_dim}, got {actual}"
        )
    if expected_rows is not None and arr.shape[0] != expected_rows:
        raise DimensionMismatchError(
            f"Embedding row mismatch: expected {expected_rows}, got {arr.shape[0]}"
        )
    if not np.all(np.isfinite(arr)):
        raise DimensionMismatchError("Embedding contains non-finite NaN/Inf values")
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0.0] = 1.0
    normalized: np.ndarray = np.asarray(arr / norms, dtype=np.float32)
    return normalized


def _openai_embed_sync(
    texts: list[str],
    dim: int = _EMBED_DIM,
    model: str = "text-embedding-3-small",
) -> tuple[np.ndarray | None, str]:
    """Call OpenAI embeddings endpoint explicitly requesting `dim` dimensions."""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return None, "unconfigured"
    try:
        import openai
    except ImportError:
        return None, "missing_sdk"

    base_url = os.getenv("OPENAI_BASE_URL", "").strip() or None
    try:
        client = openai.OpenAI(api_key=api_key, base_url=base_url, timeout=10.0)
        try:
            resp = client.embeddings.create(model=model, input=texts, dimensions=dim)
        except TypeError:
            resp = client.embeddings.create(model=model, input=texts)
        raw = np.vstack([np.asarray(v.embedding, dtype=np.float32) for v in resp.data])
        return raw, f"openai:{model}"
    except Exception:
        return None, "error"


def embed_texts(
    texts: list[str],
    dim: int = _EMBED_DIM,
    *,
    embedder: str | None = None,
    allow_fallback: bool = True,
) -> tuple[np.ndarray, str] | np.ndarray:
    """Embed texts and validate shape; returns ndarray when default args match legacy signature."""
    if embedder is None:
        # Legacy positional compatibility mode returns raw normalized ndarray.
        if not texts:
            return np.zeros((0, dim), dtype=np.float32)
        raw, _ = _openai_embed_sync(texts, dim=dim)
        if raw is not None:
            try:
                return validate_vectors(raw, dim, expected_rows=len(texts))
            except DimensionMismatchError:
                if not allow_fallback:
                    raise
        return np.vstack([_local_embed(t, dim) for t in texts]).astype(np.float32)

    if not texts:
        return np.zeros((0, dim), dtype=np.float32), embedder

    if embedder.startswith("openai"):
        raw, label = _openai_embed_sync(texts, dim=dim)
        if raw is not None:
            return validate_vectors(raw, dim, expected_rows=len(texts)), label
        if not allow_fallback:
            raise RuntimeError("Requested OpenAI embedder unavailable")
        return np.vstack([_local_embed(t, dim) for t in texts]).astype(np.float32), "local_hash"

    return np.vstack([_local_embed(t, dim) for t in texts]).astype(np.float32), "local_hash"


def embed_text(text: str, dim: int = _EMBED_DIM) -> np.ndarray:
    out = embed_texts([text], dim=dim)
    assert isinstance(out, np.ndarray)
    vec: np.ndarray = out[0]
    return vec


@dataclass
class MemoryEntry:
    """Partitioned, provenance-tracked memory row."""

    id: str
    kind: str
    goal: str
    summary: str
    error_signature: str | None = None
    strategy: str | None = None
    success: bool = True
    created_ts: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    owner_id: str = "local"
    project_id: str = "default"
    eval_arm: str = ""
    provenance: str = "live"
    verification_status: str = "unverified"
    embedder: str = "local_hash"
    dim: int = _EMBED_DIM
    embed_version: str = _EMBED_VERSION
    content_hash: str = ""
    expires_at: float | None = None
    deleted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_content_hash(
    kind: str,
    goal: str,
    summary: str,
    error_signature: str | None,
    strategy: str | None,
) -> str:
    payload = f"{kind}|{goal}|{summary}|{error_signature or ''}|{strategy or ''}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def compute_memory_id(
    owner_id: str,
    project_id: str,
    eval_arm: str,
    kind: str,
    embedder: str,
    dim: int,
    embed_version: str,
    content_hash: str,
) -> str:
    raw = (
        f"{owner_id}|{project_id}|{eval_arm}|{kind}|{embedder}|{dim}|{embed_version}|{content_hash}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class VectorStore:
    """Incremental FAISS + SQLite WAL + batched Turso outbox vector store."""

    def __init__(
        self,
        persist_dir: Path | None = None,
        dim: int = _EMBED_DIM,
        *,
        embedder: str = "local_hash",
        embed_version: str = _EMBED_VERSION,
        owner_id: str = "local",
        project_id: str = "default",
        eval_arm: str = "",
        clock: Any = None,
    ) -> None:
        self._lock = threading.RLock()
        self._dim = int(dim)
        self._embedder = embedder
        self._embed_version = embed_version
        self._default_owner = owner_id
        self._default_project = project_id
        self._default_eval_arm = eval_arm
        self._clock = clock or time.time
        self._persist_dir = Path(persist_dir) if persist_dir else None
        self._conn: sqlite3.Connection | None = None
        if self._persist_dir:
            self._persist_dir.mkdir(parents=True, exist_ok=True)
            self._conn = self._open_sqlite(self._persist_dir / "memory.db")

        self._turso_ready = False
        self._entries: list[MemoryEntry] = []
        self._by_id: dict[str, int] = {}
        self._max_rowid: int = 0
        self._last_sync_updated: float = 0.0
        self._last_data_version: int = -1
        self._cap = 32
        self._buf = np.zeros((self._cap, self._dim), dtype=np.float32)
        self._len = 0
        self._index: Any = faiss.IndexFlatIP(self._dim) if faiss is not None else None

        self._load()
        _OPEN_STORES.add(self)

    @property
    def _vectors(self) -> np.ndarray:
        return self._buf[: self._len]

    def _open_sqlite(self, db_path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(str(db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(_MEMORIES_SCHEMA)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
        migrations = {
            "content_hash": "TEXT NOT NULL DEFAULT ''",
            "owner_id": "TEXT NOT NULL DEFAULT 'local'",
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "eval_arm": "TEXT NOT NULL DEFAULT ''",
            "provenance": "TEXT NOT NULL DEFAULT 'live'",
            "verification_status": "TEXT NOT NULL DEFAULT 'unverified'",
            "embedder": "TEXT NOT NULL DEFAULT 'local_hash'",
            "dim": f"INTEGER NOT NULL DEFAULT {self._dim}",
            "embed_version": "TEXT NOT NULL DEFAULT 'v1'",
            "schema_version": "INTEGER NOT NULL DEFAULT 2",
            "updated_ts": "REAL NOT NULL DEFAULT 0.0",
            "expires_at": "REAL",
            "deleted": "INTEGER NOT NULL DEFAULT 0",
            "vector_blob": "BLOB",
        }
        for col, ddl in migrations.items():
            if col not in cols:
                conn.execute(f"ALTER TABLE memories ADD COLUMN {col} {ddl}")
        for stmt in _LOCAL_INDEX_SQL:
            conn.execute(stmt)
        conn.execute(_OUTBOX_SCHEMA)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_outbox_status_ts ON memory_outbox(status, updated_ts)"
        )
        conn.commit()
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                with contextlib.suppress(Exception):
                    self._conn.close()
                self._conn = None

    def __del__(self) -> None:
        self.close()

    def _ensure_turso(self) -> bool:
        if self._persist_dir is None:
            return False
        from backend.db import turso

        if not turso.is_configured():
            return False
        if not self._turso_ready:
            turso.execute(_MEMORIES_SCHEMA)
            self._turso_ready = True
        return True

    def _append_vector_unlocked(self, vec: np.ndarray) -> None:
        validated = validate_vectors(vec, self._dim, expected_rows=1)
        if self._len >= self._cap:
            self._cap *= 2
            new_buf = np.zeros((self._cap, self._dim), dtype=np.float32)
            new_buf[: self._len] = self._buf[: self._len]
            self._buf = new_buf
        self._buf[self._len] = validated[0]
        self._len += 1
        if self._index is not None and faiss is not None:
            self._index.add(validated)

    @staticmethod
    def _row_to_entry(r: dict[str, Any]) -> MemoryEntry:
        meta = r.get("metadata")
        parsed_meta = json.loads(meta) if isinstance(meta, str) else (meta or {})
        return MemoryEntry(
            id=str(r["id"]),
            kind=str(r["kind"]),
            goal=str(r["goal"]),
            summary=str(r["summary"]),
            error_signature=r.get("error_signature"),
            strategy=r.get("strategy"),
            success=bool(r.get("success", 1)),
            created_ts=float(r.get("created_ts") or 0.0),
            metadata=parsed_meta if isinstance(parsed_meta, dict) else {},
            owner_id=str(r.get("owner_id") or "local"),
            project_id=str(r.get("project_id") or "default"),
            eval_arm=str(r.get("eval_arm") or ""),
            provenance=str(r.get("provenance") or "live"),
            verification_status=str(r.get("verification_status") or "unverified"),
            embedder=str(r.get("embedder") or "local_hash"),
            dim=int(r.get("dim") or _EMBED_DIM),
            embed_version=str(r.get("embed_version") or _EMBED_VERSION),
            content_hash=str(r.get("content_hash") or ""),
            expires_at=float(r["expires_at"]) if r.get("expires_at") is not None else None,
            deleted=bool(r.get("deleted", 0)),
        )

    def _load(self) -> None:
        if self._conn is not None:
            # One-time migration if legacy memories.json exists alongside empty SQLite DB.
            legacy_json = (self._persist_dir / "memories.json") if self._persist_dir else None
            count_row = self._conn.execute("SELECT COUNT(*) FROM memories").fetchone()
            existing_count = int(count_row[0]) if count_row else 0
            if existing_count == 0 and legacy_json is not None and legacy_json.exists():
                self._import_legacy_json_file(legacy_json)
            self._sync_from_sqlite_unlocked(full_reload=True)
            if self._len > 0:
                return

        try:
            if self._ensure_turso():
                from backend.db import turso

                rows = turso.execute(
                    "SELECT id, kind, goal, summary, error_signature, strategy, "
                    "success, created_ts, metadata FROM memories ORDER BY created_ts ASC"
                )
                for r in rows:
                    entry = self._row_to_entry(r)
                    vec = embed_text(self._entry_text(entry), dim=self._dim).reshape(1, -1)
                    self._by_id[entry.id] = len(self._entries)
                    self._entries.append(entry)
                    self._append_vector_unlocked(vec)
        except Exception:
            pass

    def _import_legacy_json_file(self, path: Path) -> None:
        assert self._conn is not None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        rows = data.get("entries", [])
        if not rows:
            return
        now = float(self._clock())
        self._conn.execute("BEGIN IMMEDIATE")
        for row in rows:
            if not isinstance(row, dict) or not row.get("goal"):
                continue
            entry = MemoryEntry(**{k: v for k, v in row.items() if hasattr(MemoryEntry, k)})
            entry.provenance = row.get("provenance") or "legacy"
            entry.verification_status = row.get("verification_status") or "unverified"
            ch = entry.content_hash or compute_content_hash(
                entry.kind, entry.goal, entry.summary, entry.error_signature, entry.strategy
            )
            entry.content_hash = ch
            vec = _local_embed(self._entry_text(entry), self._dim)
            self._conn.execute(
                "INSERT OR IGNORE INTO memories "
                "(id, content_hash, owner_id, project_id, eval_arm, kind, goal, summary, "
                "error_signature, strategy, success, provenance, verification_status, embedder, "
                "dim, embed_version, schema_version, created_ts, updated_ts, expires_at, "
                "deleted, metadata, vector_blob) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 2, ?, ?, ?, 0, ?, ?)",
                (
                    entry.id,
                    ch,
                    entry.owner_id,
                    entry.project_id,
                    entry.eval_arm,
                    entry.kind,
                    entry.goal,
                    entry.summary,
                    entry.error_signature,
                    entry.strategy,
                    int(entry.success),
                    entry.provenance,
                    entry.verification_status,
                    entry.embedder,
                    self._dim,
                    entry.embed_version,
                    float(entry.created_ts or now),
                    now,
                    entry.expires_at,
                    json.dumps(entry.metadata, default=str),
                    vec.tobytes(),
                ),
            )
        self._conn.commit()

    def _sync_from_sqlite_unlocked(self, full_reload: bool = False) -> None:
        """Pull committed rows or deletions from SQLite (multi-writer safe, zero re-embed)."""
        if self._conn is None:
            return
        dv_row = self._conn.execute("PRAGMA data_version").fetchone()
        cur_dv = int(dv_row[0]) if dv_row else 0
        if not full_reload and cur_dv == self._last_data_version:
            return

        stats = self._conn.execute(
            "SELECT COALESCE(MAX(rowid), 0), COALESCE(MAX(updated_ts), 0.0), COUNT(*) FROM memories"
        ).fetchone()
        max_rid = int(stats[0]) if stats else 0
        max_upd = float(stats[1]) if stats else 0.0
        db_total = int(stats[2]) if stats else 0

        if (
            not full_reload
            and max_rid == self._max_rowid
            and max_upd <= self._last_sync_updated
            and db_total == len(self._entries)
        ):
            self._last_data_version = cur_dv
            return

        # Reload tombstone flags if existing rows were updated/deleted cleanly.
        if full_reload or (not full_reload and max_upd > self._last_sync_updated):
            if full_reload:
                self._entries.clear()
                self._by_id.clear()
                self._len = 0
                if self._index is not None and faiss is not None:
                    self._index.reset()
                self._max_rowid = 0
            else:
                upd_rows = self._conn.execute(
                    "SELECT id, deleted, expires_at FROM memories WHERE updated_ts > ?",
                    (self._last_sync_updated,),
                ).fetchall()
                for ur in upd_rows:
                    idx = self._by_id.get(str(ur["id"]))
                    if idx is not None:
                        self._entries[idx].deleted = bool(ur["deleted"])
                        self._entries[idx].expires_at = (
                            float(ur["expires_at"]) if ur["expires_at"] is not None else None
                        )

        fetch_from_rid = 0 if db_total != len(self._entries) else self._max_rowid
        new_rows = self._conn.execute(
            "SELECT rowid, * FROM memories WHERE rowid > ? ORDER BY rowid ASC",
            (fetch_from_rid,),
        ).fetchall()
        missing_blobs: list[tuple[int, MemoryEntry]] = []
        pending_vecs: list[tuple[int, MemoryEntry, np.ndarray]] = []
        for r in new_rows:
            rd = dict(r)
            rid = int(rd.pop("rowid"))
            self._max_rowid = max(self._max_rowid, rid)
            entry = self._row_to_entry(rd)
            if entry.id in self._by_id:
                continue
            blob = rd.get("vector_blob")
            vec: np.ndarray | None = None
            if isinstance(blob, (bytes, bytearray, memoryview)) and entry.dim == self._dim:
                arr = np.frombuffer(blob, dtype=np.float32)
                if arr.shape == (self._dim,) and np.all(np.isfinite(arr)):
                    vec = arr.copy().reshape(1, -1)
            if vec is None:
                missing_blobs.append((rid, entry))
            else:
                pending_vecs.append((rid, entry, vec))

        for _, entry, vec in pending_vecs:
            self._by_id[entry.id] = len(self._entries)
            self._entries.append(entry)
            self._append_vector_unlocked(vec)

        if missing_blobs:
            texts = [self._entry_text(e) for _, e in missing_blobs]
            mat, _ = embed_texts(texts, dim=self._dim, embedder=self._embedder)
            assert isinstance(mat, np.ndarray)
            validated = validate_vectors(mat, self._dim, expected_rows=len(missing_blobs))
            for i, (rid, entry) in enumerate(missing_blobs):
                row_vec = validated[i : i + 1]
                self._by_id[entry.id] = len(self._entries)
                self._entries.append(entry)
                self._append_vector_unlocked(row_vec)
                with contextlib.suppress(Exception):
                    self._conn.execute(
                        "UPDATE memories SET vector_blob = ? WHERE rowid = ?",
                        (row_vec[0].tobytes(), rid),
                    )
            with contextlib.suppress(Exception):
                self._conn.commit()

        self._last_sync_updated = max(self._last_sync_updated, max_upd)
        self._last_data_version = cur_dv

    @staticmethod
    def _entry_text(e: MemoryEntry) -> str:
        parts = [e.goal, e.summary]
        if e.error_signature:
            parts.append(e.error_signature)
        if e.strategy:
            parts.append(e.strategy)
        return " ".join(p for p in parts if p)

    # ---------------- Public API ----------------

    def add(
        self,
        kind: str,
        goal: str,
        summary: str,
        error_signature: str | None = None,
        strategy: str | None = None,
        success: bool = True,
        metadata: dict[str, Any] | None = None,
        *,
        owner_id: str | None = None,
        project_id: str | None = None,
        eval_arm: str | None = None,
        provenance: str | None = None,
        verification_status: str | None = None,
        ttl_seconds: float | None = None,
        vector: np.ndarray | None = None,
    ) -> MemoryEntry:
        """Insert partitioned memory transactionally and queue remote outbox outside lock."""
        eff_owner = owner_id if owner_id is not None else self._default_owner
        eff_proj = project_id if project_id is not None else self._default_project
        eff_arm = eval_arm if eval_arm is not None else self._default_eval_arm
        meta_dict = dict(metadata or {})
        eff_prov = provenance or str(meta_dict.get("provenance") or "live")
        ver_flag = kind == "solved" and meta_dict.get("verification") == "passed"
        ver_fallback = "passed" if ver_flag else "unverified"
        eff_verif = verification_status or str(meta_dict.get("verification") or ver_fallback)
        eff_ttl = (
            ttl_seconds
            if ttl_seconds is not None
            else (
                float(config.MEMORY_DEFAULT_TTL_SECONDS)
                if getattr(config, "MEMORY_DEFAULT_TTL_SECONDS", 0) > 0
                else None
            )
        )
        now = float(self._clock())
        expires_at = (now + float(eff_ttl)) if eff_ttl is not None and eff_ttl > 0 else None

        ch = compute_content_hash(kind, goal, summary, error_signature, strategy)
        entry_id = compute_memory_id(
            eff_owner,
            eff_proj,
            eff_arm,
            kind,
            self._embedder,
            self._dim,
            self._embed_version,
            ch,
        )

        # Compute & validate embedding vector BEFORE mutating state (T36).
        if vector is not None:
            vec = validate_vectors(vector, self._dim, expected_rows=1)
        else:
            raw_vec = embed_text(
                " ".join(p for p in (goal, summary, error_signature or "", strategy or "") if p),
                dim=self._dim,
            )
            vec = validate_vectors(raw_vec, self._dim, expected_rows=1)

        op_id: str | None = None

        with self._lock:
            self._sync_from_sqlite_unlocked()
            existing_idx = self._by_id.get(entry_id)
            if existing_idx is not None and not self._entries[existing_idx].deleted:
                return self._entries[existing_idx]

            entry = MemoryEntry(
                id=entry_id,
                kind=kind,
                goal=goal,
                summary=summary,
                error_signature=error_signature,
                strategy=strategy,
                success=success,
                created_ts=now,
                metadata=meta_dict,
                owner_id=eff_owner,
                project_id=eff_proj,
                eval_arm=eff_arm,
                provenance=eff_prov,
                verification_status=eff_verif,
                embedder=self._embedder,
                dim=self._dim,
                embed_version=self._embed_version,
                content_hash=ch,
                expires_at=expires_at,
                deleted=False,
            )
            meta_json = json.dumps(entry.metadata, default=str)

            if self._conn is not None:
                self._conn.execute("BEGIN IMMEDIATE")
                cur_ins = self._conn.execute(
                    "INSERT OR IGNORE INTO memories "
                    "(id, content_hash, owner_id, project_id, eval_arm, kind, goal, summary, "
                    "error_signature, strategy, success, provenance, verification_status, "
                    "embedder, dim, embed_version, schema_version, created_ts, updated_ts, "
                    "expires_at, deleted, metadata, vector_blob) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 2, ?, ?, ?, 0, ?, ?)",
                    (
                        entry.id,
                        entry.content_hash,
                        entry.owner_id,
                        entry.project_id,
                        entry.eval_arm,
                        entry.kind,
                        entry.goal,
                        entry.summary,
                        entry.error_signature,
                        entry.strategy,
                        int(entry.success),
                        entry.provenance,
                        entry.verification_status,
                        entry.embedder,
                        entry.dim,
                        entry.embed_version,
                        entry.created_ts,
                        entry.created_ts,
                        entry.expires_at,
                        meta_json,
                        vec[0].tobytes(),
                    ),
                )
                if cur_ins.rowcount == 0:
                    existing_row = self._conn.execute(
                        "SELECT deleted FROM memories WHERE id = ?", (entry.id,)
                    ).fetchone()
                    if existing_row is not None and not existing_row[0]:
                        self._conn.rollback()
                        self._sync_from_sqlite_unlocked()
                        return self._entries[self._by_id[entry.id]]
                    cur_ins = self._conn.execute(
                        "UPDATE memories SET deleted = 0, updated_ts = ?, expires_at = ?, "
                        "metadata = ?, vector_blob = ? WHERE id = ?",
                        (entry.created_ts, entry.expires_at, meta_json, vec[0].tobytes(), entry.id),
                    )
                op_id = f"up-{uuid.uuid4().hex[:12]}"
                self._conn.execute(
                    "INSERT INTO memory_outbox "
                    "(op_id, memory_id, op, payload_json, status, updated_ts) "
                    "VALUES (?, ?, 'upsert', '', 'pending', ?)",
                    (op_id, entry.id, now),
                )
                self._conn.commit()
                ins_rid = int(cur_ins.lastrowid or 0)
                if ins_rid == self._max_rowid + 1:
                    self._max_rowid = ins_rid
                self._last_sync_updated = max(self._last_sync_updated, entry.created_ts)
            self._by_id[entry.id] = len(self._entries)
            self._entries.append(entry)
            self._append_vector_unlocked(vec)

        return entry

    def delete(self, entry_id: str) -> bool:
        """Soft-delete entry in SQLite + local index + outbox cleanly (T39)."""
        now = float(self._clock())
        with self._lock:
            self._sync_from_sqlite_unlocked()
            idx = self._by_id.get(entry_id)
            if idx is None and self._conn is None:
                return False
            if idx is not None:
                self._entries[idx].deleted = True
            if self._conn is not None:
                self._conn.execute("BEGIN IMMEDIATE")
                cur = self._conn.execute(
                    "UPDATE memories SET deleted = 1, updated_ts = ? WHERE id = ? AND deleted = 0",
                    (now, entry_id),
                )
                changed = cur.rowcount > 0
                if changed:
                    self._conn.execute(
                        "INSERT INTO memory_outbox "
                        "(op_id, memory_id, op, payload_json, status, updated_ts) "
                        "VALUES (?, ?, 'delete', ?, 'pending', ?)",
                        (f"del-{uuid.uuid4().hex[:12]}", entry_id, json.dumps([entry_id]), now),
                    )
                self._conn.commit()
                self._last_sync_updated = max(self._last_sync_updated, now)
                return changed
            return idx is not None

    def purge_expired(self, now: float | None = None) -> int:
        ts = float(self._clock()) if now is None else float(now)
        purged = 0
        with self._lock:
            self._sync_from_sqlite_unlocked()
            for e in self._entries:
                if not e.deleted and e.expires_at is not None and e.expires_at <= ts:
                    e.deleted = True
                    purged += 1
            if self._conn is not None and purged > 0:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute(
                    "UPDATE memories SET deleted = 1, updated_ts = ? "
                    "WHERE deleted = 0 AND expires_at IS NOT NULL AND expires_at <= ?",
                    (ts, ts),
                )
                self._conn.commit()
                self._last_sync_updated = max(self._last_sync_updated, ts)
        return purged

    def flush_outbox(self, batch_size: int | None = None) -> dict[str, int]:
        """Flush queued writes & deletes to Turso in bounded idempotent batches outside lock."""
        from backend.db import turso

        if self._conn is None or not turso.is_configured():
            return {"flushed": 0, "failed": 0, "pending": self.outbox_pending_count()}

        cap = batch_size or getattr(config, "MEMORY_OUTBOX_BATCH_SIZE", 32)
        with self._lock:
            rows = self._conn.execute(
                "SELECT o.op_id, o.memory_id, o.op, m.kind, m.goal, m.summary, "
                "m.error_signature, m.strategy, m.success, m.created_ts, m.metadata, m.vector_blob "
                "FROM memory_outbox o LEFT JOIN memories m ON m.id = o.memory_id "
                "WHERE o.status = 'pending' ORDER BY o.updated_ts ASC LIMIT ?",
                (cap,),
            ).fetchall()
            batch: list[tuple[str, str, list[Any]]] = []
            for r in rows:
                op = str(r["op"])
                mid = str(r["memory_id"])
                if op == "delete":
                    batch.append((str(r["op_id"]), op, [mid]))
                elif r["goal"] is not None:
                    blob = r["vector_blob"]
                    arr = (
                        np.frombuffer(blob, dtype=np.float32)
                        if isinstance(blob, (bytes, bytearray, memoryview))
                        else _local_embed(str(r["goal"]), self._dim)
                    )
                    vec_json = json.dumps([round(float(x), 6) for x in arr])
                    args = [
                        mid,
                        r["kind"],
                        r["goal"],
                        r["summary"],
                        r["error_signature"],
                        r["strategy"],
                        int(r["success"]),
                        r["created_ts"],
                        r["metadata"] or "{}",
                        vec_json,
                    ]
                    batch.append((str(r["op_id"]), op, args))

        if not batch:
            return {"flushed": 0, "failed": 0, "pending": 0}

        stmts: list[tuple[str, list[Any] | None]] = []
        for _op_id, op, args in batch:
            if op == "delete":
                stmts.append(("DELETE FROM memories WHERE id = ?", list(args)))
            else:
                stmts.append(
                    (
                        "INSERT OR IGNORE INTO memories "
                        "(id, kind, goal, summary, error_signature, strategy, success, created_ts, "
                        "metadata, embedding) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, vector32(?))",
                        list(args),
                    )
                )

        now = float(self._clock())
        try:
            self._ensure_turso()
            turso.execute_many(stmts)
        except Exception as exc:
            with self._lock:
                if self._conn is not None:
                    self._conn.execute("BEGIN IMMEDIATE")
                    for op_id, _, _ in batch:
                        self._conn.execute(
                            "UPDATE memory_outbox SET attempts = attempts + 1, "
                            "last_error = ?, updated_ts = ? WHERE op_id = ?",
                            (str(exc)[:140], now, op_id),
                        )
                    self._conn.commit()
            return {"flushed": 0, "failed": len(batch), "pending": self.outbox_pending_count()}

        with self._lock:
            if self._conn is not None:
                self._conn.execute("BEGIN IMMEDIATE")
                for op_id, _, _ in batch:
                    self._conn.execute(
                        "UPDATE memory_outbox "
                        "SET status = 'synced', last_error = '', updated_ts = ? "
                        "WHERE op_id = ?",
                        (now, op_id),
                    )
                self._conn.commit()
        return {"flushed": len(batch), "failed": 0, "pending": self.outbox_pending_count()}

    def reconcile_remote(self, limit: int = 200) -> dict[str, Any]:
        """Reconcile bounded remote IDs while preserving local-only unsynced entries."""
        from backend.db import turso

        if self._conn is None or not turso.is_configured():
            return {"remote_ids": 0, "local_only": len(self.all_entries()), "requeued": 0}

        flush_res = self.flush_outbox(batch_size=limit)
        try:
            self._ensure_turso()
            remote_rows = turso.execute(
                "SELECT id FROM memories ORDER BY created_ts DESC LIMIT ?", [limit]
            )
            remote_ids = {str(r["id"]) for r in remote_rows}
        except Exception as exc:
            return {
                "remote_ids": 0,
                "local_only": 0,
                "requeued": 0,
                "error": str(exc)[:140],
                "flush": flush_res,
            }

        requeued = 0
        local_only_ids: list[str] = []
        now = float(self._clock())
        with self._lock:
            self._sync_from_sqlite_unlocked()
            local_entries = [e for e in self._entries if not e.deleted]
            for e in local_entries:
                if e.id not in remote_ids:
                    local_only_ids.append(e.id)
                    existing_pending = self._conn.execute(
                        "SELECT 1 FROM memory_outbox WHERE memory_id = ? AND status = 'pending'",
                        (e.id,),
                    ).fetchone()
                    if existing_pending is None:
                        vec = self._vectors[self._by_id[e.id]]
                        params = [
                            e.id,
                            e.kind,
                            e.goal,
                            e.summary,
                            e.error_signature,
                            e.strategy,
                            int(e.success),
                            e.created_ts,
                            json.dumps(e.metadata, default=str),
                            json.dumps([round(float(x), 6) for x in vec]),
                        ]
                        self._conn.execute(
                            "INSERT INTO memory_outbox "
                            "(op_id, memory_id, op, payload_json, status, updated_ts) "
                            "VALUES (?, ?, 'upsert', ?, 'pending', ?)",
                            (f"rec-{uuid.uuid4().hex[:12]}", e.id, json.dumps(params), now),
                        )
                        requeued += 1
            if requeued:
                self._conn.commit()
        return {
            "remote_ids": len(remote_ids),
            "local_only": len(local_only_ids),
            "requeued": requeued,
            "flush": flush_res,
        }

    def outbox_pending_count(self) -> int:
        with self._lock:
            if self._conn is None:
                return 0
            row = self._conn.execute(
                "SELECT COUNT(*) FROM memory_outbox WHERE status = 'pending'"
            ).fetchone()
            return int(row[0]) if row else 0

    def _entry_matches_scope(
        self,
        entry: MemoryEntry,
        *,
        kind: str | None,
        owner_id: str | None,
        project_id: str | None,
        eval_arm: str | None,
        now: float,
    ) -> bool:
        if entry.deleted:
            return False
        if entry.expires_at is not None and entry.expires_at <= now:
            return False
        if entry.embedder != self._embedder or entry.dim != self._dim:
            return False
        if kind is not None and entry.kind != kind:
            return False
        if owner_id is not None and entry.owner_id != owner_id:
            return False
        if project_id is not None and entry.project_id != project_id:
            return False
        return not (eval_arm is not None and entry.eval_arm != eval_arm)

    def query_closest_vec(
        self,
        query_vec: np.ndarray,
        k: int = 3,
        kind: str | None = None,
        min_score: float = 0.05,
        *,
        owner_id: str | None = None,
        project_id: str | None = None,
        eval_arm: str | None = None,
    ) -> list[tuple[MemoryEntry, float]]:
        """Search local vector index with pre-computed validated vector (single-embed T39)."""
        qv = validate_vectors(query_vec, self._dim, expected_rows=1)
        now = float(self._clock())
        with self._lock:
            self._sync_from_sqlite_unlocked()
            if self._len == 0:
                return []

            if self._index is not None and faiss is not None and self._index.ntotal > 0:
                k_eff = min(max(k * 8, 32), int(self._index.ntotal))
                scores, indices = self._index.search(qv, k_eff)
                pairs: list[tuple[MemoryEntry, float]] = []
                for sc, idx in zip(scores[0].tolist(), indices[0].tolist(), strict=False):
                    if idx < 0 or sc < min_score or idx >= len(self._entries):
                        continue
                    entry = self._entries[idx]
                    if self._entry_matches_scope(
                        entry,
                        kind=kind,
                        owner_id=owner_id,
                        project_id=project_id,
                        eval_arm=eval_arm,
                        now=now,
                    ):
                        pairs.append((entry, float(sc)))
                        if len(pairs) >= k:
                            return pairs
                # If filtered subset needed full scan past top-k_eff, fall through to exact scan.
                if len(pairs) >= k or k_eff >= self._len:
                    return pairs[:k]

            sims = self._vectors @ qv.reshape(-1)
            order = np.argsort(-sims)
            out: list[tuple[MemoryEntry, float]] = []
            for idx in order.tolist():
                sc = float(sims[idx])
                if sc < min_score:
                    continue
                entry = self._entries[idx]
                if self._entry_matches_scope(
                    entry,
                    kind=kind,
                    owner_id=owner_id,
                    project_id=project_id,
                    eval_arm=eval_arm,
                    now=now,
                ):
                    out.append((entry, sc))
                    if len(out) >= k:
                        break
            return out

    def query_closest(
        self,
        query: str,
        k: int = 3,
        kind: str | None = None,
        min_score: float = 0.05,
        *,
        owner_id: str | None = None,
        project_id: str | None = None,
        eval_arm: str | None = None,
    ) -> list[tuple[MemoryEntry, float]]:
        """Return up to k (entry, similarity) tuples above min_score."""
        unscoped = owner_id is None and project_id is None and eval_arm is None
        if self._persist_dir is not None and unscoped:
            from backend.db import turso

            if turso.is_configured():
                try:
                    self._ensure_turso()
                    qv_local = _local_embed(query, self._dim)
                    vec_json = json.dumps([round(float(x), 6) for x in qv_local])
                    if kind is not None:
                        rows = turso.execute(
                            "SELECT id, kind, goal, summary, error_signature, strategy, "
                            "success, created_ts, metadata, "
                            "(1.0 - vector_distance_cos(embedding, vector32(?))) AS sim "
                            "FROM memories WHERE kind = ? AND embedding IS NOT NULL "
                            "ORDER BY sim DESC LIMIT ?",
                            [vec_json, kind, k],
                        )
                    else:
                        rows = turso.execute(
                            "SELECT id, kind, goal, summary, error_signature, strategy, "
                            "success, created_ts, metadata, "
                            "(1.0 - vector_distance_cos(embedding, vector32(?))) AS sim "
                            "FROM memories WHERE embedding IS NOT NULL "
                            "ORDER BY sim DESC LIMIT ?",
                            [vec_json, k],
                        )
                    pairs = []
                    for r in rows:
                        sc = float(r.get("sim") or 0.0)
                        if sc < min_score:
                            continue
                        pairs.append((self._row_to_entry(r), sc))
                    # Merge any local-only unsynced entries if remote missed them.
                    local_hits = self.query_closest_vec(
                        qv_local, k=k, kind=kind, min_score=min_score
                    )
                    if local_hits:
                        seen = {e.id for e, _ in pairs}
                        for le, lsc in local_hits:
                            if le.id not in seen:
                                pairs.append((le, lsc))
                                seen.add(le.id)
                        pairs.sort(key=lambda x: x[1], reverse=True)
                    return pairs[:k]
                except Exception:
                    pass

        qv = validate_vectors(embed_text(query, dim=self._dim), self._dim, expected_rows=1)
        return self.query_closest_vec(
            qv,
            k=k,
            kind=kind,
            min_score=min_score,
            owner_id=owner_id,
            project_id=project_id,
            eval_arm=eval_arm,
        )

    def format_preamble_for_coder(
        self,
        query: str,
        max_entries: int = 4,
        *,
        owner_id: str | None = None,
        project_id: str | None = None,
        eval_arm: str | None = None,
        max_chars: int | None = None,
    ) -> str:
        """Embed query once, enforce scope/retention boundaries, and cap prompt size."""
        qv = validate_vectors(embed_text(query, dim=self._dim), self._dim, expected_rows=1)
        sols = self.query_closest_vec(
            qv,
            k=max_entries,
            kind="solved",
            owner_id=owner_id,
            project_id=project_id,
            eval_arm=eval_arm,
        )
        errs = self.query_closest_vec(
            qv,
            k=max_entries,
            kind="error",
            owner_id=owner_id,
            project_id=project_id,
            eval_arm=eval_arm,
        )
        if not sols and not errs:
            return ""
        lines: list[str] = []
        if sols:
            lines.append("Past solved goals (RAG retrieved):")
            for entry, sc in sols:
                lines.append(f"  - (sim={sc:.2f}) goal={entry.goal!r}: {entry.summary[:220]}")
        if errs:
            lines.append("Past error strategies (RAG retrieved):")
            for entry, sc in errs:
                sig = entry.error_signature or "<no traceback>"
                strat = entry.strategy or "<unknown>"
                lines.append(
                    f"  - (sim={sc:.2f}) when error matched {sig!r}, "
                    f"this strategy worked: {strat[:220]}"
                )
        out = "\n".join(lines)
        default_cap = getattr(config, "MEMORY_MAX_RECALL_CHARS", 1600)
        limit = max_chars if max_chars is not None else default_cap
        return out[:limit] if len(out) > limit else out

    def count(
        self,
        *,
        owner_id: str | None = None,
        project_id: str | None = None,
        eval_arm: str | None = None,
    ) -> int:
        now = float(self._clock())
        with self._lock:
            self._sync_from_sqlite_unlocked()
            return sum(
                1
                for e in self._entries
                if self._entry_matches_scope(
                    e,
                    kind=None,
                    owner_id=owner_id,
                    project_id=project_id,
                    eval_arm=eval_arm,
                    now=now,
                )
            )

    def all_entries(
        self,
        *,
        owner_id: str | None = None,
        project_id: str | None = None,
        eval_arm: str | None = None,
    ) -> list[MemoryEntry]:
        now = float(self._clock())
        with self._lock:
            self._sync_from_sqlite_unlocked()
            return [
                e
                for e in self._entries
                if self._entry_matches_scope(
                    e,
                    kind=None,
                    owner_id=owner_id,
                    project_id=project_id,
                    eval_arm=eval_arm,
                    now=now,
                )
            ]


_OPEN_STORES: weakref.WeakSet[VectorStore] = weakref.WeakSet()


def _close_all_open_stores() -> None:
    for st in list(_OPEN_STORES):
        with contextlib.suppress(Exception):
            st.close()


atexit.register(_close_all_open_stores)


class VectorStoreManager:
    """Bounded LRU manager sharing VectorStore instances per active namespace (T37)."""

    def __init__(self, max_cached: int | None = None) -> None:
        self._max_cached = max(
            1, int(max_cached or getattr(config, "MEMORY_MAX_CACHED_NAMESPACES", 16))
        )
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._sender: threading.Thread | None = None
        self._stores: OrderedDict[tuple[str, str, str], VectorStore] = OrderedDict()

    def get(
        self,
        persist_dir: Path,
        *,
        embedder: str = "local_hash",
        dim: int = _EMBED_DIM,
    ) -> VectorStore:
        key = (str(Path(persist_dir).resolve()), embedder, str(dim))
        with self._lock:
            if key in self._stores:
                self._stores.move_to_end(key)
                return self._stores[key]
            store = VectorStore(persist_dir=persist_dir, dim=dim, embedder=embedder)
            self._stores[key] = store
            from backend.db import turso

            if turso.is_configured() and self._sender is None:
                self._stop.clear()
                self._sender = threading.Thread(target=self._drain, daemon=True)
                self._sender.start()
            while len(self._stores) > self._max_cached:
                _, evicted = self._stores.popitem(last=False)
                evicted.close()
            return store

    def _drain(self) -> None:
        while not self._stop.wait(1):
            with self._lock:
                stores = list(self._stores.values())
            for store in stores:
                if self._stop.is_set():
                    return
                with contextlib.suppress(Exception):
                    if store.outbox_pending_count():
                        store.flush_outbox()

    def close_all(self) -> None:
        self._stop.set()
        if self._sender:
            self._sender.join()
            self._sender = None
        with self._lock:
            while self._stores:
                _, st = self._stores.popitem(last=False)
                st.close()

    def size(self) -> int:
        with self._lock:
            return len(self._stores)


def error_signature(traceback_text: str) -> str:
    """Return a normalized exception signature for RAG."""
    for line in reversed(traceback_text.splitlines()):
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^([A-Z]\w*(?:Error|Exception|Warning))\b", s)
        if m:
            return m.group(1)
        if "Error" in s or "Exception" in s:
            return s.split(":", 1)[0][:80]
    return "<unknown>"

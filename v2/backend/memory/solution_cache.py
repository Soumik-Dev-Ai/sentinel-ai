"""Verified solution cache with strict owner/verifier/input isolation (T48)."""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

_CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS verified_solutions (
    cache_key TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    eval_arm TEXT NOT NULL,
    goal TEXT NOT NULL,
    inputs_digest TEXT NOT NULL,
    runtime TEXT NOT NULL,
    dependency_version TEXT NOT NULL,
    verifier_digest TEXT NOT NULL,
    policy_digest TEXT NOT NULL,
    entry_file TEXT NOT NULL,
    files_json TEXT NOT NULL,
    verification_report_json TEXT NOT NULL,
    model_ids_json TEXT NOT NULL,
    created_ts REAL NOT NULL,
    expires_at REAL
);
CREATE INDEX IF NOT EXISTS idx_sol_scope
ON verified_solutions(owner_id, project_id, eval_arm, runtime);
"""


def compute_inputs_digest(
    workspace: Path | None,
    input_files: list[str] | None = None,
    input_text: str | None = None,
) -> str:
    """Hash caller input files and inline input text deterministically."""
    h = hashlib.sha256()
    if input_text:
        h.update(f"text:{input_text}".encode())
    if workspace is not None and workspace.exists():
        for rel in sorted(input_files or []):
            fp = workspace / rel
            if fp.exists() and fp.is_file():
                h.update(f"file:{rel}:{fp.stat().st_size}:".encode())
                h.update(fp.read_bytes())
            else:
                h.update(f"missing:{rel}".encode())
    return h.hexdigest()[:24]


def compute_policy_digest(
    require_isolation: bool,
    allow_network: bool,
    wall_timeout_s: float,
    outputs: list[str] | None = None,
) -> str:
    """Hash execution sandbox & declared output requirements."""
    payload = json.dumps(
        {
            "iso": bool(require_isolation),
            "net": bool(allow_network),
            "wall": round(float(wall_timeout_s), 3),
            "outputs": sorted(outputs or []),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("ascii")).hexdigest()[:24]


def compute_solution_key(
    *,
    owner_id: str,
    project_id: str,
    eval_arm: str,
    goal: str,
    inputs_digest: str,
    runtime: str,
    dependency_version: str,
    verifier_digest: str,
    policy_digest: str,
) -> str:
    """Compute immutable cache key scoping owner, task, inputs, runtime, policy, and verifier."""
    payload = json.dumps(
        {
            "owner": owner_id,
            "project": project_id,
            "arm": eval_arm,
            "goal": " ".join(goal.strip().split()),
            "inputs": inputs_digest,
            "runtime": runtime,
            "deps": dependency_version,
            "verifier": verifier_digest,
            "policy": policy_digest,
        },
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


class SolutionCache:
    """SQLite WAL-backed exact cache of verified solutions with revalidation hooks."""

    def __init__(self, persist_dir: Path | str | None = None, *, clock: Any = None) -> None:
        self._lock = threading.RLock()
        self._clock = clock or time.time
        self._persist_dir = Path(persist_dir) if persist_dir else None
        self._db_path: str | Path = (
            self._persist_dir / "solution_cache.db" if self._persist_dir else ":memory:"
        )
        if self._persist_dir is not None:
            self._persist_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if self._persist_dir is not None:
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=15000")
            self._conn.executescript(_CACHE_SCHEMA)
            self._conn.commit()
        self._inflight: dict[str, threading.Event] = {}
        self._stats: dict[str, int] = {
            "hits": 0,
            "misses": 0,
            "false_hits": 0,
            "saved_calls": 0,
            "rejected_unverified": 0,
            "expired": 0,
            "concurrent_coalesced": 0,
        }

    def close(self) -> None:
        with self._lock, contextlib.suppress(Exception):
            self._conn.close()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total_lookups = self._stats["hits"] + self._stats["misses"]
            return {
                **self._stats,
                "hit_rate": round(self._stats["hits"] / total_lookups, 4)
                if total_lookups
                else 0.0,
            }

    def get(
        self,
        *,
        owner_id: str,
        project_id: str,
        eval_arm: str,
        goal: str,
        inputs_digest: str,
        runtime: str,
        dependency_version: str,
        verifier_digest: str,
        policy_digest: str,
    ) -> dict[str, Any] | None:
        key = compute_solution_key(
            owner_id=owner_id,
            project_id=project_id,
            eval_arm=eval_arm,
            goal=goal,
            inputs_digest=inputs_digest,
            runtime=runtime,
            dependency_version=dependency_version,
            verifier_digest=verifier_digest,
            policy_digest=policy_digest,
        )
        now = float(self._clock())
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM verified_solutions WHERE cache_key = ?", (key,)
            ).fetchone()
            if row is None:
                self._stats["misses"] += 1
                return None
            exp = row["expires_at"]
            if exp is not None and now >= float(exp):
                self._conn.execute("DELETE FROM verified_solutions WHERE cache_key = ?", (key,))
                self._conn.commit()
                self._stats["expired"] += 1
                self._stats["misses"] += 1
                return None
            files = json.loads(row["files_json"])
            if not isinstance(files, dict) or not files:
                self._stats["misses"] += 1
                return None
            self._stats["hits"] += 1
            return {
                "cache_key": key,
                "entry_file": row["entry_file"],
                "files": files,
                "verification_report": json.loads(row["verification_report_json"]),
                "model_ids": json.loads(row["model_ids_json"]),
                "created_ts": float(row["created_ts"]),
            }

    def put(
        self,
        *,
        owner_id: str,
        project_id: str,
        eval_arm: str,
        goal: str,
        inputs_digest: str,
        runtime: str,
        dependency_version: str,
        verifier_digest: str,
        policy_digest: str,
        entry_file: str,
        files: dict[str, str],
        verification_status: str,
        success: bool,
        verification_report: dict[str, Any] | None = None,
        model_ids: list[str] | None = None,
        ttl_seconds: float | None = None,
    ) -> bool:
        """Persist only verified, successful artifact sets into the cache."""
        if not success or verification_status != "passed" or not files:
            with self._lock:
                self._stats["rejected_unverified"] += 1
            return False
        key = compute_solution_key(
            owner_id=owner_id,
            project_id=project_id,
            eval_arm=eval_arm,
            goal=goal,
            inputs_digest=inputs_digest,
            runtime=runtime,
            dependency_version=dependency_version,
            verifier_digest=verifier_digest,
            policy_digest=policy_digest,
        )
        now = float(self._clock())
        exp = (now + float(ttl_seconds)) if (ttl_seconds is not None and ttl_seconds > 0) else None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO verified_solutions (
                    cache_key, owner_id, project_id, eval_arm, goal, inputs_digest,
                    runtime, dependency_version, verifier_digest, policy_digest,
                    entry_file, files_json, verification_report_json, model_ids_json,
                    created_ts, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    entry_file = excluded.entry_file,
                    files_json = excluded.files_json,
                    verification_report_json = excluded.verification_report_json,
                    model_ids_json = excluded.model_ids_json,
                    created_ts = excluded.created_ts,
                    expires_at = excluded.expires_at
                """,
                (
                    key,
                    owner_id,
                    project_id,
                    eval_arm,
                    goal,
                    inputs_digest,
                    runtime,
                    dependency_version,
                    verifier_digest,
                    policy_digest,
                    entry_file,
                    json.dumps(files),
                    json.dumps(verification_report or {}),
                    json.dumps(list(model_ids or [])),
                    now,
                    exp,
                ),
            )
            self._conn.commit()
        return True

    def record_saved_calls(self, count: int) -> None:
        with self._lock:
            self._stats["saved_calls"] += max(0, int(count))

    def record_false_hit(self, cache_key: str) -> None:
        with self._lock:
            self._stats["false_hits"] += 1
            self._conn.execute("DELETE FROM verified_solutions WHERE cache_key = ?", (cache_key,))
            self._conn.commit()

    def run_singleflight(self, cache_key: str, fn: Callable[[], Any]) -> Any:
        """Coalesce concurrent cold misses for the exact same cache key."""
        with self._lock:
            ev = self._inflight.get(cache_key)
            if ev is None:
                ev = threading.Event()
                self._inflight[cache_key] = ev
                leader = True
            else:
                self._stats["concurrent_coalesced"] += 1
                leader = False
        if not leader:
            ev.wait(timeout=60.0)
            return None
        try:
            return fn()
        finally:
            with self._lock:
                self._inflight.pop(cache_key, None)
                ev.set()

    def semantic_candidates(
        self,
        goal: str,
        *,
        owner_id: str,
        project_id: str,
        eval_arm: str,
        runtime: str,
        limit: int = 2,
    ) -> list[dict[str, Any]]:
        """Return token-overlap adaptation candidates within the same scope (never auto-run)."""
        q_tokens = {w for w in goal.lower().split() if len(w) >= 2}
        if not q_tokens:
            return []
        now = float(self._clock())
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT goal, entry_file, files_json, expires_at
                FROM verified_solutions
                WHERE owner_id = ? AND project_id = ? AND eval_arm = ? AND runtime = ?
                """,
                (owner_id, project_id, eval_arm, runtime),
            ).fetchall()
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            if r["expires_at"] is not None and now >= float(r["expires_at"]):
                continue
            r_tokens = {w for w in str(r["goal"]).lower().split() if len(w) >= 2}
            union = q_tokens | r_tokens
            sim = len(q_tokens & r_tokens) / len(union) if union else 0.0
            if sim >= 0.35:
                files = json.loads(r["files_json"])
                scored.append(
                    (
                        sim,
                        {
                            "goal": r["goal"],
                            "similarity": round(sim, 3),
                            "entry_file": r["entry_file"],
                            "preview": str(files.get(r["entry_file"], ""))[:400],
                        },
                    )
                )
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:limit]]

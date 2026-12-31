"""Backup, resumable batch migration, quarantine, and rollback for legacy memory stores (T35)."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any

from backend.memory.vector_store import (
    VectorStore,
    _local_embed,
    compute_content_hash,
    compute_memory_id,
)

MIGRATION_VERSION = "m06-v1"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def create_backup(source_dir: Path, backup_dir: Path) -> dict[str, Any]:
    """Copy local memory/DB files to backup_dir and write verified SHA-256 manifest."""
    src = Path(source_dir)
    dst = Path(backup_dir)
    dst.mkdir(parents=True, exist_ok=True)
    files_meta: dict[str, dict[str, Any]] = {}
    if src.exists():
        for fp in sorted(src.rglob("*")):
            if not fp.is_file():
                continue
            if fp.suffix.lower() not in (".json", ".db", ".sqlite", ".wal", ".shm"):
                continue
            rel = str(fp.relative_to(src)).replace("\\", "/")
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, target)
            files_meta[rel] = {
                "bytes": target.stat().st_size,
                "sha256": _sha256_file(target),
            }
    manifest = {
        "created_ts": time.time(),
        "migration_version": MIGRATION_VERSION,
        "file_count": len(files_meta),
        "files": files_meta,
    }
    (dst / "backup_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def restore_backup(backup_dir: Path, target_dir: Path) -> dict[str, Any]:
    """Verify backup digests and restore files cleanly into target_dir."""
    bdir = Path(backup_dir)
    tdir = Path(target_dir)
    manifest_file = bdir / "backup_manifest.json"
    if not manifest_file.exists():
        raise FileNotFoundError(f"Missing backup manifest: {manifest_file}")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    tdir.mkdir(parents=True, exist_ok=True)
    restored = 0
    for rel, info in manifest.get("files", {}).items():
        src = bdir / rel
        if not src.exists():
            raise FileNotFoundError(f"Backup file missing: {rel}")
        if _sha256_file(src) != info.get("sha256"):
            raise RuntimeError(f"Backup digest mismatch for {rel}")
        dest = tdir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        restored += 1
    return {"restored_files": restored, "verified": True}


def migrate_legacy_history(
    source_json: Path,
    target_dir: Path,
    *,
    batch_size: int = 50,
    checkpoint_path: Path | None = None,
    quarantine_path: Path | None = None,
    owner_id: str = "local",
    project_id: str = "default",
    eval_arm: str = "",
    inject_fail_after_batches: int | None = None,
) -> dict[str, Any]:
    """Resumably migrate legacy memories.json into partitioned SQLite WAL storage."""
    src_path = Path(source_json)
    tgt_dir = Path(target_dir)
    tgt_dir.mkdir(parents=True, exist_ok=True)
    ckpt = checkpoint_path or (tgt_dir / "migration_checkpoint.json")
    q_file = quarantine_path or (tgt_dir / "quarantined_rows.json")

    raw_data = json.loads(src_path.read_text(encoding="utf-8"))
    entries = raw_data.get("entries", [])
    if not isinstance(entries, list):
        raise ValueError("Legacy memory JSON 'entries' must be a list")

    state = {"next_index": 0, "migrated": 0, "duplicates": 0, "quarantined": 0}
    if ckpt.exists():
        loaded = json.loads(ckpt.read_text(encoding="utf-8"))
        state.update(loaded)

    quarantined: list[dict[str, Any]] = []
    if q_file.exists():
        quarantined = json.loads(q_file.read_text(encoding="utf-8"))
    seen_q_indices = {int(q["index"]) for q in quarantined if isinstance(q, dict) and "index" in q}

    store = VectorStore(
        persist_dir=tgt_dir, owner_id=owner_id, project_id=project_id, eval_arm=eval_arm
    )
    try:
        conn = store._conn
        assert conn is not None
        now = time.time()
        start_idx = int(state["next_index"])
        batches_done = 0

        for b_start in range(start_idx, len(entries), max(1, int(batch_size))):
            b_end = min(len(entries), b_start + max(1, int(batch_size)))
            conn.execute("BEGIN IMMEDIATE")
            for idx in range(b_start, b_end):
                row = entries[idx]
                if not isinstance(row, dict):
                    if idx not in seen_q_indices:
                        quarantined.append({"index": idx, "reason": "not_a_dict", "row": row})
                        seen_q_indices.add(idx)
                        state["quarantined"] += 1
                    continue
                kind = row.get("kind")
                goal = row.get("goal")
                summary = row.get("summary")
                if (
                    kind not in ("solved", "error")
                    or not isinstance(goal, str)
                    or not goal.strip()
                    or not isinstance(summary, str)
                ):
                    if idx not in seen_q_indices:
                        quarantined.append({"index": idx, "reason": "malformed_fields", "row": row})
                        seen_q_indices.add(idx)
                        state["quarantined"] += 1
                    continue

                err_sig = row.get("error_signature")
                strat = row.get("strategy")
                ch = compute_content_hash(kind, goal, summary, err_sig, strat)
                mid = compute_memory_id(
                    owner_id,
                    project_id,
                    eval_arm,
                    kind,
                    "local_hash",
                    store._dim,
                    store._embed_version,
                    ch,
                )
                meta = dict(row.get("metadata") or {})
                meta["migration_version"] = MIGRATION_VERSION
                meta.setdefault("legacy_id", row.get("id", ""))
                text = " ".join(p for p in (goal, summary, err_sig or "", strat or "") if p)
                vec = _local_embed(text, store._dim)

                cur = conn.execute(
                    "INSERT OR IGNORE INTO memories "
                    "(id, content_hash, owner_id, project_id, eval_arm, kind, goal, summary, "
                    "error_signature, strategy, success, provenance, verification_status, "
                    "embedder, dim, embed_version, schema_version, created_ts, updated_ts, "
                    "expires_at, deleted, metadata, vector_blob) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'legacy', 'unverified', "
                    "'local_hash', ?, ?, 2, ?, ?, NULL, 0, ?, ?)",
                    (
                        mid,
                        ch,
                        owner_id,
                        project_id,
                        eval_arm,
                        kind,
                        goal,
                        summary,
                        err_sig,
                        strat,
                        int(bool(row.get("success", True))),
                        store._dim,
                        store._embed_version,
                        float(row.get("created_ts") or now),
                        now,
                        json.dumps(meta, default=str),
                        vec.tobytes(),
                    ),
                )
                if cur.rowcount > 0:
                    state["migrated"] += 1
                else:
                    state["duplicates"] += 1

            conn.commit()
            state["next_index"] = b_end
            ckpt.write_text(json.dumps(state, indent=2), encoding="utf-8")
            q_file.write_text(json.dumps(quarantined, indent=2, default=str), encoding="utf-8")
            batches_done += 1
            if (
                inject_fail_after_batches is not None
                and batches_done >= inject_fail_after_batches
                and b_end < len(entries)
            ):
                raise RuntimeError(f"Injected migration interruption after batch {batches_done}")
    finally:
        store.close()

    return {
        "migration_version": MIGRATION_VERSION,
        "total_input": len(entries),
        **state,
        "checkpoint_path": str(ckpt),
        "quarantine_path": str(q_file),
    }


def reconcile_migration(
    source_json: Path,
    target_dir: Path,
    quarantine_path: Path | None = None,
) -> dict[str, Any]:
    """Verify counts, unique IDs, provenance, and quarantine totals match source."""
    raw = json.loads(Path(source_json).read_text(encoding="utf-8"))
    entries = raw.get("entries", [])
    q_file = quarantine_path or (Path(target_dir) / "quarantined_rows.json")
    quarantined = json.loads(q_file.read_text(encoding="utf-8")) if q_file.exists() else []

    st = VectorStore(persist_dir=Path(target_dir))
    try:
        rows = st.all_entries()
        ids = {e.id for e in rows}
    finally:
        st.close()

    return {
        "input_total": len(entries),
        "unique_migrated": len(ids),
        "quarantined_count": len(quarantined),
        "all_legacy_unverified": all(
            e.provenance == "legacy" and e.verification_status == "unverified" for e in rows
        ),
        "source_intact": Path(source_json).exists(),
    }

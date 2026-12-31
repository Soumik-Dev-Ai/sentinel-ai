"""Integration tests for Phase 06 memory durability, migration, outbox, and recall (T34-T39)."""
from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from backend.db import migrate_memory, turso
from backend.memory import vector_store as vs_mod
from backend.memory.vector_store import (
    DimensionMismatchError,
    VectorStore,
    VectorStoreManager,
    embed_texts,
)


def test_memory_identity_partitioning_and_deduplication(tmp_path: Path) -> None:
    """T34: Identical text across owners/projects/eval arms stays isolated and deduplicated."""
    st = VectorStore(persist_dir=tmp_path / "mem")
    try:
        e_alice = st.add(
            "solved",
            "quicksort array",
            "use median-of-three pivot",
            owner_id="alice",
            project_id="proj-a",
            eval_arm="ON",
            verification_status="passed",
        )
        e_bob = st.add(
            "solved",
            "quicksort array",
            "use median-of-three pivot",
            owner_id="bob",
            project_id="proj-a",
            eval_arm="ON",
        )
        e_off = st.add(
            "solved",
            "quicksort array",
            "use median-of-three pivot",
            owner_id="alice",
            project_id="proj-a",
            eval_arm="OFF",
        )
        e_proj_b = st.add(
            "solved",
            "quicksort array",
            "use median-of-three pivot",
            owner_id="alice",
            project_id="proj-b",
            eval_arm="ON",
        )
        # Duplicate within identical scope deduplicates cleanly.
        e_dup = st.add(
            "solved",
            "quicksort array",
            "use median-of-three pivot",
            owner_id="alice",
            project_id="proj-a",
            eval_arm="ON",
        )

        assert e_dup.id == e_alice.id
        assert len({e_alice.id, e_bob.id, e_off.id, e_proj_b.id}) == 4
        assert st.count(owner_id="alice", project_id="proj-a", eval_arm="ON") == 1

        alice_hits = st.query_closest(
            "quicksort array", owner_id="alice", project_id="proj-a", eval_arm="ON"
        )
        assert [e.id for e, _ in alice_hits] == [e_alice.id]
        bob_hits = st.query_closest("quicksort array", owner_id="bob")
        assert [e.id for e, _ in bob_hits] == [e_bob.id]
    finally:
        st.close()


def test_legacy_backup_resumable_migration_quarantine_and_restore(tmp_path: Path) -> None:
    """T35: Backup, crash mid-migration, resume, re-run idempotently, quarantine, and restore."""
    src_dir = tmp_path / "legacy"
    src_dir.mkdir()
    entries: list[Any] = [
        {
            "id": f"old-{i}",
            "kind": "solved" if i % 2 == 0 else "error",
            "goal": f"solve problem {i}",
            "summary": f"solution summary {i}",
            "success": True,
            "created_ts": 1000.0 + i,
            "metadata": {"i": i},
        }
        for i in range(120)
    ]
    # Add 2 exact duplicates + 3 malformed records.
    entries.extend([dict(entries[0]), dict(entries[1])])
    entries.extend(
        [
            "bad-string-row",
            {"kind": "solved", "goal": "", "summary": "x"},
            {"kind": "bad", "goal": "g", "summary": "s"},
        ]
    )

    src_json = src_dir / "memories.json"
    src_json.write_text(json.dumps({"entries": entries}), encoding="utf-8")

    backup_dir = tmp_path / "backup"
    manifest = migrate_memory.create_backup(src_dir, backup_dir)
    assert manifest["file_count"] == 1

    target_dir = tmp_path / "migrated"
    with pytest.raises(RuntimeError, match="interruption"):
        migrate_memory.migrate_legacy_history(
            src_json, target_dir, batch_size=30, inject_fail_after_batches=2
        )

    # Resume cleanly from checkpoint.
    res1 = migrate_memory.migrate_legacy_history(src_json, target_dir, batch_size=30)
    assert res1["migrated"] == 120
    assert res1["duplicates"] == 2
    assert res1["quarantined"] == 3

    # Re-running migration without checkpoint stays idempotent.
    (target_dir / "migration_checkpoint.json").unlink()
    res2 = migrate_memory.migrate_legacy_history(src_json, target_dir, batch_size=30)
    assert res2["migrated"] == 0
    assert res2["duplicates"] == 122

    rec = migrate_memory.reconcile_migration(src_json, target_dir)
    assert rec["unique_migrated"] == 120
    assert rec["quarantined_count"] == 3
    assert rec["all_legacy_unverified"] is True
    assert rec["source_intact"] is True

    # Corrupt source and verify restore from digest-checked backup.
    src_json.write_text("CORRUPTED", encoding="utf-8")
    rest = migrate_memory.restore_backup(backup_dir, src_dir)
    assert rest["verified"] is True
    assert len(json.loads(src_json.read_text(encoding="utf-8"))["entries"]) == 125


def test_embedding_dimension_guards_and_space_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T36: Validate vector dims before mutating state and isolate spaces."""
    # Inject mismatched 1536-dim API response against expected 256-dim schema.
    monkeypatch.setattr(
        vs_mod,
        "_openai_embed_sync",
        lambda texts, dim=256, model="text-embedding-3-small": (
            np.ones((len(texts), 1536), dtype=np.float32),
            "openai:text-embedding-3-small",
        ),
    )
    with pytest.raises(DimensionMismatchError):
        embed_texts(
            ["hello"],
            dim=256,
            embedder="openai:text-embedding-3-small",
            allow_fallback=False,
        )

    # With fallback allowed, degrades safely to 256-dim local_hash.
    vecs = embed_texts(["hello"], dim=256)
    assert isinstance(vecs, np.ndarray) and vecs.shape == (1, 256)

    # Direct mismatched vector insertion is rejected BEFORE touching DB or FAISS.
    st_hash = VectorStore(persist_dir=tmp_path / "spaces", dim=256, embedder="local_hash")
    try:
        with pytest.raises(DimensionMismatchError):
            st_hash.add("solved", "bad vec", "s", vector=np.ones((1, 1536), dtype=np.float32))
        assert st_hash.count() == 0

        st_hash.add("solved", "quicksort partition", "O(n log n)")
    finally:
        st_hash.close()

    # Different embedder space never returns local_hash vectors.
    st_openai = VectorStore(persist_dir=tmp_path / "spaces", dim=256, embedder="openai:3-small")
    try:
        assert st_openai.query_closest("quicksort partition") == []
    finally:
        st_openai.close()


def test_two_writer_concurrency_warm_reload_and_5k_insertion_perf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T37: Two-writer processes + fast warm reopen + <10ms median durable write at 5k."""
    monkeypatch.setattr(turso, "is_configured", lambda: False)
    monkeypatch.setenv("OPENAI_API_KEY", "")
    shared_dir = tmp_path / "shared_wal"
    w1 = VectorStore(persist_dir=shared_dir)
    w2 = VectorStore(persist_dir=shared_dir)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(
                lambda: [w1.add("solved", f"task A {i}", f"sum A {i}") for i in range(25)]
            )
            f2 = pool.submit(
                lambda: [w2.add("solved", f"task B {i}", f"sum B {i}") for i in range(25)]
            )
            f1.result(timeout=10)
            f2.result(timeout=10)

        # Spawn separate OS subprocess writing an additional entry to the same SQLite DB.
        script = (
            "from pathlib import Path; "
            "from backend.memory.vector_store import VectorStore; "
            f"s = VectorStore(persist_dir=Path({str(shared_dir)!r})); "
            "s.add('solved', 'proc writer goal', 'proc writer summary'); "
            "s.close()"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(Path(__file__).resolve().parents[3]),
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        assert proc.returncode == 0
        assert w1.count() == 51
        assert w2.count() == 51
        assert w1.query_closest("proc writer goal")
    finally:
        w1.close()
        w2.close()

    # Corpus sizing check + median durable insert latency at 5,000 entries (< 10 ms target).
    perf_dir = tmp_path / "perf_5k"
    st = VectorStore(persist_dir=perf_dir)
    try:
        # Fast bulk seed to reach 4,990 entries, then time single durable add() calls at ~5,000.
        assert st._conn is not None
        now = time.time()
        st._conn.execute("BEGIN IMMEDIATE")
        for i in range(4990):
            vec = vs_mod._local_embed(f"seed goal {i} summary {i}", 256)
            st._conn.execute(
                "INSERT INTO memories (id, content_hash, owner_id, project_id, eval_arm, kind, "
                "goal, summary, success, provenance, verification_status, embedder, dim, "
                "embed_version, schema_version, created_ts, updated_ts, deleted, metadata, "
                "vector_blob) "
                "VALUES (?, ?, 'local', 'default', '', 'solved', ?, ?, 1, 'live', 'passed', "
                "'local_hash', 256, 'v1', 2, ?, ?, 0, '{}', ?)",
                (
                    f"seed-{i:05d}",
                    f"ch-{i}",
                    f"seed goal {i}",
                    f"summary {i}",
                    now,
                    now,
                    vec.tobytes(),
                ),
            )
        st._conn.commit()
        st._sync_from_sqlite_unlocked(full_reload=True)
        assert st.count() == 4990

        latencies_ms: list[float] = []
        for i in range(10):
            t0 = time.perf_counter()
            st.add("solved", f"bench 5k {i}", f"bench summary {i}")
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        assert statistics.median(latencies_ms) < 10.0
    finally:
        st.close()

    # Warm reopen loads all 5,000 vectors from vector_blob without re-embedding!
    with patch.object(vs_mod, "embed_texts", side_effect=AssertionError("must not re-embed")):
        reopened = VectorStore(persist_dir=perf_dir)
        try:
            assert reopened.count() == 5000
        finally:
            reopened.close()

    # Bounded namespace cache evicts cleanly.
    mgr = VectorStoreManager(max_cached=2)
    try:
        mgr.get(tmp_path / "ns1")
        mgr.get(tmp_path / "ns2")
        mgr.get(tmp_path / "ns3")
        assert mgr.size() == 2
    finally:
        mgr.close_all()


def test_turso_outbox_batching_outage_and_reconciliation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T38: Offline outage queues outbox, batch flush drains via execute_many, local kept intact."""
    monkeypatch.setenv("TURSO_DATABASE_URL", "https://mock-turso.example")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "tok-test")
    turso.close_client()

    st = VectorStore(persist_dir=tmp_path / "turso_outbox")
    try:
        with patch("backend.db.turso.execute", side_effect=RuntimeError("remote offline")):
            e1 = st.add("solved", "offline one", "sum 1")
            e2 = st.add("solved", "offline two", "sum 2")
            e3 = st.add("solved", "offline three", "sum 3")
            assert st.outbox_pending_count() == 3
            # Reads work cleanly even while remote is down.
            assert len(st.query_closest("offline one", k=1)) == 1

        # Remote comes back: flush in bounded batch of 2, then 1.
        batch_sizes: list[int] = []

        def _fake_many(
            stmts: list[tuple[str, Any]], timeout: float = 10.0
        ) -> list[list[dict[str, Any]]]:
            batch_sizes.append(len(stmts))
            return [[] for _ in stmts]

        with (
            patch("backend.db.turso.execute", return_value=[]),
            patch("backend.db.turso.execute_many", side_effect=_fake_many),
        ):
            r1 = st.flush_outbox(batch_size=2)
            assert r1 == {"flushed": 2, "failed": 0, "pending": 1}
            r2 = st.flush_outbox(batch_size=2)
            assert r2 == {"flushed": 1, "failed": 0, "pending": 0}
            assert batch_sizes == [2, 1]

            # Reconcile when remote misses e3 -> requeues local-only without dropping.
            with patch(
                "backend.db.turso.execute",
                side_effect=[[{"id": e1.id}, {"id": e2.id}]],
            ):
                rec = st.reconcile_remote(limit=50)
                assert rec["local_only"] == 1
                assert rec["requeued"] == 1
                assert st.outbox_pending_count() == 1
                assert st.count() == 3
                assert e3.id in {e.id for e in st.all_entries()}
    finally:
        st.close()


def test_single_embed_recall_expiry_deletion_and_prompt_bounds(tmp_path: Path) -> None:
    """T39: Single query embed across solved/error, scope + expiry + deletion filters."""
    now = [1000.0]
    st = VectorStore(persist_dir=tmp_path / "recall", clock=lambda: now[0])
    try:
        kept = st.add(
            "solved", "binary search sorted list", "use mid=(lo+hi)//2", owner_id="alice"
        )
        st.add(
            "error",
            "binary search sorted list",
            "off-by-one",
            error_signature="IndexError",
            strategy="check hi=len-1",
            owner_id="alice",
        )
        deleted_e = st.add(
            "solved", "binary search deleted", "deleted summary", owner_id="alice"
        )
        expired_e = st.add(
            "solved",
            "binary search temp",
            "short lived",
            owner_id="alice",
            ttl_seconds=5.0,
        )
        other_owner = st.add(
            "solved", "binary search sorted list", "secret bob", owner_id="bob"
        )

        assert st.delete(deleted_e.id) is True
        now[0] += 10.0  # Expires expired_e cleanly.

        embed_calls = 0
        orig_embed = vs_mod.embed_text

        def _counting_embed(text: str, dim: int = 256) -> np.ndarray:
            nonlocal embed_calls
            embed_calls += 1
            return orig_embed(text, dim=dim)

        with patch.object(vs_mod, "embed_text", side_effect=_counting_embed):
            preamble = st.format_preamble_for_coder(
                "binary search sorted list",
                max_entries=3,
                owner_id="alice",
                max_chars=320,
            )

        assert embed_calls == 1
        assert len(preamble) <= 320
        assert "use mid=(lo+hi)//2" in preamble
        assert "secret bob" not in preamble
        assert "deleted summary" not in preamble
        assert "short lived" not in preamble
        assert expired_e.id not in {
            e.id for e, _ in st.query_closest("binary search temp", owner_id="alice")
        }
        assert other_owner.id not in {
            e.id for e, _ in st.query_closest("binary search", owner_id="alice")
        }
        assert kept.id in {
            e.id for e, _ in st.query_closest("binary search", owner_id="alice")
        }
    finally:
        st.close()

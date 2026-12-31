"""Persistent storage for Sentinel AI runs and transactional evaluation jobs (T29)."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from backend.db import turso

_DB_PATH = Path.home() / ".sentinel_ai" / "history.db"
_RUNS_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    timestamp INTEGER NOT NULL,
    goal TEXT NOT NULL,
    success INTEGER NOT NULL,
    steps INTEGER NOT NULL DEFAULT 0,
    corrections INTEGER NOT NULL DEFAULT 0,
    elapsed REAL NOT NULL DEFAULT 0,
    provider TEXT NOT NULL DEFAULT '',
    tokens INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    metadata TEXT NOT NULL DEFAULT '{}',
    owner_id TEXT NOT NULL DEFAULT 'local'
)
"""
_EVAL_JOBS_SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_jobs (
    job_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT 'local',
    status TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    current_goal TEXT NOT NULL DEFAULT '',
    sc_enabled INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 0,
    created_ts INTEGER NOT NULL,
    updated_ts INTEGER NOT NULL,
    summary_json TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT ''
)
"""
_INDEX_STMTS = (
    "CREATE INDEX IF NOT EXISTS idx_runs_timestamp ON runs(timestamp DESC)",
    "CREATE INDEX IF NOT EXISTS idx_runs_owner_ts ON runs(owner_id, timestamp DESC)",
    "CREATE INDEX IF NOT EXISTS idx_eval_jobs_owner_ts ON eval_jobs(owner_id, created_ts DESC)",
    "CREATE INDEX IF NOT EXISTS idx_eval_jobs_status ON eval_jobs(status)",
)
_INSERT_RUN_SQL = (
    "INSERT OR REPLACE INTO runs "
    "(id, timestamp, goal, success, steps, corrections, elapsed, "
    "provider, tokens, cost, metadata, owner_id) "
    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
)
_RUN_SUMMARY_COLS = (
    "id, timestamp, goal, success, steps, corrections, elapsed, provider, tokens, cost, owner_id"
)
_turso_ready = False
_turso_eval_ready = False


class EvalAlreadyRunningError(RuntimeError):
    """Raised when an atomic start claim finds another active queued/running eval job."""


class StorageWriteError(RuntimeError):
    """Raised when durable persistence fails instead of silently dropping writes."""


def _ensure_turso() -> bool:
    global _turso_ready
    if not turso.is_configured():
        return False
    if not _turso_ready:
        turso.execute(_RUNS_SCHEMA)
        with contextlib.suppress(Exception):
            turso.execute("ALTER TABLE runs ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'local'")
        _turso_ready = True
    return True


def _ensure_eval_turso() -> bool:
    global _turso_eval_ready
    if not turso.is_configured():
        return False
    _ensure_turso()
    if not _turso_eval_ready:
        turso.execute(_EVAL_JOBS_SCHEMA)
        for stmt in _INDEX_STMTS:
            with contextlib.suppress(Exception):
                turso.execute(stmt)
        _turso_eval_ready = True
    return True


def _get_conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_DB_PATH), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute(_RUNS_SCHEMA)
    conn.execute(_EVAL_JOBS_SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
    if "owner_id" not in cols:
        conn.execute("ALTER TABLE runs ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'local'")
    for stmt in _INDEX_STMTS:
        conn.execute(stmt)
    conn.commit()
    return conn


def insert_run(
    run_id: str,
    goal: str,
    success: bool,
    steps: int = 0,
    corrections: int = 0,
    elapsed: float = 0.0,
    provider: str = "",
    tokens: int = 0,
    cost: float = 0.0,
    metadata: dict[str, Any] | None = None,
    owner_id: str = "local",
) -> None:
    params = [
        run_id,
        int(time.time()),
        goal,
        int(success),
        steps,
        corrections,
        elapsed,
        provider,
        tokens,
        cost,
        json.dumps(metadata or {}),
        owner_id,
    ]
    with contextlib.suppress(Exception):
        if _ensure_turso():
            turso.execute(_INSERT_RUN_SQL, params)
            return

    conn = _get_conn()
    try:
        conn.execute(_INSERT_RUN_SQL, params)
        conn.commit()
    finally:
        conn.close()


def list_runs(
    limit: int = 50,
    offset: int = 0,
    owner_id: str | None = None,
    include_metadata: bool = False,
) -> list[dict[str, Any]]:
    cols = "*" if include_metadata else _RUN_SUMMARY_COLS
    sql = (
        f"SELECT {cols} FROM runs WHERE owner_id = ? ORDER BY timestamp DESC LIMIT ? OFFSET ?"
        if owner_id is not None
        else f"SELECT {cols} FROM runs ORDER BY timestamp DESC LIMIT ? OFFSET ?"
    )
    args: list[Any] = [owner_id, limit, offset] if owner_id is not None else [limit, offset]
    try:
        if _ensure_turso():
            return turso.execute(sql, args)
    except Exception:
        pass

    conn = _get_conn()
    try:
        rows = conn.execute(sql, tuple(args)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_run(run_id: str, owner_id: str | None = None) -> dict[str, Any] | None:
    sql = (
        "SELECT * FROM runs WHERE id = ? AND owner_id = ?"
        if owner_id is not None
        else "SELECT * FROM runs WHERE id = ?"
    )
    args: list[Any] = [run_id, owner_id] if owner_id is not None else [run_id]
    try:
        if _ensure_turso():
            rows = turso.execute(sql, args)
            return rows[0] if rows else None
    except Exception:
        pass

    conn = _get_conn()
    try:
        row = conn.execute(sql, tuple(args)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Transactional Evaluation Job Persistence (T29)
# ---------------------------------------------------------------------------


def _eval_row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    raw_sum = out.get("summary_json") or ""
    if raw_sum:
        try:
            out["last_result"] = json.loads(raw_sum)
        except Exception:
            out["last_result"] = None
    else:
        out["last_result"] = None
    out["sc_enabled"] = bool(out.get("sc_enabled", 0))
    out["running"] = out.get("status") in ("queued", "running")
    return out


def recover_interrupted_eval_jobs(now_ts: int | None = None) -> int:
    """Mark any stale queued/running eval jobs from an interrupted process cleanly."""
    ts = int(time.time()) if now_ts is None else now_ts
    with contextlib.suppress(Exception):
        if _ensure_eval_turso():
            active = turso.execute(
                "SELECT job_id FROM eval_jobs WHERE status IN ('queued', 'running')"
            )
            for r in active:
                turso.execute(
                    "UPDATE eval_jobs SET status = 'interrupted', error = ?, updated_ts = ?, "
                    "revision = revision + 1 WHERE job_id = ? AND status IN ('queued', 'running')",
                    ["Interrupted by server restart", ts, r["job_id"]],
                )
            return len(active)

    conn = _get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE eval_jobs SET status = 'interrupted', error = ?, updated_ts = ?, "
            "revision = revision + 1 WHERE status IN ('queued', 'running')",
            ("Interrupted by server restart", ts),
        )
        conn.commit()
        return int(cur.rowcount or 0)
    except Exception as exc:
        with contextlib.suppress(Exception):
            conn.rollback()
        raise StorageWriteError(f"Failed recovering eval jobs: {exc}") from exc
    finally:
        conn.close()


def claim_eval_job(job_id: str, owner_id: str = "local", total: int = 0) -> dict[str, Any]:
    """Atomically claim an exclusive evaluation job; raises EvalAlreadyRunningError if busy."""
    ts = int(time.time())
    if _ensure_eval_turso():
        active = turso.execute(
            "SELECT job_id FROM eval_jobs WHERE status IN ('queued', 'running') LIMIT 1"
        )
        if active:
            raise EvalAlreadyRunningError("Evaluation already running")
        turso.execute(
            "INSERT INTO eval_jobs (job_id, owner_id, status, progress, total, current_goal, "
            "sc_enabled, revision, created_ts, updated_ts, summary_json, error) "
            "VALUES (?, ?, 'running', 0, ?, '', 0, 1, ?, ?, '', '')",
            [job_id, owner_id, total, ts, ts],
        )
        rows = turso.execute("SELECT * FROM eval_jobs WHERE job_id = ?", [job_id])
        return _eval_row_to_dict(rows[0])

    conn = _get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        busy = conn.execute(
            "SELECT job_id FROM eval_jobs WHERE status IN ('queued', 'running') LIMIT 1"
        ).fetchone()
        if busy is not None:
            conn.rollback()
            raise EvalAlreadyRunningError("Evaluation already running")
        conn.execute(
            "INSERT INTO eval_jobs (job_id, owner_id, status, progress, total, current_goal, "
            "sc_enabled, revision, created_ts, updated_ts, summary_json, error) "
            "VALUES (?, ?, 'running', 0, ?, '', 0, 1, ?, ?, '', ?)",
            (job_id, owner_id, total, ts, ts, ""),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM eval_jobs WHERE job_id = ?", (job_id,)).fetchone()
        assert row is not None
        return _eval_row_to_dict(dict(row))
    except EvalAlreadyRunningError:
        raise
    except Exception as exc:
        with contextlib.suppress(Exception):
            conn.rollback()
        raise StorageWriteError(f"Failed claiming eval job {job_id}: {exc}") from exc
    finally:
        conn.close()


def update_eval_job(
    job_id: str,
    *,
    expected_revision: int | None = None,
    status: str | None = None,
    progress: int | None = None,
    total: int | None = None,
    current_goal: str | None = None,
    sc_enabled: bool | None = None,
    summary: dict[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """Update an evaluation job transactionally with optional optimistic revision check."""
    ts = int(time.time())
    sets: list[str] = ["updated_ts = ?", "revision = revision + 1"]
    params: list[Any] = [ts]
    if status is not None:
        sets.append("status = ?")
        params.append(status)
    if progress is not None:
        sets.append("progress = ?")
        params.append(int(progress))
    if total is not None:
        sets.append("total = ?")
        params.append(int(total))
    if current_goal is not None:
        sets.append("current_goal = ?")
        params.append(current_goal)
    if sc_enabled is not None:
        sets.append("sc_enabled = ?")
        params.append(int(bool(sc_enabled)))
    if summary is not None:
        sets.append("summary_json = ?")
        params.append(json.dumps(summary))
    if error is not None:
        sets.append("error = ?")
        params.append(error)

    where = "job_id = ?"
    params.append(job_id)
    if expected_revision is not None:
        where += " AND revision = ?"
        params.append(int(expected_revision))

    sql = f"UPDATE eval_jobs SET {', '.join(sets)} WHERE {where}"

    if _ensure_eval_turso():
        turso.execute(sql, params)
        rows = turso.execute("SELECT * FROM eval_jobs WHERE job_id = ?", [job_id])
        if not rows:
            raise StorageWriteError(f"Evaluation job not found: {job_id}")
        return _eval_row_to_dict(rows[0])

    conn = _get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(sql, tuple(params))
        if cur.rowcount == 0:
            conn.rollback()
            raise StorageWriteError(
                f"Evaluation job {job_id} update conflict (revision={expected_revision})"
            )
        conn.commit()
        row = conn.execute("SELECT * FROM eval_jobs WHERE job_id = ?", (job_id,)).fetchone()
        assert row is not None
        return _eval_row_to_dict(dict(row))
    except StorageWriteError:
        raise
    except Exception as exc:
        with contextlib.suppress(Exception):
            conn.rollback()
        raise StorageWriteError(f"Failed updating eval job {job_id}: {exc}") from exc
    finally:
        conn.close()


def get_eval_job(job_id: str) -> dict[str, Any] | None:
    if _ensure_eval_turso():
        rows = turso.execute("SELECT * FROM eval_jobs WHERE job_id = ?", [job_id])
        return _eval_row_to_dict(rows[0]) if rows else None

    conn = _get_conn()
    try:
        row = conn.execute("SELECT * FROM eval_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return _eval_row_to_dict(dict(row)) if row else None
    finally:
        conn.close()


def get_latest_eval_status(owner_id: str | None = None, *, compact: bool = False) -> dict[str, Any]:
    """Return latest evaluation job formatted for status polling without JSON races."""
    # Avoid transferring and decoding the entire report on each browser poll.
    columns = (
        "job_id, owner_id, status, progress, total, current_goal, sc_enabled, revision, "
        "created_ts, updated_ts, error" if compact else "*"
    )
    where = " WHERE owner_id = ?" if owner_id is not None else ""
    sql = f"SELECT {columns} FROM eval_jobs{where} ORDER BY created_ts DESC, revision DESC LIMIT 1"
    args: tuple[Any, ...] = (owner_id,) if owner_id is not None else ()
    try:
        if _ensure_eval_turso():
            rows = turso.execute(sql, list(args))
            if rows:
                return _eval_row_to_dict(rows[0])
    except Exception:
        pass

    conn = _get_conn()
    try:
        row = conn.execute(sql, args).fetchone()
        if row is not None:
            return _eval_row_to_dict(dict(row))
    finally:
        conn.close()

    return {
        "job_id": None,
        "running": False,
        "status": "idle",
        "owner_id": owner_id or "local",
        "progress": 0,
        "total": 0,
        "current_goal": "",
        "sc_enabled": False,
        "revision": 0,
        "last_result": None,
        "error": "",
    }


def list_eval_jobs(
    limit: int = 50, offset: int = 0, owner_id: str | None = None
) -> list[dict[str, Any]]:
    sql = (
        "SELECT * FROM eval_jobs WHERE owner_id = ? ORDER BY created_ts DESC LIMIT ? OFFSET ?"
        if owner_id is not None
        else "SELECT * FROM eval_jobs ORDER BY created_ts DESC LIMIT ? OFFSET ?"
    )
    args: tuple[Any, ...] = (owner_id, limit, offset) if owner_id is not None else (limit, offset)
    conn = _get_conn()
    try:
        rows = conn.execute(sql, args).fetchall()
        return [_eval_row_to_dict(dict(r)) for r in rows]
    finally:
        conn.close()

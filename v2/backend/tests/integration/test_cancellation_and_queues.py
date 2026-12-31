"""Tests for T27 (cancellation), T28 (bounded pools/queues), and T29 (eval_jobs & pagination)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.db import store as db_store
from backend.db.store import (
    EvalAlreadyRunningError,
    StorageWriteError,
    claim_eval_job,
    get_eval_job,
    get_run,
    insert_run,
    list_runs,
    recover_interrupted_eval_jobs,
    update_eval_job,
)
from backend.execution.worker import ExecutionService, SubprocessWorkerBackend
from backend.llm.contracts import Provider, Reply
from backend.llm.router import LLMRouter
from backend.memory.vector_store import VectorStore
from backend.orchestrator.base import AgentContext
from backend.orchestrator.escalation import EscalationManager
from backend.orchestrator.pipeline import MultiAgentPipeline
from backend.server import server as srv
from backend.server.access import AccessController
from backend.server.jobs import BoundedEventQueue, BoundedJobPools, CapacityExceededError


class _CallableProvider(Provider):
    def __init__(self, fn: Any, name: str = "fake", model: str = "deepseek-chat") -> None:
        self._name = name
        self._fn = fn
        self.model = model

    @property
    def name(self) -> str:
        return self._name

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        stream_callback: Any = None,
    ) -> Reply:
        return self._fn(messages)


def test_cancel_pipeline_during_planning_backoff_and_escalation(tmp_path: Path) -> None:
    # A. Slow planning aborted promptly by cancel() without extra LLM calls or memory writes.
    calls_a = 0

    def _slow_plan(_msgs: Any) -> Reply:
        nonlocal calls_a
        calls_a += 1
        time.sleep(0.8)
        return Reply(thought="{}", action=None, finish_reason="stop")

    mem_a = VectorStore(persist_dir=tmp_path / "mem_a")
    pipe_a = MultiAgentPipeline(
        router=LLMRouter(providers=[_CallableProvider(_slow_plan)]),
        memory=mem_a,
        config={"max_total_tokens": 50_000, "max_total_cost_usd": 1.0},
    )
    threading.Timer(0.05, pipe_a.cancel).start()
    t0 = time.monotonic()
    res_a = pipe_a.run(goal="Slow plan cancel", workspace=tmp_path / "ws_a")
    dt_a = time.monotonic() - t0
    assert res_a["status"] == "cancelled"
    assert res_a["success"] is False
    assert calls_a <= 1
    assert dt_a < 0.7
    assert mem_a.all_entries() == []

    # B. Interruptible retry backoff wakes early on cancel() without starting attempt 2.
    calls_b = 0

    def _backoff_script(_msgs: Any) -> Reply:
        nonlocal calls_b
        calls_b += 1
        if calls_b == 1:
            return Reply(
                thought=json.dumps(
                    {
                        "paths": [
                            {
                                "id": "P1",
                                "description": "direct",
                                "steps": ["code", "run"],
                                "confidence": 0.9,
                                "rationale": "r",
                                "risks": [],
                            }
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage={"input_tokens": 10, "output_tokens": 10},
            )
        if calls_b == 2:
            return Reply(
                thought=json.dumps(
                    {
                        "subtasks": [
                            {"id": "S1", "desc": "Write main.py", "agent": "coder"},
                            {"id": "S2", "desc": "Run main.py", "agent": "executor"},
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage={"input_tokens": 10, "output_tokens": 10},
            )
        if calls_b == 3:
            return Reply(
                thought=json.dumps(
                    {
                        "rationale": "exit fail to enter retry backoff",
                        "filename": "main.py",
                        "code": "raise RuntimeError('intentional')\n",
                        "self_check": {"handles_edge_cases": True, "covers_acceptance": True},
                    }
                ),
                action=None,
                finish_reason="stop",
                usage={"input_tokens": 5, "output_tokens": 5},
            )
        return Reply(
            thought=json.dumps(
                {
                    "correctness": 8,
                    "edge_cases": 8,
                    "acceptance": 8,
                    "readability": 8,
                    "total": 85,
                    "passes": True,
                    "issues": [],
                    "fix_suggestions": [],
                    "verdict": "ACCEPT",
                }
            ),
            action=None,
            finish_reason="stop",
            usage={"input_tokens": 5, "output_tokens": 5},
        )

    mem_b = VectorStore(persist_dir=tmp_path / "mem_b")
    pipe_b = MultiAgentPipeline(
        router=LLMRouter(providers=[_CallableProvider(_backoff_script)]),
        memory=mem_b,
        execution_service=ExecutionService(isolated_backend=SubprocessWorkerBackend()),
        config={
            "max_retries_per_subtask": 2,
            "max_total_tokens": 50_000,
            "max_total_cost_usd": 1.0,
        },
    )
    orig_next = pipe_b.retry.next_strategy

    def _long_wait_strategy(*args: Any, **kwargs: Any) -> Any:
        dec = orig_next(*args, **kwargs)
        dec.wait_seconds = 1.5
        threading.Timer(0.05, pipe_b.cancel).start()
        return dec

    pipe_b.retry.next_strategy = _long_wait_strategy  # type: ignore[method-assign]
    t0 = time.monotonic()
    res_b = pipe_b.run(goal="Backoff cancel", workspace=tmp_path / "ws_b")
    dt_b = time.monotonic() - t0
    assert res_b["status"] == "cancelled"
    assert calls_b <= 4
    assert dt_b < 0.9
    assert mem_b.all_entries() == []

    # C. Waiting on EscalationManager is interrupted promptly by cancel().
    esc_mgr = EscalationManager()
    pipe_c = MultiAgentPipeline(
        router=LLMRouter(providers=[_CallableProvider(_backoff_script)]),
        memory=VectorStore(persist_dir=tmp_path / "mem_c"),
        escalation=esc_mgr,
        config={"human_review_enabled": True, "max_retries_per_subtask": 1},
    )
    esc_ctx = AgentContext(
        goal="Esc test",
        acceptance=[],
        workspace=tmp_path / "ws_c",
        router=pipe_c.router,
        bus=pipe_c.bus,
        cost=pipe_c.cost,
        memory=pipe_c.memory,
    )
    esc = esc_mgr.request(esc_ctx, "S1", "Need input", {})
    threading.Timer(0.05, pipe_c.cancel).start()
    t0 = time.monotonic()
    ans = esc_mgr.wait_until_answer(esc, cancel_event=pipe_c._cancelled)
    assert ans is None
    assert esc.status == "cancelled"
    assert (time.monotonic() - t0) < 0.5


def test_ws_disconnect_cancels_active_run_and_releases_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db_store, "_DB_PATH", tmp_path / "ws_cancel.db")
    monkeypatch.setattr(db_store.turso, "is_configured", lambda: False)
    monkeypatch.setitem(srv.app.state._state, "access", AccessController(require_auth=False))
    monkeypatch.setitem(
        srv.app.state._state,
        "jobs",
        BoundedJobPools(interactive_workers=2, interactive_max_pending=4),
    )

    started = threading.Event()
    calls = 0

    def _slow_reply(_msgs: Any) -> Reply:
        nonlocal calls
        calls += 1
        started.set()
        time.sleep(1.0)
        return Reply(thought="{}", action=None, finish_reason="stop")

    monkeypatch.setitem(
        srv.app.state._state, "router", LLMRouter(providers=[_CallableProvider(_slow_reply)])
    )
    client = TestClient(srv.app)
    with client.websocket_connect("/ws/run") as ws:
        ws.send_json({"goal": "Cancel on disconnect", "mode": "multi"})
        assert started.wait(timeout=3.0)
    # After disconnect, active slot should release cleanly once cancellation settles.
    deadline = time.monotonic() + 2.0
    while srv._access()._active_per_user.get("local", 0) > 0 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert srv._access()._active_per_user.get("local", 0) == 0


def test_bounded_job_pools_and_coalescing_event_queue() -> None:
    pools = BoundedJobPools(
        interactive_workers=1,
        interactive_max_pending=2,
        eval_workers=1,
        eval_max_pending=1,
    )
    release = threading.Event()
    try:
        f1 = pools.submit_interactive(lambda: release.wait(timeout=3.0))
        cancel_queued = threading.Event()
        cancel_queued.set()
        ran_skipped = {"called": False}
        f2 = pools.submit_interactive(
            lambda: ran_skipped.__setitem__("called", True),
            cancel_event=cancel_queued,
        )
        with pytest.raises(CapacityExceededError):
            pools.submit_interactive(lambda: None)

        # Eval pool stays independently available even while interactive queue is full!
        feval = pools.submit_eval(lambda: "eval-ok")
        assert feval.result(timeout=2.0) == "eval-ok"

        release.set()
        f1.result(timeout=2.0)
        f2.result(timeout=2.0)
        assert ran_skipped["called"] is False
    finally:
        release.set()
        pools.shutdown(wait=False)

    # Event coalescing + critical reservation + terminal log bounding.
    q = BoundedEventQueue(max_events=24, max_terminal_logs=10)
    for i in range(60):
        q.push({"type": "stream_thought", "kind": "k", "token": f"t{i} ", "seq": i})
    for i in range(30):
        q.push({"type": "terminal_line", "text": f"line {i}", "seq": 100 + i})
    q.push({"type": "error", "message": "critical error", "seq": 200})
    q.push({"type": "needs_human_review", "escalation_id": "e1", "seq": 201})
    q.push({"type": "completed", "result": {"status": "failed"}, "seq": 202})

    drained = q.pop_batch(100)
    types = [ev["type"] for ev in drained]
    assert "error" in types
    assert "needs_human_review" in types
    assert "completed" in types
    assert len(drained) <= 24
    assert q.coalesced_count >= 50

    logs: list[str] = []
    for i in range(25):
        q.append_terminal_log(logs, f"log-{i}")
    assert len(logs) == 10
    assert logs[-1] == "log-24"


def test_health_responds_fast_while_pools_saturated(monkeypatch: pytest.MonkeyPatch) -> None:
    pools = BoundedJobPools(
        interactive_workers=1,
        interactive_max_pending=2,
        eval_workers=1,
        eval_max_pending=1,
    )
    gate = threading.Event()
    monkeypatch.setitem(srv.app.state._state, "jobs", pools)
    try:
        pools.submit_interactive(lambda: gate.wait(timeout=3.0))
        pools.submit_eval(lambda: gate.wait(timeout=3.0))
        client = TestClient(srv.app)
        t0 = time.monotonic()
        resp = client.get("/health")
        dt = time.monotonic() - t0
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
        assert dt < 0.2
    finally:
        gate.set()
        pools.shutdown(wait=False)


def test_transactional_eval_jobs_recovery_conflict_and_paginated_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "phase04.db"
    monkeypatch.setattr(db_store, "_DB_PATH", db_file)
    monkeypatch.setattr(db_store.turso, "is_configured", lambda: False)

    # Seed interrupted running job as if server crashed mid-eval.
    claim_eval_job("eval-stale-1", owner_id="local", total=4)
    recovered = recover_interrupted_eval_jobs()
    assert recovered == 1
    stale = get_eval_job("eval-stale-1")
    assert stale is not None and stale["status"] == "interrupted"

    # Concurrent claim race: only one caller wins.
    winners: list[str] = []
    conflicts = 0
    race_lock = threading.Lock()

    def _race(i: int) -> None:
        nonlocal conflicts
        try:
            res = claim_eval_job(f"eval-race-{i}", owner_id="alice", total=2)
            with race_lock:
                winners.append(res["job_id"])
        except EvalAlreadyRunningError:
            with race_lock:
                conflicts += 1

    threads = [threading.Thread(target=_race, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(winners) == 1
    assert conflicts == 5

    # Optimistic revision check rejects stale updates cleanly.
    with pytest.raises(StorageWriteError):
        update_eval_job(winners[0], expected_revision=999, progress=1)

    # HTTP endpoint rejects concurrent eval cleanly when one is active.
    monkeypatch.setitem(srv.app.state._state, "access", AccessController(require_auth=False))
    client = TestClient(srv.app)
    r_busy = client.post("/api/evaluations/run", json={"custom_goals": [{"id": "g1", "spec": "x"}]})
    assert r_busy.status_code == 200
    assert r_busy.json() == {"status": "error", "message": "Evaluation already running"}

    # Complete active job so DB is clean.
    update_eval_job(winners[0], status="completed", summary={"passed": True})

    # Verify paginated list_runs omits heavy metadata while get_run loads it on demand.
    for i in range(5):
        insert_run(
            f"run-p4-{i}",
            goal=f"goal-{i}",
            success=True,
            steps=2,
            corrections=0,
            elapsed=0.5,
            provider="fake",
            tokens=50,
            cost=0.001,
            metadata={"large_trace": "x" * 2000, "idx": i},
            owner_id="local",
        )
        with sqlite3.connect(db_file) as c:
            c.execute("UPDATE runs SET timestamp = ? WHERE id = ?", (1000 + i, f"run-p4-{i}"))
            c.commit()

    page = list_runs(limit=2, offset=1, owner_id="local", include_metadata=False)
    assert len(page) == 2
    assert [r["id"] for r in page] == ["run-p4-3", "run-p4-2"]
    assert "metadata" not in page[0]
    full = get_run("run-p4-3", owner_id="local")
    assert full is not None and "metadata" in full and "large_trace" in full["metadata"]

    # Forced storage write failure surfaces StorageWriteError explicitly.
    with sqlite3.connect(db_file) as c:
        c.execute(
            "CREATE TRIGGER fail_eval_insert BEFORE INSERT ON eval_jobs "
            "BEGIN SELECT RAISE(ABORT, 'forced write error'); END;"
        )
        c.commit()
    with pytest.raises(StorageWriteError):
        claim_eval_job("eval-broken", owner_id="local")

"""Integration tests for T24 (lifecycle timing), T25 (pre-spend budgets), T26 (provenance)."""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from backend.ai_agent.runner import AgentRunner
from backend.ai_agent.working_memory import Goal
from backend.llm.contracts import Provider, Reply
from backend.llm.router import LLMRouter
from backend.memory.vector_store import VectorStore
from backend.orchestrator.base import EventBus
from backend.orchestrator.cost import BudgetExceededError, CostTracker, TokenBudget
from backend.orchestrator.pipeline import MultiAgentPipeline
from backend.telemetry.lifecycle import RunLifecycleTracker


class _ScriptProvider(Provider):
    def __init__(self, name: str, fn: Any, model: str = "deepseek-chat") -> None:
        self._name = name
        self._fn = fn
        self._model = model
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
        return self._fn(messages, self.model)


def _happy_replies(tokens_each: tuple[int, int] = (20, 30)) -> list[Reply]:
    usage = {"input_tokens": tokens_each[0], "output_tokens": tokens_each[1]}
    tot = Reply(
        thought=json.dumps(
            {
                "paths": [
                    {
                        "id": "P1",
                        "description": "direct",
                        "steps": ["write code", "run code"],
                        "confidence": 0.9,
                        "rationale": "simple",
                        "risks": [],
                    }
                ]
            }
        ),
        action=None,
        finish_reason="stop",
        usage=dict(usage),
    )
    plan = Reply(
        thought=json.dumps(
            {
                "subtasks": [
                    {"id": "S1", "desc": "Write main.py printing ok", "agent": "coder"},
                    {"id": "S2", "desc": "Run main.py", "agent": "executor"},
                ]
            }
        ),
        action=None,
        finish_reason="stop",
        usage=dict(usage),
    )
    code = Reply(
        thought=json.dumps(
            {
                "rationale": "print ok",
                "filename": "main.py",
                "code": "print('ok')\n",
                "self_check": {"handles_edge_cases": True, "covers_acceptance": True},
            }
        ),
        action=None,
        finish_reason="stop",
        usage=dict(usage),
    )
    critic = Reply(
        thought=json.dumps(
            {
                "correctness": 9,
                "edge_cases": 8,
                "acceptance": 9,
                "readability": 9,
                "total": 90,
                "passes": True,
                "issues": [],
                "fix_suggestions": [],
                "verdict": "ACCEPT",
            }
        ),
        action=None,
        finish_reason="stop",
        usage=dict(usage),
    )
    return [tot, plan, code, critic]


def test_lifecycle_tracker_merges_overlapping_spans_and_cancel_metrics() -> None:
    tracker = RunLifecycleTracker("run-1", admitted_mono=100.0)
    tracker.record_interval("generation", 100.1, 100.5, attempt_id="a1")
    tracker.record_interval("generation", 100.2, 100.7, attempt_id="a2")
    tracker.record_interval("planning", 100.0, 100.1)
    tracker.cancelled_ack_mono = 100.25
    tracker.released_mono = 100.85

    summary = tracker.summary()
    assert summary["stage_durations"]["generation"] == pytest.approx(0.6, abs=1e-5)
    assert summary["stage_durations"]["planning"] == pytest.approx(0.1, abs=1e-5)
    assert summary["cancelled_ack_offset_ms"] == pytest.approx(250.0, abs=0.1)
    assert summary["cancel_to_release_ms"] == pytest.approx(600.0, abs=0.1)


def test_pipeline_stage_durations_match_external_monotonic_timer(tmp_path: Path) -> None:
    script = _happy_replies()
    idx = 0
    lock = threading.Lock()

    def _fn(messages: list[dict[str, Any]], model: str | None) -> Reply:
        nonlocal idx
        with lock:
            cur = script[min(idx, len(script) - 1)]
            idx += 1
        if idx == 1:
            time.sleep(0.06)
        return cur

    router = LLMRouter(providers=[_ScriptProvider("fake", _fn)])
    memory = VectorStore(persist_dir=tmp_path / "mem")
    pipeline = MultiAgentPipeline(
        router=router,
        memory=memory,
        bus=EventBus(),
        config={
            "max_retries_per_subtask": 1,
            "max_total_tokens": 50_000,
            "max_total_cost_usd": 1.0,
        },
    )

    orig_exec_run = pipeline.executor.run

    def _slow_exec(*args: Any, **kwargs: Any) -> dict[str, Any]:
        time.sleep(0.06)
        return orig_exec_run(*args, **kwargs)

    pipeline.executor.run = _slow_exec  # type: ignore[method-assign]

    t0 = time.monotonic()
    result = pipeline.run(
        goal="Print ok",
        acceptance=["stdout contains ok"],
        workspace=tmp_path / "ws",
    )
    external_elapsed = time.monotonic() - t0

    assert result["status"] == "succeeded"
    timing = result["timing"]
    assert timing["elapsed_seconds"] == pytest.approx(external_elapsed, abs=0.25)
    assert timing["stage_durations"]["planning"] >= 0.04
    assert timing["stage_durations"]["execution"] >= 0.04
    assert timing["counters"]["model_calls"] >= 4
    assert len(timing["stage_spans"]) >= 4


def test_concurrent_pipelines_isolate_router_switches_and_counters(tmp_path: Path) -> None:
    tot, plan, code, critic = _happy_replies()
    state_lock = threading.Lock()
    fail_once = {"done": False}

    def _reply_for(messages: list[dict[str, Any]]) -> Reply:
        sys_msg = str(messages[0].get("content") or "") if messages else ""
        if "ORCHESTRATOR" in sys_msg and "approach paths" in sys_msg:
            return tot
        if "CHOSEN APPROACH" in sys_msg:
            return plan
        if "CRITIC" in sys_msg:
            return critic
        return code

    def _primary(messages: list[dict[str, Any]], model: str | None) -> Reply:
        text = json.dumps(messages)
        with state_lock:
            if "TAG_RUN_A" in text and not fail_once["done"]:
                fail_once["done"] = True
                raise RuntimeError("transient 503 on primary for run A")
        return _reply_for(messages)

    def _backup(messages: list[dict[str, Any]], model: str | None) -> Reply:
        return _reply_for(messages)

    shared_router = LLMRouter(
        providers=[_ScriptProvider("primary", _primary), _ScriptProvider("backup", _backup)]
    )
    shared_memory = VectorStore(persist_dir=tmp_path / "shared_mem")

    def _run_one(goal_prefix: str, ws: Path) -> dict[str, Any]:
        pipe = MultiAgentPipeline(
            router=shared_router,
            memory=shared_memory,
            bus=EventBus(),
            config={
                "max_retries_per_subtask": 1,
                "max_total_tokens": 50_000,
                "max_total_cost_usd": 1.0,
            },
        )
        return pipe.run(
            goal=f"{goal_prefix} print ok",
            acceptance=["stdout contains ok"],
            workspace=ws,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(_run_one, "TAG_RUN_A", tmp_path / "ws_a")
        fb = pool.submit(_run_one, "TAG_RUN_B", tmp_path / "ws_b")
        res_a = fa.result(timeout=20)
        res_b = fb.result(timeout=20)

    assert res_a["status"] == "succeeded"
    assert res_b["status"] == "succeeded"
    assert res_a["timing"]["counters"]["provider_switches"] >= 1
    assert res_b["timing"]["counters"]["provider_switches"] == 0


def test_cost_tracker_atomic_reserve_concurrency_clamp_and_idempotency() -> None:
    tracker = CostTracker(budget=TokenBudget(max_total_tokens=44))
    r1 = tracker.reserve("call-1", agent="coder", estimated_input_tokens=30, max_output_tokens=10)
    assert r1.reserved_tokens == 40

    with pytest.raises(BudgetExceededError):
        tracker.reserve("call-2", agent="coder", estimated_input_tokens=5, max_output_tokens=10)

    clamped = tracker.reserve(
        "call-2", agent="coder", estimated_input_tokens=2, max_output_tokens=10, clamp=True
    )
    assert clamped.max_output_tokens == 2
    assert clamped.reserved_tokens == 4

    # Idempotent reconciliation by call_id prevents duplicate charging.
    rec1 = tracker.reconcile(
        "call-1",
        agent="coder",
        provider="fake",
        model="deepseek-chat",
        input_tokens=20,
        output_tokens=10,
    )
    rec2 = tracker.reconcile(
        "call-1",
        agent="coder",
        provider="fake",
        model="deepseek-chat",
        input_tokens=99,
        output_tokens=99,
    )
    assert rec1 is rec2
    assert tracker.snapshot()["calls"] == 1
    assert tracker.snapshot()["total_tokens"] == 30

    # Concurrent reservation stress near exact boundary (44 tokens total remaining = 10 left).
    tracker2 = CostTracker(budget=TokenBudget(max_total_tokens=44))
    wins: list[int] = []
    win_lock = threading.Lock()

    def _try(i: int) -> None:
        try:
            r = tracker2.reserve(
                f"c-{i}", agent="coder", estimated_input_tokens=15, max_output_tokens=5
            )
            with win_lock:
                wins.append(r.reserved_tokens)
        except BudgetExceededError:
            pass

    threads = [threading.Thread(target=_try, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(wins) <= 44
    assert len(wins) == 2


def test_pipeline_and_runner_enforce_token_and_cost_ceilings(tmp_path: Path) -> None:
    # A1. Token budget 44 blocks unpayable prompts pre-spend (0 calls).
    calls_a = 0

    def _fn_a(messages: list[dict[str, Any]], model: str | None) -> Reply:
        nonlocal calls_a
        calls_a += 1
        return Reply(
            thought=_happy_replies()[0].thought,
            action=None,
            finish_reason="stop",
            usage={"input_tokens": 15, "output_tokens": 20},
        )

    pipe_a = MultiAgentPipeline(
        router=LLMRouter(providers=[_ScriptProvider("fake", _fn_a)]),
        memory=VectorStore(persist_dir=tmp_path / "mem_a"),
        config={"max_total_tokens": 44, "max_total_cost_usd": None},
    )
    res_a0 = pipe_a.run(goal="Budget token strict", workspace=tmp_path / "ws_a0")
    assert res_a0["status"] == "failed"
    assert res_a0["reason"] == "budget_exhausted"
    assert calls_a == 0

    # A2. 15 estimated input tokens/call & budget 44: Call 1 uses 35, Call 2 blocked pre-spend.
    pipe_a2 = MultiAgentPipeline(
        router=LLMRouter(providers=[_ScriptProvider("fake", _fn_a)]),
        memory=VectorStore(persist_dir=tmp_path / "mem_a2"),
        config={"max_total_tokens": 44, "max_total_cost_usd": None},
    )
    pipe_a2.orchestrator._estimate_tokens = lambda _m: 15  # type: ignore[method-assign]
    res_a2 = pipe_a2.run(goal="Budget token test", workspace=tmp_path / "ws_a2")
    assert res_a2["status"] == "failed"
    assert res_a2["reason"] == "budget_exhausted"
    assert calls_a == 1
    assert res_a2["usage"]["total_tokens"] <= 44

    # B. Cost limit $0.01 enforced cleanly independently of token count.
    def _fn_b(messages: list[dict[str, Any]], model: str | None) -> Reply:
        return Reply(
            thought=_happy_replies()[0].thought,
            action=None,
            finish_reason="stop",
            usage={"input_tokens": 2000, "output_tokens": 500},  # ~$0.0135
        )

    pipe_b = MultiAgentPipeline(
        router=LLMRouter(
            providers=[_ScriptProvider("fake", _fn_b, model="anthropic/claude-3.5-sonnet")]
        ),
        memory=VectorStore(persist_dir=tmp_path / "mem_b"),
        config={"max_total_tokens": None, "max_total_cost_usd": 0.01},
    )
    pipe_b.orchestrator._estimate_tokens = lambda _m: 50  # type: ignore[method-assign]
    res_b = pipe_b.run(goal="Budget usd test", workspace=tmp_path / "ws_b")
    assert res_b["status"] == "failed"
    assert res_b["reason"] == "budget_exhausted"

    # C. AgentRunner also enforces token/cost limits per ReAct step.
    runner_calls = 0

    def _fn_runner(messages: list[dict[str, Any]], model: str | None) -> Reply:
        nonlocal runner_calls
        runner_calls += 1
        return Reply(
            thought="run step",
            action={"tool": "noop", "args": {}},
            finish_reason="stop",
            usage={"input_tokens": 25, "output_tokens": 20},
        )

    runner = AgentRunner(
        router=LLMRouter(providers=[_ScriptProvider("fake", _fn_runner)]),
        tools=[],
        max_total_tokens=44,
        max_total_cost_usd=0.01,
    )
    mem = runner.run(Goal(id="G1", spec="Test token bound"), ["Test token bound"])
    assert mem.status == "failed"
    assert mem.reason == "budget_exhausted"
    assert runner_calls == 1


def test_usage_and_cost_provenance_accounting() -> None:
    tracker = CostTracker()
    tracker.reconcile(
        "c-paid",
        agent="coder",
        provider="openrouter",
        model="deepseek-chat",
        input_tokens=100,
        output_tokens=50,
        usage_provenance="measured",
    )
    tracker.reconcile(
        "c-free",
        agent="critic",
        provider="ollama",
        model="local-ollama",
        input_tokens=200,
        output_tokens=80,
        usage_provenance="measured",
        cached=True,
    )
    tracker.reconcile(
        "c-unknown-price",
        agent="coder",
        provider="custom",
        model="mystery-model-x",
        input_tokens=100,
        output_tokens=40,
        usage_provenance="measured",
    )
    tracker.reconcile(
        "c-missing-usage",
        agent="orchestrator",
        provider="custom",
        model="deepseek-chat",
        input_tokens=None,
        output_tokens=None,
        failed=True,
    )
    tracker.reconcile(
        "c-est",
        agent="coder",
        provider="custom",
        model="deepseek-chat",
        input_tokens=60,
        output_tokens=20,
        usage_provenance="estimated",
    )

    snap = tracker.snapshot()
    assert snap["calls"] == 5
    assert snap["measured_tokens"] == 150 + 280 + 140
    assert snap["estimated_tokens"] == 80
    assert snap["unknown_usage_calls"] == 1
    assert snap["has_unknown_usage"] is True
    assert snap["unknown_cost_calls"] == 1
    assert snap["has_unknown_cost"] is True
    assert snap["cost_verified"] is False
    assert snap["failed_calls"] == 1
    assert snap["cached_calls"] == 1

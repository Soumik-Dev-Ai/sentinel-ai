import threading
import time
from types import SimpleNamespace

import pytest

from backend import config
from backend.eval_suite import EVAL_GOALS, compare_paired_runs, run_evaluation_suite
from backend.llm.contracts import Reply
from backend.llm.router import LLMRouter
from backend.orchestrator.base import Agent, AgentContext, EventBus
from backend.orchestrator.cost import BudgetExceededError, CostTracker, TokenBudget
from backend.verification.checks import evaluate_acceptance
from backend.verification.spec import compile_acceptance_spec


def test_verification_requires_substantive_evidence(tmp_path):
    (tmp_path / "input.txt").write_text("hello")
    (tmp_path / "spec.md").write_text("wrong")
    for spec, text, expected in [
        (compile_acceptance_spec([], inputs=["input.txt"]), "", "unverified"),
        (compile_acceptance_spec(["stdout equals ok", "explain in French"]), "ok", "unverified"),
        (compile_acceptance_spec(EVAL_GOALS[3]["acceptance"]), "30", "failed"),
        (compile_acceptance_spec(EVAL_GOALS[8]["acceptance"]), "", "failed"),
    ]:
        report = evaluate_acceptance(
            spec, exec_ok=True, exit_code=0, stdout=text, stderr="", workspace=tmp_path
        )
        assert report.verification == expected


def test_early_timeout_fallback_reserves_and_bounds_each_call(tmp_path):
    caps = []

    def respond(*args, **kwargs):
        caps.append(kwargs["max_tokens"])
        if len(caps) == 1:
            raise TimeoutError("immediate")
        return Reply("ok", None, "stop", {"input_tokens": 3, "output_tokens": 2})

    router = LLMRouter(
        providers=[SimpleNamespace(name=n, chat=respond) for n in ("one", "two")],
        provider_timeout=5,
    )
    cost = CostTracker(budget=TokenBudget(max_total_tokens=44))
    ctx = AgentContext("task", [], tmp_path, router, EventBus(), cost, None)
    try:
        agent = Agent()
        agent._estimate_tokens = lambda _: 3
        start = time.monotonic()
        agent._llm_chat(ctx, [{"role": "user", "content": "hello"}], stream=False)
        assert time.monotonic() - start < 2
        assert caps == [41, 38]
        assert cost.snapshot()["calls"] == 2
        assert cost.snapshot()["pending_reserved_tokens"] == 0
    finally:
        router.close()


def test_admission_failure_has_no_provider_charge(tmp_path):
    router = LLMRouter(providers=[SimpleNamespace(name="disabled", is_configured=False)])
    cost = CostTracker(budget=TokenBudget(max_total_tokens=100))
    ctx = AgentContext("task", [], tmp_path, router, EventBus(), cost, None)
    try:
        with pytest.raises(RuntimeError, match="exhausted"):
            Agent()._llm_chat(ctx, [{"role": "user", "content": "hello"}], stream=False)
        snap = cost.snapshot()
        assert snap["calls"] == snap["estimated_tokens"] == snap["pending_reserved_tokens"] == 0
        assert ctx.scratch["provider_events"] == [{"category": "dispatch_blocked"}]
    finally:
        router.close()


def test_paired_protocol_keeps_negative_then_stops_on_blocked_arm(tmp_path, monkeypatch):
    from backend.orchestrator.pipeline import MultiAgentPipeline

    calls = []

    def run(self, **kwargs):
        calls.append(self._cfg["eval_arm"])
        if len(calls) > 1:
            return {"dispatch_blocked": True, "reason": "stage_error"}
        return {
            "status": "failed",
            "verification": "failed",
            "reason": "verification_failed:nonzero_exit",
            "usage": {
                "models": ["actual"],
                "cost_verified": True,
                "has_unknown_usage": False,
                "has_unknown_cost": False,
                "estimated_tokens": 0,
                "pending_reserved_tokens": 0,
                "measured_tokens": 10,
                "total_tokens": 10,
                "total_cost_usd": 0.001,
            },
        }

    monkeypatch.setattr(MultiAgentPipeline, "run", run)
    summary = run_evaluation_suite(
        tmp_path,
        router=SimpleNamespace(last_successful_model="stale"),
        pipeline_config={"eval_protocol": "paired-single-task-v1"},
    )
    assert calls == ["OFF", "ON"]
    assert summary["unstarted_arms"] == 18
    assert summary["paired_comparison"]["excluded_count"] == 1
    assert summary["paired_comparison"]["paired_count"] == 0
    assert [r["model_ids"] for r in summary["runs"]] == [["actual"], []]


def test_dollar_cap_clamps_output_and_blocks_parallel_overcommit():
    cost = CostTracker(budget=TokenBudget(max_total_cost_usd=0.01))
    res = cost.reserve(
        "a", agent="test", estimated_input_tokens=1000, max_output_tokens=10000, clamp=True
    )
    assert 2999 <= res.max_output_tokens <= 3000
    with pytest.raises(BudgetExceededError):
        cost.reserve("b", agent="test", estimated_input_tokens=100, max_output_tokens=1)


def test_paired_cost_does_not_impute_missing_spend():
    rows = [
        {
            "goal_id": "g",
            "pair_id": pair,
            "self_correction_enabled": on,
            "usage": {"total_cost_usd": 1} if on else {"has_unknown_cost": True},
        }
        for pair in ["first", "second"]
        for on in (False, True)
    ]
    result = compare_paired_runs(rows)
    assert result["paired_count"] == result["unknown_cost_pairs"] == 2
    assert result["mean_cost_delta_usd"] is None


def test_cancel_before_admission_and_shared_policy(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_SHARED_DEPLOYMENT", "1")
    assert config.default_execution_policy(require_isolation=False).isolation.require_isolation
    stop = threading.Event()
    stop.set()

    def unexpected():
        pytest.fail("cancelled jobs must not create a router")

    summary = run_evaluation_suite(tmp_path, router_factory=unexpected, cancel_event=stop)
    assert not summary["runs"]


def test_worker_protocol_and_undeclared_files(tmp_path, monkeypatch, capsys):
    import base64
    import json
    import sys

    from backend.execution.container_job import main

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "nested").mkdir()
    (inputs / "nested" / "data").write_text("42")
    (inputs / "main.py").write_text(
        "from pathlib import Path\nPath('out').write_bytes(Path('nested/data').read_bytes())"
    )
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr(
        sys, "argv", ["runner", json.dumps([[[sys.executable, "main.py"]], ["out"], 2])]
    )
    assert main(inputs) == 0
    files = json.loads(capsys.readouterr().out.split("SENTINEL_OUTPUTS=")[1])
    assert files == {"out": base64.b64encode(b"42").decode()}
    assert not (inputs / "out").exists()
    monkeypatch.setattr(sys, "argv", ["runner", json.dumps([[], ["out"], 1])])
    assert main(inputs) == 126


@pytest.mark.parametrize("frame", ['{"out":"NDI="}', '{"other":"NDI="}', '{"out":"?"}'])
def test_container_returns_only_manifest_files(tmp_path, monkeypatch, frame):
    from backend.execution.worker import (
        DockerWorkerBackend,
        ExecutionResult,
        ExecutionService,
        IsolationProbe,
    )
    from backend.execution.workspace import WorkspaceManifest, WorkspaceStager

    ws = tmp_path / "source"
    ws.mkdir()
    (ws / "main.py").write_text("print(42)")
    backend = DockerWorkerBackend()
    monkeypatch.setattr(backend, "probe", lambda policy: IsolationProbe(True, "container", "mock"))

    def run(*args):
        assert args[5][2] == "/opt/container_job.py"
        return ExecutionResult("succeeded", 0, "42\nSENTINEL_OUTPUTS=" + frame, "", "runtime")

    monkeypatch.setattr(backend, "_run_container_cmd", run)
    svc = ExecutionService(
        stager=WorkspaceStager(tmp_path / "stage", tmp_path / "artifacts"), isolated_backend=backend
    )
    manifest = WorkspaceManifest(
        run_id="example",
        attempt_id="attempt",
        sources=["main.py"],
        entry_point="main.py",
        outputs=["out"],
    )
    result = svc.execute_workspace(ws, manifest)
    if frame == '{"out":"NDI="}':
        assert result.ok and result.stdout == "42" and "out" in result.artifacts
    else:
        assert not result.ok and not result.artifacts


def test_overreported_usage_fails_closed(tmp_path):
    def fake(*args, **kwargs):
        return Reply("wrong", None, "stop", {"input_tokens": 5, "output_tokens": 70})

    router = SimpleNamespace(
        chat=fake, last_successful_model="default", last_successful_provider="fake"
    )
    ctx = AgentContext(
        "x",
        [],
        tmp_path,
        router,
        EventBus(),
        CostTracker(budget=TokenBudget(max_total_tokens=44)),
        None,
    )
    with pytest.raises(BudgetExceededError):
        Agent()._llm_chat(ctx, [{"role": "user", "content": "hi"}], stream=False)
    assert ctx.cost.snapshot()["total_tokens"] == 75


def test_entry_point_refuses_ambiguity(tmp_path):
    from backend.orchestrator.pipeline import MultiAgentPipeline

    (tmp_path / "main.py").write_text("print(1)")
    assert MultiAgentPipeline._single_source(tmp_path) == "main.py"
    (tmp_path / "newer.py").write_text("print(2)")
    with pytest.raises(ValueError):
        MultiAgentPipeline._single_source(tmp_path)


def test_default_benchmark_acceptance_matrix(tmp_path, monkeypatch):
    from backend.eval_suite import EVAL_GOALS
    from backend.orchestrator.pipeline import MultiAgentPipeline

    def verify(self, goal, acceptance, workspace, **kwargs):
        idx = next(i for i, task in enumerate(EVAL_GOALS, 1) if task["spec"] == goal)
        valid = self._cfg["self_correction_enabled"]
        for name, value in EVAL_GOALS[idx - 1].get("files", {}).items():
            assert (workspace / name).read_text() == value
        text = {
            1: "Hello World",
            2: "3628800",
            4: "3",
            5: "Syntax fixed",
            10: "3.140592653839794",
        }.get(idx, "")
        for output in acceptance.expected_outputs:
            truth = {
                3: "<html>offline fixture</html>",
                6: "offline example",
                8: "a.txt,b.txt",
                9: "# Project Spec",
            }
            (workspace / output).write_text(truth[idx] if valid else "wrong")
        if idx == 7:
            # Both submissions include a passing but insufficient self-test.
            body = "a+b" if valid else "4"
            (workspace / "test_math.py").write_text(
                f"def add(a,b): return {body}\ndef test_easy(): assert add(2,2)==4\n"
            )
        report = evaluate_acceptance(
            acceptance,
            exec_ok=True,
            exit_code=0,
            stdout=text if valid else "30",
            stderr="",
            workspace=workspace,
        )
        outcomes[idx, valid] = report.verification
        return {
            "success": valid,
            "status": "succeeded" if valid else "failed",
            "verification": report.verification,
        }

    outcomes = {}
    monkeypatch.setattr(MultiAgentPipeline, "run", verify)
    summary = run_evaluation_suite(
        tmp_path, router_factory=lambda: SimpleNamespace(last_successful_model="script")
    )
    assert summary["paired_comparison"]["rescued_on_vs_off"] == 10
    assert summary["paired_comparison"]["unknown_cost_pairs"] == 10
    assert outcomes == {
        (i, ok): "passed" if ok else "failed" for i in range(1, 11) for ok in (False, True)
    }


def test_cancel_eval_requires_owner(monkeypatch):
    from fastapi.testclient import TestClient

    from backend.server import server

    stop = threading.Event()
    monkeypatch.setitem(server._eval_cancellations, "job", ("alice", stop))
    client = TestClient(server.app)
    for user, expected in (("bob", 404), ("alice", 200)):
        identity = SimpleNamespace(user_id=user, role="user")
        monkeypatch.setattr(
            server, "_authenticate_http", lambda request, principal=identity: principal
        )
        assert client.post("/api/evaluations/job/cancel").status_code == expected
        assert stop.is_set() == (user == "alice")

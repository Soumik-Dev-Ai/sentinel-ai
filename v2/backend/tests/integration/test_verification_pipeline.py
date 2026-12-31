"""Integration tests for T19 (ingress sync), T21 (gating/memory), T22 (recovery), T23 (viewers)."""
from __future__ import annotations

import json
import sys
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.execution.worker import ExecutionPolicy, ExecutionService, IsolationPolicy
from backend.execution.workspace import WorkspaceStager
from backend.llm.contracts import Provider, Reply
from backend.llm.router import LLMRouter
from backend.memory.vector_store import VectorStore
from backend.orchestrator.base import EventBus
from backend.orchestrator.pipeline import MultiAgentPipeline
from backend.reporter.viewer_cli import render_run
from backend.reporter.viewer_html import render_html
from backend.run_contracts import extract_canonical_evidence
from backend.server import server as srv
from backend.server.access import AccessController, mint_signed_token
from backend.verification.spec import compile_acceptance_spec


class _ScriptedProvider(Provider):
    def __init__(self, replies: list[dict[str, Any] | str]) -> None:
        self._iter = iter(replies)

    @property
    def name(self) -> str:
        return "scripted"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        stream_callback: Any = None,
    ) -> Reply:
        nxt = next(self._iter, {})
        thought = nxt if isinstance(nxt, str) else nxt.get("thought", "{}")
        return Reply(thought=thought, action=None, finish_reason="stop")


def _tot_and_plan() -> list[dict[str, Any]]:
    return [
        {
            "thought": json.dumps(
                {
                    "paths": [
                        {
                            "id": "P1",
                            "description": "direct",
                            "steps": ["write", "run"],
                            "confidence": 0.9,
                            "rationale": "clean",
                            "risks": [],
                        },
                        {
                            "id": "P2",
                            "description": "alt",
                            "steps": ["write"],
                            "confidence": 0.6,
                            "rationale": "alt",
                            "risks": [],
                        },
                        {
                            "id": "P3",
                            "description": "alt2",
                            "steps": ["write"],
                            "confidence": 0.4,
                            "rationale": "low",
                            "risks": [],
                        },
                    ]
                }
            )
        },
        {
            "thought": json.dumps(
                {
                    "subtasks": [
                        {"id": "S1", "desc": "implement fib script", "agent": "coder"},
                    ]
                }
            )
        },
    ]


def _critic(verdict: str, passes: bool, total: int = 92) -> dict[str, Any]:
    return {
        "thought": json.dumps(
            {
                "correctness": 9 if passes else 3,
                "edge_cases": 9 if passes else 3,
                "acceptance": 9 if passes else 3,
                "readability": 9,
                "total": total,
                "passes": passes,
                "issues": [] if passes else ["wrong"],
                "fix_suggestions": [] if passes else ["fix"],
                "verdict": verdict,
            }
        )
    }


def _pipe(
    tmp_path: Path, replies: list[dict[str, Any] | str], max_retries: int = 3
) -> MultiAgentPipeline:
    router = LLMRouter(providers=[_ScriptedProvider(replies)])
    svc = ExecutionService(stager=WorkspaceStager(tmp_path / "_stg", tmp_path / "_art"))
    pol = ExecutionPolicy(isolation=IsolationPolicy(require_isolation=False))
    return MultiAgentPipeline(
        router=router,
        memory=VectorStore(persist_dir=tmp_path / "mem"),
        bus=EventBus(),
        execution_service=svc,
        execution_policy=pol,
        config={"max_retries_per_subtask": max_retries},
    )


def test_ingress_parity_websocket_eval_and_gradio_carry_identical_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = ["numeric equals 55"]
    expected_spec = compile_acceptance_spec(rules)
    seen_digests: list[str] = []

    class _CapturePipeline:
        def __init__(self, *args: Any, bus: EventBus | None = None, **kwargs: Any) -> None:
            self.bus = bus or EventBus()
            self.active_escalation = None

        def cancel(self) -> None:
            pass

        def run(self, goal: str, acceptance: Any = None, **kwargs: Any) -> dict[str, Any]:
            spec = compile_acceptance_spec(
                acceptance,
                inputs=kwargs.get("inputs"),
                outputs=kwargs.get("outputs"),
            )
            seen_digests.append(spec.spec_digest)
            res = {
                "schema_version": 1,
                "run_id": kwargs.get("run_id") or "r1",
                "status": "succeeded",
                "success": True,
                "verification": "passed",
                "acceptance_digest": spec.spec_digest,
                "subtasks": [],
                "metrics": {},
            }
            self.bus.emit("completed", result=res)
            return res

    # 1. WebSocket ingress
    secret = "t19-parity-secret-012345"
    access = AccessController(require_auth=True, signing_secret=secret)
    tok = mint_signed_token("alice", secret)
    monkeypatch.setattr(srv, "_access", lambda: access)
    monkeypatch.setattr(srv, "MultiAgentPipeline", _CapturePipeline)

    client = TestClient(srv.app)
    with client.websocket_connect(f"/ws/run?token={tok}") as ws:
        ws.send_json(
            {
                "type": "start",
                "goal": "sum nums",
                "acceptance": rules,
                "mode": "multi",
            }
        )
        while True:
            ev = ws.receive_json()
            if ev.get("type") == "completed":
                break

    # 2. Evaluation ingress (runs sc=False and sc=True)
    import backend.eval_suite as eval_mod
    import backend.orchestrator.pipeline as pipe_mod

    monkeypatch.setattr(pipe_mod, "MultiAgentPipeline", _CapturePipeline)
    monkeypatch.setattr(eval_mod, "LLMRouter", lambda **kw: _ScriptedProvider([]))
    eval_mod.run_evaluation_suite(
        tmp_path / "eval_out",
        custom_goals=[
            {
                "id": "g1",
                "spec": "sum nums",
                "input": "",
                "acceptance": rules,
            }
        ],
    )

    # 3. Gradio ingress via app.run_sentinel_agent
    class _DummyUI:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> _DummyUI:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def click(self, *args: Any, **kwargs: Any) -> None:
            pass

    if "gradio" not in sys.modules:
        fake_gr_app = type("_App", (), {"create_app": staticmethod(lambda b, *a, **k: None)})
        fake_gr_routes = type("_GR", (), {"App": fake_gr_app})
        fake_gr = type(
            "_G",
            (),
            {
                "Blocks": _DummyUI,
                "Column": _DummyUI,
                "Tabs": _DummyUI,
                "TabItem": _DummyUI,
                "Row": _DummyUI,
                "Textbox": _DummyUI,
                "Slider": _DummyUI,
                "Button": _DummyUI,
                "Examples": _DummyUI,
                "Markdown": _DummyUI,
                "Code": _DummyUI,
                "routes": fake_gr_routes,
            },
        )
        monkeypatch.setitem(sys.modules, "gradio", fake_gr)
        monkeypatch.setitem(sys.modules, "gradio.routes", fake_gr_routes)
        monkeypatch.setitem(
            sys.modules,
            "spaces",
            type("_SP", (), {"GPU": staticmethod(lambda **kw: (lambda f: f))})(),
        )
    sys.modules.pop("app", None)
    import app as app_mod

    monkeypatch.setattr(app_mod, "MultiAgentPipeline", _CapturePipeline)
    monkeypatch.setattr(app_mod, "LLMRouter", lambda **kw: _ScriptedProvider([]))
    app_mod.run_sentinel_agent("sum nums", acceptance_text="numeric equals 55\n")

    assert len(seen_digests) == 4
    assert set(seen_digests) == {expected_spec.spec_digest}


def test_gating_blocks_critic_approved_wrong_output_and_gates_memory_on_fib_retry(
    tmp_path: Path,
) -> None:
    # A: Critic approves wrong 42 output; requirement is 55 -> MUST fail & store no solved.
    replies_wrong = _tot_and_plan() + [
        {"thought": json.dumps({"filename": "main.py", "code": "print(42)\n"})},
        _critic("ACCEPT", True, total=95),
    ]
    ws_wrong = tmp_path / "ws_wrong"
    pipe_wrong = _pipe(tmp_path / "p_wrong", replies_wrong, max_retries=1)
    res_wrong = pipe_wrong.run(
        goal="Compute fib(10)",
        acceptance=["numeric equals 55"],
        workspace=ws_wrong,
    )
    assert res_wrong["status"] == "failed"
    assert res_wrong["success"] is False
    assert res_wrong["verification"] == "failed"
    assert [e for e in pipe_wrong.memory.all_entries() if e.kind == "solved"] == []

    # B: Broken fib first (3), then fixed (5) -> ONLY verified final enters solved.
    replies_fib = _tot_and_plan() + [
        {"thought": json.dumps({"filename": "fib.py", "code": "print(3)\n"})},
        _critic("ACCEPT", True, total=90),
        {"thought": json.dumps({"filename": "fib.py", "code": "print(5)\n"})},
        _critic("ACCEPT", True, total=96),
    ]
    ws_fib = tmp_path / "ws_fib"
    pipe_fib = _pipe(tmp_path / "p_fib", replies_fib, max_retries=3)
    res_fib = pipe_fib.run(
        goal="Compute fib(5)",
        acceptance=["numeric equals 5"],
        workspace=ws_fib,
    )
    assert res_fib["status"] == "succeeded"
    assert res_fib["verification"] == "passed"
    assert res_fib["self_corrections"] == 1
    solved = [e for e in pipe_fib.memory.all_entries() if e.kind == "solved"]
    errors = [e for e in pipe_fib.memory.all_entries() if e.kind == "error"]
    assert len(solved) == 1
    assert solved[0].metadata["verification"] == "passed"
    assert solved[0].metadata["provenance"] == "live"
    assert len(errors) >= 1


def test_setup_halt_loop_stop_and_no_sleep_after_last_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Missing input halts immediately as setup_error with 0 LLM calls.
    pipe_setup = _pipe(tmp_path / "p_setup", [])
    res_setup = pipe_setup.run(
        goal="Read nums.csv",
        inputs=["missing_fixture.csv"],
        workspace=tmp_path / "ws_setup",
    )
    assert res_setup["status"] == "failed"
    assert "setup_error" in str(res_setup.get("reason"))
    assert res_setup["metrics"]["calls"] == 0

    # 2. Repeated identical failing output stops early on attempt 2 even with max_retries=5.
    same_bad = {"thought": json.dumps({"filename": "main.py", "code": "print(42)\n"})}
    replies_loop = _tot_and_plan() + [
        same_bad,
        _critic("ACCEPT", True),
        same_bad,
        _critic("ACCEPT", True),
        same_bad,
        _critic("ACCEPT", True),
    ]
    pipe_loop = _pipe(tmp_path / "p_loop", replies_loop, max_retries=5)
    res_loop = pipe_loop.run(
        goal="Print 55",
        acceptance=["numeric equals 55"],
        workspace=tmp_path / "ws_loop",
    )
    assert res_loop["status"] == "failed"
    p1_attempts = [a for a in res_loop["attempt_history"] if a["path_id"] == "P1"]
    assert len(p1_attempts) == 2

    # 3. No backoff sleep called on final attempt after TimeoutError.
    import backend.orchestrator.pipeline as pipe_mod

    orig_sleep = pipe_mod.time.sleep
    backoff_sleeps: list[float] = []

    def _track_sleep(sec: float) -> None:
        if sec >= 0.5:
            backoff_sleeps.append(sec)
        else:
            orig_sleep(sec)

    monkeypatch.setattr(pipe_mod.time, "sleep", _track_sleep)
    replies_ext = _tot_and_plan() + [
        {"thought": json.dumps({"filename": "t.py", "code": "raise TimeoutError('slow')\n"})},
        _critic("ACCEPT", True),
    ]
    pipe_ext = _pipe(tmp_path / "p_ext", replies_ext, max_retries=1)
    res_ext = pipe_ext.run(goal="fetch", workspace=tmp_path / "ws_ext")
    assert res_ext["status"] == "failed"
    assert backoff_sleeps == []


def test_canonical_evidence_parity_and_xss_escaping_across_viewers() -> None:
    verified_pass = {
        "schema_version": 1,
        "run_id": "run-pass",
        "status": "succeeded",
        "success": True,
        "verification": "passed",
        "provenance": "live",
        "goal": {"spec": "Sum nums"},
        "final_output": "55",
        "output_artifacts": {"out.txt": {"byte_count": 2}},
        "verification_report": {"verification": "passed", "checks": []},
    }
    verified_fail = {
        "schema_version": 1,
        "run_id": "run-fail",
        "status": "failed",
        "success": False,
        "verification": "failed",
        "provenance": "live",
        "reason": "verification_failed:numeric_mismatch",
        "goal": {"spec": "<script>alert(1)</script>"},
        "final_output": "42",
        "verification_report": {
            "verification": "failed",
            "checks": [
                {
                    "name": "sum_55",
                    "status": "failed",
                    "expected": "55",
                    "observed": "<b>42</b>",
                    "reason": "numeric_mismatch",
                }
            ],
        },
        "corrections": [
            {"step_ix": 1, "mode": "<img src=x>", "strategy": "retry", "mutated_object": "c"}
        ],
    }
    legacy_old = {"final_output": "legacy run done", "success": True}

    for rec, exp_status, exp_verif, exp_prov in [
        (verified_pass, "succeeded", "passed", "live"),
        (verified_fail, "failed", "failed", "live"),
        (legacy_old, "historical", "unverified", "legacy"),
    ]:
        ev = extract_canonical_evidence(rec)
        assert ev["status"] == exp_status
        assert ev["verification"] == exp_verif
        assert ev["provenance"] == exp_prov

        from rich.console import Console

        buf = StringIO()
        render_run(rec, Console(file=buf, width=120))
        cli_txt = buf.getvalue()
        html_txt = render_html(rec)
        assert exp_status in cli_txt and exp_status in html_txt
        assert exp_verif in cli_txt and exp_verif in html_txt

    fail_html = render_html(verified_fail)
    assert "<script>" not in fail_html and "&lt;script&gt;" in fail_html
    assert "<b>" not in fail_html and "&lt;b&gt;" in fail_html
    assert "<img src=x>" not in fail_html and "&lt;img src=x&gt;" in fail_html

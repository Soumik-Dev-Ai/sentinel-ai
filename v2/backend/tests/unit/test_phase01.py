import json
import time
from types import SimpleNamespace

import pytest

from backend.ai_agent.runner import AgentRunner
from backend.ai_agent.working_memory import Goal
from backend.eval.metrics import compute_metrics
from backend.llm.contracts import Reply
from backend.llm.router import LLMRouter
from backend.memory.vector_store import VectorStore
from backend.orchestrator.base import EventBus
from backend.orchestrator.critic import Critic
from backend.orchestrator.escalation import EscalationManager
from backend.orchestrator.orchestrator import Orchestrator
from backend.orchestrator.pipeline import MultiAgentPipeline
from backend.run_contracts import RunLifecycle, RunResult, normalize_result


def test_contract_roundtrip_and_legacy():
    result = normalize_result({"success": True, "final_output": "historical"})
    assert result["provenance"] == "legacy"
    assert result["verification"] == "unverified"
    assert RunResult.model_validate_json(RunResult.model_validate(result).model_dump_json()).success
    life = RunLifecycle("run")
    life.transition("running")
    life.transition("waiting")
    life.transition("running")
    life.transition("cancelled")
    with pytest.raises(ValueError):
        life.transition("succeeded")


@pytest.mark.parametrize(
    "text",
    [
        "null",
        "[]",
        '"ACCEPT"',
        "{}",
        "{",
        '{"total":"100","passes":true}',
        '{"total":100,"passes":"false"}',
    ],
)
def test_invalid_verdicts(text):
    assert Critic()._parse_verdict(text) is None


def verdict(passes=True):
    return {
        "correctness": 9,
        "edge_cases": 9,
        "acceptance": 9,
        "readability": 9,
        "total": 90,
        "passes": passes,
        "verdict": "ACCEPT" if passes else "REJECT",
    }


def test_conflicting_verdict():
    value = verdict()
    value["passes"] = False
    assert Critic()._parse_verdict(json.dumps(value)) is None


@pytest.mark.parametrize(
    "tasks",
    [
        [],
        ["text"],
        [{"id": "S1", "desc": "test", "agent": "unknown"}],
        [{"id": "S1", "desc": "test", "agent": "coder", "filename": "../x"}],
        [{"id": "S1", "desc": "test", "agent": "coder"}] * 2,
    ],
)
def test_invalid_plans(tasks):
    assert Orchestrator()._parse_subtasks(json.dumps({"subtasks": tasks})) == []


class Provider:
    name = "script"

    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = 0

    def chat(self, *args, **kwargs):
        self.calls += 1
        value = next(self.replies)
        return Reply(
            value if isinstance(value, str) else json.dumps(value),
            None,
            "stop",
            {"input_tokens": 1, "output_tokens": 1},
        )


def plan():
    return [
        {"paths": [{"id": "P1", "description": "test", "steps": ["write"], "confidence": 0.9}]},
        {"subtasks": [{"id": "S1", "desc": "write", "agent": "coder"}]},
    ]


def pipeline(replies, **kwargs):
    return MultiAgentPipeline(
        router=LLMRouter(providers=[Provider(replies)]), memory=VectorStore(), **kwargs
    )


def test_empty_coder_then_recovery(tmp_path):
    pipe = pipeline(plan() + ["", {"filename": "main.py", "code": "print(1)"}, verdict()])
    events = []
    pipe.bus.subscribe(lambda e: events.append(e.to_dict()))
    result = pipe.run("test", workspace=tmp_path)
    assert result["status"] == "succeeded"
    assert result["self_corrections"] == 1
    assert result["attempts_total"] == 2
    assert result["verification"] == "unverified"
    assert len([e for e in events if e["type"] == "completed"]) == 1


def test_bad_critic_never_executes(tmp_path):
    pipe = pipeline(
        plan() + [{"filename": "main.py", "code": "print(1)"}, '"ACCEPT"'],
        config={"max_retries_per_subtask": 1},
    )
    pipe.executor.run = lambda *a, **k: pytest.fail("Invalid critic must block execution")
    result = pipe.run("test", workspace=tmp_path)
    assert result["status"] == "failed"
    assert result["path_history"][0]["subtasks"][0]["resolved"] is False


def test_exhausted_coder_is_terminal_failure(tmp_path):
    pipe = pipeline(plan() + ["", "", ""])
    assert pipe.run("test", workspace=tmp_path)["status"] == "failed"


def test_legacy_provider_failure_and_no_action():
    for router in [LLMRouter(providers=[]), LLMRouter(providers=[Provider(["done"])])]:
        memory = AgentRunner(router=router, tools=[]).run(Goal("id", "test"), ["work"])
        assert memory.status == "failed"
        assert not compute_metrics(memory.to_dict())["completed"]
    assert not compute_metrics({"final_output": "failure message"})["completed"]


@pytest.mark.parametrize(
    "action, expected",
    [("answer", "answered"), ("refuse", "refused"), ("cancel", "cancelled"), ("expire", "expired")],
)
def test_escalation_terminal_states(action, expected):
    manager = EscalationManager(timeout_seconds=0.02)
    ctx = SimpleNamespace(bus=EventBus())
    escalation = manager.request(ctx, "S1", "help")
    if action == "answer":
        manager.answer(escalation.id, "hint")
    if action == "refuse":
        manager.answer(escalation.id, "")
    if action == "cancel":
        manager.cancel(escalation.id)
    if action == "expire":
        time.sleep(0.03)
    answer = manager.wait_until_answer(escalation)
    assert escalation.status == expected
    assert answer == ("hint" if action == "answer" else None)
    assert not manager.answer(escalation.id, "late")
    assert not manager.has_pending_for("S1")


def test_human_answer_uses_final_attempt(tmp_path):
    pipe = pipeline(
        plan() + ["", "", {"filename": "main.py", "code": "print(1)"}, verdict()],
        config={"human_review_enabled": True},
    )
    reviews = []

    def answer(event):
        if event.type == "needs_human_review":
            reviews.append(event)
            pipe.escalation.answer(event.payload["escalation_id"], "Write the script")

    pipe.bus.subscribe(answer)
    result = pipe.run("test", workspace=tmp_path)
    assert result["success"] is True
    assert result["attempts_total"] == 3
    assert len(reviews) == 1


def test_cancelled_pipeline_cannot_succeed(tmp_path):
    pipe = pipeline(plan())
    pipe.cancel()
    result = pipe.run("test", workspace=tmp_path)
    assert result["status"] == "cancelled"
    assert not result["success"]


@pytest.mark.parametrize(
    "action,status,reason",
    [
        ("refuse", "failed", "refused"),
        ("expire", "timed_out", "expired"),
        ("cancel", "cancelled", "cancelled"),
    ],
)
def test_review_stops_run_without_extra_attempt(tmp_path, action, status, reason):
    pipe = pipeline(
        plan() + ["", ""],
        escalation=EscalationManager(timeout_seconds=0.01),
        config={"human_review_enabled": True},
    )
    reviews = []

    def respond(event):
        if event.type == "needs_human_review":
            reviews.append(event)
            if action == "refuse":
                pipe.escalation.answer(event.payload["escalation_id"], "")
            elif action == "cancel":
                pipe.cancel()

    pipe.bus.subscribe(respond)
    result = pipe.run("test", workspace=tmp_path)
    assert result["status"] == status
    assert result["reason"] == reason
    assert result["attempts_total"] == 2
    assert len(reviews) == 1
    assert not pipe.escalation.answer(reviews[0].payload["escalation_id"], "late")


def test_failed_fallback_preserves_each_path(tmp_path):
    replies = plan()
    replies[0]["paths"].append(
        {"id": "P2", "description": "fallback", "steps": ["rewrite"], "confidence": 0.5}
    )
    pipe = pipeline(replies + ["", ""], config={"max_retries_per_subtask": 1})
    result = pipe.run("test", workspace=tmp_path)
    assert result["status"] == "failed"
    assert [p["path_id"] for p in result["path_history"]] == ["P1", "P2"]
    assert len(result["attempt_history"]) == 2
    assert result["corrected_subtasks"] == 0


@pytest.mark.parametrize("status", ["failed", "cancelled", "succeeded"])
def test_event_roundtrip_and_exported_outcome(status):
    from backend.reporter.viewer_html import render_html
    from backend.run_contracts import RunEvent

    result = normalize_result({"status": status, "success": True}, "run")
    event = RunEvent(type="completed", run_id="run", seq=1, result=result)
    restored = RunEvent.model_validate_json(event.model_dump_json())
    assert restored.result.status == status
    assert restored.result.success == (status == "succeeded")
    report = render_html(result)
    assert f"Outcome: {status}" in report
    assert "Verification: unverified" in report
    assert "Outcome: historical" in render_html({"final_output": "old failure"})

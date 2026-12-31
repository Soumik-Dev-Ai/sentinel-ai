"""Integration tests for Phase 07 (T40-T44: registry, fixtures, ON/OFF, rollups, baseline)."""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from backend import eval_suite as eval_mod
from backend.eval.fixtures import TRUSTED_FIXTURES, run_fixture_check
from backend.eval.registry import (
    BenchmarkTask,
    SuiteValidationError,
    check_polyglot_sources,
    get_registered_suites,
    validate_suite,
)
from backend.llm.contracts import Provider, Reply
from backend.llm.router import LLMRouter


def test_suite_registry_uniqueness_versions_and_provenance() -> None:
    """T40: Verify all 4 suites, versions, provenance labels, duplicate checks, and parity."""
    suites = get_registered_suites()
    assert len(suites["default_10"]) == 10
    assert len(suites["historical_12"]) == 12
    assert len(suites["polyglot_18"]) == 18
    assert len(suites["legacy_yaml_3"]) == 3

    assert all(t.suite_version == "1.0.0" for ts in suites.values() for t in ts)
    assert all(t.provenance == "legacy_yaml" for t in suites["legacy_yaml_3"])
    assert any(t.provenance == "reconstructed" for t in suites["historical_12"])
    assert check_polyglot_sources()["synchronized"] is True

    # Validation rejects duplicates and missing acceptance/spec.
    dup = [suites["default_10"][0], suites["default_10"][0]]
    with pytest.raises(SuiteValidationError, match="Duplicate"):
        validate_suite(dup)

    missing_req = [
        BenchmarkTask(
            id="x1",
            suite_id="s",
            suite_version="1",
            task_version="1",
            language="python",
            spec="run",
            acceptance=[],
            outputs=[],
        )
    ]
    with pytest.raises(SuiteValidationError, match="acceptance"):
        validate_suite(missing_req)


def test_trusted_fixtures_known_good_vs_known_bad_and_missing_setup(tmp_path: Path) -> None:
    """T41: Verify fixtures pass known-good, fail known-bad, and block missing setup."""
    for fid, fix in TRUSTED_FIXTURES.items():
        if fix.language == "javascript" and shutil.which("node") is None:
            continue

        good = run_fixture_check(fix, tmp_path / f"{fid}_good", variant="good", include_inputs=True)
        assert good["status"] == "succeeded", f"{fid} good failed: {good}"
        assert good["verification"] == "passed"

        bad = run_fixture_check(fix, tmp_path / f"{fid}_bad", variant="bad", include_inputs=True)
        assert bad["status"] == "failed", f"{fid} bad earned false pass!"
        assert bad["verification"] == "failed"

        if fix.inputs:
            setup_err = run_fixture_check(
                fix, tmp_path / f"{fid}_noin", variant="good", include_inputs=False
            )
            assert setup_err["status"] == "failed"
            assert setup_err["report"]["failure_stage"] == "setup"
            assert "missing_input" in str(setup_err["reason"] or "")


class _BenchmarkProvider(Provider):
    def __init__(self, fn: Any, model: str = "deepseek-chat") -> None:
        self._fn = fn
        self._model = model

    @property
    def name(self) -> str:
        return "bench_mock"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: Any = None,
        response_schema: Any = None,
        stream_callback: Any = None,
        **kwargs: Any,
    ) -> Reply:
        return self._fn(messages)


def test_on_off_comparability_and_no_off_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T42: OFF disables ToT fallback & retries; order alternates cleanly with isolated memory."""
    monkeypatch.setattr("backend.db.store.insert_run", lambda *a, **k: None)

    def _fn(messages: list[dict[str, Any]]) -> Reply:
        sys_msg = str(messages[0].get("content") or "") if messages else ""
        user_msg = str(messages[1].get("content") or "") if len(messages) > 1 else ""
        usage = {"input_tokens": 20, "output_tokens": 20}
        if "ORCHESTRATOR" in sys_msg and "approach paths" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "paths": [
                            {
                                "id": "P1",
                                "description": "bad path",
                                "steps": ["write failing code"],
                                "confidence": 0.95,
                                "rationale": "primary",
                                "risks": [],
                            },
                            {
                                "id": "P2",
                                "description": "good fallback path",
                                "steps": ["write passing code"],
                                "confidence": 0.70,
                                "rationale": "backup",
                                "risks": [],
                            },
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CHOSEN APPROACH" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "subtasks": [
                            {"id": "S1", "desc": "write bad first", "agent": "coder"},
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CRITIC" in sys_msg:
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
                usage=usage,
            )
        # First attempt produces wrong answer; backup path / retry prints 42.
        if "write passing code" in user_msg or "recent_failures" in user_msg:
            code = "print('OK_RESCUED')\n"
        else:
            code = "print('WRONG')\n"
        return Reply(
            thought=json.dumps(
                {
                    "rationale": "step",
                    "filename": "main.py",
                    "code": code,
                    "self_check": {"handles_edge_cases": True, "covers_acceptance": True},
                }
            ),
            action=None,
            finish_reason="stop",
            usage=usage,
        )

    custom = [
        {
            "id": "g_pair_0",
            "spec": "Print OK_RESCUED",
            "acceptance": ["stdout contains OK_RESCUED"],
        },
        {
            "id": "g_pair_1",
            "spec": "Print OK_RESCUED",
            "acceptance": ["stdout contains OK_RESCUED"],
        },
    ]
    router = LLMRouter(providers=[_BenchmarkProvider(_fn)])
    try:
        summary = eval_mod.run_evaluation_suite(
            tmp_path / "ab_reports",
            custom_goals=custom,
            router=router,
            balance_order=True,
            seed=42,
        )
    finally:
        router.close()

    by_mode = {(r["goal_id"], r["self_correction_enabled"]): r for r in summary["runs"]}
    assert by_mode[("g_pair_0", False)]["pair_order"] == "OFF_then_ON"
    assert by_mode[("g_pair_1", False)]["pair_order"] == "ON_then_OFF"

    # OFF fails without hidden ToT fallback or retries; ON rescues cleanly!
    run_dir = tmp_path / "ab_reports" / summary["run_name"]
    off_trace = json.loads((run_dir / "g_pair_0_no_sc.json").read_text(encoding="utf-8"))
    on_trace = json.loads((run_dir / "g_pair_0_with_sc.json").read_text(encoding="utf-8"))
    assert off_trace["verification"] == "failed"
    assert len(off_trace["path_history"]) == 1
    assert off_trace["self_corrections"] == 0
    assert on_trace["verification"] == "passed"
    assert summary["paired_comparison"]["rescued_on_vs_off"] == 2


def test_raw_rollup_preserves_crash_delay_and_unknown_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T43: Crashes preserve elapsed delay, missing pricing stays unknown, summary regenerable."""
    monkeypatch.setattr("backend.db.store.insert_run", lambda *a, **k: None)

    def _fn_unknown_price(messages: list[dict[str, Any]]) -> Reply:
        sys_msg = str(messages[0].get("content") or "") if messages else ""
        if "ORCHESTRATOR" in sys_msg and "approach paths" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "paths": [
                            {
                                "id": "P1",
                                "description": "fast",
                                "steps": ["write", "run"],
                                "confidence": 0.9,
                                "rationale": "ok",
                                "risks": [],
                            }
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage={"input_tokens": 10, "output_tokens": 10},
            )
        if "CHOSEN APPROACH" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "subtasks": [
                            {"id": "S1", "desc": "Print DONE", "agent": "coder"},
                            {"id": "S2", "desc": "Run", "agent": "executor"},
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage={"input_tokens": 10, "output_tokens": 10},
            )
        if "CRITIC" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "correctness": 9,
                        "edge_cases": 9,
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
                usage={"input_tokens": 10, "output_tokens": 10},
            )
        return Reply(
            thought=json.dumps(
                {
                    "rationale": "ok",
                    "filename": "main.py",
                    "code": "print('DONE')\n",
                    "self_check": {"handles_edge_cases": True, "covers_acceptance": True},
                }
            ),
            action=None,
            finish_reason="stop",
            usage={"input_tokens": 10, "output_tokens": 10},
        )

    from backend.orchestrator.pipeline import MultiAgentPipeline

    orig_run = MultiAgentPipeline.run

    def _delayed_crash_on_g2(self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if "CRASH_GOAL" in str(kwargs.get("goal") or ""):
            time.sleep(0.08)
            raise RuntimeError("boom after delay")
        return orig_run(self, *args, **kwargs)

    monkeypatch.setattr(MultiAgentPipeline, "run", _delayed_crash_on_g2)

    custom = [
        {"id": "g_ok", "spec": "Print DONE", "acceptance": ["stdout contains DONE"]},
        {"id": "g_crash", "spec": "CRASH_GOAL", "acceptance": ["stdout contains DONE"]},
    ]
    router = LLMRouter(providers=[_BenchmarkProvider(_fn_unknown_price, model="mystery-model-x")])
    try:
        summary = eval_mod.run_evaluation_suite(
            tmp_path / "rollup",
            custom_goals=custom,
            router=router,
        )
    finally:
        router.close()

    run_dir = tmp_path / "rollup" / summary["run_name"]
    crash_trace = json.loads((run_dir / "g_crash_with_sc.json").read_text(encoding="utf-8"))
    assert crash_trace["elapsed_seconds"] >= 0.06
    assert crash_trace["usage"]["has_unknown_cost"] is True
    assert summary["metrics_with_self_correction"]["has_unknown_cost"] is True
    assert summary["metrics_with_self_correction"]["total_elapsed_seconds"] >= 0.12

    # Tamper summary.json and regenerate directly from raw trace files.
    (run_dir / "summary.json").write_text("{}", encoding="utf-8")
    regen = eval_mod.regenerate_summary_from_dir(run_dir)
    assert regen["metrics_with_self_correction"]["assigned_count"] == 2
    assert (
        regen["metrics_with_self_correction"]["total_elapsed_seconds"]
        == summary["metrics_with_self_correction"]["total_elapsed_seconds"]
    )


def test_serial_vs_bounded_parallel_eval_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T44: Serial and bounded parallel execution agree on outcomes with improved throughput."""
    monkeypatch.setattr("backend.db.store.insert_run", lambda *a, **k: None)

    def _fast_fn(messages: list[dict[str, Any]]) -> Reply:
        time.sleep(0.03)
        sys_msg = str(messages[0].get("content") or "") if messages else ""
        usage = {"input_tokens": 10, "output_tokens": 10}
        if "ORCHESTRATOR" in sys_msg and "approach paths" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "paths": [
                            {
                                "id": "P1",
                                "description": "d",
                                "steps": ["write", "run"],
                                "confidence": 0.9,
                                "rationale": "ok",
                                "risks": [],
                            }
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CHOSEN APPROACH" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "subtasks": [
                            {"id": "S1", "desc": "Print OK", "agent": "coder"},
                            {"id": "S2", "desc": "Run", "agent": "executor"},
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CRITIC" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "correctness": 9,
                        "edge_cases": 9,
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
                usage=usage,
            )
        return Reply(
            thought=json.dumps(
                {
                    "rationale": "ok",
                    "filename": "main.py",
                    "code": "print('OK')\n",
                    "self_check": {"handles_edge_cases": True, "covers_acceptance": True},
                }
            ),
            action=None,
            finish_reason="stop",
            usage=usage,
        )

    custom = [
        {"id": f"par_{i}", "spec": "Print OK", "acceptance": ["stdout contains OK"]}
        for i in range(3)
    ]

    t0 = time.monotonic()
    s_sum = eval_mod.run_evaluation_suite(
        tmp_path / "serial",
        custom_goals=custom,
        router_factory=lambda: LLMRouter(providers=[_BenchmarkProvider(_fast_fn)]),
        max_workers=1,
    )
    t_serial = time.monotonic() - t0

    t1 = time.monotonic()
    p_sum = eval_mod.run_evaluation_suite(
        tmp_path / "parallel",
        custom_goals=custom,
        router_factory=lambda: LLMRouter(providers=[_BenchmarkProvider(_fast_fn)]),
        max_workers=3,
    )
    t_parallel = time.monotonic() - t1

    assert (
        s_sum["metrics_with_self_correction"]["verified_count"]
        == p_sum["metrics_with_self_correction"]["verified_count"]
        == 3
    )
    assert t_parallel < t_serial

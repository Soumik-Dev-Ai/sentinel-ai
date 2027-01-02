"""Comparable, reproducible A/B evaluation suite and raw-trace rollup engine (T40-T44)."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import random
import shutil
import statistics
import time
import uuid
from collections import Counter
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from backend import config
from backend.llm.pacing import PairedQuota
from backend.llm.router import LLMRouter
from backend.memory.vector_store import VectorStore

EVAL_GOALS: list[dict[str, Any]] = [
    {
        "id": "goal_1",
        "spec": "Write a Python script 'hello.py' that prints 'Hello World'.",
        "input": "",
        "acceptance": ["stdout equals Hello World"],
    },
    {
        "id": "goal_2",
        "spec": (
            "Write a Python script 'math_op.py' that calculates "
            "the factorial of 10 and prints the result."
        ),
        "input": "",
        "acceptance": ["numeric equals 3628800"],
    },
    {
        "id": "goal_3",
        "spec": "Copy the supplied page.html to index.html without changing its contents.",
        "files": {"page.html": "<html>offline fixture</html>"},
        "acceptance": [
            {
                "kind": "file_equals",
                "name": "html",
                "target": "index.html",
                "expected": "<html>offline fixture</html>",
            }
        ],
        "outputs": ["index.html"],
    },
    {
        "id": "goal_4",
        "spec": (
            "Write a Python script 'file_read.py' that reads 'input.txt' and "
            "counts the number of lines, then prints the count."
        ),
        "input": "Line 1\nLine 2\nLine 3",
        "acceptance": ["stdout equals 3"],
    },
    {
        "id": "goal_5",
        "spec": (
            "Write a Python script 'bad_syntax.py' that intentionally contains a syntax error "
            "(e.g. missing parenthesis on print), run it using RunPythonTool to observe the "
            "error, then fix the script to have correct syntax and print 'Syntax fixed', "
            "and run it again."
        ),
        "input": "",
        "acceptance": ["stdout equals Syntax fixed"],
    },
    {
        "id": "goal_6",
        "spec": "Read todo.json and write its title to todo.txt.",
        "files": {"todo.json": '{"title":"offline example"}'},
        "acceptance": [
            {
                "kind": "file_equals",
                "name": "title",
                "target": "todo.txt",
                "expected": "offline example",
            }
        ],
        "outputs": ["todo.txt"],
    },
    {
        "id": "goal_7",
        "spec": (
            "Write a Python script 'test_math.py' containing a function 'add(a, b)' and a test "
            "using 'assert add(2, 2) == 5'. Run the tests using RunTestsTool, observe the "
            "failure, and fix the assertion to equal 4. Run the tests again to ensure they pass."
        ),
        "input": "",
        "acceptance": [{"kind": "pytest_pass", "name": "math", "target": "test_math.py"}],
    },
    {
        "id": "goal_8",
        "spec": "Write sorted names of files in data/ separated by commas to files.txt.",
        "files": {"data/b.txt": "b", "data/a.txt": "a"},
        "acceptance": [
            {
                "kind": "file_equals",
                "name": "names",
                "target": "files.txt",
                "expected": "a.txt,b.txt",
            }
        ],
        "outputs": ["files.txt"],
    },
    {
        "id": "goal_9",
        "spec": (
            "Use the SpecCheckTool to check the specification against the generated files. "
            "Wait, just write a file 'spec.md' with the content '# Project Spec'."
        ),
        "input": "",
        "outputs": ["spec.md"],
        "acceptance": [
            {
                "kind": "file_equals",
                "name": "content",
                "target": "spec.md",
                "expected": "# Project Spec",
            }
        ],
    },
    {
        "id": "goal_10",
        "spec": (
            "Write a Python script 'calc_pi.py' that calculates an approximation of Pi using "
            "the Leibniz formula for 1000 iterations and prints the result. Run the script."
        ),
        "input": "",
        "acceptance": ["numeric equals 3.140592653839794"],
    },
]


def _extract_model_ids(result: dict[str, Any]) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    usage = result.get("usage") or {}
    if isinstance(usage, dict):
        for k in ("model", "models"):
            v = usage.get(k)
            if isinstance(v, str) and v and v not in seen:
                seen.add(v)
                found.append(v)
            elif isinstance(v, list):
                for item in v:
                    if isinstance(item, str) and item and item not in seen:
                        seen.add(item)
                        found.append(item)
        for rec in usage.get("records", []) if isinstance(usage.get("records"), list) else []:
            m = rec.get("model") if isinstance(rec, dict) else None
            if isinstance(m, str) and m and m not in seen:
                seen.add(m)
                found.append(m)
    for k in ("model_id", "model"):
        v = result.get(k)
        if isinstance(v, str) and v and v not in seen:
            seen.add(v)
            found.append(v)
    return found


def calc_arm_metrics(res_list: list[dict[str, Any]]) -> dict[str, Any]:
    """Recompute complete arm metrics exclusively from raw run traces (T43)."""
    n = len(res_list)
    if n == 0:
        return {}
    completed_count = sum(1 for r in res_list if bool(r.get("success")))
    verified_count = sum(1 for r in res_list if r.get("verification") == "passed")
    unverified_count = sum(1 for r in res_list if r.get("verification") == "unverified")
    failed_verif_count = sum(1 for r in res_list if r.get("verification") == "failed")
    elapsed_vals = [float(r.get("elapsed_seconds") or 0.0) for r in res_list]
    sorted_el = sorted(elapsed_vals)
    p95_idx = min(n - 1, max(0, int(0.95 * (n - 1))))

    total_tokens = 0
    total_cost = 0.0
    total_calls = 0
    unknown_cost_runs = 0
    total_switches = 0
    model_ids: set[str] = set()
    reasons: Counter[str] = Counter()

    for r in res_list:
        raw_usage = r.get("usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        if usage:
            total_tokens += int(usage.get("total_tokens") or 0)
            total_cost += float(usage.get("total_cost_usd") or 0.0)
            total_calls += int(usage.get("calls") or 0)
            if (
                usage.get("total_cost_usd") is None
                or usage.get("has_unknown_usage")
                or bool(usage.get("has_unknown_cost"))
                or not bool(usage.get("cost_verified", True))
            ):
                unknown_cost_runs += 1
        else:
            unknown_cost_runs += 1

        raw_timing = r.get("timing")
        timing: dict[str, Any] = raw_timing if isinstance(raw_timing, dict) else {}
        raw_counters = timing.get("counters")
        counters: dict[str, Any] = raw_counters if isinstance(raw_counters, dict) else {}
        total_switches += int(r.get("provider_switches") or counters.get("provider_switches") or 0)
        model_ids.update(r.get("model_ids") or _extract_model_ids(r))
        if not bool(r.get("success")) and r.get("reason"):
            reasons[str(r["reason"])] += 1

    total_elapsed = sum(elapsed_vals)
    return {
        "assigned_count": n,
        "completed_count": completed_count,
        "verified_count": verified_count,
        "completion_rate": round(completed_count / n, 6),
        "verified_rate": round(verified_count / n, 6),
        "unverified_count": unverified_count,
        "failed_verification_count": failed_verif_count,
        "avg_steps": sum(int(r.get("steps") or 0) for r in res_list) / n,
        "total_self_corrections": sum(int(r.get("self_corrections") or 0) for r in res_list),
        "total_elapsed_seconds": round(total_elapsed, 4),
        "avg_elapsed": round(total_elapsed / n, 4),
        "median_elapsed": round(statistics.median(elapsed_vals), 4),
        "p95_elapsed": round(sorted_el[p95_idx], 4),
        "tokens_total": total_tokens,
        "cost_total_usd": round(total_cost, 6),
        "unknown_cost_runs": unknown_cost_runs,
        "has_unknown_cost": unknown_cost_runs > 0,
        "cost_verified": unknown_cost_runs == 0,
        "total_calls": total_calls,
        "total_provider_switches": total_switches,
        "model_ids": sorted(model_ids),
        "failure_reasons": dict(reasons),
    }


def compare_paired_runs(
    results: list[dict[str, Any]],
    excluded_pairs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute paired ON vs OFF deltas and uncertainty across matched goal pairs."""
    by_goal: dict[str, dict[bool, dict[str, Any]]] = {}
    for r in results:
        gid = str(r.get("goal_id"))
        sc = bool(r.get("self_correction_enabled"))
        pair = str(r.get("pair_id") or gid)
        if sc in by_goal.setdefault(pair, {}):
            raise ValueError(f"Duplicate arm for {pair}")
        by_goal[pair][sc] = r

    excl = list(excluded_pairs or [])
    paired_ids: list[str] = []
    rescued = 0
    regressed = 0
    both_pass = 0
    both_fail = 0
    elapsed_diffs: list[float] = []
    cost_diffs: list[float] = []

    for gid, arms in sorted(by_goal.items()):
        if True not in arms or False not in arms:
            excl.append({"goal_id": gid, "reason": "incomplete_pair"})
            continue
        on_r, off_r = arms[True], arms[False]
        if any(r.get("protocol") == "paired-single-task-v1" for r in arms.values()) and (
            not all(_complete_observation(r) for r in arms.values())
            or on_r.get("protocol") != off_r.get("protocol")
            or on_r.get("acceptance_digest") != off_r.get("acceptance_digest")
            or sorted(on_r["model_ids"]) != sorted(off_r["model_ids"])
        ):
            excl.append({"goal_id": gid, "reason": "incomplete_observation"})
            continue
        if any(on_r.get(k) != off_r.get(k) for k in ("goal_id", "fixture_digest", "config_digest")):
            excl.append({"goal_id": gid, "reason": "incompatible_pair"})
            continue
        paired_ids.append(gid)
        on_ok = on_r.get("verification") == "passed"
        off_ok = off_r.get("verification") == "passed"
        if on_ok and not off_ok:
            rescued += 1
        elif off_ok and not on_ok:
            regressed += 1
        elif on_ok and off_ok:
            both_pass += 1
        else:
            both_fail += 1
        elapsed_diffs.append(
            float(on_r.get("elapsed_seconds") or 0.0) - float(off_r.get("elapsed_seconds") or 0.0)
        )
        on_usage, off_usage = on_r.get("usage") or {}, off_r.get("usage") or {}
        if all(
            u.get("total_cost_usd") is not None
            and not u.get("has_unknown_cost")
            and u.get("cost_verified", True)
            and not u.get("has_unknown_usage")
            for u in (on_usage, off_usage)
        ):
            cost_diffs.append(
                float(on_usage["total_cost_usd"]) - float(off_usage["total_cost_usd"])
            )

    n_pairs = len(paired_ids)
    mean_el_diff = round(statistics.mean(elapsed_diffs), 4) if elapsed_diffs else 0.0
    stdev_el_diff = round(statistics.stdev(elapsed_diffs), 4) if len(elapsed_diffs) > 1 else 0.0
    mean_cost_diff = round(statistics.mean(cost_diffs), 6) if cost_diffs else None
    return {
        "paired_count": n_pairs,
        "excluded_count": len(excl),
        "excluded_pairs": excl,
        "rescued_on_vs_off": rescued,
        "regressed_on_vs_off": regressed,
        "both_verified": both_pass,
        "both_failed": both_fail,
        "net_verified_lift": round((rescued - regressed) / n_pairs, 6) if n_pairs else 0.0,
        "mean_elapsed_delta_s": mean_el_diff,
        "stdev_elapsed_delta_s": stdev_el_diff,
        "mean_cost_delta_usd": mean_cost_diff,
        "unknown_cost_pairs": n_pairs - len(cost_diffs),
        "measured_cost_pairs": len(cost_diffs),
    }


def recompute_summary_from_traces(
    results: list[dict[str, Any]],
    *,
    run_name: str,
    owner_id: str = "local",
    timestamp: int = 0,
    total_goals: int | None = None,
    seed: int = 42,
    balance_order: bool = True,
    max_workers: int = 1,
    excluded_pairs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Derive a complete auditable benchmark summary from raw run trace dicts."""
    ordered = sorted(
        results, key=lambda r: (str(r.get("goal_id", "")), bool(r.get("self_correction_enabled")))
    )
    sc_results = [r for r in ordered if bool(r.get("self_correction_enabled"))]
    base_results = [r for r in ordered if not bool(r.get("self_correction_enabled"))]
    goal_count = (
        total_goals
        if total_goals is not None
        else len({str(r.get("goal_id", "")) for r in ordered})
    )
    return {
        "schema_version": 2,
        "run_name": run_name,
        "owner_id": owner_id,
        "timestamp": timestamp,
        "seed": seed,
        "balance_order": balance_order,
        "max_workers": max_workers,
        "total_goals": goal_count,
        "unstarted_arms": max(0, 2 * goal_count - len(results)),
        "metrics_with_self_correction": calc_arm_metrics(sc_results),
        "metrics_baseline": calc_arm_metrics(base_results),
        "paired_comparison": compare_paired_runs(ordered, excluded_pairs=excluded_pairs),
        "runs": [
            {
                "goal_id": r["goal_id"],
                "pair_id": r.get("pair_id"),
                "pair_order": r.get("pair_order"),
                "suite_id": r.get("suite_id"),
                "suite_version": r.get("suite_version"),
                "task_version": r.get("task_version"),
                "provenance": r.get("provenance", "live"),
                "self_correction_enabled": r["self_correction_enabled"],
                "success": r["success"],
                "status": r.get("status", "failed"),
                "verification": r.get("verification", "unverified"),
                "reason": r.get("reason"),
                "acceptance_digest": r.get("acceptance_digest"),
                "fixture_digest": r.get("fixture_digest"),
                "model_ids": r.get("model_ids") or [],
                "protocol": r.get("protocol"),
                "provider_quota": r.get("provider_quota", {}),
                "config_digest": r.get("config_digest"),
                "provider_failures": r.get("provider_failures", []),
                "dispatch_blocked": r.get("dispatch_blocked", False),
                "steps": r.get("steps", 0),
                "self_corrections": r.get("self_corrections", 0),
                "provider_switches": r.get("provider_switches", 0),
                "elapsed_seconds": round(float(r.get("elapsed_seconds") or 0.0), 4),
                "usage": r.get("usage") or {},
            }
            for r in ordered
        ],
    }


def regenerate_summary_from_dir(run_dir: Path) -> dict[str, Any]:
    """Read individual trace JSONs from `run_dir` and recompute canonical summary.json."""
    traces: list[dict[str, Any]] = []
    for fp in sorted(run_dir.glob("*.json")):
        if fp.name == "summary.json":
            continue
        traces.append(json.loads(fp.read_text(encoding="utf-8")))
    old_sum: dict[str, Any] = {}
    sum_file = run_dir / "summary.json"
    if sum_file.exists():
        old_sum = json.loads(sum_file.read_text(encoding="utf-8"))
    summary = recompute_summary_from_traces(
        traces,
        run_name=str(old_sum.get("run_name") or run_dir.name),
        owner_id=str(old_sum.get("owner_id") or "local"),
        timestamp=int(old_sum.get("timestamp") or 0),
        seed=int(old_sum.get("seed") or 42),
        balance_order=bool(old_sum.get("balance_order", True)),
        max_workers=int(old_sum.get("max_workers") or 1),
        excluded_pairs=old_sum.get("excluded_pairs"),
    )
    sum_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def _complete_observation(row: dict[str, Any]) -> bool:
    """Keep negative solutions, never score missing measurements or interrupted work."""
    usage = row.get("usage") or {}
    return bool(
        row.get("model_ids")
        and not row.get("dispatch_blocked")
        and not row.get("provider_failures")
        and row.get("provenance") == "live"
        and (
            (row.get("status"), row.get("verification")) == ("succeeded", "passed")
            or (
                (row.get("status"), row.get("verification")) == ("failed", "failed")
                and str(row.get("reason")).startswith("verification_failed:")
            )
        )
        and usage.get("cost_verified") is True
        and usage.get("has_unknown_usage") is False
        and usage.get("has_unknown_cost") is False
        and usage.get("estimated_tokens") == 0
        and usage.get("pending_reserved_tokens") == 0
        and usage.get("measured_tokens", 0) > 0
        and usage.get("total_tokens") == usage["measured_tokens"]
    )


def run_evaluation_suite(
    report_dir: Path | str,
    on_progress: Any = None,
    custom_goals: list[dict[str, Any]] | None = None,
    owner_id: str = "local",
    cancel_event: Any = None,
    *,
    router: LLMRouter | None = None,
    router_factory: Any = None,
    balance_order: bool = True,
    seed: int = 42,
    max_workers: int = 1,
    pipeline_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    report_dir = Path(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)

    timestamp = int(time.time())
    run_name = f"eval_{timestamp}_{uuid.uuid4().hex[:10]}"
    run_dir = report_dir / run_name
    run_dir.mkdir(exist_ok=True)

    from backend.eval.registry import load_default_10_suite
    from backend.execution.workspace import normalize_logical_path, validate_identifier

    protocol = (pipeline_config or {}).get("eval_protocol")
    paired = protocol == "paired-single-task-v1"
    if paired and (custom_goals is not None or max_workers != 1):
        raise ValueError("Paired single-task evaluation requires the serial default suite")
    goals_to_run = custom_goals or [g.to_goal_dict() for g in load_default_10_suite()]
    if not custom_goals:
        for task in goals_to_run:
            if task["id"] == "goal_7":
                hidden = Path(__file__).parent / "eval" / "hidden_math"
                task["check_digest"] = hashlib.sha256(
                    (hidden / "addition.py").read_bytes()
                ).hexdigest()
                task["trusted_checks"] = [
                    {
                        "kind": "pytest_pass",
                        "name": "addition_contract",
                        "target": str(hidden),
                        "trusted_source": "hidden_fixture",
                    }
                ]
    counts = Counter(validate_identifier(g["id"], "goal_id") for g in goals_to_run)
    for g in goals_to_run:
        for name in g.get("files", {}):
            normalize_logical_path(name)
    rng = random.Random(seed)
    scheduled_items: list[tuple[dict[str, Any], bool, str, str]] = []
    for idx, gd in enumerate(goals_to_run):
        pair_id = f"{gd['id']}_p{idx}"
        if balance_order:
            first_sc = (idx % 2 == 1) if seed == 42 else rng.choice([True, False])
            order = (first_sc, not first_sc)
            order_label = "ON_then_OFF" if first_sc else "OFF_then_ON"
        else:
            order = (False, True)
            order_label = "OFF_then_ON"
        for sc in order:
            scheduled_items.append((gd, sc, pair_id, order_label))

    total_runs = len(scheduled_items)

    owned_router = False
    quota = None
    if router is None and router_factory is None:
        if paired and config.SHARED_DEPLOYMENT:
            quota = PairedQuota()
        shared_router: LLMRouter | None = LLMRouter(
            provider_timeout=getattr(config, "PROVIDER_TIMEOUT_SECONDS", 90),
            paired_quota=quota,
        )
        owned_router = True
    else:
        shared_router = router

    def run_single_eval(
        goal_data: dict[str, Any],
        self_correction_enabled: bool,
        pair_id: str,
        pair_order: str,
    ) -> dict[str, Any]:
        if quota is not None:
            quota.future_arms = total_runs - len(results) - 1
        workspace = Path(mkdtemp(prefix=f"eval_ws_{goal_data['id']}_"))
        if goal_data.get("input"):
            (workspace / "input.txt").write_text(goal_data["input"], encoding="utf-8")

        for filename, content in goal_data.get("files", {}).items():
            dest = workspace / normalize_logical_path(filename)
            dest.parent.mkdir(exist_ok=True, parents=True)
            dest.write_text(content, encoding="utf-8")
        fixture_digest = hashlib.sha256(
            json.dumps(
                {
                    "id": goal_data["id"],
                    "spec": goal_data["spec"],
                    "input": goal_data.get("input", ""),
                    "acceptance": goal_data.get("acceptance"),
                    "version": goal_data.get("task_version"),
                    "files": goal_data.get("files"),
                    "trusted_checks": goal_data.get("check_digest")
                    or goal_data.get("trusted_checks"),
                    "inputs": goal_data.get("inputs"),
                    "outputs": goal_data.get("outputs"),
                },
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:16]

        arm_label = "ON" if self_correction_enabled else "OFF"
        mem_dir = workspace / f".mem_{arm_label}"
        mem_store = VectorStore(
            persist_dir=mem_dir,
            owner_id=f"{owner_id}:{pair_id}",
            project_id=str(goal_data.get("suite_id") or "eval"),
            eval_arm=arm_label,
        )
        arm_router = router_factory() if router_factory is not None else shared_router
        start_mono = time.monotonic()

        try:
            from backend.execution.worker import ExecutionService
            from backend.orchestrator.escalation import EscalationManager
            from backend.orchestrator.pipeline import MultiAgentPipeline
            from backend.verification.spec import compile_acceptance_spec

            declared_inputs = list(goal_data.get("inputs") or [])
            declared_inputs.extend(
                k for k in goal_data.get("files", {}) if k not in declared_inputs
            )
            if goal_data.get("input") and "input.txt" not in declared_inputs:
                declared_inputs.append("input.txt")
            spec = compile_acceptance_spec(
                goal_data.get("acceptance"),
                inputs=declared_inputs,
                outputs=list(goal_data.get("outputs") or []),
                hidden_tests_dir=goal_data.get("hidden_tests_dir"),
                trusted_checks=goal_data.get("trusted_checks"),
            )

            pipeline = MultiAgentPipeline(
                router=arm_router,
                memory=mem_store,
                escalation=EscalationManager(timeout_seconds=10),
                execution_service=ExecutionService(),
                cancel_event=cancel_event,
                execution_policy=config.default_execution_policy(),
                config={
                    **(pipeline_config or {}),
                    "self_correction_enabled": self_correction_enabled,
                    "max_retries_per_subtask": 3 if self_correction_enabled else 1,
                    "max_total_tokens": int(goal_data.get("max_total_tokens", 100_000)),
                    "max_total_cost_usd": float(goal_data.get("max_total_cost_usd", 1.0)),
                    "max_wall_seconds": float(goal_data.get("max_wall_seconds", 180.0)),
                    "human_review_enabled": False,
                    "project_id": str(goal_data.get("suite_id") or "eval"),
                    "eval_arm": arm_label,
                    "eval_recovery_task": paired and goal_data["id"] in {"goal_5", "goal_7"},
                    "eval_test_path": (
                        "test_math.py" if paired and goal_data["id"] == "goal_7" else None
                    ),
                },
            )
            if cancel_event is not None and cancel_event.is_set():
                pipeline.cancel()

            result = pipeline.run(
                goal=goal_data["spec"],
                acceptance=spec,
                workspace=workspace,
                input_text=goal_data.get("input", ""),
                owner_id=f"{owner_id}:{pair_id}",
            )
            elapsed = round(time.monotonic() - start_mono, 4)

            success = bool(result.get("success", False))
            steps = result.get("steps_taken", 0)
            self_corrections = result.get("self_corrections", 0)
            usage = result.get("usage") or {}
            timing = result.get("timing") or {}
            counters = timing.get("counters") or {}
            model_ids = _extract_model_ids(result)

            legacy_steps = [
                {
                    "thought": (
                        f"Subtask [{st.get('subtask_id', 'unknown')}]: "
                        f"{st.get('agent', 'coder')} assignment"
                    ),
                    "tool": "MultiAgent",
                    "args": {"agent": st.get("agent", "unknown")},
                    "result": {"resolved": st.get("resolved"), "attempts": st.get("attempts")},
                    "correction_trigger": None,
                }
                for st in result.get("subtasks", [])
            ]

            run_result = {
                "goal_id": goal_data["id"],
                "pair_id": pair_id,
                "pair_order": pair_order,
                "suite_id": goal_data.get("suite_id", "default"),
                "suite_version": goal_data.get("suite_version", "1.0.0"),
                "task_version": goal_data.get("task_version", "1.0.0"),
                "spec": goal_data["spec"],
                "acceptance_digest": result.get("acceptance_digest") or spec.spec_digest,
                "fixture_digest": fixture_digest,
                "self_correction_enabled": self_correction_enabled,
                "success": success,
                "status": result.get("status", "failed"),
                "verification": result.get("verification", "unverified"),
                "verification_report": result.get("verification_report"),
                "provenance": result.get("provenance", "live"),
                "reason": result.get("reason"),
                "run_id": result.get("run_id"),
                "model_ids": model_ids,
                "provider_failures": result.get("provider_failures", []),
                "dispatch_blocked": result.get("dispatch_blocked", False),
                "usage": usage,
                "timing": timing,
                "provider_switches": int(counters.get("provider_switches") or 0),
                "output_artifacts": result.get("output_artifacts") or {},
                "generated_code": result.get("generated_code") or {},
                "attempt_history": result.get("attempt_history", []),
                "path_history": result.get("path_history", []),
                "all_paths": (result.get("plan") or {}).get("all_paths", []),
                "steps": steps,
                "self_corrections": self_corrections,
                "elapsed_seconds": elapsed,
                "memory_dump": {
                    "final_output": result.get("final_output"),
                    "steps": legacy_steps,
                },
            }
        except Exception as e:
            # Always preserve true elapsed time & unknown-cost flag when crashing (T43).
            elapsed = round(time.monotonic() - start_mono, 4)
            run_result = {
                "goal_id": goal_data["id"],
                "pair_id": pair_id,
                "pair_order": pair_order,
                "suite_id": goal_data.get("suite_id", "default"),
                "suite_version": goal_data.get("suite_version", "1.0.0"),
                "task_version": goal_data.get("task_version", "1.0.0"),
                "spec": goal_data["spec"],
                "fixture_digest": fixture_digest,
                "self_correction_enabled": self_correction_enabled,
                "success": False,
                "status": "failed",
                "verification": "failed",
                "reason": f"evaluation_error:{type(e).__name__}",
                "model_ids": [],
                "usage": {
                    "total_tokens": 0,
                    "total_cost_usd": 0.0,
                    "has_unknown_cost": True,
                    "cost_verified": False,
                },
                "timing": {"elapsed_seconds": elapsed},
                "provider_switches": 0,
                "attempt_history": [],
                "path_history": [],
                "steps": 0,
                "self_corrections": 0,
                "elapsed_seconds": elapsed,
                "memory_dump": {
                    "final_output": f"Agent crashed: {type(e).__name__}: {e}",
                    "steps": [],
                },
            }
        finally:
            mem_store.close()
            if router_factory is not None and arm_router is not None:
                close_fn = getattr(arm_router, "close", None)
                if callable(close_fn):
                    close_fn()
            shutil.rmtree(workspace, ignore_errors=True)

        mode_str = "with_sc" if self_correction_enabled else "no_sc"
        run_result["protocol"] = protocol
        if quota is not None:
            run_result["provider_quota"] = dict(quota.data)
        run_result["config_digest"] = hashlib.sha256(
            json.dumps(
                [
                    pipeline_config,
                    goal_data.get("max_total_tokens"),
                    goal_data.get("max_total_cost_usd"),
                    goal_data.get("max_wall_seconds"),
                ],
                sort_keys=True,
                default=str,
            ).encode()
        ).hexdigest()
        stem = pair_id if counts[goal_data["id"]] > 1 else goal_data["id"]
        trace_path = run_dir / f"{stem}_{mode_str}.json"
        trace_path.write_text(json.dumps(run_result, indent=2), encoding="utf-8")
        return run_result

    workers = max(1, int(max_workers))
    results: list[dict[str, Any]] = []
    try:
        pending = iter(scheduled_items)
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            active: set[concurrent.futures.Future[dict[str, Any]]] = set()
            while True:
                while len(active) < workers and not (cancel_event and cancel_event.is_set()):
                    item = next(pending, None)
                    if item is None:
                        break
                    active.add(executor.submit(run_single_eval, *item))
                if not active:
                    break
                done, active = concurrent.futures.wait(
                    active, return_when=concurrent.futures.FIRST_COMPLETED
                )
                for future in done:
                    res = future.result()
                    results.append(res)
                    if on_progress:
                        on_progress(
                            len(results), total_runs, res["goal_id"], res["self_correction_enabled"]
                        )
                    # No additional paid work once a strict comparison is impossible.
                    # A measured, verified-negative solution remains a valid observation.
                    if paired and (
                        not _complete_observation(res)
                        or (
                            len(results) % 2 == 0
                            and compare_paired_runs(results[-2:])["excluded_count"]
                        )
                    ):
                        pending = iter(())
    finally:
        if owned_router and shared_router is not None:
            close_fn = getattr(shared_router, "close", None)
            if callable(close_fn):
                close_fn()

    summary = recompute_summary_from_traces(
        results,
        run_name=run_name,
        owner_id=owner_id,
        timestamp=timestamp,
        total_goals=len(goals_to_run),
        seed=seed,
        balance_order=balance_order,
        max_workers=workers,
    )
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary

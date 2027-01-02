"""MultiAgentPipeline — Sentinel AI 2.0 master orchestrator.

Wires together:
    - Orchestrator (Tree-of-Thought planning)
    - Coder (writes code)
    - Critic (LLM-as-a-Judge, must score >= 8/10 before execution)
    - Executor (runs the code)
    - RetryRouter (adaptive: syntax -> line_patch, logic -> rewrite, external -> backoff)
    - EscalationManager (human-in-the-loop after 2 retries @ conf < 0.5)
    - VectorStore (RAG memory persisted on disk)
    - CostTracker (token + USD budget telemetry)

Pipeline pseudocode per subtask:

    plan = Orchestrator.run(goal)         # ToT -> 3 paths -> 1 -> subtasks
    for subtask in plan.subtasks:
        for retry in range(max_retries_per_subtask):
            code = Coder.run(subtask, prior_failures=...)

            critique = Critic.run(code)
            if not critique.passes:
                # rejected by judge — counts as a self-correction
                record_attempt(subtask, confidence = critique.total / 100)
                if escalation.should_escalate(subtask):
                    question = build_clarifying_question(subtask, critique)
                    escalation.request(ctx, subtask, question)
                    answer = escalation.wait_until_answer(...)
                    if answer is None:
                        mark_unresolvable; continue outer loop
                    append answer to prior_failures; continue
                else:
                    prior_failures.append(critique.as_failure())
                    continue retry loop

            exec_result = Executor.run(code)
            if exec_result.success:
                memory.add(kind="solved", goal=..., summary=..., strategy=...)
                break

            failure = classify(exec_result)
            strategy = RetryRouter.next_strategy(subtask, failure)
            emit retry_strategy
            if strategy.wait_seconds > 0:
                time.sleep(strategy.wait_seconds)
            record_attempt(subtask, confidence=1.0 - severity_score(failure))
            if escalation.should_escalate(subtask):
                escalation.request(...)
                ...
            prior_failures.append(strategy.as_failure())
        else:
            memory.add(kind="error", goal=..., strategy=...,
                       error_signature=...)

The pipeline is the single blocking function called by the FastAPI server.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from backend import config as _cfg_mod
from backend.llm.router import LLMRouter
from backend.memory.vector_store import VectorStore, error_signature
from backend.orchestrator.base import AgentContext, EventBus
from backend.orchestrator.coder import Coder
from backend.orchestrator.cost import CostTracker, TokenBudget
from backend.orchestrator.critic import Critic
from backend.orchestrator.escalation import EscalationManager
from backend.orchestrator.executor import Executor
from backend.orchestrator.orchestrator import Orchestrator, classify_task_complexity
from backend.orchestrator.retry import Failure, RetryRouter

PIPELINE_DEFAULTS = {
    "max_retries_per_subtask": 3,
    "telemetry_emit_interval_seconds": 1.0,
    "max_total_cost_usd": 5.0,
    "max_total_tokens": 200_000,
    "execution_dedup_enabled": _cfg_mod.EXECUTION_DEDUP_ENABLED,
    "complexity_routing_enabled": _cfg_mod.COMPLEXITY_ROUTING_ENABLED,
    "context_compression_enabled": _cfg_mod.CONTEXT_COMPRESSION_ENABLED,
    "solution_cache_enabled": _cfg_mod.SOLUTION_CACHE_ENABLED,
    "review_schedule": _cfg_mod.REVIEW_SCHEDULE,
}


def _infer_runtime_from_goal(goal: str) -> str:
    low = (goal or "").lower()
    if any(k in low for k in ("c++", ".cpp", "cpp")):
        return "cpp"
    if any(k in low for k in ("rust", ".rs", "cargo")):
        return "rust"
    if any(k in low for k in ("golang", ".go", "in go ")):
        return "go"
    if any(k in low for k in ("javascript", "node.js", ".js", "nodejs")):
        return "javascript"
    if any(k in low for k in ("in c ", ".c ", "c99", "gcc")):
        return "c"
    return "python"


def _compute_execution_dedup_key(
    workspace: Path,
    *,
    filename: str,
    runtime: str,
    spec_digest: str,
    test_mode: bool,
    test_path: str | None,
    outputs: list[str],
    policy: Any,
) -> str:
    """Hash workspace file contents, entry point, runtime, test policy, and command (T45)."""
    from backend.execution.workspace import discover_workspace_files

    h = hashlib.sha256()
    srcs, inps = discover_workspace_files(workspace)
    for rel in sorted(set(srcs) | set(inps)):
        h.update(rel.encode() + b"\0")
        h.update(hashlib.sha256((workspace / rel).read_bytes()).digest())
    if policy is not None:
        h.update(policy.model_dump_json().encode())
    iso = getattr(policy, "isolation", None)
    lim = getattr(policy, "resource_limits", None)
    cmd_kind = "pytest" if test_mode else "run"
    meta = "|".join(
        [
            cmd_kind,
            filename,
            runtime,
            spec_digest,
            str(test_path or ""),
            ",".join(sorted(outputs)),
            str(getattr(iso, "require_isolation", False)),
            str(getattr(iso, "allow_network", False)),
            str(getattr(lim, "wall_timeout_s", "")),
        ]
    )
    h.update(meta.encode("utf-8"))
    return h.hexdigest()


def _failure_fingerprint(
    workspace: Path,
    filename: str | None,
    input_files: list[str],
    category: str,
    exception: str,
    stderr: str,
) -> str:
    h = hashlib.sha256()
    if filename:
        src = workspace / filename
        if src.exists() and src.is_file():
            with contextlib.suppress(Exception):
                h.update(src.read_bytes())
    for rel in sorted(input_files):
        inp = workspace / rel
        if inp.exists() and inp.is_file():
            with contextlib.suppress(Exception):
                h.update(inp.read_bytes())
    h.update(f"|{category}|{exception}|{stderr.strip()[:300]}".encode())
    return h.hexdigest()


def _public_steps(
    steps: list[dict[str, Any]],
    field: str,
    on_artifacts: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """Project executor outcomes without mutating records shared across histories."""
    public = []
    for step in steps:
        outcome = step.get(field)
        if isinstance(outcome, dict) and "artifact_records" in outcome:
            outcome = dict(outcome)
            records = outcome.pop("artifact_records")
            if records and on_artifacts is not None:
                on_artifacts(records)
            step = {**step, field: outcome}
        public.append(step)
    return public


def _public_result(
    result: dict[str, Any],
    on_artifacts: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Use the same data for persistence, WebSocket delivery and owner inspection."""
    return {
        **result,
        # Only final subtasks may register downloads, never superseded attempts.
        "subtasks": _public_steps(result.get("subtasks") or [], "outcome", on_artifacts),
        "attempt_history": _public_steps(result["attempt_history"], "execution"),
        "path_history": [
            {**path, "subtasks": _public_steps(path["subtasks"], "outcome")}
            for path in result["path_history"]
        ],
    }


class MultiAgentPipeline:
    """The blocking pipeline the WebSocket server invokes in a worker thread."""

    on_artifacts: Callable[[dict[str, Any]], None] | None = None

    def __init__(
        self,
        router: LLMRouter | None = None,
        memory: VectorStore | None = None,
        bus: EventBus | None = None,
        cost: CostTracker | None = None,
        escalation: EscalationManager | None = None,
        retry: RetryRouter | None = None,
        orchestrator: Orchestrator | None = None,
        coder: Coder | None = None,
        critic: Critic | None = None,
        executor: Executor | None = None,
        config: dict[str, Any] | None = None,
        execution_service: Any = None,
        execution_policy: Any = None,
        solution_cache: Any = None,
        cancel_event: threading.Event | None = None,
    ) -> None:

        self._cancelled = cancel_event or threading.Event()
        self._attempt_history: list[dict[str, Any]] = []
        self._path_history: list[dict[str, Any]] = []
        self._asked: set[str] = set()
        self._stop_reason: str | None = None
        self._verified_candidates: list[dict[str, Any]] = []
        self._lifecycle: Any = None
        self._cache_meta: dict[str, Any] | None = None
        self._cfg = {**PIPELINE_DEFAULTS, **(config or {})}
        cfg_override = config or {}
        max_tokens_raw = self._cfg.get("max_total_tokens")
        if "budget" in cfg_override and "max_total_tokens" not in cfg_override:
            max_tokens_raw = cfg_override["budget"]
        max_cost_raw = self._cfg.get("max_total_cost_usd")
        max_attempts_raw = self._cfg.get("max_attempts")
        max_wall_raw = self._cfg.get("max_wall_seconds")

        self.bus = bus or EventBus()
        self.memory = memory or VectorStore(
            persist_dir=Path.home() / ".sentinel_ai" / "memory",
        )
        self.cost = cost or CostTracker(
            budget=TokenBudget(
                max_total_tokens=int(max_tokens_raw) if max_tokens_raw is not None else None,
                max_total_cost_usd=float(max_cost_raw) if max_cost_raw is not None else None,
                max_attempts=int(max_attempts_raw) if max_attempts_raw is not None else None,
                max_wall_seconds=float(max_wall_raw) if max_wall_raw is not None else None,
            ),
            on_record=lambda rec: self.bus.emit("telemetry_update", **self.cost.snapshot()),
        )
        self.router = router or LLMRouter()
        self.escalation = escalation or EscalationManager()
        self.retry = retry or RetryRouter()
        self.orchestrator = orchestrator or Orchestrator()
        self.coder = coder or Coder()
        self.critic = critic or Critic()
        self.execution_service = execution_service
        self.execution_policy = execution_policy
        self.executor = executor or Executor(
            execution_service=execution_service,
            policy=execution_policy,
        )
        self.solution_cache = solution_cache

    @property
    def active_escalation(self) -> EscalationManager:
        """The escalation manager this pipeline is using.
        The WebSocket server should route escalation answers here, not
        to the module-level global singleton."""
        return self.escalation

    # ----------------------------------------------------------------

    def cancel(self) -> None:
        self._cancelled.set()
        if self._lifecycle is not None:
            self._lifecycle.mark_cancelled_acknowledged()
        for escalation in self.escalation.pending():
            self.escalation.cancel(escalation.id)

    def run(
        self,
        goal: str,
        acceptance: list[str] | dict[str, Any] | Any | None = None,
        workspace: Path | None = None,
        input_text: str | None = None,
        run_id: str | None = None,
        owner_id: str = "local",
        inputs: list[str] | None = None,
        outputs: list[str] | None = None,
        hidden_tests_dir: str | None = None,
        trusted_checks: list[dict[str, Any]] | None = None,
        deadline_monotonic: float | None = None,
        admitted_mono: float | None = None,
        queue_wait_s: float = 0.0,
    ) -> dict[str, Any]:
        from backend.orchestrator.cost import BudgetExceededError
        from backend.run_contracts import RunLifecycle, Status, normalize_result
        from backend.telemetry.lifecycle import RunLifecycleTracker
        from backend.verification.checks import VerificationReport, gate_run_outcome
        from backend.verification.spec import compile_acceptance_spec

        spec = compile_acceptance_spec(
            acceptance,
            inputs=inputs,
            outputs=list(outputs or self._cfg.get("declared_outputs") or []),
            hidden_tests_dir=hidden_tests_dir,
            trusted_checks=trusted_checks,
        )

        run_id = run_id or uuid.uuid4().hex[:12]
        tracker = RunLifecycleTracker(run_id, admitted_mono=admitted_mono)
        self._lifecycle = tracker
        if queue_wait_s > 0:
            tracker.record_interval(
                "queue_wait", tracker.admitted_mono, tracker.admitted_mono + queue_wait_s
            )
        if deadline_monotonic is None and self._cfg.get("max_wall_seconds") is not None:
            deadline_monotonic = tracker.admitted_mono + float(self._cfg["max_wall_seconds"])
        self._deadline_mono = deadline_monotonic

        lifecycle = RunLifecycle(run_id)
        lifecycle.transition("running")
        self.bus.run_id = run_id
        self._owner_id = owner_id
        self._project_id = str(self._cfg.get("project_id") or "default")
        self._eval_arm = str(self._cfg.get("eval_arm") or "")
        self._run_events: list[dict[str, Any]] = []
        self._attempt_history = []
        self._path_history = []
        self._asked = set()
        self._stop_reason = None
        self._verified_candidates = []
        self._cache_meta = None
        start = time.monotonic()

        def _execute_and_gate() -> tuple[
            dict[str, Any], VerificationReport, Status, Any, str | None
        ]:
            try:
                res = (
                    self._final_result(False, goal, "Cancelled.", {})
                    if self._cancelled.is_set()
                    else self._run(goal, spec, workspace, input_text, run_id)
                )
            except BudgetExceededError as exc:
                self._stop_reason = self._stop_reason or "budget_exhausted"
                snap = self.cost.snapshot()
                res = self._final_result(
                    False,
                    goal,
                    f"Budget exhausted: {exc}",
                    {
                        "tokens_total": snap["total_tokens"],
                        "cost_total_usd": snap["total_cost_usd"],
                        "calls": snap["calls"],
                    },
                )
                res["reason"] = "budget_exhausted"
            except Exception as exc:
                res = self._final_result(False, goal, "Run failed.", {})
                res["reason"] = "stage_error:" + type(exc).__name__
                if self._eval_arm:
                    self._stop_reason = self._stop_reason or "stage_error"

            raw_status: Status = "succeeded" if res["success"] else "failed"
            if self._cancelled.is_set():
                raw_status = "cancelled"
            elif self._stop_reason == "expired" or (
                deadline_monotonic is not None and time.monotonic() >= deadline_monotonic
            ):
                raw_status = "timed_out"

            rep_raw = res.get("verification_report")
            if isinstance(rep_raw, dict):
                v_rep = VerificationReport.model_validate(rep_raw)
            else:
                v_rep = VerificationReport(
                    verification="unverified",
                    spec_digest=spec.spec_digest,
                    reason="no_verification_report",
                )
            g_status, g_verif, g_reason = gate_run_outcome(
                exec_ok=bool(res["success"]),
                exec_status=raw_status,
                report=v_rep,
                spec=spec,
            )
            r_reason = self._stop_reason or g_reason or res.get("reason")
            if g_status == "succeeded" and not r_reason and self._stop_reason is None:
                r_reason = None

            if g_status == "succeeded" and g_verif == "passed" and not self._cancelled.is_set():
                with tracker.span("persistence"):
                    for cand in self._verified_candidates:
                        self.memory.add(
                            kind="solved",
                            goal=goal,
                            summary=str(cand.get("summary") or goal),
                            error_signature=None,
                            strategy=None,
                            success=True,
                            owner_id=self._owner_id,
                            project_id=self._project_id,
                            eval_arm=self._eval_arm,
                            provenance="live",
                            verification_status="passed",
                            metadata={
                                "subtask_id": cand.get("subtask_id"),
                                "filename": cand.get("filename"),
                                "verification": "passed",
                                "provenance": "live",
                                "spec_digest": spec.spec_digest,
                                "run_id": run_id,
                            },
                        )
                        ctx_sub = cand.get("subtask_id")
                        ctx_file = cand.get("filename")
                        self.bus.emit(
                            "memory_stored",
                            kind="solved",
                            subtask_id=ctx_sub,
                            filename=ctx_file,
                        )
                if (
                    self.solution_cache is not None
                    and bool(self._cfg.get("solution_cache_enabled", False))
                    and self._cache_meta is not None
                    and not (res.get("metrics") or {}).get("cache_hit")
                    and (res.get("generated_code") or {})
                ):
                    from backend.execution.worker import EXT_RUNTIME_MAP

                    files_map = dict(res.get("generated_code") or {})
                    entry_file = (
                        self._verified_candidates[-1].get("filename")
                        if self._verified_candidates
                        else next(iter(files_map))
                    )
                    actual_rt = EXT_RUNTIME_MAP.get(
                        Path(str(entry_file)).suffix.lower(), self._cache_meta["runtime"]
                    )
                    self.solution_cache.put(
                        owner_id=self._owner_id,
                        project_id=self._project_id,
                        eval_arm=self._eval_arm,
                        goal=goal,
                        inputs_digest=self._cache_meta["inputs_digest"],
                        runtime=actual_rt,
                        dependency_version=_cfg_mod.PROVIDER_CONFIG_VERSION,
                        verifier_digest=spec.spec_digest,
                        policy_digest=self._cache_meta["policy_digest"],
                        entry_file=str(entry_file),
                        files=files_map,
                        verification_status=g_verif,
                        success=(g_status == "succeeded"),
                        verification_report=v_rep.model_dump(),
                        ttl_seconds=self._cfg.get("solution_cache_ttl_seconds"),
                    )
            return res, v_rep, g_status, g_verif, r_reason

        outcome_tuple: tuple[dict[str, Any], VerificationReport, Status, Any, str | None] | None = (
            None
        )
        if (
            self.solution_cache is not None
            and bool(self._cfg.get("solution_cache_enabled", False))
            and not self._cancelled.is_set()
        ):
            from backend.memory.solution_cache import (
                compute_inputs_digest,
                compute_policy_digest,
                compute_solution_key,
            )

            sf_pol = self.execution_policy or _cfg_mod.default_execution_policy()
            sf_in = compute_inputs_digest(workspace, spec.input_files, input_text)
            sf_out = list(
                dict.fromkeys([*(self._cfg.get("declared_outputs") or []), *spec.expected_outputs])
            )
            sf_pdig = compute_policy_digest(
                sf_pol.isolation.require_isolation,
                sf_pol.isolation.allow_network,
                sf_pol.resource_limits.wall_timeout_s,
                sf_out,
            )
            sf_rt = str(self._cfg.get("runtime") or _infer_runtime_from_goal(goal))
            sf_key = compute_solution_key(
                owner_id=self._owner_id,
                project_id=self._project_id,
                eval_arm=self._eval_arm,
                goal=goal,
                inputs_digest=sf_in,
                runtime=sf_rt,
                dependency_version=_cfg_mod.PROVIDER_CONFIG_VERSION,
                verifier_digest=spec.spec_digest,
                policy_digest=sf_pdig,
            )
            outcome_tuple = self.solution_cache.run_singleflight(sf_key, _execute_and_gate)
        if outcome_tuple is None:
            outcome_tuple = _execute_and_gate()
        result, verif_report, status, gated_verif, reason = outcome_tuple

        # Keep storage handles private, even when a singleflight outcome is shared.
        result = dict(result)
        usage = self.cost.snapshot()
        result.update(
            schema_version=1,
            run_id=run_id,
            status=status,
            success=status == "succeeded",
            verification=gated_verif,
            verification_report=verif_report.model_dump(),
            acceptance_digest=spec.spec_digest,
            provenance="live",
            provider_failures=[
                event["category"] for event in self._run_events
                if event.get("category") in {
                    "timeout", "rate_limit", "auth_permanent", "bad_request", "transient"
                }
            ],
            dispatch_blocked=any(
                event.get("category") == "dispatch_blocked" for event in self._run_events
            ),
            reason=reason,
            attempt_history=self._attempt_history,
            path_history=self._path_history,
            usage=usage,
        )
        result = _public_result(result, self.on_artifacts)

        try:
            from backend.db.store import insert_run

            with tracker.span("persistence"):
                insert_run(
                    run_id=run_id,
                    goal=goal,
                    success=(status == "succeeded"),
                    elapsed=time.monotonic() - start,
                    tokens=usage["total_tokens"],
                    cost=usage["total_cost_usd"],
                    steps=len(result["subtasks"]),
                    metadata={"result": result},
                    owner_id=owner_id,
                )
        except Exception:
            self.bus.emit("storage_error", message="Run history could not be saved")

        tracker.mark_released()
        lc_summary = tracker.summary()
        result.update(
            timing={
                "elapsed_seconds": lc_summary["elapsed_seconds"],
                "stage_durations": lc_summary["stage_durations"],
                "stage_spans": lc_summary["stage_spans"],
                "counters": lc_summary["counters"],
                "cancelled_ack_offset_ms": lc_summary["cancelled_ack_offset_ms"],
                "cancel_to_release_ms": lc_summary["cancel_to_release_ms"],
            },
        )
        result["attempts_total"] = len(self._attempt_history)
        result["self_corrections"] = sum(1 for a in self._attempt_history if a["attempt"] > 1)
        result["corrected_subtasks"] = len(
            {(a["path_id"], a["subtask_id"]) for a in self._attempt_history if a["attempt"] > 1}
        )
        result = normalize_result(result, run_id)
        lifecycle.transition(status)
        self.bus.emit("completed", result=result)
        return result

    def _run(
        self,
        goal: str,
        acceptance: Any = None,
        workspace: Path | None = None,
        input_text: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Main entry point -- blocks until pipeline is done."""
        from backend.verification.checks import (
            VerificationReport,
            check_input_files,
            evaluate_acceptance,
        )
        from backend.verification.spec import (
            AcceptanceSpec,
            compile_acceptance_spec,
            verify_spec_integrity,
        )

        run_id = run_id or uuid.uuid4().hex[:12]
        spec = (
            acceptance
            if isinstance(acceptance, AcceptanceSpec)
            else compile_acceptance_spec(
                acceptance, outputs=list(self._cfg.get("declared_outputs") or [])
            )
        )
        initial_digest = spec.spec_digest
        t_init = time.monotonic()
        if workspace is None:
            import tempfile

            workspace = Path(tempfile.mkdtemp(prefix="agent_ws_"))
        workspace.mkdir(parents=True, exist_ok=True)
        ctx = AgentContext(
            goal=goal,
            acceptance=list(spec.raw_rules),
            workspace=workspace,
            router=self.router,
            bus=self.bus,
            cost=self.cost,
            memory=self.memory,
            run_id=run_id,
        )
        if self.execution_service is not None:
            ctx.scratch["execution_service"] = self.execution_service
        if self.execution_policy is not None:
            ctx.scratch["execution_policy"] = self.execution_policy
        ctx.scratch["cancel_event"] = self._cancelled
        ctx.scratch["deadline_monotonic"] = getattr(self, "_deadline_mono", None)
        ctx.scratch["lifecycle_tracker"] = self._lifecycle
        ctx.scratch["owner_id"] = getattr(self, "_owner_id", "local")
        ctx.scratch["project_id"] = getattr(self, "_project_id", "default")
        ctx.scratch["eval_arm"] = getattr(self, "_eval_arm", "")
        ctx.scratch["provider_events"] = self._run_events
        ctx.scratch["source_revisions"] = []
        ctx.scratch["output_artifacts"] = {}
        ctx.scratch["artifact_records"] = {}
        ctx.scratch["declared_outputs"] = list(
            dict.fromkeys([*(self._cfg.get("declared_outputs") or []), *spec.expected_outputs])
        )
        ctx.scratch["acceptance_spec"] = spec
        ctx.scratch["acceptance_digest"] = initial_digest
        ctx.scratch["last_execution"] = {}
        ctx.scratch["exec_dedup_cache"] = {}
        ctx.scratch["execution_dedup_enabled"] = bool(
            self._cfg.get("execution_dedup_enabled", _cfg_mod.EXECUTION_DEDUP_ENABLED)
        )
        ctx.scratch["context_compression_enabled"] = bool(
            self._cfg.get("context_compression_enabled", _cfg_mod.CONTEXT_COMPRESSION_ENABLED)
        )
        if "max_history_chars" in self._cfg:
            ctx.scratch["max_history_chars"] = int(self._cfg["max_history_chars"])
        ctx.scratch["execution_dedup_hits"] = 0
        ctx.scratch["worker_invocations"] = 0
        ctx.scratch["repair_calls"] = 0
        ctx.scratch["tentative_outputs_discarded"] = 0
        ctx.scratch["cache_hit"] = False
        ctx.scratch["review_schedule"] = str(
            self._cfg.get("review_schedule") or _cfg_mod.REVIEW_SCHEDULE
        )
        ctx.scratch["overlap_eligible"] = False
        if self._lifecycle is not None:
            self._lifecycle.record_interval("initialization", t_init, time.monotonic())
        # Emit initial telemetry snapshot so UI shows zeroed counters immediately.
        self.bus.emit("telemetry_update", **self.cost.snapshot())
        self.bus.emit(
            "acceptance_preserved",
            spec_digest=initial_digest,
            rule_count=len(spec.raw_rules),
            check_count=len(spec.checks),
        )

        ctx.bus.emit(
            "terminal_line",
            text=(
                f"[SENTINEL 2.0] Starting multi-agent run id={run_id}\n"
                f"  goal: {goal}\n  acceptance: {spec.raw_rules or '—'}\n"
                f"  memory: {self.memory.count()} entries  workspace: {workspace.name}"
            ),
            line_type="step",
        )

        # If input text provided, drop it into the workspace for any reads.
        if input_text:
            with contextlib.suppress(Exception):
                (Path(workspace) / "input.txt").write_text(input_text, encoding="utf-8")

        # Validate required caller inputs before burning LLM tokens on planning/coding.
        if spec.input_files:
            in_checks = check_input_files(spec, workspace)
            if any(c.status == "failed" for c in in_checks):
                rep = VerificationReport(
                    verification="failed",
                    spec_digest=initial_digest,
                    reason="missing_input",
                    failure_stage="setup",
                    checks=in_checks,
                    passed_count=sum(1 for c in in_checks if c.status == "passed"),
                    failed_count=sum(1 for c in in_checks if c.status == "failed"),
                )
                self._stop_reason = "setup_error:missing_input"
                early = self._final_result(
                    False,
                    goal,
                    "Setup failed: required input file missing.",
                    self._summary_metrics(ctx, 0.0),
                )
                early["verification_report"] = rep.model_dump()
                early["acceptance_digest"] = initial_digest
                return early

        # ----- 0. Verified solution cache lookup & mandatory revalidation (T48) -----
        rt_guess = str(self._cfg.get("runtime") or _infer_runtime_from_goal(goal))
        pol_obj = self.execution_policy or _cfg_mod.default_execution_policy()
        if self.solution_cache is not None and bool(self._cfg.get("solution_cache_enabled", False)):
            from backend.memory.solution_cache import (
                compute_inputs_digest,
                compute_policy_digest,
                compute_solution_key,
            )

            inputs_dig = compute_inputs_digest(workspace, spec.input_files, input_text)
            policy_dig = compute_policy_digest(
                pol_obj.isolation.require_isolation,
                pol_obj.isolation.allow_network,
                pol_obj.resource_limits.wall_timeout_s,
                ctx.scratch["declared_outputs"],
            )
            self._cache_meta = {
                "inputs_digest": inputs_dig,
                "policy_digest": policy_dig,
                "runtime": rt_guess,
            }
            cached_hit = self._try_cached_solution(
                ctx, spec, workspace, goal, inputs_dig, rt_guess, policy_dig, run_id
            )
            if cached_hit is not None:
                return cached_hit

            cache_key = compute_solution_key(
                owner_id=self._owner_id,
                project_id=self._project_id,
                eval_arm=self._eval_arm,
                goal=goal,
                inputs_digest=inputs_dig,
                runtime=rt_guess,
                dependency_version=_cfg_mod.PROVIDER_CONFIG_VERSION,
                verifier_digest=spec.spec_digest,
                policy_digest=policy_dig,
            )
            ctx.scratch["solution_cache_key"] = cache_key
            cands = self.solution_cache.semantic_candidates(
                goal,
                owner_id=self._owner_id,
                project_id=self._project_id,
                eval_arm=self._eval_arm,
                runtime=rt_guess,
            )
            if cands:
                ctx.scratch["adaptation_candidates"] = cands

        # ----- 1. Complexity classification & routing (T46) -----
        route_tier, route_reasons = classify_task_complexity(
            goal,
            list(spec.raw_rules),
            has_deterministic_checks=spec.has_deterministic_checks,
            input_files=list(spec.input_files),
            expected_outputs=list(spec.expected_outputs),
            hidden_tests_dir=spec.hidden_tests_dir,
        )
        ctx.scratch["route_tier"] = route_tier
        ctx.scratch["route_reasons"] = route_reasons
        routing_enabled = bool(self._cfg.get("complexity_routing_enabled", False))
        used_direct_route = routing_enabled and route_tier in ("simple", "moderate")

        plan: dict[str, Any]
        subtasks: list[dict[str, Any]]
        paired = self._eval_arm in {"ON", "OFF"} and (
            self._cfg.get("eval_protocol") == "paired-single-task-v1"
        )
        if paired:
            # Keep the same unit of work in both arms. The correction loop
            # owns retries, including deliberate failure and repair tasks.
            subtasks = [{"id": "S1", "desc": goal, "agent": "coder", "model_tier": "coding"}]
            if self._cfg.get("eval_test_path"):
                subtasks[0]["filename"] = self._cfg["eval_test_path"]
                subtasks[0]["eval_test_path"] = self._cfg["eval_test_path"]
            plan = {
                "chosen_path": {"id": "PAIRED_SINGLE_TASK", "steps": [goal]},
                "all_paths": [],
                "subtasks": subtasks,
            }
        elif used_direct_route:
            tier_model = "fast_eval" if route_tier == "simple" else "coding"
            subtasks = [
                {
                    "id": "S1",
                    "desc": goal,
                    "agent": "coder",
                    "model_tier": tier_model,
                    "skip_critic_first_pass": route_tier == "simple",
                }
            ]
            plan = {
                "chosen_path": {
                    "id": f"ROUTE_{route_tier.upper()}",
                    "description": f"Complexity route ({route_tier})",
                    "confidence": 0.95 if route_tier == "simple" else 0.88,
                    "steps": [goal],
                },
                "all_paths": [],
                "subtasks": subtasks,
            }
            ctx.bus.emit(
                "terminal_line",
                text=(f"[ROUTE] tier={route_tier} reasons={route_reasons} skip_tot=True"),
                line_type="step",
            )
        else:
            ctx.subtask_desc = "plan"
            ctx.subtask_id = "S0"
            plan_result = self.orchestrator.run(ctx)
            if not plan_result["ok"]:
                early_plan = self._final_result(
                    False, goal, "Orchestrator failed to plan.", self._summary_metrics(ctx, 0.0)
                )
                early_plan["acceptance_digest"] = initial_digest
                return early_plan

            plan = plan_result["plan"]
            subtasks = plan["subtasks"]
            ctx.bus.emit(
                "terminal_line",
                text=(
                    f"[ORCH] Plan: chosen_path='{plan['chosen_path'].get('id')}' "
                    f"| subtasks={len(subtasks)}"
                ),
                line_type="success",
            )

        # ----- 2. Drive subtasks through the agent stack with ToT fallback -----
        all_paths = sorted(
            plan.get("all_paths", []),
            key=lambda p: float(p.get("confidence", 0.0)),
            reverse=True,
        )
        attempted_path_ids: set[str] = set()
        plan_chosen_path = plan.get("chosen_path", {})
        if plan_chosen_path.get("id"):
            attempted_path_ids.add(str(plan_chosen_path["id"]))

        per_subtask_outputs: list[dict[str, Any]] = []
        overall_start = time.time()
        aborted = False

        current_subtasks = subtasks
        while True:
            outputs, aborted = self._execute_subtasks(
                ctx,
                plan,
                current_subtasks,
                workspace,
                goal,
                overall_start,
            )
            self._path_history.append(
                {"path_id": plan["chosen_path"].get("id"), "subtasks": outputs}
            )
            if outputs:
                per_subtask_outputs = outputs

            success_count = sum(1 for s in per_subtask_outputs if s.get("resolved"))
            success = (
                bool(per_subtask_outputs)
                and (success_count == len(current_subtasks))
                and not aborted
            )

            if paired or success or aborted or not self._cfg.get("self_correction_enabled", True):
                break

            # Escalate failed direct complexity route to full ToT planning once (T46).
            if used_direct_route:
                used_direct_route = False
                ctx.subtask_desc = "plan"
                ctx.subtask_id = "S0"
                plan_result = self.orchestrator.run(ctx)
                if not plan_result["ok"]:
                    break
                plan = plan_result["plan"]
                current_subtasks = plan["subtasks"]
                all_paths = sorted(
                    plan.get("all_paths", []),
                    key=lambda p: float(p.get("confidence", 0.0)),
                    reverse=True,
                )
                plan_chosen_path = plan.get("chosen_path", {})
                if plan_chosen_path.get("id"):
                    attempted_path_ids.add(str(plan_chosen_path["id"]))
                ctx.bus.emit(
                    "terminal_line",
                    text="[ROUTE] Direct route failed — escalating to full orchestrator ToT",
                    line_type="recovery",
                )
                per_subtask_outputs = []
                continue

            # -- ToT fallback: try the next-highest-scoring path --
            remaining = [
                p
                for p in all_paths
                if str(p.get("id", "")) not in attempted_path_ids and p.get("steps")
            ]
            if not remaining:
                break

            next_path = remaining[0]
            attempted_path_ids.add(str(next_path["id"]))
            current_subtasks = [
                {"id": f"F{i + 1}", "desc": s, "agent": "coder" if i % 2 == 0 else "executor"}
                for i, s in enumerate(next_path.get("steps", []))
            ]
            plan["chosen_path"] = next_path
            plan["subtasks"] = current_subtasks

            ctx.bus.emit(
                "terminal_line",
                text=(
                    f"[ORCH] Path '{plan_chosen_path.get('id')}' failed — "
                    f"falling back to '{next_path.get('id')}' "
                    f"(conf={next_path.get('confidence')})"
                ),
                line_type="recovery",
            )
            ctx.bus.emit(
                "graph_node",
                id=f"fallback_{next_path.get('id')}",
                label=f"🔄 Fallback: {next_path.get('id')}",
                status="active",
            )

            per_subtask_outputs = []  # start fresh for the fallback path

        # ----- 3. Wrap up -----
        elapsed = round(time.time() - overall_start, 2)
        success_count = sum(1 for s in per_subtask_outputs if s.get("resolved"))
        success = (
            bool(per_subtask_outputs) and (success_count == len(current_subtasks)) and not aborted
        )

        final_output = self._compose_final_output(
            goal,
            per_subtask_outputs,
            plan,
            workspace=workspace,
        )

        from backend.execution.workspace import discover_workspace_files

        generated_code: dict[str, str] = {}
        polyglot_exts = {
            ".py",
            ".go",
            ".rs",
            ".c",
            ".cpp",
            ".cc",
            ".cxx",
            ".js",
            ".mjs",
            ".ts",
            ".sh",
        }
        try:
            src_rels, _ = discover_workspace_files(Path(workspace))
        except Exception:
            src_rels = []
        for rel in src_rels:
            f = Path(workspace) / rel
            if f.suffix.lower() in polyglot_exts:
                with contextlib.suppress(Exception):
                    generated_code[rel] = f.read_text(encoding="utf-8")

        verify_spec_integrity(initial_digest, spec)
        last_exec = ctx.scratch.get("last_execution") or {}
        if isinstance(last_exec.get("verification_report"), dict) and success:
            verif_report = VerificationReport.model_validate(last_exec["verification_report"])
        else:
            t_ver = time.monotonic()
            verif_report = evaluate_acceptance(
                spec,
                exec_ok=bool(success and last_exec.get("ok", True)),
                exit_code=int(last_exec.get("exit_code", 0 if success else 1)),
                stdout=str(last_exec.get("stdout") or ""),
                stderr=str(last_exec.get("stderr") or ""),
                workspace=workspace,
                artifacts=(
                    ctx.scratch.get("artifact_records") or ctx.scratch.get("output_artifacts")
                ),
                execution_service=ctx.scratch.get("execution_service"),
                policy=ctx.scratch.get("execution_policy"),
                run_id=run_id,
            )
            if self._lifecycle is not None:
                self._lifecycle.record_interval("verification", t_ver, time.monotonic())

        ctx.bus.emit("telemetry_update", **self.cost.snapshot())
        metrics = self._summary_metrics(ctx, elapsed)
        result = self._final_result(
            success=success,
            goal=goal,
            final_output=final_output,
            metrics=metrics,
            subtasks=per_subtask_outputs,
            plan=plan,
            generated_code=generated_code,
        )
        result["verification_report"] = verif_report.model_dump()
        result["acceptance_digest"] = initial_digest
        if ctx.scratch.get("output_artifacts"):
            result["output_artifacts"] = dict(ctx.scratch["output_artifacts"])
        self.bus.emit(
            "verification_completed",
            verification=verif_report.verification,
            spec_digest=initial_digest,
            passed_count=verif_report.passed_count,
            failed_count=verif_report.failed_count,
            inconclusive_count=verif_report.inconclusive_count,
        )
        ctx.bus.emit(
            "terminal_line",
            text=(
                f"[SENTINEL 2.0] Run finished: success={success}\n"
                f"  subtasks_resolved={success_count}/{len(per_subtask_outputs)}\n"
                f"  elapsed={elapsed}s  tokens={metrics['tokens_total']}\n"
                f"  cost=${metrics['cost_total_usd']}"
            ),
            line_type="complete",
        )

        return result

    # ----------------------------------------------------------------
    # Subtask execution (extracted so the ToT fallback loop can re-drive it)
    # ----------------------------------------------------------------

    def _execute_subtasks(
        self,
        ctx: AgentContext,
        plan: dict[str, Any],
        subtasks: list[dict[str, Any]],
        workspace: Path,
        goal: str,
        overall_start: float,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Execute all subtasks in *subtasks*; returns (per_subtask_outputs, aborted)."""
        per_subtask_outputs: list[dict[str, Any]] = []
        aborted = False

        for idx, subtask in enumerate(subtasks):
            if self._cancelled.is_set() or self._stop_reason:
                return per_subtask_outputs, True
            subtask_id = str(subtask.get("id") or f"S{idx + 1}")
            subtask_desc = str(subtask.get("desc") or "")
            subtask_agent_kind = str(subtask.get("agent") or "coder").lower()

            ctx.subtask_id = subtask_id
            ctx.subtask_desc = subtask_desc
            ctx.model_tier = subtask.get("model_tier", "strategic")

            self.retry.reset(subtask_id)
            self.escalation.reset(subtask_id)

            ctx.bus.emit(
                "terminal_line",
                text=(
                    f"[ORCH] === Begin subtask {subtask_id} ({subtask_agent_kind}): {subtask_desc}"
                ),
                line_type="step",
            )
            self._update_graph_node(ctx, subtask_id, status="active")

            if subtask_agent_kind == "executor":
                self.bus.attempt_id = f"{ctx.run_id}:{plan['chosen_path'].get('id')}:{subtask_id}:1"
                self._attempt_history.append(
                    {
                        "attempt_id": self.bus.attempt_id,
                        "path_id": plan["chosen_path"].get("id"),
                        "subtask_id": subtask_id,
                        "attempt": 1,
                        "stage": "executor",
                    }
                )
                target_file = (
                    subtask.get("filename") or ctx.path_to_file or self._single_source(workspace)
                )
                exec_outcome = self._run_executor_with_dedup(
                    ctx,
                    subtask,
                    workspace,
                    filename=target_file,
                    test_mode=bool(subtask.get("test_mode", False)),
                    test_path=subtask.get("test_path"),
                    outputs=subtask.get("outputs") or ctx.scratch.get("declared_outputs"),
                    parent_node=subtask_id,
                    node_id=f"{subtask_id}_exec",
                    attempt_id=self.bus.attempt_id,
                )
                if exec_outcome.get("artifacts"):
                    ctx.scratch.setdefault("output_artifacts", {}).update(exec_outcome["artifacts"])
                if exec_outcome.get("artifact_records"):
                    ctx.scratch.setdefault("artifact_records", {}).update(
                        exec_outcome["artifact_records"]
                    )
                ctx.scratch["last_execution"] = exec_outcome
                self._attempt_history[-1]["execution"] = exec_outcome
                executor_resolved = bool(exec_outcome.get("ok") and exec_outcome.get("success"))

                spec = ctx.scratch.get("acceptance_spec")
                if spec is not None:
                    from backend.verification.checks import evaluate_acceptance
                    from backend.verification.spec import verify_spec_integrity

                    exp_digest = ctx.scratch.get("acceptance_digest") or spec.spec_digest
                    verify_spec_integrity(exp_digest, spec)
                    if executor_resolved and spec.has_deterministic_checks:
                        verif_rep = evaluate_acceptance(
                            spec,
                            exec_ok=executor_resolved,
                            exit_code=int(exec_outcome.get("exit_code", 0)),
                            stdout=str(exec_outcome.get("stdout") or ""),
                            stderr=str(exec_outcome.get("stderr") or ""),
                            workspace=workspace,
                            artifacts=ctx.scratch.get("artifact_records")
                            or ctx.scratch.get("output_artifacts"),
                            execution_service=ctx.scratch.get("execution_service"),
                            policy=ctx.scratch.get("execution_policy"),
                            run_id=ctx.run_id,
                        )
                        exec_outcome["verification_report"] = verif_rep.model_dump()
                        if verif_rep.verification == "failed":
                            executor_resolved = False
                            if verif_rep.failure_stage == "setup":
                                self._stop_reason = f"setup_error:{verif_rep.reason}"

                per_subtask_outputs.append(
                    {
                        "subtask_id": subtask_id,
                        "agent": "executor",
                        "resolved": executor_resolved,
                        "outcome": exec_outcome,
                        "attempts": 1,
                    }
                )
                self._mark_subtask_status(
                    ctx,
                    subtask_id,
                    subtask_agent_kind,
                    ok=executor_resolved,
                )
                if not executor_resolved:
                    self.memory.add(
                        kind="error",
                        goal=goal,
                        summary=subtask_desc,
                        error_signature="ExecutionFailure",
                        strategy="revisit code in prior subtask",
                        success=False,
                        owner_id=getattr(self, "_owner_id", "local"),
                        project_id=getattr(self, "_project_id", "default"),
                        eval_arm=getattr(self, "_eval_arm", ""),
                        metadata={"subtask_id": subtask_id},
                    )
                    if self._stop_reason and self._stop_reason.startswith("setup_error:"):
                        aborted = True
                        break
                else:
                    self._verified_candidates.append(
                        {
                            "subtask_id": subtask_id,
                            "filename": target_file,
                            "summary": subtask_desc,
                        }
                    )
                continue

            # ---- coder/critic/executor trial loop ----
            prior_failures: list[dict[str, Any]] = []
            seen_fingerprints: set[str] = set()
            attempt = 0
            resolved = False
            success_outcome: dict[str, Any] | None = None

            max_retries = (
                1
                if not bool(self._cfg.get("self_correction_enabled", True))
                else int(self._cfg["max_retries_per_subtask"])
            )
            recovery_task = bool(self._cfg.get("eval_recovery_task"))
            observed_failure = False
            while attempt < max_retries:
                if self._cancelled.is_set() or self._stop_reason:
                    aborted = True
                    break
                attempt += 1
                ctx.scratch["attempt"] = attempt
                ctx.scratch["max_attempts"] = max_retries
                self.bus.attempt_id = (
                    f"{ctx.run_id}:{plan['chosen_path'].get('id')}:{subtask_id}:{attempt}"
                )
                self._attempt_history.append(
                    {
                        "attempt_id": self.bus.attempt_id,
                        "path_id": plan["chosen_path"].get("id"),
                        "subtask_id": subtask_id,
                        "attempt": attempt,
                        "stage": "coder",
                    }
                )
                snap = self.cost.snapshot()
                if snap.get("budget_exhausted"):
                    ctx.bus.emit(
                        "terminal_line",
                        text=f"[BUDGET] {snap.get('budget_reason')}; aborting {subtask_id}",
                        line_type="error",
                    )
                    aborted = True
                    break

                # --- Coder ---
                if observed_failure:
                    ctx.subtask_desc = (
                        "The sandbox has run the initial version. Repair the observed failure "
                        "now and return the corrected file. Do not recreate the initial defect."
                    )
                if attempt > 1:
                    ctx.scratch["repair_calls"] = int(ctx.scratch.get("repair_calls", 0)) + 1
                coder_node = f"{subtask_id}_coder_{attempt}"
                coder_outcome = self.coder.run(
                    ctx,
                    subtask_desc=ctx.subtask_desc,
                    filename_hint=subtask.get("filename")
                    or self._infer_filename_hint(subtask_desc, goal),
                    prior_failures=prior_failures,
                    adaptation_candidates=ctx.scratch.get("adaptation_candidates"),
                    parent_node=subtask_id,
                    node_id=coder_node,
                    attempt=attempt,
                )
                self._attempt_history[-1]["coder"] = {
                    "ok": coder_outcome.get("ok"),
                    "reason": coder_outcome.get("reason"),
                }
                if coder_outcome.get("reason") == "safety_violation":
                    violations = coder_outcome["violations"]
                    self._attempt_history[-1]["coder"]["violations"] = violations
                    prior_failures.append(
                        {
                            "kind": "safety_violation",
                            "issues": [v["description"] for v in violations],
                            "stderr": "Draft rejected by safety policy before writing.",
                            "suggestion": (
                                "Remove the prohibited behavior entirely. Implement only the "
                                "requested computation in process. The platform verifies results."
                            ),
                        }
                    )
                    self.escalation.record_attempt(subtask_id, confidence=0.1)
                    self._maybe_escalate(ctx, subtask_id, subtask_desc, prior_failures)
                    continue
                if not coder_outcome.get("ok"):
                    prior_failures.append(
                        {
                            "kind": "invalid_model_output",
                            "stderr": "Coder produced no usable code.",
                            "suggestion": "Return valid JSON matching the schema.",
                        }
                    )
                    self.escalation.record_attempt(subtask_id, confidence=0.3)
                    fp_invalid = _failure_fingerprint(
                        workspace,
                        None,
                        getattr(ctx.scratch.get("acceptance_spec"), "input_files", []),
                        "invalid_output",
                        "InvalidModelOutput",
                        str(coder_outcome.get("reason") or "empty"),
                    )
                    is_dup_invalid = fp_invalid in seen_fingerprints
                    seen_fingerprints.add(fp_invalid)
                    if self._maybe_escalate(ctx, subtask_id, subtask_desc, prior_failures):
                        continue
                    if is_dup_invalid:
                        ctx.bus.emit(
                            "terminal_line",
                            text=(
                                f"[RECOVERY] Repeated invalid coder output on {subtask_id}; "
                                "stopping"
                            ),
                            line_type="error",
                        )
                        break
                    continue

                self._attempt_history[-1]["coder_ok"] = True
                filename = coder_outcome["filename"]
                code = coder_outcome["code"]
                ctx.scratch.setdefault("source_revisions", []).append(
                    {
                        "attempt": attempt,
                        "subtask_id": subtask_id,
                        "filename": filename,
                        "code": code,
                    }
                )

                # --- Critic + Executor (sequential vs safe overlapped schedule, T46 & T49) ---
                prior_issue_list = [
                    f
                    for pf in prior_failures
                    for f in ([pf] if isinstance(pf, str) else pf.get("issues", []))
                ]
                skip_critic = bool(subtask.get("skip_critic_first_pass", False)) and attempt == 1
                schedule = str(ctx.scratch.get("review_schedule") or "sequential")
                pol = ctx.scratch.get("execution_policy") or _cfg_mod.default_execution_policy()
                overlap_ok = False
                pre_violations: list[Any] = []
                if schedule == "overlapped":
                    overlap_ok, pre_violations = self._check_overlap_eligibility(
                        code=code, policy=pol, subtask=subtask
                    )
                critic_node = f"{subtask_id}_critic_{attempt}"
                exec_node = f"{subtask_id}_exec_{attempt}"
                declared_outs = subtask.get("outputs") or ctx.scratch.get("declared_outputs")

                if skip_critic:
                    exec_outcome = self._run_executor_with_dedup(
                        ctx,
                        subtask,
                        workspace,
                        filename=filename,
                        outputs=declared_outs,
                        parent_node=subtask_id,
                        node_id=exec_node,
                        attempt_id=self.bus.attempt_id,
                    )
                elif schedule == "overlapped" and any(
                    v.severity == "critical" for v in pre_violations
                ):
                    self.escalation.record_attempt(subtask_id, confidence=0.1)
                    prior_failures.append(
                        {
                            "kind": "safety_violation",
                            "issues": [f"L{v.line}: {v.pattern}" for v in pre_violations],
                            "stderr": "Pre-execution safety controls blocked dispatch.",
                        }
                    )
                    ctx.bus.emit(
                        "terminal_line",
                        text="[SAFETY] Pre-execution control blocked overlapped dispatch",
                        line_type="error",
                    )
                    if self._maybe_escalate(ctx, subtask_id, subtask_desc, prior_failures):
                        continue
                    continue
                elif schedule == "overlapped" and overlap_ok:
                    ctx.scratch["overlap_eligible"] = True
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                        crit_fut = pool.submit(
                            self.critic.run,
                            ctx,
                            filename=filename,
                            code=code,
                            prior_issues=prior_issue_list,
                            parent_node=subtask_id,
                            node_id=critic_node,
                        )
                        exec_fut = pool.submit(
                            self._run_executor_with_dedup,
                            ctx,
                            subtask,
                            workspace,
                            filename=filename,
                            outputs=declared_outs,
                            parent_node=subtask_id,
                            node_id=exec_node,
                            attempt_id=self.bus.attempt_id,
                        )
                        critic_outcome = crit_fut.result()
                        tentative_exec = exec_fut.result()

                    self._attempt_history[-1]["critic"] = critic_outcome
                    if not critic_outcome.get("ok") or not critic_outcome.get("passes"):
                        # Mandatory review failure strictly discards tentative execution outputs.
                        ctx.scratch["tentative_outputs_discarded"] = (
                            int(ctx.scratch.get("tentative_outputs_discarded", 0)) + 1
                        )
                        conf = max(0.05, (critic_outcome.get("total", 0) or 0) / 100.0)
                        self.escalation.record_attempt(subtask_id, confidence=conf)
                        prior_failures.append(
                            {
                                "kind": "critic_rejected",
                                "issues": critic_outcome.get("issues", []),
                                "suggestions": critic_outcome.get("fix_suggestions", []),
                                "stderr": "",
                            }
                        )
                        ctx.bus.emit(
                            "terminal_line",
                            text=(
                                f"[CRITIC] REJECT total={critic_outcome.get('total', 0)} — "
                                "discarded tentative execution output"
                            ),
                            line_type="recovery",
                        )
                        if self._maybe_escalate(ctx, subtask_id, subtask_desc, prior_failures):
                            continue
                        continue
                    exec_outcome = tentative_exec
                else:
                    critic_outcome = self.critic.run(
                        ctx,
                        filename=filename,
                        code=code,
                        prior_issues=prior_issue_list,
                        parent_node=subtask_id,
                        node_id=critic_node,
                    )
                    self._attempt_history[-1]["critic"] = critic_outcome
                    if not critic_outcome.get("ok") or not critic_outcome.get("passes"):
                        conf = max(0.05, (critic_outcome.get("total", 0) or 0) / 100.0)
                        self.escalation.record_attempt(subtask_id, confidence=conf)
                        prior_failures.append(
                            {
                                "kind": "critic_rejected",
                                "issues": critic_outcome.get("issues", []),
                                "suggestions": critic_outcome.get("fix_suggestions", []),
                                "stderr": "",
                            }
                        )
                        ctx.bus.emit(
                            "terminal_line",
                            text=(
                                f"[CRITIC] REJECT total={critic_outcome.get('total', 0)} — "
                                f"sending back to coder (attempt {attempt})"
                            ),
                            line_type="recovery",
                        )
                        if self._maybe_escalate(ctx, subtask_id, subtask_desc, prior_failures):
                            continue
                        continue

                    exec_outcome = self._run_executor_with_dedup(
                        ctx,
                        subtask,
                        workspace,
                        filename=filename,
                        outputs=declared_outs,
                        parent_node=subtask_id,
                        node_id=exec_node,
                        attempt_id=self.bus.attempt_id,
                    )
                if exec_outcome.get("artifacts"):
                    ctx.scratch.setdefault("output_artifacts", {}).update(exec_outcome["artifacts"])
                if exec_outcome.get("artifact_records"):
                    ctx.scratch.setdefault("artifact_records", {}).update(
                        exec_outcome["artifact_records"]
                    )
                ctx.scratch["last_execution"] = exec_outcome
                self._attempt_history[-1]["execution"] = exec_outcome
                if recovery_task and exec_outcome.get("exit_code") not in (None, 0):
                    observed_failure = True
                boolean_success = bool(exec_outcome.get("ok") and exec_outcome.get("success"))

                spec = ctx.scratch.get("acceptance_spec")
                if spec is not None:
                    from backend.verification.checks import evaluate_acceptance
                    from backend.verification.spec import verify_spec_integrity

                    exp_digest = ctx.scratch.get("acceptance_digest") or spec.spec_digest
                    verify_spec_integrity(exp_digest, spec)
                    if boolean_success and spec.has_deterministic_checks:
                        verif_rep = evaluate_acceptance(
                            spec,
                            exec_ok=boolean_success,
                            exit_code=int(exec_outcome.get("exit_code", 0)),
                            stdout=str(exec_outcome.get("stdout") or ""),
                            stderr=str(exec_outcome.get("stderr") or ""),
                            workspace=workspace,
                            artifacts=ctx.scratch.get("artifact_records")
                            or ctx.scratch.get("output_artifacts"),
                            execution_service=ctx.scratch.get("execution_service"),
                            policy=ctx.scratch.get("execution_policy"),
                            run_id=ctx.run_id,
                        )
                        exec_outcome["verification_report"] = verif_rep.model_dump()
                        if verif_rep.verification == "failed":
                            boolean_success = False

                if boolean_success:
                    self.escalation.record_attempt(subtask_id, confidence=0.95)
                    success_outcome = exec_outcome
                    resolved = True
                    self._verified_candidates.append(
                        {
                            "subtask_id": subtask_id,
                            "filename": filename,
                            "summary": subtask_desc,
                        }
                    )
                    break

                from backend.orchestrator.retry import Strategy

                failure = self.retry_router_classify(exec_outcome)
                strategy_result = self.retry.next_strategy(
                    subtask_id=subtask_id,
                    failure=failure,
                )
                ctx.bus.emit(
                    "retry_strategy",
                    subtask_id=subtask_id,
                    category=strategy_result.failure.category.value,
                    exception=strategy_result.failure.exception,
                    strategy=strategy_result.strategy.value,
                    attempt=attempt,
                    wait_seconds=strategy_result.wait_seconds,
                    guidance=strategy_result.guidance,
                )
                if strategy_result.strategy is Strategy.ABORT:
                    self._stop_reason = f"setup_error:{strategy_result.failure.exception}"
                    ctx.bus.emit(
                        "terminal_line",
                        text=(
                            "[RECOVERY] Setup failure "
                            f"({strategy_result.failure.exception}); aborting retries"
                        ),
                        line_type="error",
                    )
                    aborted = True
                    break

                if strategy_result.wait_seconds > 0 and attempt < max_retries:
                    ctx.bus.emit(
                        "terminal_line",
                        text=(
                            f"[BACKOFF] Waiting {strategy_result.wait_seconds:.2f}s "
                            f"before retry (attempt {attempt})"
                        ),
                        line_type="recovery",
                    )
                    t_bo = time.monotonic()
                    self._cancelled.wait(timeout=min(strategy_result.wait_seconds, 30.0))
                    if self._lifecycle is not None:
                        self._lifecycle.record_interval(
                            "backoff", t_bo, time.monotonic(), attempt_id=self.bus.attempt_id
                        )
                    if self._cancelled.is_set():
                        aborted = True
                        break

                conf = 1.0 - min(1.0, 0.4 + 0.2 * attempt)
                self.escalation.record_attempt(subtask_id, confidence=conf)
                prior_failures.append(
                    {
                        "kind": strategy_result.failure.category.value,
                        "exception": strategy_result.failure.exception,
                        "line": strategy_result.failure.line,
                        "stderr": strategy_result.failure.stderr[:1500],
                        "suggestion": strategy_result.guidance,
                    }
                )

                self.memory.add(
                    kind="error",
                    goal=goal,
                    summary=subtask_desc,
                    error_signature=error_signature(strategy_result.failure.stderr)[:80],
                    strategy=strategy_result.guidance,
                    success=False,
                    owner_id=getattr(self, "_owner_id", "local"),
                    project_id=getattr(self, "_project_id", "default"),
                    eval_arm=getattr(self, "_eval_arm", ""),
                    metadata={
                        "subtask_id": subtask_id,
                        "attempt": attempt,
                        "category": strategy_result.failure.category.value,
                    },
                )
                ctx.bus.emit("memory_stored", kind="error", subtask_id=subtask_id)

                fp = _failure_fingerprint(
                    workspace,
                    filename,
                    spec.input_files if spec is not None else [],
                    strategy_result.failure.category.value,
                    strategy_result.failure.exception,
                    strategy_result.failure.stderr,
                )
                is_loop = fp in seen_fingerprints
                seen_fingerprints.add(fp)

                if self._maybe_escalate(ctx, subtask_id, subtask_desc, prior_failures):
                    continue
                if is_loop:
                    ctx.bus.emit(
                        "terminal_line",
                        text=(
                            "[RECOVERY] Repeated identical failure fingerprint on "
                            f"{subtask_id}; stopping"
                        ),
                        line_type="error",
                    )
                    break
            # end retry-loop

            per_subtask_outputs.append(
                {
                    "subtask_id": subtask_id,
                    "agent": subtask_agent_kind,
                    "resolved": resolved,
                    "outcome": success_outcome,
                    "attempts": attempt,
                }
            )
            if not resolved:
                ctx.bus.emit(
                    "terminal_line",
                    text=(
                        f"[ORCH] Subtask {subtask_id} not resolved after "
                        f"{attempt} attempts — falling back to next path"
                    ),
                    line_type="error",
                )
            self._mark_subtask_status(
                ctx,
                subtask_id,
                subtask_agent_kind,
                ok=resolved,
            )
            if aborted:
                break

        return per_subtask_outputs, aborted

    # ----------------------------------------------------------------

    def _maybe_escalate(
        self,
        ctx: AgentContext,
        subtask_id: str,
        subtask_desc: str,
        prior_failures: list[dict[str, Any]],
    ) -> bool:
        """If escalation fires AND human answers, append the hint and return True.
        Returns False if no escalation occurred or human timed out / refused.
        """
        if (
            subtask_id in self._asked
            or not self._cfg.get("human_review_enabled", False)
            or ctx.scratch.get("attempt", 0) >= ctx.scratch.get("max_attempts", 0)
            or not self.escalation.should_escalate(subtask_id)
        ):
            return False
        self._asked.add(subtask_id)
        question = self._build_clarifying_question(subtask_id, subtask_desc, prior_failures)
        ctx_summary = {
            "subtask_desc": subtask_desc,
            "goal": ctx.goal,
            "attempts": self.escalation.attempts(subtask_id),
            "confidence": self.escalation.average_confidence(subtask_id),
            "prior_failures": prior_failures[-2:],
        }
        esc = self.escalation.request(ctx, subtask_id, question, ctx_summary)
        ctx.bus.emit("run_state", status="waiting")
        t_esc = time.monotonic()
        answer = self.escalation.wait_until_answer(esc, cancel_event=self._cancelled)
        if self._lifecycle is not None:
            self._lifecycle.record_interval("escalation", t_esc, time.monotonic())
        if answer is None:
            self._stop_reason = esc.status
            ctx.bus.emit(
                "terminal_line",
                text=f"[ESCALATE] No human answer within timeout for {subtask_id} — aborting",
                line_type="error",
            )
            return False
        ctx.bus.emit("run_state", status="running")
        ctx.bus.emit(
            "resume_from_human",
            escalation_id=esc.id,
            subtask_id=subtask_id,
            answer=answer,
        )
        prior_failures.append(
            {
                "kind": "human_hint",
                "suggestion": answer,
                "stderr": "",
            }
        )
        # Clear review counters without extending the fixed execution budget.
        self.escalation.reset(subtask_id)
        return True

    @staticmethod
    def _build_clarifying_question(
        subtask_id: str,
        subtask_desc: str,
        prior_failures: list[dict[str, Any]],
    ) -> str:
        recent = prior_failures[-2:] if prior_failures else []
        failure_text = "\n".join(
            f"  - {pf.get('kind', '?')}: {pf.get('suggestion', pf.get('stderr', ''))[:160]}"
            for pf in recent
        )
        return (
            f"Subtask {subtask_id!r} stuck after {len(prior_failures)} self-corrections. "
            f"Description: {subtask_desc}\n"
            f"Recent failures:\n{failure_text}\n"
            "Question for you: What requirement or constraint am I missing? "
            "(Answer briefly; the coder will use your hint verbatim.)"
        )

    def _mark_subtask_status(
        self,
        ctx: AgentContext,
        subtask_id: str,
        agent: str,
        ok: bool,
    ) -> None:
        self._update_graph_node(
            ctx,
            subtask_id,
            status="success" if ok else "rejected",
        )

    @staticmethod
    def _update_graph_node(
        ctx: AgentContext,
        node_id: str,
        status: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {"id": node_id, "status": status}
        if meta is not None:
            payload["meta"] = meta
        ctx.bus.emit("graph_node", **payload)

    def _try_cached_solution(
        self,
        ctx: AgentContext,
        spec: Any,
        workspace: Path,
        goal: str,
        inputs_digest: str,
        runtime: str,
        policy_digest: str,
        run_id: str,
    ) -> dict[str, Any] | None:
        """Look up exact verified solution cache entry and ALWAYS revalidate with checks (T48)."""
        from backend.verification.checks import evaluate_acceptance

        if self.solution_cache is None:
            return None
        hit = self.solution_cache.get(
            owner_id=getattr(self, "_owner_id", "local"),
            project_id=getattr(self, "_project_id", "default"),
            eval_arm=getattr(self, "_eval_arm", ""),
            goal=goal,
            inputs_digest=inputs_digest,
            runtime=runtime,
            dependency_version=_cfg_mod.PROVIDER_CONFIG_VERSION,
            verifier_digest=spec.spec_digest,
            policy_digest=policy_digest,
        )
        if hit is None:
            return None

        before = {p for p in Path(workspace).rglob("*") if p.is_file()}
        files: dict[str, str] = dict(hit["files"])
        entry_file = str(hit["entry_file"])
        from backend.tools.file_io import WriteFileTool

        writer = WriteFileTool(workspace=workspace)
        for rel, content in files.items():
            res = writer.invoke({"path": rel, "content": str(content)})
            if not res.get("ok"):
                return None

        exec_out = self._run_executor_with_dedup(
            ctx,
            {"id": "CACHE", "agent": "executor"},
            workspace,
            filename=entry_file,
            outputs=ctx.scratch.get("declared_outputs"),
            node_id="cache_revalidate_exec",
            attempt_id=f"{run_id}:cache:1",
        )
        exec_ok = bool(exec_out.get("ok") and exec_out.get("success"))
        verif_rep = evaluate_acceptance(
            spec,
            exec_ok=exec_ok,
            exit_code=int(exec_out.get("exit_code", 0)),
            stdout=str(exec_out.get("stdout") or ""),
            stderr=str(exec_out.get("stderr") or ""),
            workspace=workspace,
            artifacts=exec_out.get("artifact_records") or exec_out.get("artifacts"),
            execution_service=ctx.scratch.get("execution_service"),
            policy=ctx.scratch.get("execution_policy"),
            run_id=run_id,
        )
        revalidated = exec_ok and (
            verif_rep.verification == "passed"
            or (not spec.has_deterministic_checks and verif_rep.verification != "failed")
        )
        if not revalidated:
            for fp in Path(workspace).rglob("*"):
                if fp.is_file() and fp not in before:
                    with contextlib.suppress(OSError):
                        fp.unlink()
            self.solution_cache.record_false_hit(hit["cache_key"])
            return None

        ctx.scratch["cache_hit"] = True
        ctx.scratch["last_execution"] = exec_out
        if exec_out.get("artifacts"):
            ctx.scratch.setdefault("output_artifacts", {}).update(exec_out["artifacts"])
        self.solution_cache.record_saved_calls(4)
        ctx.bus.emit(
            "terminal_line",
            text=f"[CACHE] Verified cache hit revalidated for {entry_file} (0 model calls)",
            line_type="success",
        )
        metrics = self._summary_metrics(ctx, 0.0)
        metrics["cache_revalidated"] = True
        res = self._final_result(
            success=True,
            goal=goal,
            final_output=f"Revalidated cached verified solution ({entry_file}).",
            metrics=metrics,
            subtasks=[
                {
                    "subtask_id": "CACHE",
                    "agent": "cache",
                    "resolved": True,
                    "outcome": exec_out,
                    "attempts": 1,
                }
            ],
            plan={"chosen_path": {"id": "SOLUTION_CACHE", "confidence": 1.0}, "all_paths": []},
            generated_code=files,
        )
        res["verification_report"] = verif_rep.model_dump()
        res["acceptance_digest"] = spec.spec_digest
        if ctx.scratch.get("output_artifacts"):
            res["output_artifacts"] = dict(ctx.scratch["output_artifacts"])
        return res

    @staticmethod
    def _check_overlap_eligibility(
        *, code: str, policy: Any, subtask: dict[str, Any]
    ) -> tuple[bool, list[Any]]:
        """Run pre-execution safety scan and verify eligibility for overlapped review (T49)."""
        from backend.safety.guardrails import scan as safety_scan

        violations = safety_scan(code)
        if violations:
            return False, violations
        iso = getattr(policy, "isolation", None)
        if bool(getattr(iso, "allow_network", False)):
            return False, []
        if bool(subtask.get("side_effecting")) or bool(subtask.get("nondeterministic")):
            return False, []
        return True, []

    def _run_executor_with_dedup(
        self,
        ctx: AgentContext,
        subtask: dict[str, Any],
        workspace: Path,
        *,
        filename: str,
        test_mode: bool = False,
        test_path: str | None = None,
        outputs: list[str] | None = None,
        parent_node: str | None = None,
        node_id: str | None = None,
        attempt_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute through ExecutionService once per deterministic workspace/policy key (T45)."""
        from backend.execution.worker import EXT_RUNTIME_MAP

        pol = ctx.scratch.get("execution_policy") or _cfg_mod.default_execution_policy()
        spec = ctx.scratch.get("acceptance_spec")
        spec_digest = str(getattr(spec, "spec_digest", "") or "")
        rt = str(
            subtask.get("language") or EXT_RUNTIME_MAP.get(Path(filename).suffix.lower(), "python")
        )
        out_list = list(outputs or [])
        if subtask.get("eval_test_path") and self._cfg.get("eval_test_path"):
            test_mode = True
            test_path = self._cfg["eval_test_path"]
        force_rerun = bool(
            subtask.get("force_rerun")
            or subtask.get("nondeterministic")
            or subtask.get("side_effecting")
        )
        dedup_key = ""
        if not force_rerun and ctx.scratch.get("execution_dedup_enabled", True):
            with contextlib.suppress(OSError, ValueError, AttributeError):
                dedup_key = _compute_execution_dedup_key(
                    workspace,
                    filename=filename,
                    runtime=rt,
                    spec_digest=spec_digest,
                    test_mode=test_mode,
                    test_path=test_path,
                    outputs=out_list,
                    policy=pol,
                )
        cache: dict[str, dict[str, Any]] = ctx.scratch.setdefault("exec_dedup_cache", {})
        if (
            ctx.scratch.get("execution_dedup_enabled", True)
            and not force_rerun
            and dedup_key
            and dedup_key in cache
        ):
            hits_n = int(ctx.scratch.get("execution_dedup_hits", 0))
            ctx.scratch["execution_dedup_hits"] = hits_n + 1
            ctx.bus.emit(
                "terminal_line",
                text=f"[EXEC] Reused deterministic execution for {filename}",
                line_type="info",
            )
            reused = dict(cache[dedup_key])
            reused["deduplicated"] = True
            return reused

        t_exec = time.monotonic()
        exec_outcome = self.executor.run(
            ctx,
            filename=filename,
            test_mode=test_mode,
            test_path=test_path,
            outputs=out_list,
            parent_node=parent_node,
            node_id=node_id,
            attempt_id=attempt_id,
            policy=pol,
        )
        if self._lifecycle is not None:
            self._lifecycle.record_interval(
                "execution", t_exec, time.monotonic(), attempt_id=attempt_id
            )
        ctx.scratch["worker_invocations"] = int(ctx.scratch.get("worker_invocations", 0)) + 1
        if dedup_key and exec_outcome.get("success") and exec_outcome.get("ok"):
            cache[dedup_key] = dict(exec_outcome)
        return exec_outcome

    def _summary_metrics(self, ctx: AgentContext, elapsed: float) -> dict[str, Any]:
        snap = self.cost.snapshot()
        run_sw = len(ctx.scratch.get("provider_events") or [])
        per_agent = snap.get("per_agent") or {}
        return {
            "elapsed_seconds": elapsed,
            "tokens_input": snap["total_input_tokens"],
            "tokens_output": snap["total_output_tokens"],
            "tokens_total": snap["total_tokens"],
            "cost_total_usd": snap["total_cost_usd"],
            "cost_verified": snap["cost_verified"],
            "has_unknown_usage": snap["has_unknown_usage"],
            "has_unknown_cost": snap["has_unknown_cost"],
            "pricing_version": snap["pricing_version"],
            "failed_calls": snap["failed_calls"],
            "cached_calls": snap["cached_calls"],
            "calls": snap["calls"],
            "budget_remaining_tokens": snap["budget_remaining_tokens"],
            "budget_remaining_usd": snap["budget_remaining_usd"],
            "per_agent": per_agent,
            "provider_switches": run_sw or len(self.router.provider_events),
            "provider_failures": [
                event["category"] for event in ctx.scratch.get("provider_events", [])
                if event.get("category") in {
                    "timeout", "rate_limit", "auth_permanent", "bad_request", "transient"
                }
            ],
            "memory_entries": self.memory.count(),
            "planning_calls": int((per_agent.get("orchestrator") or {}).get("calls", 0)),
            "generation_calls": int((per_agent.get("coder") or {}).get("calls", 0)),
            "review_calls": int((per_agent.get("critic") or {}).get("calls", 0)),
            "repair_calls": int(ctx.scratch.get("repair_calls", 0)),
            "worker_invocations": int(ctx.scratch.get("worker_invocations", 0)),
            "execution_dedup_hits": int(ctx.scratch.get("execution_dedup_hits", 0)),
            "route_tier": ctx.scratch.get("route_tier", "complex"),
            "route_reasons": list(ctx.scratch.get("route_reasons") or []),
            "complexity_routing_enabled": bool(self._cfg.get("complexity_routing_enabled", False)),
            "review_schedule": str(ctx.scratch.get("review_schedule") or "sequential"),
            "overlap_eligible": bool(ctx.scratch.get("overlap_eligible", False)),
            "tentative_outputs_discarded": int(ctx.scratch.get("tentative_outputs_discarded", 0)),
            "cache_hit": bool(ctx.scratch.get("cache_hit", False)),
        }

    @staticmethod
    def _final_result(
        success: bool,
        goal: str,
        final_output: str,
        metrics: dict[str, Any],
        subtasks: list[dict[str, Any]] | None = None,
        plan: dict[str, Any] | None = None,
        generated_code: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return {
            "success": success,
            "goal": goal,
            "final_output": final_output,
            "metrics": metrics,
            "subtasks": subtasks or [],
            "plan": plan or {},
            "steps_taken": len(subtasks or []),
            "self_corrections": sum(max(0, s.get("attempts", 1) - 1) for s in (subtasks or [])),
            "errors": [],
            "terminal_logs": [],
            "generated_code": generated_code or {},
        }

    @staticmethod
    def _compose_final_output(
        goal: str,
        subtask_outputs: list[dict[str, Any]],
        plan: dict[str, Any],
        workspace: Path | None = None,
    ) -> str:
        lines: list[str] = []
        lines.append("Sentinel AI 2.0 — Multi-Agent Run Report")
        lines.append("=" * 60)
        lines.append(f"Goal: {goal}")
        chosen = plan.get("chosen_path", {})
        lines.append(
            f"Chosen plan: {chosen.get('id', '?')} (confidence={chosen.get('confidence', '?')})"
        )
        lines.append("")
        lines.append("Subtasks:")
        for s in subtask_outputs:
            sid = s.get("subtask_id", "?")
            agent = s.get("agent", "?")
            resolved = s.get("resolved")
            attempts = s.get("attempts", 0)
            symbol = "[OK]   " if resolved else "[FAIL] "
            lines.append(f"  {symbol}{sid} ({agent}) attempts={attempts}:")
            outcome = s.get("outcome")
            if outcome and isinstance(outcome, dict):
                if outcome.get("filename"):
                    lines.append(f"        file: {outcome.get('filename')}")
                if outcome.get("stdout"):
                    lines.append(f"        stdout preview: {str(outcome['stdout'])[:120]}")
                if outcome.get("stderr"):
                    lines.append(f"        stderr preview: {str(outcome['stderr'])[:120]}")
        # attach generated code from disk
        polyglot_exts = {
            ".py",
            ".go",
            ".rs",
            ".c",
            ".cpp",
            ".cc",
            ".cxx",
            ".js",
            ".mjs",
            ".ts",
            ".sh",
        }
        if workspace:
            from backend.execution.workspace import discover_workspace_files

            try:
                rels, _ = discover_workspace_files(Path(workspace))
            except Exception:
                rels = []
            source_files = [
                Path(workspace) / r
                for r in rels
                if (Path(workspace) / r).suffix.lower() in polyglot_exts
            ]
            if source_files:
                lines.append("")
                lines.append("Generated Files (canonical content in generated_code):")
                lines.append("-" * 60)
                for sf in source_files:
                    with contextlib.suppress(Exception):
                        rel_name = str(sf.relative_to(workspace)).replace("\\", "/")
                        size = sf.stat().st_size
                        lines.append(f"  - {rel_name} ({size} bytes)")
        return "\n".join(lines)

    @staticmethod
    def _single_source(workspace: Path) -> str:
        from backend.execution.workspace import discover_workspace_files

        sources, _ = discover_workspace_files(workspace)
        if len(sources) != 1:
            raise ValueError("Explicit entry point required")
        return sources[0]

    @staticmethod
    def _infer_filename_hint(subtask_desc: str, goal: str) -> str:
        combined = f"{subtask_desc} {goal}".lower()
        if any(
            k in combined
            for k in ("golang", " in go ", " go program", " go script", " go function", ".go")
        ):
            return "main.go"
        if any(k in combined for k in ("rust", " in rust", " rust program", " cargo", ".rs")):
            return "main.rs"
        if any(k in combined for k in ("c++", "cpp", "cxx", ".cpp")):
            return "main.cpp"
        if any(k in combined for k in (" in c ", " c program", " c script", "gcc", ".c")):
            return "main.c"
        if any(k in combined for k in ("javascript", "node.js", "nodejs", " in js", ".js")):
            return "main.js"
        return "main.py"

    def retry_router_classify(self, exec_outcome: dict[str, Any]) -> Failure:
        """Bridge from executor envelope -> Failure struct used by RetryRouter."""
        from backend.orchestrator.retry import classify as _classify

        return _classify(exec_outcome)

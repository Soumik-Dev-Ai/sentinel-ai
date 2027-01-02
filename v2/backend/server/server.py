"""FastAPI HTTP & WebSocket server with access control, quotas, and isolated execution."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from tempfile import mkdtemp
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

load_dotenv()

from backend import config  # noqa: E402
from backend.ai_agent.runner import AgentRunner  # noqa: E402
from backend.ai_agent.working_memory import Goal  # noqa: E402
from backend.db import store as db_store  # noqa: E402
from backend.db.store import (  # noqa: E402
    EvalAlreadyRunningError,
    StorageWriteError,
    claim_eval_job,
    get_latest_eval_status,
    recover_interrupted_eval_jobs,
    update_eval_job,
)
from backend.execution.worker import ExecutionService  # noqa: E402
from backend.execution.workspace import normalize_logical_path  # noqa: E402
from backend.llm.router import LLMRouter  # noqa: E402
from backend.memory.vector_store import VectorStoreManager  # noqa: E402
from backend.orchestrator.base import EventBus  # noqa: E402
from backend.orchestrator.escalation import EscalationManager  # noqa: E402
from backend.orchestrator.pipeline import MultiAgentPipeline  # noqa: E402
from backend.run_contracts import normalize_result  # noqa: E402
from backend.server.access import (  # noqa: E402
    AccessController,
    AuthError,
    Principal,
    QuotaExceededError,
    redact_text,
    validate_safe_id,
)
from backend.server.jobs import (  # noqa: E402
    BoundedEventQueue,
    BoundedJobPools,
    CapacityExceededError,
)
from backend.telemetry.tracing import get_operational_telemetry  # noqa: E402
from backend.tools.code_exec import RunPythonTool  # noqa: E402
from backend.tools.file_io import ReadFileTool, WriteFileTool  # noqa: E402
from backend.tools.flaky_net import FlakyNetTool  # noqa: E402
from backend.tools.polyglot_sandbox import PolyglotSandboxTool  # noqa: E402
from backend.tools.spec_check import SpecCheckTool  # noqa: E402
from backend.tools.test_run import RunTestsTool  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    with suppress(Exception):
        recover_interrupted_eval_jobs()
    if getattr(app.state, "jobs", None) is None:
        app.state.jobs = BoundedJobPools()
    yield
    with _eval_lock:
        for _, stop in _eval_cancellations.values():
            stop.set()
    router = getattr(app.state, "router", None)
    if router is not None and hasattr(router, "close"):
        with suppress(Exception):
            router.close()
    jobs = getattr(app.state, "jobs", None)
    if jobs is not None:
        await asyncio.to_thread(jobs.shutdown, wait=True)
        app.state.jobs = None
    await asyncio.to_thread(app.state.memory_manager.close_all)
    app.state.router = None


app = FastAPI(title="Sentinel AI Agent API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

app.state.jobs = BoundedJobPools()
app.state.access = AccessController()
app.state.memory_manager = VectorStoreManager()
_eval_cancellations: dict[str, tuple[str, threading.Event]] = {}
_eval_lock = threading.Lock()
app.state.execution_service = ExecutionService()


def _jobs() -> BoundedJobPools:
    pools = getattr(app.state, "jobs", None)
    if pools is None:
        pools = BoundedJobPools()
        app.state.jobs = pools
    return pools


_router_init_lock = threading.Lock()


def _shared_router() -> LLMRouter:
    with _router_init_lock:
        router = getattr(app.state, "router", None)
        if router is None:
            router = LLMRouter()
            app.state.router = router
        return router


def _access() -> AccessController:
    ctrl = getattr(app.state, "access", None)
    if ctrl is None:
        ctrl = AccessController()
        app.state.access = ctrl
    return ctrl


def _exec_service() -> ExecutionService:
    svc = getattr(app.state, "execution_service", None)
    if svc is None:
        svc = ExecutionService()
        app.state.execution_service = svc
    return svc


def _extract_bearer(header: str | None) -> str | None:
    if not header:
        return None
    parts = header.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def _authenticate_http(request: Request, check_rate: bool = True) -> Principal:
    access = _access()
    origin = request.headers.get("origin")
    if not access.is_origin_allowed(origin, config.ALLOWED_ORIGINS):
        raise HTTPException(status_code=403, detail="Origin not allowed")
    token = _extract_bearer(request.headers.get("authorization"))
    if not token and os.getenv("SENTINEL_SHARED_DEPLOYMENT") != "1":
        token = request.query_params.get("token")
    try:
        principal = access.authenticate(token)
        if check_rate:
            access.check_rate_limit(principal.user_id)
        return principal
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=redact_text(str(exc))) from None
    except QuotaExceededError as exc:
        raise HTTPException(status_code=429, detail=redact_text(str(exc))) from None


def _collect_generated_code(workspace: Path) -> dict[str, str]:
    generated: dict[str, str] = {}
    if not workspace.exists():
        return generated
    for fp in workspace.rglob("*"):
        if fp.is_file():
            try:
                content = fp.read_text(encoding="utf-8")
            except Exception:
                continue
            generated[str(fp.relative_to(workspace))] = content
    return generated


def _build_result(
    success: bool,
    goal: str,
    steps_taken: int,
    self_corrections: int,
    final_output: Any,
    errors: list[str],
    terminal_logs: list[str],
    generated_code: dict[str, str],
    metrics: dict[str, Any],
    status: str | None = None,
    reason: str | None = None,
    verification: str = "unverified",
    verification_report: dict[str, Any] | None = None,
    acceptance_digest: str | None = None,
    output_artifacts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "success": success,
        "status": status or ("succeeded" if success else "failed"),
        "reason": reason,
        "verification": verification,
        "verification_report": verification_report,
        "acceptance_digest": acceptance_digest,
        "provenance": "live",
        "goal": goal,
        "steps_taken": steps_taken,
        "self_corrections": self_corrections,
        "final_output": final_output,
        "errors": errors,
        "terminal_logs": terminal_logs,
        "generated_code": generated_code,
        "output_artifacts": output_artifacts or {},
        "metrics": metrics,
    }


@app.websocket("/ws/run")
async def ws_run(websocket: WebSocket) -> None:
    """Authenticated, quota-enforced bidirectional WebSocket runner."""
    access = _access()
    origin = websocket.headers.get("origin")
    if not access.is_origin_allowed(origin, config.ALLOWED_ORIGINS):
        await websocket.close(code=4403, reason="Origin not allowed")
        return

    token = _extract_bearer(websocket.headers.get("authorization"))
    # Browsers cannot set Authorization on the handshake. Never echo the credential.
    protocols = websocket.scope.get("subprotocols", [])
    if not token and "sentinel.v2" in protocols:
        encoded = next((p[5:] for p in protocols if p.startswith("auth.")), "")
        try:
            token = base64.b64decode(
                encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
            ).decode("utf-8") or None
        except ValueError:
            await websocket.close(code=4401)
            return
    if not token and os.getenv("SENTINEL_SHARED_DEPLOYMENT") != "1":
        token = websocket.query_params.get("token")
    try:
        principal = access.authenticate(token)
        access.check_rate_limit(principal.user_id)
    except AuthError:
        await websocket.close(code=4401, reason="Unauthorized")
        return
    except QuotaExceededError:
        await websocket.close(code=4429, reason="Rate limit exceeded")
        return

    await websocket.accept(subprotocol="sentinel.v2" if "sentinel.v2" in protocols else None)

    run_id = uuid.uuid4().hex
    terminal = False
    event_sequence = 0
    event_lock = threading.Lock()
    reserved = False
    cancel_flag = threading.Event()
    stop_lock = threading.Lock()
    stop_callbacks: list[Any] = []

    def _register_stop(fn: Any) -> None:
        with stop_lock:
            stop_callbacks.append(fn)

    def stop_work() -> None:
        cancel_flag.set()
        with stop_lock:
            cbs = list(stop_callbacks)
        for cb in cbs:
            with suppress(Exception):
                cb()

    event_queue = BoundedEventQueue(max_events=512, max_terminal_logs=2000)
    event_avail = asyncio.Event()
    cancel_event = asyncio.Event()
    terminal_logs: list[str] = []
    errors: list[str] = []
    loop = asyncio.get_running_loop()

    def _q(event: dict[str, Any]) -> None:
        nonlocal terminal, event_sequence
        with event_lock:
            if terminal:
                return
            if event.get("type") == "completed":
                res_obj = normalize_result(event["result"], run_id)
                event["result"] = res_obj
                access.update_run(run_id, status=res_obj["status"], result=res_obj)
                meta = res_obj.get("usage") or res_obj.get("metrics") or {}
                get_operational_telemetry().record_run_outcome(
                    run_id=run_id,
                    status=str(res_obj.get("status") or "failed"),
                    verification=str(res_obj.get("verification") or "unverified"),
                    cost_usd=float(meta.get("total_cost_usd", meta.get("cost_total_usd")) or 0.0),
                    has_unknown_cost=bool(meta.get("has_unknown_cost", False)),
                    retries=int(res_obj.get("self_corrections") or 0),
                )
                if res_obj.get("reason") == "budget_exhausted":
                    get_operational_telemetry().emit_alert(
                        "spend_rejection", run_id=run_id, detail="Budget exhausted"
                    )
                terminal = True
            event_sequence += 1
            event["seq"] = event_sequence
            event.setdefault("attempt_id", None)
            event.setdefault("run_id", run_id)
            event_queue.push(event)
        try:
            loop.call_soon_threadsafe(event_avail.set)
        except Exception:
            event_avail.set()

    def _subscriber(ev_agent_event: Any) -> None:
        try:
            payload = ev_agent_event.to_dict()
        except Exception:
            payload = {"type": "error", "message": "Failed to serialize event"}
        _q(payload)

    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=30)
    except TimeoutError:
        await websocket.send_json({"type": "error", "message": "Timeout waiting for goal"})
        await websocket.close()
        return

    if len(raw.encode("utf-8")) > access.quotas.max_ws_message_bytes:
        await websocket.send_json({"type": "error", "message": "Request payload too large"})
        await websocket.close(code=4413)
        return

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        await websocket.send_json({"type": "error", "message": "Invalid JSON"})
        await websocket.close()
        return

    if not isinstance(payload, dict):
        await websocket.send_json({"type": "error", "message": "Expected a JSON object"})
        await websocket.close()
        return

    goal_spec = str(payload.get("goal") or "").strip()
    input_text = str(payload.get("input") or "").strip()
    mode = str(payload.get("mode") or "multi").strip().lower()
    raw_outputs = payload.get("outputs") or []
    raw_inputs = payload.get("inputs") or []
    raw_acceptance = payload.get("acceptance") or []

    if not goal_spec:
        await websocket.send_json({"type": "error", "message": "Goal is required"})
        await websocket.close()
        return
    if (
        len(goal_spec) > access.quotas.max_goal_chars
        or len(input_text) > access.quotas.max_input_chars
    ):
        await websocket.send_json({"type": "error", "message": "Input exceeds allowed size limits"})
        await websocket.close(code=4413)
        return

    from backend.verification.spec import compile_acceptance_spec

    try:
        if payload.get("hidden_tests_dir") or not isinstance(raw_acceptance, (list, dict)):
            raise ValueError("Invalid public acceptance spec")
        declared_outputs = [normalize_logical_path(str(p)) for p in raw_outputs]
        declared_inputs = [normalize_logical_path(str(p)) for p in raw_inputs]
        if input_text and "input.txt" not in declared_inputs:
            declared_inputs.append("input.txt")
        acceptance_spec = compile_acceptance_spec(
            raw_acceptance,
            inputs=declared_inputs,
            outputs=declared_outputs,
        )
        if acceptance_spec.hidden_tests_dir or any(
            check.trusted_source == "hidden_fixture" for check in acceptance_spec.checks
        ):
            raise ValueError("Private checks must be configured by the server")
    except Exception:
        await websocket.send_json(
            {"type": "error", "message": "Invalid declared acceptance or output specification"}
        )
        await websocket.close(code=4400)
        return

    try:
        access.reserve_active_run(principal.user_id)
        reserved = True
    except QuotaExceededError as exc:
        await websocket.send_json({"type": "error", "message": redact_text(str(exc))})
        await websocket.close(code=4429)
        return

    admitted_mono = time.monotonic()
    bus = EventBus()

    def _tline(text: str, line_type: str) -> None:
        ts = time.strftime("%H:%M:%S")
        safe_txt = redact_text(text)
        _q({"type": "terminal_line", "text": f"[{ts}] {safe_txt}", "line_type": line_type})
        event_queue.append_terminal_log(terminal_logs, safe_txt)

    workspace = Path(mkdtemp(prefix="agent_ws_"))
    workspace.mkdir(parents=True, exist_ok=True)
    if input_text:
        (workspace / "input.txt").write_text(input_text, encoding="utf-8")

    exec_service = _exec_service()
    exec_policy = config.default_execution_policy()
    future = None
    _escalation_manager = EscalationManager()

    def _cleanup_run_resources() -> None:
        nonlocal reserved
        shutil.rmtree(workspace, ignore_errors=True)
        if reserved:
            access.release_active_run(principal.user_id)
            reserved = False

    if mode in ("multi", "multi-v2"):
        access.register_run(
            run_id=run_id,
            owner_id=principal.user_id,
            cancel_fn=stop_work,
            escalation_manager=_escalation_manager,
        )

        bus.subscribe(_subscriber)

        def run_blocking() -> None:
            try:
                if cancel_flag.is_set():
                    return
                queue_wait_s = max(0.0, time.monotonic() - admitted_mono)
                pipe_router = _shared_router()
                pipeline = MultiAgentPipeline(
                    router=pipe_router,
                    memory=app.state.memory_manager.get(Path.home() / ".sentinel_ai" / "memory"),
                    bus=bus,
                    execution_service=exec_service,
                    execution_policy=exec_policy,
                    escalation=_escalation_manager,
                    config={
                        "human_review_enabled": True,
                        "declared_outputs": declared_outputs,
                    },
                )
                _register_stop(pipeline.cancel)
                pipeline.on_artifacts = lambda records: access.update_run(run_id, artifacts=records)
                if cancel_flag.is_set():
                    pipeline.cancel()
                    return
                _tline(f"[Multi-Agent] Pipeline started: {goal_spec}", "step")
                pipeline.run(
                    goal=goal_spec,
                    acceptance=acceptance_spec,
                    workspace=workspace,
                    input_text=input_text,
                    run_id=run_id,
                    owner_id=principal.user_id,
                    admitted_mono=admitted_mono,
                    queue_wait_s=queue_wait_s,
                )
            except Exception as exc:
                safe_err = redact_text(f"{type(exc).__name__}: {exc}")
                _q({"type": "error", "message": f"Execution failed: {safe_err}"})
                _q(
                    {
                        "type": "completed",
                        "result": {
                            "success": False,
                            "status": "failed",
                            "reason": f"stage_error:{type(exc).__name__}",
                            "goal": goal_spec,
                            "final_output": f"Error: {safe_err}",
                            "errors": [safe_err],
                            "terminal_logs": terminal_logs,
                            "generated_code": {},
                            "steps_taken": 0,
                            "self_corrections": 0,
                            "metrics": {
                                "elapsed_seconds": 0,
                                "tokens_total": 0,
                                "cost_total_usd": 0,
                                "calls": 0,
                            },
                            "subtasks": [],
                            "plan": {},
                        },
                    }
                )
            finally:
                _cleanup_run_resources()

        try:
            # Always enter the wrapper's finally, even if cancelled while queued.
            future = _jobs().submit_interactive(run_blocking)
        except CapacityExceededError as exc:
            get_operational_telemetry().emit_alert("queue_pressure", run_id=run_id, detail=str(exc))
            _cleanup_run_resources()
            await websocket.send_json({"type": "error", "message": redact_text(str(exc))})
            await websocket.close(code=4429)
            return
    else:
        tools = [
            ReadFileTool(workspace),
            WriteFileTool(workspace),
            RunPythonTool(workspace, execution_service=exec_service, run_id=run_id),
            RunTestsTool(workspace, execution_service=exec_service, run_id=run_id),
            PolyglotSandboxTool(workspace, execution_service=exec_service, run_id=run_id),
            SpecCheckTool(workspace, execution_service=exec_service, run_id=run_id),
            FlakyNetTool(),
        ]

        def _cb_step(t: Any, ok: Any, thought: Any, ix: Any) -> None:
            _tline(f"Step {ix} ({t}):\n{thought}", "success" if ok else "error")

        def _cb_step_record(r: Any) -> None:
            _q({"type": "step_recorded", "step": r})

        def _cb_correction(c: Any) -> None:
            _tline(
                f"[RECOVERY] Triggered by {c.get('trigger', '?')}\n"
                f"Strategy: {c.get('strategy', '?')}\n"
                f"Remaining Budget: {c.get('budget_after', '?')}",
                "recovery",
            )
            _q({"type": "correction_applied", "correction": c})

        def _cb_provider(f: Any, t: Any, r: Any) -> None:
            _tline(f"Provider: {f} -> {t} ({redact_text(str(r))[:80]})", "error")

        def _cb_file(p: Any, c: Any) -> None:
            _q({"type": "code_update", "path": p, "content": c})

        def _cb_subtask(s: Any) -> None:
            _tline(f"Subtask advanced: {s.get('desc', 'done')}", "success")

        def _cb_stream(stream_type: str, token: str) -> None:
            if stream_type == "thought":
                _q({"type": "stream_thought", "token": token})
            elif stream_type == "action":
                _q({"type": "stream_action", "token": token})

        access.register_run(run_id=run_id, owner_id=principal.user_id, cancel_fn=stop_work)

        def run_blocking() -> None:
            try:
                if cancel_flag.is_set():
                    return
                router = _shared_router()
                _tline(
                    f"LLM chain: {', '.join(p.name for p in router._providers)} | "
                    f"Tools: {', '.join(t.name for t in tools)}",
                    "info",
                )
                runner = AgentRunner(
                    router=router,
                    tools=tools,
                    callbacks={
                        "step_started": lambda ix: _tline(
                            f"Initializing AI reasoning step {ix}...", "info"
                        ),
                        "step_completed": _cb_step,
                        "step_recorded": _cb_step_record,
                        "correction_applied": _cb_correction,
                        "provider_switched": _cb_provider,
                        "file_updated": _cb_file,
                        "subtask_advanced": _cb_subtask,
                        "stream_callback": _cb_stream,
                    },
                )
                _register_stop(runner.cancelled.set)
                if cancel_flag.is_set():
                    runner.cancelled.set()
                    return
                _tline(f"Starting agent: {goal_spec}", "step")
                start = time.time()
                memory = runner.run(
                    Goal(id="WS-1", spec=goal_spec, acceptance=acceptance_spec.raw_rules),
                    [goal_spec],
                )
                elapsed = round(time.time() - start, 2)

                if memory.unresolvable:
                    errors.extend(
                        f"[UNRESOLVABLE {u.subtask_id}] {redact_text(u.hypothesis)}"
                        for u in memory.unresolvable
                    )

                generated = _collect_generated_code(workspace)
                metrics_raw = memory.to_metrics()
                budget_remaining = (
                    memory.get_budget(memory.active_subtask.id) if memory.active_subtask else 0
                )
                success = memory.status == "succeeded"

                _tline(
                    f"Finished: success={success}, verification={memory.verification}, "
                    f"steps={len(memory.executed)}, corrections={len(memory.corrections)}, "
                    f"elapsed={elapsed}s",
                    "complete",
                )
                _q(
                    {
                        "type": "completed",
                        "result": _build_result(
                            success=success,
                            goal=goal_spec,
                            status=memory.status,
                            reason=memory.reason,
                            verification=memory.verification,
                            verification_report=memory.verification_report,
                            acceptance_digest=memory.acceptance_digest,
                            output_artifacts=memory.output_artifacts,
                            steps_taken=len(memory.executed),
                            self_corrections=len(memory.corrections),
                            final_output=memory.final_output or "No output",
                            errors=errors,
                            terminal_logs=terminal_logs,
                            generated_code=generated,
                            metrics={
                                "steps": metrics_raw.get("steps", 0),
                                "self_corrections": metrics_raw.get("self_corrections", 0),
                                "provider_switches": metrics_raw.get("provider_switches", 0),
                                "unresolvable_count": metrics_raw.get("unresolvable_count", 0),
                                "elapsed_seconds": elapsed,
                                "budget_remaining": budget_remaining,
                            },
                        ),
                    }
                )
            except Exception as exc:
                safe_err = redact_text(f"{type(exc).__name__}: {exc}")
                _tline(f"FATAL: {safe_err}", "error")
                _q(
                    {
                        "type": "completed",
                        "result": _build_result(
                            success=False,
                            goal=goal_spec,
                            steps_taken=0,
                            self_corrections=0,
                            final_output=f"Error: {safe_err}",
                            errors=[safe_err],
                            terminal_logs=terminal_logs,
                            generated_code={},
                            metrics={
                                "steps": 0,
                                "self_corrections": 0,
                                "provider_switches": 0,
                                "unresolvable_count": 0,
                                "elapsed_seconds": 0,
                                "budget_remaining": 0,
                            },
                        ),
                    }
                )
            finally:
                _cleanup_run_resources()

        try:
            future = _jobs().submit_interactive(run_blocking)
        except CapacityExceededError as exc:
            get_operational_telemetry().emit_alert("queue_pressure", run_id=run_id, detail=str(exc))
            _cleanup_run_resources()
            await websocket.send_json({"type": "error", "message": redact_text(str(exc))})
            await websocket.close(code=4429)
            return

    async def _drain_outgoing() -> None:
        sent_completed = False
        while True:
            with suppress(TimeoutError):
                await asyncio.wait_for(event_avail.wait(), timeout=0.1)
            event_avail.clear()
            while True:
                batch = event_queue.pop_batch(128)
                if not batch:
                    break
                for ev in batch:
                    try:
                        await websocket.send_json(ev)
                    except (TypeError, ValueError):
                        stop_work()
                        with suppress(WebSocketDisconnect, RuntimeError):
                            await websocket.send_json(
                                {"type": "error", "message": "Event serialization failed"}
                            )
                            await websocket.close(code=1011)
                        return
                    except (WebSocketDisconnect, RuntimeError):
                        stop_work()
                        return
                    if ev.get("type") == "completed":
                        sent_completed = True
            if sent_completed:
                return
            if future is not None and future.done() and not len(event_queue):
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": "Agent thread finished without completion event",
                    }
                )
                return
            if cancel_event.is_set() and not len(event_queue):
                return

    async def _listen_incoming() -> None:
        try:
            while True:
                msg = await websocket.receive_text()
                try:
                    data = json.loads(msg)
                except json.JSONDecodeError:
                    continue
                mtype = data.get("type")
                if mtype == "escalation_answer" and _escalation_manager is not None:
                    _escalation_manager.answer(
                        data.get("escalation_id", ""),
                        str(data.get("answer", "")),
                    )
                elif mtype == "escalation_dismiss" and _escalation_manager is not None:
                    _escalation_manager.answer(data.get("escalation_id", ""), "")
                elif mtype == "cancel":
                    stop_work()
                    cancel_event.set()
                    _q(
                        {
                            "type": "completed",
                            "result": {
                                "status": "cancelled",
                                "success": False,
                                "reason": "user_cancelled",
                                "goal": goal_spec,
                            },
                        }
                    )
                    continue
                elif mtype == "ping":
                    await websocket.send_json({"type": "pong", "ts": time.time()})
        except WebSocketDisconnect:
            stop_work()
            cancel_event.set()
            _q(
                {
                    "type": "completed",
                    "result": {"status": "cancelled", "success": False, "reason": "disconnected"},
                }
            )
        except Exception:
            pass

    tasks = [
        asyncio.ensure_future(_drain_outgoing()),
        asyncio.ensure_future(_listen_incoming()),
    ]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        for t in done:
            t.result()
    except WebSocketDisconnect:
        pass
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        if reserved and future is None:
            _cleanup_run_resources()


EVAL_DIR = Path("reports")
EVAL_STATE_FILE = EVAL_DIR / "eval_state.json"


@app.get("/health")
@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "version": "2.0"}


@app.get("/api/release")
def release_readiness(request: Request, response: Response) -> dict[str, Any]:
    """Authenticated deployment check. Keep worker probes off the health path."""
    principal = _authenticate_http(request)
    policy = config.default_execution_policy().isolation
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "revision": os.getenv("SENTINEL_RELEASE_SHA", "unknown"),
        "owner": principal.user_id,
        "role": principal.role,
        "auth": _access().auth_required(),
        "shared": os.getenv("SENTINEL_SHARED_DEPLOYMENT") == "1",
        "isolation": policy.require_isolation,
        "network": policy.allow_network,
        "worker_ready": policy.require_isolation
        and _exec_service().probe_isolation(policy).isolated,
    }


@app.get("/api/metrics")
def operational_metrics(request: Request) -> dict[str, Any]:
    """Return bounded, redacted operational counters & stage latencies (T60)."""
    _authenticate_http(request, check_rate=False)
    return {**get_operational_telemetry().snapshot(), "jobs": _jobs().stats()}


@app.get("/api/alerts")
def operational_alerts(request: Request) -> list[dict[str, Any]]:
    """Return recent redacted alert events correlated by run/trace ID (T60)."""
    _authenticate_http(request, check_rate=False)
    return list(get_operational_telemetry().snapshot().get("recent_alerts") or [])


# ---- Owner-scoped run inspection, escalation, cancellation, and artifacts ----


class EscalationAnswerRequest(BaseModel):
    escalation_id: str
    answer: str = ""


@app.get("/api/runs/{run_id}")
def get_run_details(run_id: str, request: Request) -> dict[str, Any]:
    principal = _authenticate_http(request)
    access = _access()
    try:
        entry = access.authorize_run(run_id, principal)
        return {
            "run_id": entry.run_id,
            "owner_id": entry.owner_id,
            "status": entry.status,
            "result": entry.result,
            "artifacts": [
                {
                    "artifact_id": rec.artifact_id,
                    "path": rec.path,
                    "byte_count": rec.byte_count,
                    "sha256": rec.sha256,
                }
                for rec in entry.artifacts.values()
            ],
        }
    except AuthError as exc:
        if exc.status_code != 404:
            raise HTTPException(status_code=exc.status_code, detail=redact_text(str(exc))) from None
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid run identifier") from None

    from backend.db.store import get_run

    row = get_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    row_owner = row.get("owner_id", "local")
    if principal.role != "admin" and row_owner != principal.user_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    return row


@app.post("/api/runs/{run_id}/escalation")
def submit_escalation_answer(
    run_id: str, body: EscalationAnswerRequest, request: Request
) -> dict[str, Any]:
    principal = _authenticate_http(request)
    try:
        entry = _access().authorize_run(run_id, principal)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=redact_text(str(exc))) from None
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid run identifier") from None
    if entry.escalation_manager is None:
        raise HTTPException(status_code=409, detail="Run has no active escalation manager")
    accepted = bool(entry.escalation_manager.answer(body.escalation_id, body.answer))
    return {"accepted": accepted, "run_id": run_id}


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str, request: Request) -> dict[str, Any]:
    principal = _authenticate_http(request)
    try:
        entry = _access().authorize_run(run_id, principal)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=redact_text(str(exc))) from None
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid run identifier") from None
    if entry.cancel_fn is not None:
        entry.cancel_fn()
    return {"cancelled": True, "run_id": run_id}


@app.get("/api/runs/{run_id}/artifacts/{artifact_id}")
def download_artifact(run_id: str, artifact_id: str, request: Request) -> Response:
    principal = _authenticate_http(request)
    try:
        rec = _access().get_artifact(run_id, artifact_id, principal)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=redact_text(str(exc))) from None
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid identifier") from None
    if rec.storage_path is None or not rec.storage_path.exists():
        raise HTTPException(status_code=404, detail="Artifact payload missing")
    return Response(
        content=rec.storage_path.read_bytes(),
        media_type="application/octet-stream",
        headers={"X-Content-Type-Options": "nosniff"},
    )


# ---- Evaluation endpoints ----


def get_shared_eval_state(owner_id: str | None = None) -> dict[str, Any]:
    return get_latest_eval_status(owner_id=owner_id)


class RunEvalRequest(BaseModel):
    custom_goals: list[dict[str, Any]] | None = None
    protocol: Literal["paired-single-task-v1"] | None = None


@app.post("/api/evaluations/run")
def start_evaluation(request: Request, req: RunEvalRequest | None = None) -> dict[str, Any]:
    principal = _authenticate_http(request)
    access = _access()
    custom_goals = req.custom_goals if req else None
    protocol = req.protocol if req else None
    if protocol and custom_goals is not None:
        raise HTTPException(status_code=400, detail="Paired protocol requires the default suite")
    if custom_goals is not None:
        if len(custom_goals) > access.quotas.max_custom_goals:
            raise HTTPException(status_code=400, detail="Too many custom goals")
        for g in custom_goals:
            if (
                set(g) - {"id", "spec", "input", "acceptance", "outputs", "inputs"}
                or not isinstance(g.get("acceptance", []), list)
                or any(not isinstance(rule, str) for rule in g.get("acceptance", []))
            ):
                raise HTTPException(status_code=400, detail="Unsupported custom goal fields")
            gid = str(g.get("id") or "")
            spec = str(g.get("spec") or "")
            inp = str(g.get("input") or "")
            try:
                validate_safe_id(gid, "goal_id")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
            if (
                not spec.strip()
                or len(spec) > access.quotas.max_goal_chars
                or len(inp) > access.quotas.max_input_chars
            ):
                raise HTTPException(status_code=400, detail="Custom goal payload out of bounds")

    job_id = f"eval-{uuid.uuid4().hex[:12]}"
    try:
        claim_eval_job(
            job_id,
            owner_id=principal.user_id,
            total=len(custom_goals) if custom_goals else 0,
        )
    except EvalAlreadyRunningError:
        return {"status": "error", "message": "Evaluation already running"}
    except StorageWriteError as exc:
        get_operational_telemetry().emit_alert("storage_failure", run_id=job_id, detail=str(exc))
        raise HTTPException(status_code=500, detail=redact_text(str(exc))) from None

    def _progress(current: int, total: int, goal_id: str, sc_enabled: bool) -> None:
        with suppress(StorageWriteError):
            update_eval_job(
                job_id,
                progress=current,
                total=total,
                current_goal=goal_id,
                sc_enabled=sc_enabled,
            )

    stop = threading.Event()
    with _eval_lock:
        _eval_cancellations[job_id] = (principal.user_id, stop)

    def _run_task() -> None:
        try:
            from backend.eval_suite import run_evaluation_suite

            result = run_evaluation_suite(
                EVAL_DIR,
                on_progress=_progress,
                custom_goals=custom_goals,
                pipeline_config={"eval_protocol": protocol} if protocol else None,
                cancel_event=stop,
                owner_id=principal.user_id,
            )
            with _eval_lock:
                _eval_cancellations.pop(job_id, None)
            update_eval_job(
                job_id, status="cancelled" if stop.is_set() else "completed", summary=result
            )
        except Exception as e:
            err = redact_text(f"{type(e).__name__}: {e}")
            with suppress(StorageWriteError):
                update_eval_job(
                    job_id,
                    status="failed",
                    summary={"error": err},
                    error=err,
                )

        finally:
            with _eval_lock:
                _eval_cancellations.pop(job_id, None)

    try:
        _jobs().submit_eval(_run_task)
    except CapacityExceededError as exc:
        with _eval_lock:
            _eval_cancellations.pop(job_id, None)
        with suppress(StorageWriteError):
            update_eval_job(job_id, status="failed", error=redact_text(str(exc)))
        raise HTTPException(status_code=429, detail=redact_text(str(exc))) from None
    return {"status": "started", "job_id": job_id}


@app.post("/api/evaluations/{job_id}/cancel")
def cancel_evaluation(job_id: str, request: Request) -> dict[str, str]:
    principal = _authenticate_http(request)
    with _eval_lock:
        job = _eval_cancellations.get(job_id)
        if not job or (principal.role != "admin" and principal.user_id != job[0]):
            raise HTTPException(status_code=404, detail="Active evaluation not found")
        job[1].set()
    return {"status": "cancelling", "job_id": job_id}


@app.get("/api/evaluations/status")
def get_evaluation_status(request: Request, compact: bool = False) -> dict[str, Any]:
    principal = _authenticate_http(request, check_rate=False)
    owner_filter = None if principal.role in ("admin", "local") else principal.user_id
    state = (
        get_latest_eval_status(owner_id=owner_filter, compact=True)
        if compact
        else get_shared_eval_state(owner_id=owner_filter)
    )
    state_owner = state.get("owner_id", "local")
    if principal.role not in ("admin", "local") and state_owner != principal.user_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    return state


@app.get("/api/evaluations")
def list_evaluations(request: Request) -> list[dict[str, Any]]:
    principal = _authenticate_http(request, check_rate=False)
    if not EVAL_DIR.exists():
        return []

    reports = []
    for d in EVAL_DIR.iterdir():
        if d.is_dir():
            summary_file = d / "summary.json"
            if summary_file.exists():
                try:
                    data = json.loads(summary_file.read_text())
                    owner = data.get("owner_id", "local")
                    if principal.role not in ("admin", "local") and owner != principal.user_id:
                        continue
                    reports.append(data)
                except Exception:
                    pass
    return sorted(reports, key=lambda x: x.get("timestamp", 0), reverse=True)


@app.get("/api/evaluations/{run_name}")
def get_evaluation(run_name: str, request: Request) -> dict[str, Any]:
    principal = _authenticate_http(request, check_rate=False)
    try:
        safe_name = validate_safe_id(run_name, "run_name")
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "Invalid evaluation name"})  # type: ignore[return-value]

    run_dir = (EVAL_DIR / safe_name).resolve()
    if not run_dir.is_relative_to(EVAL_DIR.resolve()):
        return JSONResponse(status_code=400, content={"error": "Invalid evaluation path"})  # type: ignore[return-value]

    summary_file = run_dir / "summary.json"
    if not summary_file.exists():
        return {"error": "Not found"}

    try:
        summary: dict[str, Any] = dict(json.loads(summary_file.read_text()))
        owner = summary.get("owner_id", "local")
        if principal.role not in ("admin", "local") and owner != principal.user_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        runs_data = []
        for f in run_dir.glob("*.json"):
            if f.name != "summary.json":
                runs_data.append(json.loads(f.read_text()))
        summary["detailed_runs"] = runs_data
        return summary
    except HTTPException:
        raise
    except Exception as e:
        return {"error": redact_text(f"{type(e).__name__}: {e}")}


@app.get("/api/providers/health")
def get_providers_health(request: Request, active: bool = False) -> dict[str, Any]:
    principal = _authenticate_http(request)
    if active and principal.role not in ("admin", "local"):
        raise HTTPException(status_code=403, detail="Active provider probe requires admin role")
    router = _shared_router()
    raw: dict[str, Any] = dict(router.probe_providers(active=active))
    for meta in raw.values():
        if isinstance(meta, dict) and isinstance(meta.get("last_error"), str):
            meta["last_error"] = redact_text(meta["last_error"])
    for item in raw.get("providers", []) if isinstance(raw.get("providers"), list) else []:
        if isinstance(item, dict):
            for k in ("error", "last_error"):
                if isinstance(item.get(k), str):
                    item[k] = redact_text(item[k])
    return raw


@app.get("/api/history")
def get_run_history(request: Request, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    principal = _authenticate_http(request, check_rate=False)
    bounded_limit = max(1, min(limit, 100))
    bounded_offset = max(0, offset)
    owner_filter = None if principal.role == "admin" else principal.user_id
    return db_store.list_runs(limit=bounded_limit, offset=bounded_offset, owner_id=owner_filter)


# Serve static frontend if built (single-container deployment)
frontend_dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if frontend_dist.exists():
    from starlette.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")

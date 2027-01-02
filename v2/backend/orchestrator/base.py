"""Base types & event bus shared by all Sentinel AI 2.0 agents.

Design goals
------------
* Decouple agents from the WebSocket layer: agents emit `AgentEvent`s through
  an `EventBus`, and the WebSocket server subscribes to the bus and forwards
  events over the wire.
* Allow fine-grained UI updates: every agent lifecycle change (start, stream
  token, judge score, retry, escalate, finish) is its own event.
* Be thread-safe (agents run inside a ThreadPoolExecutor invoked from the
  async event loop of FastAPI).
"""

from __future__ import annotations

import contextlib
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from backend.llm.contracts import Reply
from backend.llm.router import LLMRouter
from backend.memory.vector_store import VectorStore
from backend.orchestrator.cost import CostTracker

# -----------------------------------------------------------------------------
# Event types
# -----------------------------------------------------------------------------

# All event types pushed to the frontend over the WebSocket.
EVENT_TYPES = {
    "agent_started",  # agent phase started (planning / writing / judging / executing)
    "agent_finished",  # agent phase finished
    "agent_stream",  # streaming token from an agent
    "graph_node",  # add or update a node in the execution graph
    "graph_edge",  # add an edge in the execution graph
    "critic_verdict",  # critic produced a score
    "code_written",  # coder wrote a file
    "code_executed",  # executor produced stdout/stderr
    "retry_strategy",  # retry router chose a strategy
    "needs_human_review",  # escalation to human-in-the-loop
    "resume_from_human",  # human answered an escalation
    "telemetry_update",  # token / cost snapshot
    "memory_stored",  # a memory was written to the vector db
    "memory_recall",  # memory was retrieved from the vector db
    "terminal_line",  # free-form log line
    "step_recorded",  # generic milestone record (compat w/ legacy UI)
    "correction_applied",  # generic correction (compat w/ legacy UI)
    "completed",  # the whole run is done
    "error",  # fatal error
}


@dataclass
class AgentEvent:
    """One event in the agent lifecycle.

    `ts` is set automatically; `seq` is assigned by the EventBus so the
    frontend can defensively re-sort if needed.
    """

    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)
    seq: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Flatten the `payload` fields into the top-level dict so the frontend
        can read e.g. ``msg.result`` instead of ``msg.payload.result``."""
        flat: dict[str, Any] = {"type": self.type, "seq": self.seq, "ts": self.ts}
        flat.update(self.payload)
        return flat


# -----------------------------------------------------------------------------
# Event Bus
# -----------------------------------------------------------------------------


class EventBus:
    """Thread-safe publish/subscribe bus for AgentEvents.

    The WebSocket server attaches one subscriber which drains events into the
    per-client deque. Agents never touch the WebSocket directly.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: list[Callable[[AgentEvent], None]] = []
        self._seq = 0
        self.run_id: str | None = None
        self.attempt_id: str | None = None

    def subscribe(self, cb: Callable[[AgentEvent], None]) -> None:
        with self._lock:
            self._subs.append(cb)

    def unsubscribe(self, cb: Callable[[AgentEvent], None]) -> None:
        with self._lock:
            if cb in self._subs:
                self._subs.remove(cb)

    def publish(self, event: AgentEvent) -> None:
        with self._lock:
            self._seq += 1
            event.seq = self._seq
            event.payload.setdefault("run_id", self.run_id)
            event.payload.setdefault("attempt_id", self.attempt_id)
            subs = list(self._subs)
        for cb in subs:
            with contextlib.suppress(Exception):
                # Never let a slow/crashing subscriber break the agent.
                cb(event)

    def emit(self, type_: str, **payload: Any) -> AgentEvent:
        """Convenience helper: build + publish."""
        ev = AgentEvent(type=type_, payload=payload)
        self.publish(ev)
        return ev


# -----------------------------------------------------------------------------
# Execution context (passed to all agents)
# -----------------------------------------------------------------------------


@dataclass
class AgentContext:
    """Everything an agent needs to do its job without touching globals."""

    goal: str
    acceptance: list[str]
    workspace: Any  # pathlib.Path
    router: LLMRouter
    bus: EventBus
    cost: CostTracker
    memory: VectorStore
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    # filled in by subtask routing
    subtask_id: str = ""
    subtask_desc: str = ""
    model_tier: str = "strategic"
    path_to_file: str | None = None  # current file under work
    # mutable scratch pad shared across agents
    scratch: dict[str, Any] = field(default_factory=dict)


# -----------------------------------------------------------------------------
# Base Agent
# -----------------------------------------------------------------------------


class Agent:
    """Common agent shape — subclassed by Orchestrator / Coder / Critic / Executor.

    Subclasses implement `run(ctx, **kw)` returning a structured dict (the
    "result envelope"). All emit events through `ctx.bus`.
    """

    name: str = "agent"
    human_label: str = "Agent"

    def __init__(self) -> None:
        self._node_counter = 0

    # ---------- helpers ----------

    def _llm_chat(
        self,
        ctx: AgentContext,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        stream: bool = True,
        model_tier: str | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> Reply:
        """Wrap router.chat with reservation, cancel/deadline checks, and reconciliation."""
        from backend.orchestrator.cost import BudgetExceededError
        from backend.telemetry.tracing import agent_span

        cancel_ev = ctx.scratch.get("cancel_event")
        if cancel_ev is not None and cancel_ev.is_set():
            raise RuntimeError("Cancelled before LLM call")
        deadline_mono = ctx.scratch.get("deadline_monotonic")
        if deadline_mono is not None and time.monotonic() >= float(deadline_mono):
            raise RuntimeError("Wall deadline exhausted before LLM call")

        tier = model_tier or ctx.model_tier
        call_id = f"{ctx.run_id}:{self.name}:{uuid.uuid4().hex[:8]}"
        from backend import config as runtime_config

        est_in = self._estimate_tokens(messages)
        import inspect

        active_provider = ""
        active_model = ""
        active_cap = 0
        reservations = 0
        root_id = call_id

        def reserve_attempt(provider: Any, identity: str) -> int:
            nonlocal call_id, active_provider, active_model, active_cap, reservations
            if active_cap:
                ctx.cost.reconcile(
                    call_id,
                    agent=self.name,
                    provider=active_provider,
                    model=active_model,
                    input_tokens=est_in,
                    output_tokens=0,
                    usage_provenance="unknown",
                    failed=True,
                )
                active_cap = 0
            call_id = identity
            active_provider = getattr(provider, "name", "router")
            active_model = runtime_config.shared_model(active_provider) or (
                getattr(provider, "_model", None) or getattr(provider, "model", None) or "default"
            )
            reservation = ctx.cost.reserve(
                call_id,
                agent=self.name,
                model=active_model,
                estimated_input_tokens=est_in,
                max_output_tokens=int(ctx.scratch.get("reserve_max_output_tokens") or 4096),
                clamp=True,
            )
            active_cap = reservation.max_output_tokens
            reservations += 1
            return active_cap

        lifecycle = ctx.scratch.get("lifecycle_tracker")
        run_provider_events = ctx.scratch.setdefault("provider_events", [])
        pre_event_len = len(run_provider_events)
        t0 = time.monotonic()
        with agent_span(self.name, subtask_id=ctx.subtask_id, model_tier=tier) as span:
            reply: Reply | None = None
            failed_call = False
            try:
                sig = inspect.signature(ctx.router.chat)
                opts: dict[str, Any] = {
                    "tools": tools,
                    "response_schema": response_schema,
                    "stream_callback": self._make_stream_cb(ctx) if stream else None,
                    "model_tier": tier,
                    "cancel_event": cancel_ev,
                    "deadline_monotonic": deadline_mono,
                    "event_sink": run_provider_events,
                    "call_id": root_id,
                }
                if "reserve_attempt" in sig.parameters:
                    opts["reserve_attempt"] = reserve_attempt
                else:
                    opts["max_tokens"] = reserve_attempt(ctx.router, root_id)
                if not any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    opts = {k: v for k, v in opts.items() if k in sig.parameters}
                reply = ctx.router.chat(messages, **opts)
            except Exception as exc:
                failed_call = True
                # Admission (pacing, circuit, cancellation) can fail before a
                # provider has been selected. There is no usage to estimate then.
                if active_cap and not isinstance(exc, BudgetExceededError):
                    if lifecycle is not None:
                        lifecycle.inc_counter("provider_failures", 1)
                    ctx.cost.reconcile(
                        call_id,
                        agent=self.name,
                        provider=active_provider or "router",
                        model=active_model or "unknown",
                        input_tokens=est_in,
                        output_tokens=0,
                        usage_provenance="estimated",
                        failed=True,
                    )
                elif active_cap:
                    ctx.cost.release(call_id)
                elif not reservations and not isinstance(exc, BudgetExceededError):
                    run_provider_events.append({"category": "dispatch_blocked"})
                raise
            finally:
                if lifecycle is not None:
                    stage = (
                        "planning"
                        if self.name == "orchestrator"
                        else ("criticism" if self.name == "critic" else "generation")
                    )
                    lifecycle.record_interval(
                        stage, t0, time.monotonic(), attempt_id=ctx.subtask_id or None
                    )
                    if reservations:
                        lifecycle.inc_counter("model_calls", reservations)
                    delta_sw = sum(
                        event.get("category") != "dispatch_blocked"
                        for event in run_provider_events[pre_event_len:]
                    )
                    if delta_sw:
                        lifecycle.inc_counter("provider_switches", delta_sw)

            assert reply is not None
            provider_name = ctx.router.last_successful_provider or ""
            model_name = ctx.router.last_successful_model or ""
            raw_usage = dict(reply.usage or {})
            if raw_usage:
                model_name = str(raw_usage.get("model") or model_name or "default")
                provider_name = str(raw_usage.get("provider") or provider_name or "router")
                if "input_tokens" not in raw_usage and "prompt_tokens" not in raw_usage:
                    raw_usage["input_tokens"] = est_in
                    raw_usage["usage_provenance"] = "estimated"
            else:
                out_toks = max(1, len((reply.thought or "").split()))
                raw_usage = {
                    "input_tokens": est_in,
                    "output_tokens": out_toks,
                    "model": model_name or "unknown",
                    "provider": provider_name or "router",
                    "usage_provenance": "estimated",
                }
            record = ctx.cost.reconcile(
                call_id,
                agent=self.name,
                provider=provider_name or model_name or "router",
                model=model_name or "unknown",
                input_tokens=int(
                    raw_usage.get("input_tokens", raw_usage.get("prompt_tokens", est_in))
                ),
                output_tokens=(
                    int(raw_usage["output_tokens"])
                    if "output_tokens" in raw_usage
                    else (
                        int(raw_usage["completion_tokens"])
                        if "completion_tokens" in raw_usage
                        else None
                    )
                ),
                usage_provenance=raw_usage.get("usage_provenance", "measured"),
                failed=failed_call,
                cached=bool(raw_usage.get("cached") or raw_usage.get("cached_tokens", 0) > 0),
            )
            if record.output_tokens > active_cap:
                raise BudgetExceededError("provider exceeded completion cap")
            if (
                ctx.cost.budget.max_total_cost_usd is not None
                and ctx.cost.snapshot()["total_cost_usd"] > ctx.cost.budget.max_total_cost_usd
            ):
                raise BudgetExceededError("provider exceeded cost budget")
            if (
                ctx.cost.budget.max_total_tokens is not None
                and ctx.cost.snapshot()["total_tokens"] > ctx.cost.budget.max_total_tokens
            ):
                raise BudgetExceededError("provider exceeded reserved tokens")
            span.set_attribute("provider", provider_name or model_name)
            span.set_attribute("model", model_name or "default")
            span.set_attribute("tokens.input", raw_usage.get("input_tokens", 0))
            span.set_attribute("tokens.output", raw_usage.get("output_tokens", 0))
            return reply

    def _estimate_tokens(self, messages: list[dict[str, Any]]) -> int:
        """Rough token estimate when the provider omits usage stats."""
        try:
            import tiktoken

            enc = tiktoken.get_encoding("cl100k_base")
        except Exception:
            return sum(len((m.get("content") or "").split()) for m in messages)
        total = 0
        for m in messages:
            content = m.get("content", "")
            if isinstance(content, str):
                total += len(enc.encode(content))
            elif isinstance(content, list):
                for piece in content:
                    if isinstance(piece, dict):
                        total += len(enc.encode(str(piece.get("text", ""))))
        return total

    def _make_stream_cb(self, ctx: AgentContext) -> Callable[[str, str], None]:
        def _cb(kind: str, token: str, call_id: str | None = None) -> None:
            ctx.bus.emit(
                "agent_stream",
                agent=self.name,
                kind=kind,  # "thought" or "action"
                token=token,
                call_id=call_id,
                ts=time.time(),
            )

        return _cb

    # ---------- graph helpers ----------

    def add_graph_node(
        self,
        ctx: AgentContext,
        node_id: str,
        label: str,
        agent: str,
        status: str = "active",
        parent: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """Tell the frontend to render a node in the execution graph."""
        payload = {
            "id": node_id,
            "label": label,
            "agent": agent,
            "status": status,
            "meta": meta or {},
        }
        if parent is not None:
            payload["parent"] = parent
        ctx.bus.emit("graph_node", **payload)
        if parent:
            ctx.bus.emit(
                "graph_edge",
                id=f"{parent}->{node_id}",
                source=parent,
                target=node_id,
                animated=(status == "active"),
            )

    def update_graph_node(
        self,
        ctx: AgentContext,
        node_id: str,
        **fields: Any,
    ) -> None:
        ctx.bus.emit("graph_node", id=node_id, **fields)

    # ---------- to be overridden ----------

    def run(self, ctx: AgentContext, **kw: Any) -> dict[str, Any]:
        raise NotImplementedError


# -----------------------------------------------------------------------------
# Result envelope shape used across agents
# -----------------------------------------------------------------------------


def ok(**payload: Any) -> dict[str, Any]:
    return {"ok": True, **payload}


def fail(reason: str, **payload: Any) -> dict[str, Any]:
    return {"ok": False, "reason": reason, **payload}

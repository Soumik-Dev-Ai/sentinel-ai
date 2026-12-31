"""Redacted OpenTelemetry tracing and bounded operational metrics/alerts (T60)."""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

_provider = TracerProvider()
if os.getenv("OTEL_EXPORTER", "").lower() == "console":
    _provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
trace.set_tracer_provider(_provider)

tracer = trace.get_tracer("sentinel_ai", "2.0.0")

AlertFamily = str  # queue_pressure | spend_rejection | storage_failure | provider | verification


@contextmanager
def agent_span(
    agent_name: str,
    subtask_id: str = "",
    run_id: str = "",
    **attrs: Any,
) -> Generator[trace.Span, None, None]:
    """Create a span correlated by trace/run ID without attaching raw prompt/goal text."""
    safe_attrs: dict[str, str] = {
        "agent.name": str(agent_name)[:48],
        "subtask.id": str(subtask_id)[:48],
    }
    if run_id:
        safe_attrs["run.id"] = str(run_id)[:48]
    for k, v in attrs.items():
        if k.lower() in ("prompt", "goal", "input", "code", "secret", "token"):
            continue
        safe_attrs[str(k)[:48]] = str(v)[:120]
    with tracer.start_as_current_span(f"{agent_name}.run", attributes=safe_attrs) as span:
        yield span


class OperationalTelemetry:
    """Bounded in-memory metrics + redacted alert dispatcher (T60)."""

    def __init__(self, *, max_samples: int = 256) -> None:
        self._lock = threading.RLock()
        self._queue_depth = 0
        self._active_jobs = 0
        self._counters: dict[str, int] = {
            "runs_started": 0,
            "runs_completed": 0,
            "cancellations": 0,
            "retries": 0,
            "unknown_cost_runs": 0,
            "verification_failures": 0,
            "storage_failures": 0,
            "spend_rejections": 0,
            "provider_degraded": 0,
            "exporter_errors": 0,
        }
        self._cost_total_usd = 0.0
        self._stage_latency_ms: dict[str, deque[float]] = {}
        self._first_token_ms: deque[float] = deque(maxlen=max_samples)
        self._alerts: deque[dict[str, Any]] = deque(maxlen=128)
        self._sinks: list[Callable[[dict[str, Any]], None]] = []

    def register_sink(self, sink: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if sink not in self._sinks:
                self._sinks.append(sink)

    def unregister_sink(self, sink: Callable[[dict[str, Any]], None]) -> None:
        with self._lock, suppress(ValueError):
            self._sinks.remove(sink)

    def _emit_to_sinks(self, record: dict[str, Any]) -> None:
        with self._lock:
            sinks = list(self._sinks)
        for sink in sinks:
            try:
                sink(record)
            except Exception:
                with self._lock:
                    self._counters["exporter_errors"] += 1

    def set_queue_state(
        self, *, queue_depth: int, active_jobs: int, high_watermark: int = 16
    ) -> None:
        with self._lock:
            self._queue_depth = max(0, int(queue_depth))
            self._active_jobs = max(0, int(active_jobs))
        if queue_depth >= high_watermark:
            self.emit_alert(
                "queue_pressure",
                run_id="",
                detail=f"queue_depth={queue_depth} >= {high_watermark}",
            )

    def record_stage_latency(self, stage: str, elapsed_ms: float) -> None:
        key = str(stage)[:32]
        with self._lock:
            dq = self._stage_latency_ms.setdefault(key, deque(maxlen=256))
            dq.append(max(0.0, float(elapsed_ms)))

    def record_first_token(self, elapsed_ms: float) -> None:
        with self._lock:
            self._first_token_ms.append(max(0.0, float(elapsed_ms)))

    def record_run_outcome(
        self,
        *,
        run_id: str,
        status: str,
        verification: str = "unverified",
        cost_usd: float = 0.0,
        has_unknown_cost: bool = False,
        retries: int = 0,
    ) -> None:
        with self._lock:
            self._counters["runs_completed"] += 1
            self._counters["retries"] += max(0, int(retries))
            self._cost_total_usd += max(0.0, float(cost_usd))
            if has_unknown_cost:
                self._counters["unknown_cost_runs"] += 1
            if status == "cancelled":
                self._counters["cancellations"] += 1
            if verification == "failed":
                self._counters["verification_failures"] += 1
        self._emit_to_sinks(
            {
                "kind": "metric_run",
                "run_id": run_id[:48],
                "status": status[:24],
                "verification": verification[:24],
                "cost_usd": round(float(cost_usd), 6),
                "has_unknown_cost": bool(has_unknown_cost),
                "ts": time.time(),
            }
        )
        if verification == "failed":
            self.emit_alert(
                "verification_regression",
                run_id=run_id,
                detail="Run failed deterministic acceptance checks",
            )

    def emit_alert(
        self,
        family: AlertFamily,
        *,
        run_id: str = "",
        detail: str = "",
        severity: str = "warning",
    ) -> dict[str, Any]:
        from backend.server.access import redact_text

        span_ctx = trace.get_current_span().get_span_context()
        trace_id = format(span_ctx.trace_id, "032x") if span_ctx.is_valid else ""
        counter_map = {
            "spend_rejection": "spend_rejections",
            "storage_failure": "storage_failures",
            "provider_degraded": "provider_degraded",
        }
        event = {
            "kind": "alert",
            "family": str(family)[:40],
            "severity": str(severity)[:16],
            "run_id": str(run_id)[:48],
            "trace_id": trace_id,
            "detail": redact_text(str(detail)[:160]),
            "ts": time.time(),
        }
        with self._lock:
            key = counter_map.get(family)
            if key:
                self._counters[key] += 1
            self._alerts.append(event)
        self._emit_to_sinks(event)
        return event

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            stage_avg = {
                k: round(sum(v) / len(v), 2) if v else 0.0
                for k, v in self._stage_latency_ms.items()
            }
            ft_avg = (
                round(sum(self._first_token_ms) / len(self._first_token_ms), 2)
                if self._first_token_ms
                else 0.0
            )
            return {
                "queue_depth": self._queue_depth,
                "active_jobs": self._active_jobs,
                "counters": dict(self._counters),
                "cost_total_usd": round(self._cost_total_usd, 6),
                "stage_latency_avg_ms": stage_avg,
                "first_token_avg_ms": ft_avg,
                "recent_alerts": list(self._alerts)[-20:],
            }


_OP_TELEMETRY = OperationalTelemetry()


def get_operational_telemetry() -> OperationalTelemetry:
    return _OP_TELEMETRY

"""Monotonic run-lifecycle stage timing and non-overlapping span accounting (T24)."""
from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

LIFECYCLE_STAGES = (
    "queue_wait",
    "initialization",
    "planning",
    "model_discovery",
    "generation",
    "criticism",
    "execution",
    "backoff",
    "escalation",
    "verification",
    "persistence",
)


@dataclass(frozen=True)
class LifecycleSpan:
    stage: str
    start_offset_s: float
    end_offset_s: float
    duration_s: float
    attempt_id: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def _merge_interval_duration(intervals: list[tuple[float, float]]) -> float:
    """Compute union length of potentially overlapping intervals (no double counting)."""
    if not intervals:
        return 0.0
    ordered = sorted((max(0.0, s), max(0.0, e)) for s, e in intervals if e >= s)
    if not ordered:
        return 0.0
    total = 0.0
    cur_s, cur_e = ordered[0]
    for s, e in ordered[1:]:
        if s <= cur_e:
            if e > cur_e:
                cur_e = e
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return round(total, 6)


class RunLifecycleTracker:
    """Thread-safe monotonic timer and stage-span recorder scoped to a single run."""

    def __init__(
        self,
        run_id: str,
        admitted_mono: float | None = None,
        admitted_wall: float | None = None,
    ) -> None:
        self.run_id = run_id
        self.admitted_mono = time.monotonic() if admitted_mono is None else admitted_mono
        self.admitted_wall = time.time() if admitted_wall is None else admitted_wall
        self._lock = threading.Lock()
        self._spans: list[LifecycleSpan] = []
        self._stage_intervals: dict[str, list[tuple[float, float]]] = {}
        self._counters: dict[str, int] = {
            "provider_failures": 0,
            "provider_switches": 0,
            "model_calls": 0,
            "retries": 0,
        }
        self.cancelled_ack_mono: float | None = None
        self.released_mono: float | None = None

    def elapsed(self) -> float:
        return max(0.0, time.monotonic() - self.admitted_mono)

    def inc_counter(self, name: str, delta: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + delta

    def record_interval(
        self,
        stage: str,
        start_mono: float,
        end_mono: float,
        attempt_id: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> LifecycleSpan:
        s_off = max(0.0, start_mono - self.admitted_mono)
        e_off = max(s_off, end_mono - self.admitted_mono)
        sp = LifecycleSpan(
            stage=stage,
            start_offset_s=round(s_off, 6),
            end_offset_s=round(e_off, 6),
            duration_s=round(e_off - s_off, 6),
            attempt_id=attempt_id,
            meta=dict(meta or {}),
        )
        with self._lock:
            self._spans.append(sp)
            self._stage_intervals.setdefault(stage, []).append((s_off, e_off))
        return sp

    @contextmanager
    def span(
        self,
        stage: str,
        attempt_id: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Iterator[None]:
        t0 = time.monotonic()
        try:
            yield
        finally:
            self.record_interval(stage, t0, time.monotonic(), attempt_id=attempt_id, meta=meta)

    def mark_cancelled_acknowledged(self) -> None:
        with self._lock:
            if self.cancelled_ack_mono is None:
                self.cancelled_ack_mono = time.monotonic()

    def mark_released(self) -> None:
        with self._lock:
            if self.released_mono is None:
                self.released_mono = time.monotonic()

    def summary(self) -> dict[str, Any]:
        with self._lock:
            stage_durations = {
                st: _merge_interval_duration(ivs)
                for st, ivs in self._stage_intervals.items()
            }
            spans_out = [
                {
                    "stage": sp.stage,
                    "start_offset_s": sp.start_offset_s,
                    "end_offset_s": sp.end_offset_s,
                    "duration_s": sp.duration_s,
                    "attempt_id": sp.attempt_id,
                    "meta": sp.meta,
                }
                for sp in self._spans
            ]
            ack_ms = (
                round(max(0.0, self.cancelled_ack_mono - self.admitted_mono) * 1000.0, 2)
                if self.cancelled_ack_mono is not None
                else None
            )
            rel_ms = (
                round(max(0.0, self.released_mono - self.admitted_mono) * 1000.0, 2)
                if self.released_mono is not None
                else None
            )
            cancel_to_release_ms = (
                round(max(0.0, self.released_mono - self.cancelled_ack_mono) * 1000.0, 2)
                if (self.released_mono is not None and self.cancelled_ack_mono is not None)
                else None
            )
            return {
                "run_id": self.run_id,
                "admitted_at_wall": self.admitted_wall,
                "elapsed_seconds": round(self.elapsed(), 6),
                "stage_durations": stage_durations,
                "stage_spans": spans_out,
                "counters": dict(self._counters),
                "cancelled_ack_offset_ms": ack_ms,
                "released_offset_ms": rel_ms,
                "cancel_to_release_ms": cancel_to_release_ms,
            }

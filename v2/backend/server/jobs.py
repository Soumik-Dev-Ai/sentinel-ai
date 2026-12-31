"""Bounded job admission pools and coalescing event queue (T28)."""
from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any


class CapacityExceededError(RuntimeError):
    """Raised when interactive or evaluation admission queue is at capacity."""


_COALESCE_EVENT_TYPES = frozenset({"stream_thought", "stream_action", "agent_stream"})
_CRITICAL_EVENT_TYPES = frozenset(
    {
        "error",
        "needs_human_review",
        "completed",
        "run_state",
        "verification_completed",
        "telemetry_update",
        "graph_node",
        "graph_edge",
    }
)


class BoundedJobPools:
    """Separates interactive runs from batch evaluation jobs with hard queue caps."""

    def __init__(
        self,
        interactive_workers: int = 4,
        interactive_max_pending: int = 8,
        eval_workers: int = 1,
        eval_max_pending: int = 2,
    ) -> None:
        self._interactive_cap = max(1, interactive_max_pending)
        self._eval_cap = max(1, eval_max_pending)
        self._interactive_pool = ThreadPoolExecutor(
            max_workers=max(1, interactive_workers),
            thread_name_prefix="sentinel-run",
        )
        self._eval_pool = ThreadPoolExecutor(
            max_workers=max(1, eval_workers),
            thread_name_prefix="sentinel-eval",
        )
        self._lock = threading.Lock()
        self._interactive_pending = 0
        self._eval_pending = 0

    def submit_interactive(
        self,
        fn: Callable[..., Any],
        *args: Any,
        cancel_event: threading.Event | None = None,
        **kwargs: Any,
    ) -> Future[Any]:
        with self._lock:
            if self._interactive_pending >= self._interactive_cap:
                raise CapacityExceededError(
                    f"Interactive queue full ({self._interactive_pending}/{self._interactive_cap})"
                )
            self._interactive_pending += 1

        def _wrapped() -> Any:
            try:
                if cancel_event is not None and cancel_event.is_set():
                    return None
                return fn(*args, **kwargs)
            finally:
                with self._lock:
                    self._interactive_pending = max(0, self._interactive_pending - 1)

        try:
            return self._interactive_pool.submit(_wrapped)
        except Exception:
            with self._lock:
                self._interactive_pending = max(0, self._interactive_pending - 1)
            raise

    def submit_eval(
        self,
        fn: Callable[..., Any],
        *args: Any,
        cancel_event: threading.Event | None = None,
        **kwargs: Any,
    ) -> Future[Any]:
        with self._lock:
            if self._eval_pending >= self._eval_cap:
                raise CapacityExceededError(
                    f"Evaluation queue full ({self._eval_pending}/{self._eval_cap})"
                )
            self._eval_pending += 1

        def _wrapped() -> Any:
            try:
                if cancel_event is not None and cancel_event.is_set():
                    return None
                return fn(*args, **kwargs)
            finally:
                with self._lock:
                    self._eval_pending = max(0, self._eval_pending - 1)

        try:
            return self._eval_pool.submit(_wrapped)
        except Exception:
            with self._lock:
                self._eval_pending = max(0, self._eval_pending - 1)
            raise

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "interactive_active_or_queued": self._interactive_pending,
                "interactive_capacity": self._interactive_cap,
                "eval_active_or_queued": self._eval_pending,
                "eval_capacity": self._eval_cap,
            }

    def shutdown(self, wait: bool = False) -> None:
        self._interactive_pool.shutdown(wait=wait)
        self._eval_pool.shutdown(wait=wait)


class BoundedEventQueue:
    """Thread-safe bounded WS event queue with stream coalescing and critical reservation."""

    def __init__(self, max_events: int = 512, max_terminal_logs: int = 2000) -> None:
        self.max_events = max(16, int(max_events))
        self.max_terminal_logs = max(1, int(max_terminal_logs))
        self._lock = threading.Lock()
        self._deque: deque[dict[str, Any]] = deque()
        self.dropped_count = 0
        self.coalesced_count = 0

    def push(self, event: dict[str, Any]) -> None:
        etype = str(event.get("type") or "")
        with self._lock:
            is_stream = etype in _COALESCE_EVENT_TYPES
            is_critical = etype in _CRITICAL_EVENT_TYPES

            # Coalesce adjacent replaceable stream fragments when tail matches.
            if is_stream and self._deque:
                tail = self._deque[-1]
                if tail.get("type") == etype and all(
                    tail.get(key) == event.get(key)
                    for key in ("kind", "run_id", "attempt_id", "call_id", "agent")
                ) and len(str(tail.get("token") or "")) < 8192:
                    tail_tok = str(tail.get("token") or "")
                    new_tok = str(event.get("token") or "")
                    tail["token"] = f"{tail_tok}{new_tok}"
                    tail["seq"] = event.get("seq", tail.get("seq"))
                    self.coalesced_count += 1
                    return

            if len(self._deque) >= self.max_events:
                if is_stream:
                    # Drop incoming replaceable delta under heavy pressure cleanly.
                    self.dropped_count += 1
                    return
                if is_critical:
                    # Reserve delivery by evicting the oldest non-critical item first.
                    evicted = False
                    for idx, item in enumerate(self._deque):
                        if str(item.get("type") or "") not in _CRITICAL_EVENT_TYPES:
                            del self._deque[idx]
                            self.dropped_count += 1
                            evicted = True
                            break
                    if not evicted:
                        self._deque.popleft()
                        self.dropped_count += 1
                else:
                    # Evict oldest replaceable stream item if present, else oldest non-critical.
                    evicted = False
                    for idx, item in enumerate(self._deque):
                        if str(item.get("type") or "") in _COALESCE_EVENT_TYPES:
                            del self._deque[idx]
                            self.dropped_count += 1
                            evicted = True
                            break
                    if not evicted:
                        for idx, item in enumerate(self._deque):
                            if str(item.get("type") or "") not in _CRITICAL_EVENT_TYPES:
                                del self._deque[idx]
                                self.dropped_count += 1
                                evicted = True
                                break
                        if not evicted:
                            self.dropped_count += 1
                            return

            self._deque.append(event)

    def pop_batch(self, max_items: int = 128) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        with self._lock:
            while self._deque and len(out) < max_items:
                out.append(self._deque.popleft())
        return out

    def append_terminal_log(self, logs: list[str], line: str) -> None:
        if len(logs) >= self.max_terminal_logs:
            del logs[: len(logs) - self.max_terminal_logs + 1]
        logs.append(line)

    def __len__(self) -> int:
        with self._lock:
            return len(self._deque)

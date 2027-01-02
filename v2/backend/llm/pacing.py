"""Process-wide admission control for shared Groq traffic, including evaluation routers."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any


class TokenPacer:
    """Reserve capacity before dispatch. Never infer billable usage from this estimate."""

    def __init__(
        self,
        tokens_per_minute: int,
        requests_per_minute: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if min(tokens_per_minute, requests_per_minute) <= 0:
            raise ValueError("Provider pacing limits must be positive")
        self.capacity = tokens_per_minute
        self.spacing = 60.0 / requests_per_minute
        self.clock = clock
        self._changed = threading.Condition()
        self._balance = float(self.capacity)
        self._last = self._next = clock()

    def _refill(self, now: float) -> None:
        self._balance = min(self.capacity, self._balance + (now - self._last) * self.capacity / 60)
        self._last = now

    def acquire(
        self,
        tokens: int,
        cancel: threading.Event | None,
        deadline: float | None,
    ) -> int:
        reserved = min(self.capacity, max(1, tokens))
        with self._changed:
            while True:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("Cancelled before provider dispatch")
                now = self.clock()
                self._refill(now)
                delay = max(self._next - now, (reserved - self._balance) * 60 / self.capacity)
                if deadline is not None and now + max(0.0, delay) >= deadline:
                    raise TimeoutError("Provider pacing would exceed wall deadline")
                if delay <= 0:
                    self._balance -= reserved
                    self._next = now + self.spacing
                    return reserved
                self._changed.wait(min(delay, 0.2) if cancel is not None else delay)

    def settle(self, reserved: int, usage: dict[str, Any]) -> None:
        total = usage.get("total_tokens")
        if usage.get("usage_provenance") != "measured" or not isinstance(total, int) or total <= 0:
            return  # Retain the full debit for failed or unmetered calls.
        with self._changed:
            self._refill(self.clock())
            self._balance = min(self.capacity, self._balance + reserved - total)
            self._changed.notify_all()

    def backoff(self, seconds: float) -> None:
        with self._changed:
            self._next = max(self._next, self.clock() + seconds)


def request_size(messages: list[dict[str, Any]], tools: Any, schema: Any) -> int:
    """Include schema/tool overhead and the maximum Groq completion reservation."""
    body = json.dumps([messages, tools, schema], ensure_ascii=False).encode()
    return 4096 + len(body) // 2 + 64


# One shared deployment uses a single pinned Groq model. Leave headroom under 8k/10.
shared_groq = TokenPacer(7200, 9)

"""Process-wide admission control for shared Groq traffic, including evaluation routers."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any


def _seconds(value: str) -> float | None:
    """Groq sends durations such as 2m59.56s and decimal Retry-After seconds."""
    if not value or len(value) > 48:
        return None
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|[smhd])", value)
    if parts and "".join(n + u for n, u in parts) == value:
        scale = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}
        return sum(float(n) * scale[u] for n, u in parts)
    return float(value) if re.fullmatch(r"\d+(?:\.\d+)?", value) else None


class PairedQuota:
    """Per-suite admission for serial Groq evaluations. Never estimates billed usage."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.observed_at = 0.0
        self.future_arms = 0
        self.data: dict[str, int | str] = {}

    def observe(self, headers: Any, *, rejected: bool = False) -> None:
        self.observed_at = self.clock()
        # Never persist arbitrary headers, error bodies, IDs or credentials.
        for dimension in ("requests", "tokens"):
            for kind in ("limit", "remaining"):
                key = f"{kind}_{dimension}"
                value = str(headers.get(f"x-ratelimit-{kind}-{dimension}", ""))
                if re.fullmatch("[0-9]{1,12}", value):
                    self.data[key] = int(value)
                else:
                    self.data.pop(key, None)
            duration = _seconds(str(headers.get(f"x-ratelimit-reset-{dimension}", "")))
            key = f"reset_{dimension}_s"
            if duration is None:
                self.data.pop(key, None)
            else:
                self.data[key] = math.ceil(duration)
        if rejected:
            self.data["stop"] = "groq_http_429"
            retry = _seconds(str(headers.get("retry-after", "")))
            if retry is not None:
                self.data["retry_after_s"] = math.ceil(retry)

    def admission_delay(self, *, review: bool, tokens: int) -> float:
        # One draft + review per future arm. Each extra repair is checked again.
        needed = 2 * self.future_arms + (1 if review else 2)
        remaining = self.data.get("remaining_requests")
        if isinstance(remaining, int) and remaining < needed:
            self.data.update(stop="groq_daily_request_shortfall", required_requests=needed)
            raise RuntimeError("Insufficient Groq request allowance for paired benchmark")
        # A low TPM balance can recover inside an arm. Respect the provider's
        # reset time as well as the process-wide rolling window and cancellation.
        balance = self.data.get("remaining_tokens")
        reset = self.data.get("reset_tokens_s")
        if isinstance(balance, int) and isinstance(reset, int) and balance < tokens:
            return max(0.0, self.observed_at + reset - self.clock())
        return 0.0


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
        self._recent: deque[tuple[float, int]] = deque()
        self._waiting: deque[object] = deque()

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
        ticket = object()
        with self._changed:
            self._waiting.append(ticket)
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise RuntimeError("Cancelled before provider dispatch")
                    now = self.clock()
                    self._refill(now)
                    delay = max(self._next - now, (reserved - self._balance) * 60 / self.capacity)
                    # Refilling the bucket alone can overshoot a rolling minute.
                    # Cover the prompt and 1K output headroom against actual recent
                    # usage, in addition to reserving full capacity in the bucket.
                    while self._recent and self._recent[0][0] <= now:
                        self._recent.popleft()
                    needed = min(self.capacity, max(1024, tokens - 4096 + 1024))
                    excess = sum(n for _, n in self._recent) + needed - self.capacity
                    for expires, count in self._recent:
                        if excess <= 0:
                            break
                        delay = max(delay, expires - now)
                        excess -= count
                    if deadline is not None and now + max(0.0, delay) >= deadline:
                        raise TimeoutError("Provider pacing would exceed wall deadline")
                    if self._waiting[0] is not ticket:
                        self._changed.wait(0.2)
                    elif delay <= 0:
                        self._balance -= reserved
                        self._next = now + self.spacing
                        return reserved
                    else:
                        self._changed.wait(min(delay, 0.2) if cancel is not None else delay)
            finally:
                self._waiting.remove(ticket)
                self._changed.notify_all()

    def settle(self, reserved: int, usage: dict[str, Any]) -> None:
        total = usage.get("total_tokens")
        if usage.get("usage_provenance") != "measured" or not isinstance(total, int) or total <= 0:
            return  # Retain the full debit for failed or unmetered calls.
        with self._changed:
            now = self.clock()
            self._refill(now)
            self._recent.append((now + 60, total))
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

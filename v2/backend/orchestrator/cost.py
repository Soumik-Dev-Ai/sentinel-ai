"""Pre-spend budget reservation and provenance-aware token/cost accounting (T25, T26)."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

PRICING_VERSION = "2026-12-v1"

UsageProvenance = Literal["measured", "estimated", "unknown"]
CostStatus = Literal["known_paid", "known_free", "unknown"]

# Per-million-token USD pricing for known models.
# Unknown model names are accounted as cost_status="unknown", never coerced to verified $0.
DEFAULT_PRICING_USD_PER_MTok: dict[str, dict[str, float]] = {
    "anthropic/claude-3.5-sonnet": {"input": 3.00, "output": 15.00},
    "claude-3.5-sonnet": {"input": 3.00, "output": 15.00},
    "deepseek-chat": {"input": 0.27, "output": 1.10},
    "deepseek/deepseek-chat": {"input": 0.27, "output": 1.10},
    "llama-3.3-70b-versatile": {"input": 0.59, "output": 0.79},
    "openai/gpt-oss-120b": {"input": 0.33, "output": 0.71},
    "command-r-plus-08-2024": {"input": 2.50, "output": 10.00},
    "meta/llama-3.1-70b-instruct": {"input": 0.64, "output": 0.64},
    "local-ollama": {"input": 0.0, "output": 0.0},
    "free": {"input": 0.0, "output": 0.0},
    "default": {"input": 1.00, "output": 3.00},
}


class BudgetExceededError(RuntimeError):
    """Raised before spending when token, cost, attempt, or wall limits are exhausted."""


@dataclass
class UsageRecord:
    """A single LLM call's metering snapshot with explicit provenance."""

    agent: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    call_id: str | None = None
    usage_provenance: UsageProvenance = "measured"
    cost_status: CostStatus = "known_paid"
    pricing_version: str = PRICING_VERSION
    failed: bool = False
    cached: bool = False
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "agent": self.agent,
            "provider": self.provider,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "usage_provenance": self.usage_provenance,
            "cost_status": self.cost_status,
            "pricing_version": self.pricing_version,
            "failed": self.failed,
            "cached": self.cached,
            "ts": self.ts,
        }


@dataclass(frozen=True)
class BudgetReservation:
    call_id: str
    agent: str
    reserved_tokens: int
    reserved_cost_usd: float
    max_output_tokens: int


def resolve_model_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    pricing: dict[str, dict[str, float]] | None = None,
) -> tuple[float | None, CostStatus]:
    """Compute USD cost and whether pricing is known_paid, known_free, or unknown."""
    table = pricing if pricing is not None else DEFAULT_PRICING_USD_PER_MTok
    rate = table.get(model)
    if rate is None:
        return None, "unknown"
    in_cost = (input_tokens / 1_000_000.0) * rate["input"]
    out_cost = (output_tokens / 1_000_000.0) * rate["output"]
    usd = round(in_cost + out_cost, 6)
    status: CostStatus = (
        "known_free" if (rate["input"] == 0.0 and rate["output"] == 0.0) else "known_paid"
    )
    return usd, status


def estimate_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    pricing: dict[str, dict[str, float]] | None = None,
) -> float:
    """Estimate USD cost for a single call (uses default rate if model rate unknown)."""
    usd, _ = resolve_model_cost(model, input_tokens, output_tokens, pricing=pricing)
    if usd is not None:
        return usd
    table = pricing if pricing is not None else DEFAULT_PRICING_USD_PER_MTok
    rate = table.get("default") or {"input": 1.00, "output": 3.00}
    in_cost = (input_tokens / 1_000_000.0) * rate["input"]
    out_cost = (output_tokens / 1_000_000.0) * rate["output"]
    return round(in_cost + out_cost, 6)


class TokenBudget:
    """Hard ceiling on tokens, USD, attempts, and wall seconds for a single run."""

    def __init__(
        self,
        max_total_tokens: int | None = None,
        max_total_cost_usd: float | None = None,
        max_attempts: int | None = None,
        max_wall_seconds: float | None = None,
    ) -> None:
        self.max_total_tokens = max_total_tokens
        self.max_total_cost_usd = max_total_cost_usd
        self.max_attempts = max_attempts
        self.max_wall_seconds = max_wall_seconds

    def is_exhausted(
        self,
        used_tokens: int,
        used_cost: float,
        used_attempts: int = 0,
        elapsed_seconds: float = 0.0,
    ) -> tuple[bool, str]:
        if self.max_total_tokens is not None and used_tokens >= self.max_total_tokens:
            return True, f"token budget exhausted ({used_tokens}/{self.max_total_tokens})"
        if self.max_total_cost_usd is not None and used_cost >= self.max_total_cost_usd:
            return True, f"cost budget exhausted (${used_cost:.4f}/${self.max_total_cost_usd:.4f})"
        if self.max_attempts is not None and used_attempts >= self.max_attempts:
            return True, f"attempt budget exhausted ({used_attempts}/{self.max_attempts})"
        if self.max_wall_seconds is not None and elapsed_seconds >= self.max_wall_seconds:
            return (
                True,
                f"wall time budget exhausted ({elapsed_seconds:.2f}s/{self.max_wall_seconds:.2f}s)",
            )
        return False, ""


class CostTracker:
    """Thread-safe atomic reservation + reconciliation of usage and pricing provenance."""

    def __init__(
        self,
        budget: TokenBudget | None = None,
        on_record: Callable[[UsageRecord], Any] | None = None,
        pricing: dict[str, dict[str, float]] | None = None,
        started_mono: float | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._records: list[UsageRecord] = []
        self._records_by_call: dict[str, UsageRecord] = {}
        self._pending: dict[str, BudgetReservation] = {}
        self._total_input = 0
        self._total_output = 0
        self._measured_tokens = 0
        self._estimated_tokens = 0
        self._unknown_usage_calls = 0
        self._unknown_cost_calls = 0
        self._failed_calls = 0
        self._cached_calls = 0
        self._total_cost = 0.0
        self._per_agent: dict[str, dict[str, Any]] = {}
        self._budget = budget or TokenBudget()
        self._on_record = on_record
        self._pricing = pricing
        self._started_mono = time.monotonic() if started_mono is None else started_mono

    def reserve(
        self,
        call_id: str,
        agent: str,
        estimated_input_tokens: int,
        max_output_tokens: int = 512,
        model: str = "default",
        clamp: bool = False,
    ) -> BudgetReservation:
        """Atomically reserve projected tokens and cost before invoking an LLM."""
        in_tok = max(0, int(estimated_input_tokens))
        out_tok = max(0, int(max_output_tokens))
        with self._lock:
            if call_id in self._pending:
                return self._pending[call_id]

            committed_tok = self._total_input + self._total_output
            pending_tok = sum(r.reserved_tokens for r in self._pending.values())
            used_tok = committed_tok + pending_tok

            committed_cost = self._total_cost
            pending_cost = sum(r.reserved_cost_usd for r in self._pending.values())
            used_cost = committed_cost + pending_cost

            used_attempts = len(self._records) + len(self._pending)
            elapsed = time.monotonic() - self._started_mono
            exhausted, reason = self._budget.is_exhausted(
                used_tok, used_cost, used_attempts=used_attempts, elapsed_seconds=elapsed
            )
            if exhausted:
                raise BudgetExceededError(reason)

            if self._budget.max_total_tokens is not None:
                rem_tok = self._budget.max_total_tokens - used_tok
                if in_tok > rem_tok:
                    raise BudgetExceededError(
                        "token budget insufficient "
                        f"({used_tok}+{in_tok}>{self._budget.max_total_tokens})"
                    )
                elif in_tok + out_tok > rem_tok:
                    if clamp:
                        out_tok = max(0, rem_tok - in_tok)
                    else:
                        raise BudgetExceededError(
                            "token budget insufficient "
                            f"({used_tok}+{in_tok + out_tok}>{self._budget.max_total_tokens})"
                        )

            req_tok = in_tok + out_tok
            usd, _ = resolve_model_cost(model, in_tok, out_tok, pricing=self._pricing)
            if os.getenv("SENTINEL_SHARED_DEPLOYMENT") == "1" and (
                usd is None or self._budget.max_total_cost_usd is None
            ):
                raise BudgetExceededError("Shared calls require known pricing and a cost limit")
            req_cost = (
                usd
                if usd is not None
                else estimate_cost_usd(model, in_tok, out_tok, pricing=self._pricing)
            )

            if self._budget.max_total_cost_usd is not None and (
                used_cost + req_cost > self._budget.max_total_cost_usd
            ):
                if not clamp:
                    raise BudgetExceededError(
                        f"cost budget insufficient (${used_cost + req_cost:.4f}>"
                        f"${self._budget.max_total_cost_usd:.4f})"
                    )
                rem_usd = max(0.0, self._budget.max_total_cost_usd - used_cost)
                if rem_usd <= 0:
                    raise BudgetExceededError("cost budget exhausted")
                table = self._pricing or DEFAULT_PRICING_USD_PER_MTok
                rates = (
                    table.get(model)
                    or table.get("default")
                    or DEFAULT_PRICING_USD_PER_MTok["default"]
                )
                base = rates["input"] * in_tok / 1_000_000
                unit = rates["output"] / 1_000_000
                if base > rem_usd or unit <= 0:
                    raise BudgetExceededError("cost budget insufficient for prompt")
                out_tok = min(out_tok, int((rem_usd - base) / unit))
                req_tok = in_tok + out_tok
                req_cost = estimate_cost_usd(model, in_tok, out_tok, pricing=self._pricing)
            if max_output_tokens and out_tok < 1:
                raise BudgetExceededError("no completion budget")

            res = BudgetReservation(
                call_id=call_id,
                agent=agent,
                reserved_tokens=req_tok,
                reserved_cost_usd=req_cost,
                max_output_tokens=out_tok,
            )
            self._pending[call_id] = res
            return res

    def release(self, call_id: str) -> None:
        with self._lock:
            self._pending.pop(call_id, None)

    def reconcile(
        self,
        call_id: str | None,
        *,
        agent: str,
        provider: str,
        model: str,
        input_tokens: int | None,
        output_tokens: int | None,
        usage_provenance: UsageProvenance = "measured",
        cost_status: CostStatus | None = None,
        failed: bool = False,
        cached: bool = False,
    ) -> UsageRecord:
        """Reconcile a reservation (once per call_id) or record usage directly."""
        if input_tokens is None and output_tokens is None:
            usage_provenance = "unknown"
        in_tok = max(0, int(input_tokens or 0))
        out_tok = max(0, int(output_tokens or 0))

        resolved_usd, resolved_status = resolve_model_cost(
            model, in_tok, out_tok, pricing=self._pricing
        )
        eff_status = cost_status or resolved_status
        if os.getenv("SENTINEL_SHARED_DEPLOYMENT") == "1" and usage_provenance != "measured":
            eff_status = "unknown"
        eff_usd = 0.0 if resolved_usd is None else resolved_usd

        with self._lock:
            if call_id is not None:
                self._pending.pop(call_id, None)
                if call_id in self._records_by_call:
                    return self._records_by_call[call_id]

            rec = UsageRecord(
                call_id=call_id,
                agent=agent,
                provider=provider,
                model=model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cost_usd=eff_usd,
                usage_provenance=usage_provenance,
                cost_status=eff_status,
                pricing_version=PRICING_VERSION,
                failed=failed,
                cached=cached,
            )
            self._records.append(rec)
            if call_id is not None:
                self._records_by_call[call_id] = rec
            self._total_input += in_tok
            self._total_output += out_tok
            tot = in_tok + out_tok
            if usage_provenance == "measured":
                self._measured_tokens += tot
            elif usage_provenance == "estimated":
                self._estimated_tokens += tot
            else:
                self._unknown_usage_calls += 1
            if eff_status == "unknown":
                self._unknown_cost_calls += 1
            if failed:
                self._failed_calls += 1
            if cached:
                self._cached_calls += 1
            self._total_cost += eff_usd

            agg = self._per_agent.setdefault(
                agent, {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0}
            )
            agg["input_tokens"] += in_tok
            agg["output_tokens"] += out_tok
            agg["cost_usd"] = round(float(agg["cost_usd"]) + eff_usd, 6)
            agg["calls"] += 1

        if self._on_record is not None:
            with contextlib.suppress(Exception):
                self._on_record(rec)
        return rec

    def record(
        self,
        agent: str,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
    ) -> UsageRecord:
        """Record one LLM call (legacy direct helper)."""
        return self.reconcile(
            None,
            agent=agent,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage_provenance="measured",
        )

    def record_from_reply(
        self,
        agent: str,
        provider: str,
        model: str,
        reply_usage: dict[str, Any],
        call_id: str | None = None,
        failed: bool = False,
    ) -> UsageRecord:
        """Pull input/output tokens and provenance from a Reply.usage dict."""
        has_in = "input_tokens" in reply_usage or "prompt_tokens" in reply_usage
        has_out = "output_tokens" in reply_usage or "completion_tokens" in reply_usage
        in_raw = reply_usage.get("input_tokens", reply_usage.get("prompt_tokens"))
        out_raw = reply_usage.get("output_tokens", reply_usage.get("completion_tokens"))
        prov_raw = str(reply_usage.get("usage_provenance") or "").strip()
        if prov_raw in ("measured", "estimated", "unknown"):
            prov: UsageProvenance = prov_raw  # type: ignore[assignment]
        elif has_in and has_out:
            prov = "measured"
        elif has_in or has_out:
            prov = "estimated"
        else:
            prov = "unknown"

        cached = bool(reply_usage.get("cached") or reply_usage.get("cached_tokens", 0) > 0)
        return self.reconcile(
            call_id,
            agent=agent,
            provider=provider,
            model=model,
            input_tokens=int(in_raw) if in_raw is not None else None,
            output_tokens=int(out_raw) if out_raw is not None else None,
            usage_provenance=prov,
            failed=failed,
            cached=cached,
        )

    def snapshot(self) -> dict[str, Any]:
        """Immutable telemetry snapshot suitable for sending over the wire."""
        with self._lock:
            per_agent = {a: dict(v) for a, v in self._per_agent.items()}
            total_tokens = self._total_input + self._total_output
            used_cost = round(self._total_cost, 6)
            pending_tok = sum(r.reserved_tokens for r in self._pending.values())
            pending_cost = round(sum(r.reserved_cost_usd for r in self._pending.values()), 6)
            budget_remaining_tokens: int | None = None
            budget_remaining_usd: float | None = None
            if self._budget.max_total_tokens is not None:
                budget_remaining_tokens = max(
                    0, self._budget.max_total_tokens - total_tokens - pending_tok
                )
            if self._budget.max_total_cost_usd is not None:
                budget_remaining_usd = round(
                    max(0.0, self._budget.max_total_cost_usd - used_cost - pending_cost), 6
                )
            elapsed = time.monotonic() - self._started_mono
            exhausted, reason = self._budget.is_exhausted(
                total_tokens,
                used_cost,
                used_attempts=len(self._records),
                elapsed_seconds=elapsed,
            )
            return {
                "total_input_tokens": self._total_input,
                "total_output_tokens": self._total_output,
                "total_tokens": total_tokens,
                "total_cost_usd": used_cost,
                "cost_verified": self._unknown_cost_calls == 0,
                "has_unknown_usage": self._unknown_usage_calls > 0,
                "has_unknown_cost": self._unknown_cost_calls > 0,
                "measured_tokens": self._measured_tokens,
                "estimated_tokens": self._estimated_tokens,
                "unknown_usage_calls": self._unknown_usage_calls,
                "unknown_cost_calls": self._unknown_cost_calls,
                "failed_calls": self._failed_calls,
                "cached_calls": self._cached_calls,
                "pricing_version": PRICING_VERSION,
                "pending_reserved_tokens": pending_tok,
                "pending_reserved_usd": pending_cost,
                "per_agent": per_agent,
                "budget_remaining_tokens": budget_remaining_tokens,
                "budget_remaining_usd": budget_remaining_usd,
                "budget_exhausted": exhausted,
                "budget_reason": reason,
                "calls": len(self._records),
                "models": sorted({r.model for r in self._records if not r.failed and r.model}),
            }

    @property
    def budget(self) -> TokenBudget:
        return self._budget

    def reset(self) -> None:
        with self._lock:
            self._records.clear()
            self._records_by_call.clear()
            self._pending.clear()
            self._total_input = 0
            self._total_output = 0
            self._measured_tokens = 0
            self._estimated_tokens = 0
            self._unknown_usage_calls = 0
            self._unknown_cost_calls = 0
            self._failed_calls = 0
            self._cached_calls = 0
            self._total_cost = 0.0
            self._per_agent.clear()

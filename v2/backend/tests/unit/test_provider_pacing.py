"""Shared quota behaviour without making provider requests."""

import threading
from unittest.mock import Mock

import pytest

from backend.llm import router
from backend.llm.contracts import Reply
from backend.llm.pacing import PairedQuota, TokenPacer, request_size


def test_daily_quota_stops_before_reserve_and_never_switches_model(monkeypatch):
    monkeypatch.setattr(router.config, "SHARED_DEPLOYMENT", True)
    monkeypatch.setattr(router.config, "GROQ_API_KEY", "test")
    quota = PairedQuota()
    quota.future_arms = 19
    quota.observe({"x-ratelimit-remaining-requests": "10", "x-ratelimit-limit-requests": "100"})
    instance = router.LLMRouter(paired_quota=quota)
    reserve = Mock()
    try:
        assert {p.name for p in instance._providers} == {"groq"}
        with pytest.raises(RuntimeError, match="Insufficient Groq"):
            instance.chat([], model_tier="fast_eval", reserve_attempt=reserve)
        reserve.assert_not_called()
        assert quota.data["required_requests"] == 39
        assert quota.data["stop"] == "groq_daily_request_shortfall"
    finally:
        instance.close()


def test_quota_header_units_and_extra_repair_capacity():
    now = [0.0]
    quota = PairedQuota(clock=lambda: now[0])
    quota.future_arms = 14
    quota.observe({
        "x-ratelimit-remaining-requests": "29",
        "x-ratelimit-remaining-tokens": "700",
        "x-ratelimit-reset-tokens": "7.66s",
        "x-ratelimit-reset-requests": "2m59.56s",
        "x-secret": "private",
    })
    assert quota.admission_delay(review=True, tokens=5000) == 8
    assert quota.data["reset_requests_s"] == 180
    now[0] = 9
    assert quota.admission_delay(review=True, tokens=5000) == 0
    with pytest.raises(RuntimeError):
        quota.admission_delay(review=False, tokens=5000)
    assert quota.data["required_requests"] == 30
    assert "private" not in str(quota.data)


def test_quota_does_not_invent_header_values():
    quota = PairedQuota()
    quota.observe({"x-ratelimit-remaining-requests": "unknown", "retry-after": "NaN"})
    assert quota.data == {}
    quota.observe({"retry-after": "128.2"}, rejected=True)
    assert quota.data == {"retry_after_s": 129, "stop": "groq_http_429"}


def test_measured_refund_spacing_and_unmetered_debit() -> None:
    now = [0.0]
    pacer = TokenPacer(6000, 10, clock=lambda: now[0])
    first = pacer.acquire(4900, None, 1)
    pacer.settle(first, {"usage_provenance": "measured", "total_tokens": 1000})
    with pytest.raises(TimeoutError):
        pacer.acquire(4900, None, 5)
    now[0] = 6.0
    second = pacer.acquire(4900, None, 7)
    pacer.settle(second, {"usage_provenance": "unknown", "total_tokens": 0})
    now[0] = 12.0
    with pytest.raises(TimeoutError):
        pacer.acquire(4900, None, 40)
    now[0] = 48.0
    assert pacer.acquire(4900, None, 49) == 4900


def test_retry_after_and_cancellation() -> None:
    pacer = TokenPacer(7200, 9, clock=lambda: 0.0)
    pacer.backoff(90)
    with pytest.raises(TimeoutError):
        pacer.acquire(100, None, 65)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(RuntimeError, match="Cancelled"):
        pacer.acquire(100, cancel, None)


def test_rolling_minute_still_applies_after_bucket_refills() -> None:
    now = [0.0]
    pacer = TokenPacer(7200, 9, clock=lambda: now[0])
    charge = pacer.acquire(6000, None, 1)
    pacer.settle(charge, {"usage_provenance": "measured", "total_tokens": 5900})
    now[0] = 50.0
    with pytest.raises(TimeoutError):
        pacer.acquire(5200, None, 59)
    now[0] = 60.0
    assert pacer.acquire(5200, None, 61) == 5200


def test_router_shares_admission_across_tiers(monkeypatch: pytest.MonkeyPatch) -> None:
    pacer = Mock()
    pacer.acquire.return_value = 4500
    monkeypatch.setattr(router, "shared_groq", pacer)
    monkeypatch.setattr(router.config, "SHARED_DEPLOYMENT", True)
    provider = Mock()
    provider.name = "groq"
    usage = {"total_tokens": 540, "usage_provenance": "measured"}
    provider.chat.return_value = Reply("ok", None, "stop", usage)
    messages = [{"role": "user", "content": "hi"}]
    for tier in ("coding", "strategic", "fast_eval"):
        instance = router.LLMRouter(providers=[provider])
        try:
            instance.chat(messages, model_tier=tier)
        finally:
            instance.close()
    assert pacer.acquire.call_count == pacer.settle.call_count == 3
    pacer.settle.assert_called_with(4500, usage)
    assert request_size(messages, None, {"description": "a" * 500}) > 4300

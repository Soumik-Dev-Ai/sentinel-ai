"""Shared quota behaviour without making provider requests."""

import threading
from unittest.mock import Mock

import pytest

from backend.llm import router
from backend.llm.contracts import Reply
from backend.llm.pacing import TokenPacer, request_size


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

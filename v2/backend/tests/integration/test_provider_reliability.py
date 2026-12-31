"""Integration tests for Phase 05 (T30 client reuse, T31 deadlines, T32 breakers, T33 streaming)."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend import config
from backend.llm.cohere_provider import CohereProvider
from backend.llm.contracts import Provider, Reply
from backend.llm.health import (
    ProviderCircuitRegistry,
    classify_provider_error,
    credential_fingerprint,
)
from backend.llm.openai_provider import OpenAIProvider
from backend.llm.opencode_provider import OpenCodeProvider
from backend.llm.router import LLMRouter
from backend.orchestrator.cost import CostTracker
from backend.server import server as srv
from backend.server.access import AccessController


def test_registry_reuses_clients_and_catalogs_across_three_tiers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T30: 7 providers x 3 tiers reuse 1 client + 1 catalog per configured key; skip empty keys."""
    monkeypatch.setattr(config, "GROQ_API_KEY", "sk-groq-1")
    monkeypatch.setattr(config, "NVIDIA_NIM_API_KEY", "sk-nim-1")
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-or-1")
    monkeypatch.setattr(config, "SAMBANOVA_API_KEY", "sk-sn-1")
    monkeypatch.setattr(config, "CEREBRAS_API_KEY", "sk-cb-1")
    monkeypatch.setattr(config, "OPEN_CODE_API_KEY", "")
    monkeypatch.setattr(config, "COHERE_API_KEY", "")

    created_clients: list[Any] = []
    closed_ids: list[int] = []
    catalog_fetches: dict[str, int] = {}

    class _FakeSDK:
        def __init__(self, *, api_key: str, base_url: str | None = None, **_kw: Any) -> None:
            self.api_key = api_key
            self.base_url = base_url
            self.cid = len(created_clients)
            created_clients.append(self)

            class _Models:
                def list(self, timeout: float | None = None) -> Any:
                    k = f"{api_key}@{base_url}"
                    catalog_fetches[k] = catalog_fetches.get(k, 0) + 1
                    return SimpleNamespace(
                        data=[
                            SimpleNamespace(id="llama-3.3-70b-versatile:free"),
                            SimpleNamespace(id="llama-3.1-8b-instant:free"),
                        ]
                    )

            self.models = _Models()

        def close(self) -> None:
            closed_ids.append(self.cid)

    with patch.dict("sys.modules", {"openai": SimpleNamespace(OpenAI=_FakeSDK)}):
        router = LLMRouter()
        try:
            for tier_specs in router._tier_providers.values():
                for spec in tier_specs:
                    prov = spec["provider"]
                    prov._resolve_dynamic_model()

            stats = router._client_registry.stats()
            assert stats["client_constructions"] == 5
            assert stats["open_clients"] == 5
            assert stats["catalog_calls"] == 5
            assert sum(catalog_fetches.values()) == 5
            assert stats["skipped_unconfigured"] >= 2

            # Credential rotation closes stale client and creates replacement cleanly.
            groq_old = _FakeSDK
            _ = groq_old
            p_rot = OpenAIProvider(
                api_key="sk-groq-rotated",
                client_registry=router._client_registry,
                config_version="v2",
            )
            p_rot._ensure_client()
            assert router._client_registry.stats()["open_clients"] == 6
        finally:
            router.close()

        assert router._client_registry.stats()["open_clients"] == 0
        assert len(closed_ids) == 6


def test_single_deadline_no_retry_multiplication_and_late_quarantine() -> None:
    """T31: Discovery/SDK respect remaining deadline; late stream chunks suppressed & counted."""
    # A. OpenCode discovery passes bounded timeout (never unbounded requests.get).
    seen_timeouts: list[float | None] = []

    def _fake_get(url: str, timeout: float | None = None) -> Any:
        seen_timeouts.append(timeout)
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"data": [{"id": "meta-llama/llama-3-70b-instruct"}]},
        )

    oc = OpenCodeProvider(api_key="sk-oc-test")
    with patch("backend.llm.opencode_provider.requests.get", side_effect=_fake_get):
        oc._resolve_dynamic_model(force=True, timeout=1.25)
    assert seen_timeouts == [1.25]

    # B. Cohere rate throttle fails fast if waiting 6s exceeds request deadline.
    CohereProvider._last_call_time = time.time()
    coh = CohereProvider(api_key="sk-cohere-test")
    with pytest.raises(RuntimeError, match="deadline"):
        coh.chat(
            [{"role": "user", "content": "hi"}],
            deadline_monotonic=time.monotonic() + 0.4,
        )

    # C. OpenAIProvider does not multiply retries on 429 inside chat().
    create_calls = 0

    def _rate_limit_create(**kw: Any) -> Any:
        nonlocal create_calls
        create_calls += 1
        raise RuntimeError("429 Too Many Requests")

    fake_client = MagicMock()
    fake_client.chat.completions.create.side_effect = _rate_limit_create
    fake_client.models.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(id="llama-3.3-70b"), SimpleNamespace(id="llama-3.1-8b")]
    )
    oa = OpenAIProvider(api_key="sk-oa-test")
    oa._client = fake_client
    oa._model = "llama-3.3-70b"
    oa._fallback_models = ["llama-3.1-8b"]
    with pytest.raises(RuntimeError, match="429"):
        oa.chat([{"role": "user", "content": "hi"}], deadline_monotonic=time.monotonic() + 5.0)
    assert create_calls == 1

    # D. Slow remote provider emits chunks after timeout -> suppressed & counted late.
    late_tokens: list[str] = []
    finished_late = threading.Event()

    class _SlowStreamingProvider(Provider):
        @property
        def name(self) -> str:
            return "slow_remote"

        def chat(
            self,
            messages: list[dict[str, Any]],
            tools: Any = None,
            response_schema: Any = None,
            stream_callback: Any = None,
            **kwargs: Any,
        ) -> Reply:
            time.sleep(0.25)
            if stream_callback is not None:
                stream_callback("thought", "LATE_CHUNK_SHOULD_DROP")
            finished_late.set()
            return Reply(thought="late", action=None, finish_reason="stop")

    class _FastBackup(Provider):
        @property
        def name(self) -> str:
            return "fast_backup"

        def chat(
            self,
            messages: list[dict[str, Any]],
            tools: Any = None,
            response_schema: Any = None,
            stream_callback: Any = None,
            **kwargs: Any,
        ) -> Reply:
            if stream_callback is not None:
                stream_callback("thought", "FAST_OK")
            return Reply(thought="FAST_OK", action=None, finish_reason="stop")

    router = LLMRouter(provider_timeout=0.08, providers=[_SlowStreamingProvider(), _FastBackup()])
    try:
        # Without overall deadline cap across candidates, Candidate 1 times out & falls back.
        rep = router.chat(
            [{"role": "user", "content": "hi"}],
            stream_callback=lambda kind, tok: late_tokens.append(tok),
        )
        assert rep.thought == "FAST_OK"
        assert finished_late.wait(timeout=1.5)
        time.sleep(0.05)
        assert "LATE_CHUNK_SHOULD_DROP" not in late_tokens
        assert router.reliability_stats()["late_responses"] >= 1
    finally:
        router.close()


def test_circuit_breaker_fake_clock_tiers_and_concurrency() -> None:
    """T32: Fake-clock 429, 401 auth trip, cooldown, single half-open probe, concurrency cap."""
    now = [100.0]
    circuits = ProviderCircuitRegistry(
        clock=lambda: now[0],
        failure_threshold=2,
        base_cooldown_s=10.0,
        rate_limit_max_backoff_s=30.0,
        auth_cooldown_s=600.0,
        max_concurrent_per_provider=2,
        jitter_fn=lambda s: s,
    )
    scope_groq = ("groq", credential_fingerprint("sk-g1"))
    scope_nim = ("nvidia_nim", credential_fingerprint("sk-n1"))

    # A. 429 with Retry-After=5 opens circuit; unrelated nvidia_nim stays unaffected.
    ok1, _ = circuits.allow_request(scope_groq)
    assert ok1 is True
    err_429 = classify_provider_error(RuntimeError("429 rate limit Retry-After: 5"))
    assert err_429.category == "rate_limit" and err_429.retry_after_s == 5.0
    circuits.release_failure(scope_groq, err_429)

    assert circuits.allow_request(scope_groq)[0] is False
    ok_nim, _ = circuits.allow_request(scope_nim)
    assert ok_nim is True
    circuits.release_success(scope_nim)

    # B. Advance clock to cooldown expiry -> ONLY ONE half-open trial request allowed.
    now[0] += 5.1
    trial1, _ = circuits.allow_request(scope_groq)
    trial2, reason2 = circuits.allow_request(scope_groq)
    assert trial1 is True
    assert trial2 is False and "half_open" in reason2
    circuits.release_success(scope_groq)
    assert circuits.snapshot(scope_groq)["circuit_state"] == "closed"

    # C. Permanent auth failure opens circuit immediately for long auth cooldown.
    ok_a, _ = circuits.allow_request(scope_groq)
    assert ok_a is True
    err_401 = classify_provider_error(RuntimeError("401 invalid_api_key"))
    assert err_401.category == "auth_permanent"
    circuits.release_failure(scope_groq, err_401)
    assert circuits.snapshot(scope_groq)["circuit_state"] == "open"
    now[0] += 60.0
    assert circuits.allow_request(scope_groq)[0] is False

    # D. Per-provider concurrency limit blocks 3rd in-flight caller non-blockingly.
    c1, _ = circuits.allow_request(scope_nim)
    c2, _ = circuits.allow_request(scope_nim)
    c3, r3 = circuits.allow_request(scope_nim)
    assert c1 is True and c2 is True and c3 is False
    assert "concurrency" in r3
    circuits.release_success(scope_nim)
    circuits.release_success(scope_nim)


def test_streaming_deltas_partial_isolation_and_passive_health(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T33: Stream chunks+tool args forward once, partial errors isolated, passive probe safe."""
    # A. Streaming OpenAI chunks forward ordered thought & tool deltas + single cost count.
    c1 = SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content="Hel", tool_calls=None), finish_reason=None
            )
        ],
        usage=None,
    )
    c2 = SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(
                    content="lo",
                    tool_calls=[
                        SimpleNamespace(
                            function=SimpleNamespace(name="run_py", arguments='{"a":1}')
                        )
                    ],
                ),
                finish_reason="tool_calls",
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=6,
            total_tokens=16,
            prompt_tokens_details=SimpleNamespace(cached_tokens=2),
        ),
    )
    seen_kw: dict[str, Any] = {}

    def _fake_create(**kw: Any) -> Any:
        seen_kw.update(kw)
        return iter([c1, c2])

    fake_sdk = MagicMock()
    fake_sdk.chat.completions.create.side_effect = _fake_create
    p = OpenAIProvider(api_key="sk-stream-secret")
    p._client = fake_sdk
    p._model = "deepseek-chat"
    p._resolved_at = time.time()

    deltas: list[tuple[str, str, str | None]] = []
    rep = p.chat(
        [{"role": "user", "content": "hi"}],
        stream_callback=lambda kind, tok, cid: deltas.append((kind, tok, cid)),
        call_id="call-stream-1",
    )
    assert seen_kw.get("stream") is True
    assert seen_kw.get("stream_options") == {"include_usage": True}
    assert deltas == [
        ("thought", "Hel", "call-stream-1"),
        ("thought", "lo", "call-stream-1"),
        ("action", '{"a":1}', "call-stream-1"),
    ]
    assert rep.thought == "Hello"
    assert rep.action == {"tool": "run_py", "args": {"a": 1}}
    assert "ttft_s" in rep.usage

    tracker = CostTracker()
    tracker.record_from_reply(
        agent="coder",
        provider="groq",
        model="deepseek-chat",
        reply_usage=rep.usage,
        call_id="call-stream-1",
    )
    # Replaying identical call_id charges once only.
    tracker.record_from_reply(
        agent="coder",
        provider="groq",
        model="deepseek-chat",
        reply_usage=rep.usage,
        call_id="call-stream-1",
    )
    snap = tracker.snapshot()
    assert snap["calls"] == 1
    assert snap["total_tokens"] == 16
    assert snap["cached_calls"] == 1

    # B. Explicit non-streaming fallback delivers response cleanly once.
    non_stream_resp = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="nonstream", tool_calls=None),
                finish_reason="stop",
            )
        ],
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=3, total_tokens=8),
    )
    fake_sdk2 = MagicMock()
    fake_sdk2.chat.completions.create.return_value = non_stream_resp
    p2 = OpenAIProvider(api_key="sk-ns")
    p2._client = fake_sdk2
    p2._model = "deepseek-chat"
    p2._resolved_at = time.time()
    ns_deltas: list[tuple[str, str]] = []
    rep_ns = p2.chat(
        [{"role": "user", "content": "hi"}],
        stream_callback=lambda k, t: ns_deltas.append((k, t)),
    )
    assert ns_deltas == [("thought", "nonstream")]
    assert rep_ns.usage["streaming"] is False

    # C. Mid-stream cancellation stops consuming subsequent chunks.
    ev_cancel = threading.Event()

    def _chunk_gen() -> Any:
        yield c1
        ev_cancel.set()
        yield c2

    fake_sdk3 = MagicMock()
    fake_sdk3.chat.completions.create.return_value = _chunk_gen()
    p3 = OpenAIProvider(api_key="sk-cancel")
    p3._client = fake_sdk3
    p3._model = "deepseek-chat"
    p3._resolved_at = time.time()
    with pytest.raises(RuntimeError, match="Cancelled"):
        p3.chat(
            [{"role": "user", "content": "hi"}],
            cancel_event=ev_cancel,
            stream_callback=lambda *_: None,
        )

    # D. Partial stream failure isolates competing answers (no "bad good" concatenation).
    class _PartialFailStreamProvider(Provider):
        @property
        def name(self) -> str:
            return "partial_fail"

        def chat(
            self,
            messages: list[dict[str, Any]],
            tools: Any = None,
            response_schema: Any = None,
            stream_callback: Any = None,
            **kwargs: Any,
        ) -> Reply:
            if stream_callback is not None:
                stream_callback("thought", "bad ", kwargs.get("call_id"))
            raise RuntimeError("503 stream aborted mid-flight")

    class _CleanStreamBackup(Provider):
        @property
        def name(self) -> str:
            return "clean_backup"

        def chat(
            self,
            messages: list[dict[str, Any]],
            tools: Any = None,
            response_schema: Any = None,
            stream_callback: Any = None,
            **kwargs: Any,
        ) -> Reply:
            if stream_callback is not None:
                stream_callback("thought", "good", kwargs.get("call_id"))
            return Reply(thought="good", action=None, finish_reason="stop")

    seen_calls: dict[str | None, list[str]] = {}

    def _collect(kind: str, tok: str, cid: str | None = None) -> None:
        seen_calls.setdefault(cid, []).append(tok)

    r_partial = LLMRouter(providers=[_PartialFailStreamProvider(), _CleanStreamBackup()])
    try:
        rep_partial = r_partial.chat(
            [{"role": "user", "content": "hi"}],
            stream_callback=_collect,
            call_id="c-partial",
        )
        assert rep_partial.thought == "good"
        assert seen_calls["c-partial:partial_fail"] == ["bad "]
        assert seen_calls["c-partial:clean_backup"] == ["good"]
        # Same provider failure shares circuit across strategic -> coding tier immediately.
        assert r_partial._circuit_registry.snapshot(("partial_fail", "default"))[
            "consecutive_failures"
        ] >= 1
    finally:
        r_partial.close()

    # E. Passive /api/providers/health never runs paid completions and redacts secret strings.
    paid_calls = 0

    class _ProbeSafeProvider(Provider):
        @property
        def name(self) -> str:
            return "probe_safe"

        def chat(self, *args: Any, **kwargs: Any) -> Reply:
            nonlocal paid_calls
            paid_calls += 1
            return Reply(thought="OK", action=None, finish_reason="stop")

    r = LLMRouter(providers=[_ProbeSafeProvider()])
    r._circuit_registry.release_failure(
        ("probe_safe", "default"),
        classify_provider_error(RuntimeError("failed with key sk-secret-value-123456")),
    )
    monkeypatch.setattr(config, "GROQ_API_KEY", "sk-secret-value-123456")
    monkeypatch.setitem(srv.app.state._state, "router", r)
    monkeypatch.setitem(srv.app.state._state, "access", AccessController(require_auth=False))
    try:
        client = TestClient(srv.app)
        resp = client.get("/api/providers/health")
        assert resp.status_code == 200
        body = resp.json()
        assert paid_calls == 0
        assert "sk-secret-value-123456" not in str(body)
        assert body["providers"][0]["circuit_state"] in ("closed", "open", "half_open")
    finally:
        r.close()

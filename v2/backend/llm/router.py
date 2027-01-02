"""Resilient multi-tier LLM router with client reuse, single deadlines, and circuit breakers."""

from __future__ import annotations

import concurrent.futures
import contextlib
import inspect
import threading
import time
from collections.abc import Callable
from typing import Any

from backend import config
from backend.llm.contracts import Provider, Reply
from backend.llm.health import (
    CredentialScope,
    ProviderCircuitRegistry,
    ProviderClientRegistry,
    ProviderErrorInfo,
    classify_provider_error,
)
from backend.llm.pacing import PairedQuota, request_size, shared_groq


def _sanitize(msg: str) -> str:
    patterns = [
        config.GROQ_API_KEY,
        config.NVIDIA_NIM_API_KEY,
        config.OPENROUTER_API_KEY,
        getattr(config, "SAMBANOVA_API_KEY", ""),
        getattr(config, "COHERE_API_KEY", ""),
        config.CEREBRAS_API_KEY,
        getattr(config, "OPEN_CODE_API_KEY", ""),
        getattr(config, "GEMINI_API_KEY", ""),
    ]
    for key in patterns:
        if key:
            msg = msg.replace(key, "***")
    return msg


def _wall_time_from_mono(
    mono_clock: Callable[[], float], base_wall: float, base_mono: float
) -> float:
    return base_wall + max(0.0, mono_clock() - base_mono)


class LLMRouter:
    """Tiered LLM router sharing clients, enforcing single deadlines, and guarding capacity."""

    def __init__(
        self,
        provider_timeout: int | float | None = None,
        providers: list[Provider] | None = None,
        client_registry: ProviderClientRegistry | None = None,
        circuit_registry: ProviderCircuitRegistry | None = None,
        clock: Callable[[], float] = time.monotonic,
        paired_quota: PairedQuota | None = None,
    ) -> None:
        self._paired_quota = paired_quota
        self._provider_timeout = float(provider_timeout or config.PROVIDER_TIMEOUT_SECONDS)
        self._clock = clock
        self._base_wall = time.time()
        self._base_mono = clock()
        self._client_registry = client_registry or ProviderClientRegistry(
            clock=lambda: _wall_time_from_mono(self._clock, self._base_wall, self._base_mono)
        )
        self._circuit_registry = circuit_registry or ProviderCircuitRegistry(
            clock=self._clock,
            failure_threshold=getattr(config, "PROVIDER_CIRCUIT_FAILURE_THRESHOLD", 2),
            rate_limit_max_backoff_s=getattr(config, "PROVIDER_RATE_LIMIT_MAX_BACKOFF_S", 30.0),
            max_concurrent_per_provider=getattr(config, "PROVIDER_MAX_CONCURRENT", 4),
        )
        self._provider_events: list[dict[str, Any]] = []
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=8, thread_name_prefix="llm-router"
        )
        self._last_successful_provider: str = ""
        self._last_successful_model: str = ""
        self._probe_lock = threading.Lock()
        self._probe_cache: dict[str, Any] | None = None
        self._probe_ts: float = 0.0
        self._stats_lock = threading.Lock()
        self._late_responses = 0
        self._abandoned_in_flight = 0
        self._closed = False

        self._tier_providers: dict[str, list[dict[str, Any]]] = {}
        if providers is not None:
            for tier in ("strategic", "coding", "fast_eval"):
                self._tier_providers[tier] = [
                    {
                        "provider": p,
                        "is_preferred": True,
                        "is_free": True,
                        "is_backup": False,
                        "usage_count": 0,
                    }
                    for p in providers
                ]
        else:
            for tier, models in config.MODEL_TIERS.items():
                self._tier_providers[tier] = []
                for spec in models:
                    if paired_quota is not None and spec["provider"] != "groq":
                        continue
                    provider = self._make_provider(
                        str(spec["provider"]),
                        str(spec.get("reasoning_type", "logical")),
                        client_registry=self._client_registry,
                    )
                    if provider is not None:
                        if paired_quota is not None:
                            from backend.llm.groq_provider import GroqProvider

                            if not isinstance(provider, GroqProvider):
                                raise ValueError("Paired evaluation requires the Groq provider")
                            provider.paired_quota = paired_quota
                        self._tier_providers[tier].append(
                            {
                                "provider": provider,
                                "is_preferred": spec.get("is_preferred", False),
                                "is_free": spec.get("is_free", False),
                                "is_backup": spec.get("is_backup", False),
                                "usage_count": 0,
                            }
                        )

        self._providers = [
            spec["provider"] for specs in self._tier_providers.values() for spec in specs
        ]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            self._client_registry.close_all()
        executor = getattr(self, "_executor", None)
        if executor is not None:
            with contextlib.suppress(Exception):
                executor.shutdown(wait=False)

    def __del__(self) -> None:
        self.close()

    @staticmethod
    def _make_provider(
        name: str,
        reasoning_type: str = "logical",
        model: str | None = None,
        client_registry: ProviderClientRegistry | None = None,
    ) -> Provider | None:
        def _mk(module: str, cls_name: str) -> Provider:
            import importlib

            cls = getattr(importlib.import_module(f"backend.llm.{module}"), cls_name)
            p: Provider = cls(reasoning_type=reasoning_type)
            if client_registry is not None:
                p._client_registry = client_registry  # type: ignore[attr-defined]
            if model:
                p._model = model  # type: ignore[attr-defined]
            return p

        factories = {
            "groq": ("groq_provider", "GroqProvider"),
            "nvidia_nim": ("nvidia_nim_provider", "NVIDIANIMProvider"),
            "openrouter": ("openrouter_provider", "OpenRouterProvider"),
            "cerebras": ("cerebras_provider", "CerebrasProvider"),
            "sambanova": ("sambanova_provider", "SambaNovaProvider"),
            "opencode": ("opencode_provider", "OpenCodeProvider"),
            "cohere": ("cohere_provider", "CohereProvider"),
        }
        if name not in factories:
            return None
        return _mk(*factories[name])

    @staticmethod
    def _scope_for(provider_inst: Provider) -> CredentialScope:
        scope = getattr(provider_inst, "credential_scope", None)
        if isinstance(scope, tuple) and len(scope) == 2:
            return (str(scope[0]), str(scope[1]))
        return (provider_inst.name, "default")

    def _sort_providers(self, providers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now = time.time()
        cooldown = getattr(config, "PROVIDER_HEALTH_COOLDOWN_SECONDS", 300)
        for p in providers:
            if p.get("fail_count", 0) > 0 and (now - p.get("last_fail_ts", 0.0)) >= cooldown:
                p["fail_count"] = 0

        def _sort_key(x: dict[str, Any]) -> tuple[int, int, bool, bool, bool]:
            prov = x["provider"]
            c_state = self._circuit_registry.snapshot(self._scope_for(prov))["circuit_state"]
            circuit_rank = 0 if c_state == "open" else 1
            return (
                circuit_rank,
                -int(x.get("fail_count", 0)),
                not x.get("is_backup", False),
                bool(x.get("is_preferred", False)),
                bool(x.get("is_free", False)),
            )

        providers.sort(key=_sort_key, reverse=True)
        return providers

    @staticmethod
    def _invoke_provider(
        provider_inst: Provider,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        response_schema: dict[str, Any] | None,
        stream_callback: Any,
        *,
        timeout: float,
        cancel_event: threading.Event,
        deadline_monotonic: float,
        call_id: str | None,
        max_tokens: int | None,
    ) -> Reply:
        schema = response_schema if getattr(provider_inst, "supports_json_schema", True) else None
        sig = inspect.signature(provider_inst.chat)
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        options = {
            "timeout": timeout,
            "cancel_event": cancel_event,
            "deadline_monotonic": deadline_monotonic,
            "call_id": call_id,
            "max_tokens": max_tokens,
        }
        extra: dict[str, Any] = {
            k: v
            for k, v in options.items()
            if v is not None and (accepts_kw or k in sig.parameters)
        }
        return provider_inst.chat(messages, tools, schema, stream_callback, **extra)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        stream_callback: Any = None,
        model_tier: str = "strategic",
        cancel_event: threading.Event | None = None,
        deadline_monotonic: float | None = None,
        event_sink: list[dict[str, Any]] | None = None,
        reserve_attempt: Any = None,
        call_id: str | None = None,
    ) -> Reply:
        tier_list = self._tier_providers.get(model_tier, [])
        if not tier_list:
            raise RuntimeError(
                f"All providers in tier '{model_tier}' exhausted. "
                "Chain of failures: none configured"
            )

        # Immutable selection snapshot for this single request.
        candidates = list(self._sort_providers(list(tier_list)))
        overall_deadline = float(deadline_monotonic) if deadline_monotonic is not None else None
        error_chain: list[str] = []
        sink = self._provider_events if event_sink is None else event_sink

        seen_names: set[str] = set()
        for ordinal, p in enumerate(candidates):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Cancelled before provider call")

            provider_inst: Provider = p["provider"]
            if not getattr(provider_inst, "is_configured", True):
                self._client_registry.note_skipped_unconfigured()
                continue
            # Wait outside the SDK timeout, circuit slot and spend reservation. All
            # tiers and evaluation routers draw on the same deployed Groq quota.
            debit = 0
            if provider_inst.name == "groq" and config.SHARED_DEPLOYMENT:
                size = request_size(messages, tools, response_schema)
                if self._paired_quota is not None:
                    delay = self._paired_quota.admission_delay(
                        review=model_tier == "fast_eval", tokens=size
                    )
                    if delay:
                        shared_groq.backoff(delay)
                allowance = 125.0
                if overall_deadline is not None:
                    allowance = min(allowance, overall_deadline - self._clock())
                try:
                    debit = shared_groq.acquire(
                        size,
                        cancel_event,
                        time.monotonic() + allowance,
                    )
                except TimeoutError:
                    if self._paired_quota is not None:
                        self._paired_quota.data["stop"] = "groq_pacing_deadline"
                    error_chain.append("groq skipped: insufficient quota before deadline")
                    continue

            now_c = self._clock()
            if overall_deadline is not None:
                rem_call = overall_deadline - now_c
                if rem_call <= 0:
                    raise RuntimeError("Wall deadline exhausted before provider call")
                per_attempt_cap = min(self._provider_timeout, rem_call)
            else:
                per_attempt_cap = self._provider_timeout
            attempt_deadline = now_c + per_attempt_cap

            scope = self._scope_for(provider_inst)
            allowed, skip_reason = self._circuit_registry.allow_request(scope)
            if not allowed:
                error_chain.append(f"{provider_inst.name} skipped: {skip_reason}")
                continue

            attempt_active = threading.Event()
            attempt_active.set()
            req_cancel = threading.Event()
            released_slot = False
            suffix = (
                f"{ordinal}:{provider_inst.name}"
                if provider_inst.name in seen_names
                else provider_inst.name
            )
            seen_names.add(provider_inst.name)
            attempt_call_id = f"{call_id}:{suffix}" if call_id else None
            try:
                output_cap = (
                    reserve_attempt(provider_inst, attempt_call_id) if reserve_attempt else None
                )
            except Exception:
                self._circuit_registry.release_success(scope)
                raise

            def _guarded_stream(
                kind: str,
                token: str,
                delta_cid: str | None = None,
                *,
                _active: threading.Event = attempt_active,
                _attempt_cid: str | None = attempt_call_id,
                _deadline: float = attempt_deadline,
            ) -> None:
                if not _active.is_set():
                    return
                if cancel_event is not None and cancel_event.is_set():
                    return
                if self._clock() >= _deadline:
                    return
                if stream_callback is not None:
                    try:
                        sig = inspect.signature(stream_callback)
                        if len(sig.parameters) >= 3 or any(
                            pr.kind == inspect.Parameter.VAR_POSITIONAL
                            for pr in sig.parameters.values()
                        ):
                            stream_callback(kind, token, delta_cid or _attempt_cid)
                            return
                    except (ValueError, TypeError):
                        pass
                    stream_callback(kind, token)

            stream_arg = _guarded_stream if stream_callback is not None else None
            wall_offset = max(0.0, self._clock() - time.monotonic())
            wall_deadline_mono = attempt_deadline - wall_offset

            try:
                future = self._executor.submit(
                    self._invoke_provider,
                    provider_inst,
                    messages,
                    tools,
                    response_schema,
                    stream_arg,
                    timeout=per_attempt_cap,
                    cancel_event=req_cancel,
                    deadline_monotonic=wall_deadline_mono,
                    call_id=attempt_call_id,
                    max_tokens=output_cap,
                )

                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        attempt_active.clear()
                        req_cancel.set()
                        future.cancel()
                        raise RuntimeError("Cancelled during provider call")
                    rem_loop = attempt_deadline - self._clock()
                    if rem_loop <= 0:
                        attempt_active.clear()
                        req_cancel.set()
                        was_cancelled = future.cancel()
                        with self._stats_lock:
                            if not was_cancelled:
                                self._abandoned_in_flight += 1

                        def _on_late_done(
                            f: concurrent.futures.Future[Reply],
                            *,
                            _was_cancelled: bool = was_cancelled,
                        ) -> None:
                            if not _was_cancelled and not f.cancelled():
                                with self._stats_lock:
                                    self._late_responses += 1
                                    self._abandoned_in_flight = max(
                                        0, self._abandoned_in_flight - 1
                                    )

                        future.add_done_callback(_on_late_done)
                        raise concurrent.futures.TimeoutError()
                    done, _ = concurrent.futures.wait([future], timeout=min(0.05, rem_loop))
                    if done:
                        reply = future.result()
                        break

                attempt_active.clear()
                if debit:
                    shared_groq.settle(debit, reply.usage or {})
                self._circuit_registry.release_success(scope)
                released_slot = True
                p["usage_count"] = int(p.get("usage_count", 0)) + 1
                p["fail_count"] = 0
                self._last_successful_provider = provider_inst.name
                self._last_successful_model = (
                    (getattr(reply, "usage", None) or {}).get("model")
                    or getattr(provider_inst, "_model", None)
                    or getattr(provider_inst, "model", "dynamic")
                )
                return reply

            except concurrent.futures.TimeoutError:
                attempt_active.clear()
                model_label = getattr(provider_inst, "_model", "dynamic")
                last_error = (
                    f"{provider_inst.name} ({model_label}) timed out within request deadline"
                )
                if not released_slot:
                    self._circuit_registry.release_failure(
                        scope, ProviderErrorInfo(category="transient", reason=last_error)
                    )
                    released_slot = True
                p["fail_count"] = p.get("fail_count", 0) + 1
                p["last_fail_ts"] = time.time()
                error_chain.append(last_error)
                sink.append(
                    {
                        "ts": time.time(),
                        "from": provider_inst.name,
                        "to": "next",
                        "reason": last_error,
                        "category": "timeout",
                    }
                )
            except Exception as exc:
                attempt_active.clear()
                err_info = classify_provider_error(exc)
                if debit and err_info.category == "rate_limit":
                    shared_groq.backoff(err_info.retry_after_s or 60.0)
                if not released_slot:
                    self._circuit_registry.release_failure(scope, err_info)
                    released_slot = True
                if cancel_event is not None and cancel_event.is_set():
                    raise
                p["fail_count"] = p.get("fail_count", 0) + 1
                p["last_fail_ts"] = time.time()
                last_error = (
                    f"{provider_inst.name} failed ({err_info.category}): {_sanitize(str(exc))}"
                )
                error_chain.append(last_error)
                sink.append(
                    {
                        "ts": time.time(),
                        "from": provider_inst.name,
                        "to": "next",
                        "reason": last_error,
                        "category": err_info.category,
                    }
                )

        chain_summary = " | ".join(_sanitize(err) for err in error_chain)
        raise RuntimeError(
            f"All providers in tier '{model_tier}' exhausted. Chain of failures: {chain_summary}"
        )

    @property
    def last_successful_provider(self) -> str:
        return self._last_successful_provider

    @property
    def last_successful_model(self) -> str:
        return self._last_successful_model

    @property
    def provider_events(self) -> list[dict[str, Any]]:
        return self._provider_events

    @provider_events.setter
    def provider_events(self, value: list[dict[str, Any]]) -> None:
        self._provider_events = value

    def reliability_stats(self) -> dict[str, Any]:
        with self._stats_lock:
            late = self._late_responses
            abandoned = self._abandoned_in_flight
        return {
            "registry": self._client_registry.stats(),
            "late_responses": late,
            "abandoned_in_flight": abandoned,
        }

    def probe_providers(
        self, active: bool = False, min_interval: int | None = None
    ) -> dict[str, Any]:
        """Catalog-cached readiness probe (passive=no paid calls) or budgeted active probe."""
        now = time.time()
        interval = (
            getattr(config, "PROVIDER_HEALTH_COOLDOWN_SECONDS", 300)
            if min_interval is None
            else min_interval
        )
        with self._probe_lock:
            if (
                self._probe_cache
                and (now - self._probe_ts) < interval
                and not (active and not self._probe_cache.get("active_probe"))
            ):
                return {**self._probe_cache, "cached": True}

            unique: dict[str, Provider] = {}
            for specs in self._tier_providers.values():
                for spec in specs:
                    prov = spec["provider"]
                    unique.setdefault(prov.name, prov)

            def _check(prov: Provider) -> dict[str, Any]:
                t0 = self._clock()
                scope = self._scope_for(prov)
                c_snap = self._circuit_registry.snapshot(scope)
                configured = getattr(prov, "is_configured", True)
                if not configured:
                    self._client_registry.note_skipped_unconfigured()
                    return {
                        "provider": prov.name,
                        "model": "default-model",
                        "status": "unconfigured_or_unreachable",
                        "latency_s": round(self._clock() - t0, 4),
                        "model_diff": {"added": [], "removed": []},
                        **c_snap,
                    }
                try:
                    if hasattr(prov, "_resolve_dynamic_model"):
                        if active:
                            try:
                                model = prov._resolve_dynamic_model(force=True, timeout=5.0)
                            except TypeError:
                                model = prov._resolve_dynamic_model(force=True)
                        else:
                            model = getattr(prov, "_model", None) or "cached_or_lazy"
                    else:
                        model = getattr(prov, "model", getattr(prov, "_model", "unknown"))
                    diff = getattr(prov, "_last_model_diff", {"added": [], "removed": []})
                    if active:
                        prov.chat([{"role": "user", "content": "OK"}], None, None, None)
                    status = "ok" if model != "default-model" else "unconfigured_or_unreachable"
                    return {
                        "provider": prov.name,
                        "model": model,
                        "status": status,
                        "latency_s": round(self._clock() - t0, 4),
                        "model_diff": diff,
                        **c_snap,
                    }
                except Exception as exc:
                    return {
                        "provider": prov.name,
                        "model": getattr(prov, "_model", "unknown"),
                        "status": "error",
                        "latency_s": round(self._clock() - t0, 4),
                        "error": _sanitize(str(exc))[:140],
                        **c_snap,
                    }

            results = list(self._executor.map(_check, unique.values()))
            report = {
                "checked_at": time.time(),
                "cached": False,
                "active_probe": active,
                "providers": results,
                **self.reliability_stats(),
            }
            self._probe_cache = report
            self._probe_ts = time.time()
            return report

"""OpenAI-compatible provider with shared clients, streaming, and single deadlines."""

from __future__ import annotations

import contextlib
import inspect
import json
import threading
import time
from copy import deepcopy
from typing import TYPE_CHECKING, Any

from backend import config
from backend.llm.contracts import Provider, Reply
from backend.llm.health import ClientKey, credential_fingerprint
from backend.llm.pacing import PairedQuota

if TYPE_CHECKING:
    from backend.llm.health import ProviderClientRegistry


def _groq_strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Adapt Pydantic's schema without modifying the application's validation rules."""
    def visit(node: dict[str, Any]) -> None:
        node.pop("default", None)
        if node.get("type") == "object":
            node["additionalProperties"] = False
            node["required"] = list(node.get("properties", {}))
        for key in ("properties", "$defs"):
            for child in node.get(key, {}).values():
                visit(child)
        if isinstance(node.get("items"), dict):
            visit(node["items"])
        for child in node.get("anyOf", []):
            visit(child)

    result = deepcopy(schema)
    visit(result)
    return result


def _emit_stream_delta(
    cb: Any,
    kind: str,
    delta: str,
    call_id: str | None = None,
) -> None:
    if cb is None or not delta:
        return
    if call_id is not None:
        try:
            sig = inspect.signature(cb)
            if len(sig.parameters) >= 3 or any(
                p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values()
            ):
                cb(kind, delta, call_id)
                return
        except (ValueError, TypeError):
            pass
    cb(kind, delta)


class OpenAIProvider(Provider):
    """OpenAI-compatible chat provider sharing clients and catalogs via registry."""

    BASE_URL: str | None = None
    _base_url: str | None = None

    def __init__(
        self,
        api_key: str = "",
        reasoning_type: str = "advanced",
        max_tokens: int | None = 4096,
        client_registry: ProviderClientRegistry | None = None,
        config_version: str | None = None,
    ) -> None:
        self._api_key = api_key
        self._reasoning_type = reasoning_type
        self._model: str | None = None
        self._max_tokens = max_tokens
        self._client: Any = None
        self.paired_quota: PairedQuota | None = None
        self._client_attempted = False
        self._client_registry = client_registry
        self._config_version = config_version or getattr(config, "PROVIDER_CONFIG_VERSION", "v1")
        self._resolved_at: float = 0.0
        self._known_models: set[str] = set()
        self._dead_models: set[str] = set()
        self._fallback_models: list[str] = []
        self._last_model_diff: dict[str, list[str]] = {"added": [], "removed": []}

    @property
    def name(self) -> str:
        return "openai"

    @property
    def endpoint(self) -> str:
        return self._base_url or self.BASE_URL or "https://api.openai.com/v1"

    @property
    def credential_scope(self) -> tuple[str, str]:
        return (self.name, credential_fingerprint(self._api_key))

    @property
    def is_configured(self) -> bool:
        return bool((self._api_key or "").strip()) or self._client is not None

    def _client_key(self) -> ClientKey:
        return (
            self.name,
            self.endpoint,
            credential_fingerprint(self._api_key),
            self._config_version,
        )

    def _ensure_client(self) -> None:
        """Lazily obtain or share the SDK client (skips when unconfigured)."""
        if self._client is not None:
            return
        if not (self._api_key or "").strip():
            self._client_attempted = True
            if self._client_registry is not None:
                self._client_registry.note_skipped_unconfigured()
            return

        def _build() -> Any:
            try:
                from openai import OpenAI

                return OpenAI(
                    api_key=self._api_key,
                    base_url=self.endpoint if self._base_url or self.BASE_URL else None,
                    timeout=getattr(config, "PROVIDER_CALL_TIMEOUT_SECONDS", 20),
                    max_retries=0,  # Router handles retries within single request budget.
                )
            except ImportError:
                return None

        if self._client_registry is not None:
            self._client = self._client_registry.get_or_create_client(self._client_key(), _build)
            self._client_attempted = True
            return

        if self._client_attempted:
            return
        self._client_attempted = True
        self._client = _build()

    def close(self) -> None:
        if self._client_registry is not None:
            return
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            with contextlib.suppress(Exception):
                close_fn()
        self._client = None

    def _classify_models(self, models: list[str]) -> tuple[str, list[str]]:
        active = [m for m in models if m not in self._dead_models] or list(models)
        if not active:
            return "default-model", []

        heavy_tags = ("70b", "72b", "90b", "120b", "405b", "large", "plus", "kimi", "32b", "31b")
        light_tags = (
            "8b",
            "7b",
            "11b",
            "14b",
            "17b",
            "20b",
            "27b",
            "31b",
            "32b",
            "33b",
            "instant",
            "small",
            "mini",
        )
        heavy = [m for m in active if any(s in m.lower() for s in heavy_tags)]
        light = [m for m in active if any(s in m.lower() for s in light_tags)]

        if self._reasoning_type in ("advanced", "logical"):
            chosen = heavy[0] if heavy else active[0]
            rest = heavy[1:] + light + active
        elif self._reasoning_type == "fast":
            chosen = light[0] if light else active[-1]
            rest = light[1:] + heavy + active
        else:
            chosen = active[0]
            rest = active[1:]

        seen = {chosen}
        deduped: list[str] = []
        for m in rest:
            if m not in seen:
                seen.add(m)
                deduped.append(m)
        return chosen, deduped

    def _fetch_remote_models(self, timeout: float | None = None) -> list[str]:
        if not self._client:
            return []
        list_fn = self._client.models.list
        if timeout is not None:
            try:
                sig = inspect.signature(list_fn)
                if "timeout" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    model_list = list_fn(timeout=timeout)
                else:
                    model_list = list_fn()
            except (ValueError, TypeError):
                model_list = list_fn()
        else:
            model_list = list_fn()

        valid_families = (
            "llama",
            "gpt",
            "claude",
            "mistral",
            "qwen",
            "mixtral",
            "codellama",
            "nemotron",
            "gemma",
            "phi",
            "deepseek",
            "kimi",
            "moonshot",
        )
        invalid_families = (
            "whisper",
            "dall",
            "embed",
            "orpheus",
            "guard",
            "vision",
            "audio",
            "safeguard",
            "tts",
        )
        if self.name == "openrouter":
            return [m.id for m in model_list.data if ":free" in m.id.lower()]

        models = []
        for m in model_list.data:
            mid = m.id.lower()
            if any(bad in mid for bad in invalid_families):
                continue
            if any(good in mid for good in valid_families):
                models.append(m.id)
        if not models:
            models = [
                m.id
                for m in model_list.data
                if "embed" not in m.id.lower() and "guard" not in m.id.lower()
            ]
        return models

    def _resolve_dynamic_model(
        self,
        force: bool = False,
        timeout: float | None = None,
    ) -> str:
        if not self.is_configured:
            if self._client_registry is not None:
                self._client_registry.note_skipped_unconfigured()
            self._model = self._model or "default-model"
            return self._model

        self._ensure_client()
        ttl = float(getattr(config, "MODEL_REFRESH_TTL_SECONDS", 3600))
        if (
            self._model
            and not force
            and (self._resolved_at == 0.0 or (time.time() - self._resolved_at) < ttl)
        ):
            return self._model

        if self.name == "cohere":
            self._model = (
                "command-r-plus-08-2024"
                if self._reasoning_type == "advanced"
                else "command-r-08-2024"
            )
            self._resolved_at = time.time()
            return self._model

        try:
            if not self._client:
                return self._model or "default-model"

            if self._client_registry is not None:
                models, diff = self._client_registry.get_catalog(
                    self._client_key(),
                    ttl_s=ttl,
                    fetcher=lambda: self._fetch_remote_models(timeout=timeout),
                    force=force,
                )
                if diff["added"] or diff["removed"]:
                    self._last_model_diff = diff
                elif models and not self._known_models:
                    self._last_model_diff = {"added": [], "removed": []}
                self._known_models = set(models)
            else:
                models = self._fetch_remote_models(timeout=timeout)
                new_set = set(models)
                if self._known_models:
                    self._last_model_diff = {
                        "added": sorted(new_set - self._known_models),
                        "removed": sorted(self._known_models - new_set),
                    }
                self._known_models = new_set

            self._model, self._fallback_models = self._classify_models(models)
            self._resolved_at = time.time()
        except Exception:
            if not self._model:
                self._model = "default-model"
                self._fallback_models = []

        return self._model

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        stream_callback: Any = None,
        *,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
        deadline_monotonic: float | None = None,
        call_id: str | None = None,
        max_tokens: int | None = None,
    ) -> Reply:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Cancelled before provider call")

        def _rem() -> float | None:
            rem_vals: list[float] = []
            if deadline_monotonic is not None:
                rem_vals.append(deadline_monotonic - time.monotonic())
            if timeout is not None:
                rem_vals.append(float(timeout))
            return min(rem_vals) if rem_vals else None

        rem0 = _rem()
        if rem0 is not None and rem0 <= 0:
            raise TimeoutError(f"{self.name} deadline exceeded before call")

        self._ensure_client()
        if self._client is None:
            raise RuntimeError(f"{self.name} client not configured (no API key or SDK missing)")

        disc_timeout = (
            rem0
            if rem0 is not None
            else float(getattr(config, "PROVIDER_CALL_TIMEOUT_SECONDS", 20))
        )
        pinned = config.shared_model(self.name)
        if pinned and (not max_tokens or max_tokens < 1):
            raise RuntimeError("Shared calls require a reserved token limit")
        selected = pinned or self._resolve_dynamic_model(timeout=disc_timeout)

        rem1 = _rem()
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Cancelled during discovery")
        if rem1 is not None and rem1 <= 0:
            raise TimeoutError(f"{self.name} deadline exceeded during discovery")

        formatted_tools = None
        if tools:
            formatted_tools = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
                    },
                }
                for t in tools
            ]

        limits = {
            "groq": 4096,
            "cerebras": 4000,
            "sambanova": 4000,
            "nvidia_nim": 4000,
            "cohere": 4000,
        }
        cap = limits.get(self.name, 4096)
        eff_max_tokens = (
            cap if (self._max_tokens is None or self._max_tokens > cap) else self._max_tokens
        )

        kwargs: dict[str, Any] = {
            "model": selected,
            "messages": messages,
            "max_tokens": min(eff_max_tokens, max_tokens or eff_max_tokens),
            "temperature": 0.1,
        }
        if formatted_tools:
            kwargs["tools"] = formatted_tools
        groq_structured = self.name == "groq" and bool(response_schema)
        if response_schema:
            if groq_structured:
                response_schema = _groq_strict_schema(response_schema)
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "schema", "schema": response_schema, "strict": True},
            }
        if rem1 is not None:
            kwargs["timeout"] = max(0.05, rem1)
        # Groq structured outputs require a non-streamed request. The callback
        # still receives the completed content through the normal reply path.
        if stream_callback is not None and not groq_structured:
            kwargs["stream"] = True
            kwargs["stream_options"] = {"include_usage": True}

        t_call = time.monotonic()

        def _invoke(kw: dict[str, Any]) -> Any:
            if self.paired_quota is not None:
                # Use the very same inference response, including streaming calls.
                # No extra probe, SDK retry or alternate completion.
                try:
                    raw = self._client.chat.completions.with_raw_response.create(**kw)
                except Exception as exc:
                    if getattr(exc, "status_code", None) == 429:
                        headers = getattr(getattr(exc, "response", None), "headers", {})
                        self.paired_quota.observe(headers or {}, rejected=True)
                    raise
                self.paired_quota.observe(raw.headers)
                return raw.parse()
            try:
                return self._client.chat.completions.create(**kw)
            except TypeError as te:
                if "stream_options" in str(te) and "stream_options" in kw:
                    alt = {k: v for k, v in kw.items() if k != "stream_options"}
                    return self._client.chat.completions.create(**alt)
                raise

        resp: Any = None
        try:
            resp = _invoke(kwargs)
            if (
                hasattr(resp, "choices")
                and resp.choices
                and not (resp.choices[0].message.content or resp.choices[0].message.tool_calls)
            ):
                raise RuntimeError("400 empty model response")
        except Exception as exc:
            err_str = str(exc).lower()
            if not pinned and "stream_options" in err_str and "stream_options" in kwargs:
                kwargs.pop("stream_options", None)
                resp = _invoke(kwargs)
            elif (
                any(d in err_str for d in ("404", "not found", "decommissioned"))
                and max_tokens is None
                and self._fallback_models
                and (cancel_event is None or not cancel_event.is_set())
            ):
                rem_fb = _rem()
                if rem_fb is not None and rem_fb <= 0.1:
                    raise
                fallback = self._fallback_models[0]
                if self._model:
                    self._dead_models.add(self._model)
                self._fallback_models.remove(fallback)
                self._model = fallback
                kwargs["model"] = fallback
                if rem_fb is not None:
                    kwargs["timeout"] = max(0.05, rem_fb)
                resp = _invoke(kwargs)
            else:
                raise

        thought_parts: list[str] = []
        tool_name: str | None = None
        tool_args = ""
        finish_reason = "stop"
        usage_obj: Any = getattr(resp, "usage", None)
        ttft_s: float | None = None

        stream_mode = not hasattr(resp, "choices")
        if stream_mode:
            for chunk in resp:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Cancelled during streaming")
                rem_s = _rem()
                if rem_s is not None and rem_s <= 0:
                    raise TimeoutError(f"{self.name} deadline exceeded during streaming")

                if usage_obj is None:
                    usage_obj = getattr(chunk, "usage", None)
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                delta = getattr(choice, "delta", None)
                if delta is None:
                    delta = getattr(choice, "message", None)
                content = getattr(delta, "content", None) if delta is not None else None
                if content:
                    if ttft_s is None:
                        ttft_s = round(time.monotonic() - t_call, 4)
                    thought_parts.append(content)
                    _emit_stream_delta(stream_callback, "thought", content, call_id)
                tcs = getattr(delta, "tool_calls", None) if delta is not None else None
                if tcs:
                    for tc in tcs:
                        fn = getattr(tc, "function", None)
                        if fn is None:
                            continue
                        if getattr(fn, "name", None):
                            tool_name = fn.name
                        arg_piece = getattr(fn, "arguments", None)
                        if arg_piece:
                            if ttft_s is None:
                                ttft_s = round(time.monotonic() - t_call, 4)
                            tool_args += arg_piece
                            _emit_stream_delta(stream_callback, "action", arg_piece, call_id)
                fr = getattr(choice, "finish_reason", None)
                if fr:
                    finish_reason = fr
        else:
            choice = resp.choices[0]
            msg = choice.message
            if msg.content:
                ttft_s = round(time.monotonic() - t_call, 4)
                thought_parts.append(msg.content)
                _emit_stream_delta(stream_callback, "thought", msg.content, call_id)
            if msg.tool_calls:
                fn = msg.tool_calls[0].function
                tool_name = fn.name
                tool_args = fn.arguments or ""
                if ttft_s is None:
                    ttft_s = round(time.monotonic() - t_call, 4)
                if tool_args:
                    _emit_stream_delta(stream_callback, "action", tool_args, call_id)
            if choice.finish_reason:
                finish_reason = choice.finish_reason

        cached_tokens = 0
        details = getattr(usage_obj, "prompt_tokens_details", None)
        if details is not None:
            cached_tokens = int(getattr(details, "cached_tokens", 0) or 0)

        if usage_obj is not None and (
            getattr(usage_obj, "prompt_tokens", None) is not None
            or getattr(usage_obj, "completion_tokens", None) is not None
        ):
            in_tok = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
            out_tok = int(getattr(usage_obj, "completion_tokens", 0) or 0)
            tot_tok = int(getattr(usage_obj, "total_tokens", None) or (in_tok + out_tok))
            usage_dict: dict[str, Any] = {
                "model": kwargs["model"],
                "provider": self.name,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": tot_tok,
                "cached_tokens": cached_tokens,
                "usage_provenance": "measured",
                "streaming": stream_mode,
            }
        else:
            joined = "".join(thought_parts)
            est_out = max(1, len(joined.split())) if (joined or tool_args) else None
            usage_dict = {
                "model": kwargs["model"],
                "provider": self.name,
                "cached_tokens": cached_tokens,
                "usage_provenance": "estimated" if est_out is not None else "unknown",
                "streaming": stream_mode,
            }
            if est_out is not None:
                usage_dict["output_tokens"] = est_out

        if ttft_s is not None:
            usage_dict["ttft_s"] = ttft_s
        if call_id is not None:
            usage_dict["call_id"] = call_id

        action = None
        if tool_name:
            try:
                parsed_args = json.loads(tool_args) if tool_args else {}
            except (json.JSONDecodeError, TypeError):
                parsed_args = {"raw": tool_args}
            action = {"tool": tool_name, "args": parsed_args}

        return Reply(
            thought="".join(thought_parts),
            action=action,
            finish_reason=finish_reason or "stop",
            usage=usage_dict,
        )

"""Cohere provider with shared session reuse, single request deadline, and streaming callback."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

import requests

from backend import config
from backend.llm.contracts import Provider, Reply
from backend.llm.health import ClientKey, credential_fingerprint
from backend.llm.openai_provider import _emit_stream_delta

if TYPE_CHECKING:
    from backend.llm.health import ProviderClientRegistry


class CohereProvider(Provider):
    """Cohere chat API provider honoring single deadlines and credential-scoped sessions."""

    supports_json_schema = False
    BASE_URL = "https://api.cohere.com/v1/chat"
    _last_call_time: float = 0.0

    def __init__(
        self,
        api_key: str | None = None,
        reasoning_type: str = "advanced",
        client_registry: ProviderClientRegistry | None = None,
        config_version: str | None = None,
    ) -> None:
        self._api_key = getattr(config, "COHERE_API_KEY", "") if api_key is None else api_key
        self._reasoning_type = reasoning_type
        self._model = (
            "command-r-plus-08-2024" if reasoning_type == "advanced" else "command-r-08-2024"
        )
        self._fallback_models: list[str] = []
        self._client_registry = client_registry
        self._config_version = config_version or getattr(config, "PROVIDER_CONFIG_VERSION", "v1")
        self._resolved_at: float = 0.0
        self._known_models: set[str] = set()
        self._last_model_diff: dict[str, list[str]] = {"added": [], "removed": []}
        self._session: requests.Session | None = None

    @property
    def name(self) -> str:
        return "cohere"

    @property
    def credential_scope(self) -> tuple[str, str]:
        return (self.name, credential_fingerprint(self._api_key))

    @property
    def is_configured(self) -> bool:
        return bool((self._api_key or "").strip())

    def _client_key(self) -> ClientKey:
        return (
            self.name,
            self.BASE_URL,
            credential_fingerprint(self._api_key),
            self._config_version,
        )

    def _get_session(self) -> Any:
        if self._session is not None:
            return self._session
        if not self.is_configured:
            if self._client_registry is not None:
                self._client_registry.note_skipped_unconfigured()
            return requests
        if self._client_registry is not None:
            self._session = self._client_registry.get_or_create_client(
                self._client_key(), requests.Session
            )
            return self._session or requests
        return requests

    def _fetch_models(self, timeout: float | None = None) -> list[str]:
        req_timeout = max(0.05, min(10.0, timeout if timeout is not None else 10.0))
        sess = self._get_session()
        resp = sess.get(
            "https://api.cohere.com/v1/models",
            headers={"Authorization": f"Bearer {self._api_key}"},
            timeout=req_timeout,
        )
        if resp.status_code == 200:
            data = resp.json().get("models", [])
            models = [m["name"] for m in data if "chat" in m.get("endpoints", [])]
            if models:
                return models
        return ["command-r-plus-08-2024", "command-r-08-2024"]

    def _resolve_dynamic_model(
        self,
        force: bool = False,
        timeout: float | None = None,
    ) -> str:
        if not self.is_configured:
            if self._client_registry is not None:
                self._client_registry.note_skipped_unconfigured()
            self._model = "default-model"
            return self._model

        ttl = float(getattr(config, "MODEL_REFRESH_TTL_SECONDS", 3600))
        if (
            self._fallback_models
            and not force
            and (self._resolved_at == 0.0 or (time.time() - self._resolved_at) < ttl)
        ):
            return self._model

        try:
            if self._client_registry is not None:
                models, diff = self._client_registry.get_catalog(
                    self._client_key(),
                    ttl_s=ttl,
                    fetcher=lambda: self._fetch_models(timeout=timeout),
                    force=force,
                )
                if diff["added"] or diff["removed"]:
                    self._last_model_diff = diff
                self._known_models = set(models)
            else:
                models = self._fetch_models(timeout=timeout)
                self._known_models = set(models)

            heavy = [m for m in models if "plus" in m.lower() or "32b" in m.lower()]
            light = [m for m in models if "plus" not in m.lower() and "32b" not in m.lower()]
            if self._reasoning_type == "advanced":
                self._model = heavy[0] if heavy else models[0]
                self._fallback_models = heavy[1:] + light
            elif self._reasoning_type == "fast":
                self._model = light[0] if light else models[-1]
                self._fallback_models = light[1:] + heavy
            else:
                self._model = models[0]
                self._fallback_models = models[1:]
            self._resolved_at = time.time()
        except Exception:
            self._model = (
                "command-r-plus-08-2024"
                if self._reasoning_type == "advanced"
                else "command-r-08-2024"
            )
            self._fallback_models = (
                ["command-r-08-2024"]
                if self._reasoning_type == "advanced"
                else ["command-r-plus-08-2024"]
            )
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
            raise RuntimeError("Cancelled before cohere call")
        if not self.is_configured:
            raise RuntimeError("COHERE_API_KEY is not set.")

        def _rem() -> float:
            caps = [float(getattr(config, "PROVIDER_CALL_TIMEOUT_SECONDS", 20))]
            if deadline_monotonic is not None:
                caps.append(deadline_monotonic - time.monotonic())
            if timeout is not None:
                caps.append(float(timeout))
            return min(caps)

        rem = _rem()
        if rem <= 0:
            raise TimeoutError("cohere deadline exceeded before call")

        pinned = config.shared_model(self.name)
        if pinned and (not max_tokens or max_tokens < 1):
            raise RuntimeError("Shared calls require a reserved token limit")

        # Interruptible deadline-bounded rate throttle (never sleep past remaining deadline).
        elapsed = time.time() - CohereProvider._last_call_time
        if elapsed < 6.0 and CohereProvider._last_call_time > 0.0:
            need = 6.0 - elapsed
            if need >= rem:
                raise RuntimeError("cohere rate limit throttle exceeds request deadline")
            if cancel_event is not None:
                if cancel_event.wait(need):
                    raise RuntimeError("Cancelled during cohere rate throttle")
            else:
                time.sleep(need)
        CohereProvider._last_call_time = time.time()

        chat_history: list[dict[str, str]] = []
        message = ""
        for msg in messages:
            role = msg["role"]
            content = msg["content"]
            if role == "system":
                chat_history.append({"role": "SYSTEM", "message": content})
            elif role == "user":
                if msg == messages[-1]:
                    message = content
                else:
                    chat_history.append({"role": "USER", "message": content})
            elif role == "assistant":
                chat_history.append({"role": "CHATBOT", "message": content})
        if not message and chat_history:
            message = chat_history.pop()["message"]

        headers = {
            "accept": "application/json",
            "content-type": "application/json",
            "authorization": f"Bearer {self._api_key}",
        }
        sess = self._get_session()
        t_call = time.monotonic()

        # At most one model adjustment for 404/decommissioned model; never multiply retries on 429.
        for attempt in range(1 if max_tokens else 2):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Cancelled before cohere request")
            rem_req = _rem()
            if rem_req <= 0:
                raise TimeoutError("cohere deadline exceeded before request")
            payload: dict[str, Any] = {
                "model": pinned or self._model,
                "message": message,
                "chat_history": chat_history,
            }
            if max_tokens:
                payload["max_tokens"] = max_tokens
            resp = sess.post(
                self.BASE_URL, json=payload, headers=headers, timeout=max(0.05, rem_req)
            )
            if resp.status_code == 429:
                raise RuntimeError(
                    "cohere rate limited (429 Too Many Requests); backing off to next provider"
                )
            if (
                not max_tokens
                and resp.status_code in (400, 404)
                and attempt == 0
                and self._fallback_models
            ):
                self._model = self._fallback_models.pop(0)
                continue
            resp.raise_for_status()
            data = resp.json()
            text = data.get("text", "")
            usage = data.get("meta", {}).get("billed_units", {})
            in_tok = int(usage.get("input_tokens", 0) or 0)
            out_tok = int(usage.get("output_tokens", 0) or 0)
            ttft_s = round(time.monotonic() - t_call, 4)
            if stream_callback is not None and text:
                _emit_stream_delta(stream_callback, "thought", text, call_id)
            usage_out: dict[str, Any] = {
                "model": pinned or self._model,
                "provider": self.name,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": in_tok + out_tok,
                "usage_provenance": "measured" if usage else "unknown",
                "streaming": False,
                "ttft_s": ttft_s,
            }
            if call_id is not None:
                usage_out["call_id"] = call_id
            return Reply(thought=text, action=None, finish_reason="stop", usage=usage_out)

        raise RuntimeError("cohere exhausted fallback attempts")

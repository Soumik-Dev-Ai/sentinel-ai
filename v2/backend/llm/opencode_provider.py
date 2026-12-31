"""OpenCode provider with bounded discovery timeout and catalog reuse."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

import requests

from backend import config
from backend.llm.openai_provider import OpenAIProvider

if TYPE_CHECKING:
    from backend.llm.health import ProviderClientRegistry


class OpenCodeProvider(OpenAIProvider):
    """OpenCode inference provider sharing SDK client and catalog safely."""

    def __init__(
        self,
        api_key: str | None = None,
        reasoning_type: str = "logical",
        client_registry: ProviderClientRegistry | None = None,
        config_version: str | None = None,
    ) -> None:
        super().__init__(
            api_key=config.OPEN_CODE_API_KEY if api_key is None else api_key,
            max_tokens=None,
            reasoning_type=reasoning_type,
            client_registry=client_registry,
            config_version=config_version,
        )
        self._base_url = getattr(
            config, "OPEN_CODE_BASE_URL", "https://opencode.ai/inference/openai/v1"
        )

    @property
    def name(self) -> str:
        return "opencode"

    def _fetch_opencode_models(self, timeout: float | None = None) -> list[str]:
        default_t = float(getattr(config, "PROVIDER_CALL_TIMEOUT_SECONDS", 20))
        req_timeout = max(0.05, min(10.0, timeout if timeout is not None else default_t))
        resp = requests.get("https://opencode.ai/inference/v1/models", timeout=req_timeout)
        if resp.status_code == 200:
            data = resp.json()
            models = [m["id"] for m in data.get("data", []) if isinstance(m, dict) and "id" in m]
            if models:
                return models
        return ["meta-llama/llama-3-70b-instruct", "meta-llama/llama-3-8b-instruct"]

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

        ttl = float(getattr(config, "MODEL_REFRESH_TTL_SECONDS", 3600))
        if self._model and not force and (
            self._resolved_at == 0.0 or (time.time() - self._resolved_at) < ttl
        ):
            return self._model

        try:
            if self._client_registry is not None:
                models, diff = self._client_registry.get_catalog(
                    self._client_key(),
                    ttl_s=ttl,
                    fetcher=lambda: self._fetch_opencode_models(timeout=timeout),
                    force=force,
                )
                if diff["added"] or diff["removed"]:
                    self._last_model_diff = diff
                self._known_models = set(models)
            else:
                models = self._fetch_opencode_models(timeout=timeout)
                self._known_models = set(models)

            self._model, self._fallback_models = self._classify_models(models)
            self._resolved_at = time.time()
        except Exception:
            if not self._model:
                self._model = "meta-llama/llama-3-70b-instruct"
                self._fallback_models = ["meta-llama/llama-3-8b-instruct"]

        return self._model

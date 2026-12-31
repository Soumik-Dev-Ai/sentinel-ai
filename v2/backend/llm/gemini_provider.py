from __future__ import annotations

from backend import config
from backend.llm.openai_provider import OpenAIProvider


class GeminiProvider(OpenAIProvider):
    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-2.5-pro",
        max_tokens: int = 4096,
    ):
        self._api_key = getattr(config, "GEMINI_API_KEY", "") if api_key is None else api_key
        self._model = model
        self._max_tokens = max_tokens
        self._client = None
        self._client_attempted = False
        self._client_registry = None
        self._config_version = getattr(config, "PROVIDER_CONFIG_VERSION", "v1")
        self._resolved_at = 0.0
        self._known_models = set()
        self._dead_models = set()
        self._fallback_models = []
        self._last_model_diff = {"added": [], "removed": []}
        self._reasoning_type = "advanced"
        self._ensure_client()

    @property
    def name(self) -> str:
        return "gemini"

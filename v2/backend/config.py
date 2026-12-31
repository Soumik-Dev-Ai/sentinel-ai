from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import load_dotenv

if TYPE_CHECKING:
    from backend.execution.worker import ExecutionPolicy

WORKSPACE_ROOT = Path(__file__).parent.parent
load_dotenv(WORKSPACE_ROOT / ".env")

MODEL_TIERS = {
    "strategic": [
        {"provider": "groq", "reasoning_type": "advanced", "is_preferred": True, "is_free": True},
        {
            "provider": "nvidia_nim",
            "reasoning_type": "advanced",
            "is_preferred": True,
            "is_free": True,
        },
        {
            "provider": "openrouter",
            "reasoning_type": "advanced",
            "is_preferred": False,
            "is_free": True,
        },
        {"provider": "sambanova", "reasoning_type": "advanced", "is_backup": True},
        {"provider": "opencode", "reasoning_type": "advanced", "is_backup": True},
        {"provider": "cohere", "reasoning_type": "advanced", "is_backup": True},
        {"provider": "cerebras", "reasoning_type": "advanced", "is_backup": True},
    ],
    "coding": [
        {"provider": "groq", "reasoning_type": "logical", "is_preferred": True, "is_free": True},
        {
            "provider": "nvidia_nim",
            "reasoning_type": "logical",
            "is_preferred": True,
            "is_free": True,
        },
        {
            "provider": "openrouter",
            "reasoning_type": "logical",
            "is_preferred": False,
            "is_free": True,
        },
        {"provider": "sambanova", "reasoning_type": "logical", "is_backup": True},
        {"provider": "opencode", "reasoning_type": "logical", "is_backup": True},
        {"provider": "cohere", "reasoning_type": "logical", "is_backup": True},
        {"provider": "cerebras", "reasoning_type": "logical", "is_backup": True},
    ],
    "fast_eval": [
        {"provider": "groq", "reasoning_type": "fast", "is_preferred": True, "is_free": True},
        {
            "provider": "nvidia_nim",
            "reasoning_type": "fast",
            "is_preferred": True,
            "is_free": True,
        },
        {
            "provider": "openrouter",
            "reasoning_type": "fast",
            "is_preferred": False,
            "is_free": True,
        },
        {"provider": "sambanova", "reasoning_type": "fast", "is_backup": True},
        {"provider": "opencode", "reasoning_type": "fast", "is_backup": True},
        {"provider": "cohere", "reasoning_type": "fast", "is_backup": True},
        {"provider": "cerebras", "reasoning_type": "fast", "is_backup": True},
    ],
}

EVAL_REPORTS_DIR = WORKSPACE_ROOT / "eval" / "reports"
PROVIDER_TIMEOUT_SECONDS = 25
PROVIDER_CALL_TIMEOUT_SECONDS = 20
MODEL_REFRESH_TTL_SECONDS = int(os.getenv("MODEL_REFRESH_TTL_SECONDS", "3600"))
PROVIDER_HEALTH_COOLDOWN_SECONDS = int(os.getenv("PROVIDER_HEALTH_COOLDOWN_SECONDS", "300"))
PROVIDER_MAX_CONCURRENT = int(os.getenv("PROVIDER_MAX_CONCURRENT", "4"))
PROVIDER_CIRCUIT_FAILURE_THRESHOLD = int(os.getenv("PROVIDER_CIRCUIT_FAILURE_THRESHOLD", "2"))
PROVIDER_RATE_LIMIT_MAX_BACKOFF_S = float(os.getenv("PROVIDER_RATE_LIMIT_MAX_BACKOFF_S", "30.0"))
PROVIDER_CONFIG_VERSION = os.getenv("PROVIDER_CONFIG_VERSION", "v1")

# Ordered fallback chain (derived from the strategic tier) — legacy e2e API.
LLM_CHAIN = [spec["provider"] for spec in MODEL_TIERS["strategic"]]

# Restored Original Variables
RECOVERY_BUDGET_PER_SUBTASK = int(os.getenv("RECOVERY_BUDGET_PER_SUBTASK", "3"))
MAX_AGENT_STEPS = int(os.getenv("MAX_AGENT_STEPS", "25"))
TOOL_TIMEOUT_SECONDS = int(os.getenv("TOOL_TIMEOUT_SECONDS", "30"))
HEVA_E2E = os.getenv("HEVA_E2E", "0") == "1"
NVIDIA_NIM_BASE_URL = os.getenv("NVIDIA_NIM_BASE_URL", "https://integrate.api.nvidia.com/v1")

# API Keys
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
COHERE_API_KEY = os.getenv("COHERE_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
CEREBRAS_API_KEY = os.getenv("CEREBRAS_API_KEY", "")
SAMBANOVA_API_KEY = os.getenv("SAMBANOVA_API_KEY", "")
NVIDIA_NIM_API_KEY = os.getenv("NVIDIA_NIM_API_KEY", "")
OPEN_CODE_API_KEY = os.getenv("OPEN_CODE_API_KEY", "")
TOGETHER_API_KEY = os.getenv("TOGETHER_API_KEY", "")
OPEN_CODE_BASE_URL = os.getenv("OPEN_CODE_BASE_URL", "https://opencode.ai/inference/openai/v1")

# Turso (libSQL) Remote Storage (optional — falls back to local SQLite/FAISS)
TURSO_DATABASE_URL = os.getenv("TURSO_DATABASE_URL", "")
TURSO_AUTH_TOKEN = os.getenv("TURSO_AUTH_TOKEN", "")

# Memory Storage & Vector Settings (Phase 06)
MEMORY_EMBED_DIM = int(os.getenv("MEMORY_EMBED_DIM", "256"))
MEMORY_MAX_CACHED_NAMESPACES = int(os.getenv("MEMORY_MAX_CACHED_NAMESPACES", "16"))
MEMORY_MAX_RECALL_CHARS = int(os.getenv("MEMORY_MAX_RECALL_CHARS", "1600"))
MEMORY_OUTBOX_BATCH_SIZE = int(os.getenv("MEMORY_OUTBOX_BATCH_SIZE", "32"))
MEMORY_DEFAULT_TTL_SECONDS = int(os.getenv("MEMORY_DEFAULT_TTL_SECONDS", "0"))

# Orchestration Optimization Settings (Phase 08)
EXECUTION_DEDUP_ENABLED = os.getenv("SENTINEL_EXECUTION_DEDUP", "1") == "1"
COMPLEXITY_ROUTING_ENABLED = os.getenv("SENTINEL_COMPLEXITY_ROUTING", "0") == "1"
CONTEXT_COMPRESSION_ENABLED = os.getenv("SENTINEL_CONTEXT_COMPRESSION", "1") == "1"
CONTEXT_MAX_HISTORY_CHARS = int(os.getenv("SENTINEL_CONTEXT_MAX_HISTORY_CHARS", "1800"))
SOLUTION_CACHE_ENABLED = os.getenv("SENTINEL_SOLUTION_CACHE", "0") == "1"
REVIEW_SCHEDULE = os.getenv("SENTINEL_REVIEW_SCHEDULE", "sequential")

# Execution & API Security Policy (Phase 02)
EXECUTION_REQUIRE_ISOLATION = os.getenv("SENTINEL_REQUIRE_ISOLATION", "0") == "1"
EXECUTION_ALLOW_NETWORK = os.getenv("SENTINEL_ALLOW_EXEC_NETWORK", "0") == "1"
SHARED_DEPLOYMENT = os.getenv("SENTINEL_SHARED_DEPLOYMENT", "0") == "1"
REQUIRE_AUTH = os.getenv("SENTINEL_REQUIRE_AUTH", "0") == "1" or SHARED_DEPLOYMENT
_DEFAULT_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:4173,http://127.0.0.1:4173,"
    "https://sentinel-ai-private.vercel.app,"
    "https://172.198.142.166.sslip.io,"
    "https://soumik041-sentinel-ai.hf.space"
)
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv("SENTINEL_ALLOWED_ORIGINS", _DEFAULT_ORIGINS).split(",")
    if o.strip()
]


def shared_model(provider: str) -> str | None:
    """Shared workers must use the same reviewed model for reservation and dispatch."""
    if os.getenv("SENTINEL_SHARED_DEPLOYMENT") != "1":
        return None
    key = "SENTINEL_MODEL_" + provider.upper().replace("-", "_")
    model = os.getenv(key, "").strip()
    if not model or model in {"default", "default-model", "unknown"}:
        raise RuntimeError(f"Missing shared model pin: {key}")
    return model


def default_execution_policy(
    wall_timeout_s: float | None = None,
    require_isolation: bool | None = None,
    allow_network: bool | None = None,
) -> ExecutionPolicy:
    from backend.execution.limits import ResourceLimits
    from backend.execution.worker import ExecutionPolicy, IsolationPolicy

    req_iso = os.getenv("SENTINEL_SHARED_DEPLOYMENT", "0") == "1" or (
        require_isolation
        if require_isolation is not None
        else (os.getenv("SENTINEL_REQUIRE_ISOLATION", "0") == "1")
    )
    allow_net = (
        allow_network
        if allow_network is not None
        else (os.getenv("SENTINEL_ALLOW_EXEC_NETWORK", "0") == "1")
    )
    timeout = float(wall_timeout_s if wall_timeout_s is not None else TOOL_TIMEOUT_SECONDS)
    return ExecutionPolicy(
        isolation=IsolationPolicy(require_isolation=req_iso, allow_network=allow_net),
        resource_limits=ResourceLimits(wall_timeout_s=timeout, cpu_seconds=max(1, int(timeout))),
    )

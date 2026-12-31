"""Authentication, origin checks, per-user quotas, ownership registry, and secret redaction."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

from backend.execution.workspace import ArtifactRecord

_SAFE_GOAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\b(?:sk|gsk|nvapi|ghp|gho|hf)_[A-Za-z0-9_\-]{8,}"), "[REDACTED_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"), "[REDACTED_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+"), "[REDACTED_JWT]"),
    (
        re.compile(r"(?i)(password|token|api_key|secret)\s*[=:]\s*['\"]?[^\s'\";]+"),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"([A-Za-z]:\\[^\s'\"]+|/(?:home|Users|tmp|var|etc)/[^\s'\"]+)"), "[PATH]"),
)


def redact_text(text: str) -> str:
    """Strip credentials, tokens, host paths, and raw traceback headers from external output."""
    if not text:
        return ""
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    # Strip multi-line Python traceback bodies cleanly.
    tb_idx = cleaned.find("Traceback (most recent call last):")
    if tb_idx != -1:
        cleaned = cleaned[:tb_idx].rstrip() or "Internal execution error"
    return cleaned


def validate_safe_id(raw: str, label: str = "id") -> str:
    """Validate opaque/slug IDs against traversal and shell/path injection."""
    if not isinstance(raw, str) or not _SAFE_GOAL_ID_RE.match(raw) or ".." in raw:
        raise ValueError(f"Invalid {label}: {raw!r}")
    return raw


class AuthError(PermissionError):
    def __init__(self, message: str, status_code: int = 401) -> None:
        super().__init__(message)
        self.status_code = status_code


class QuotaExceededError(RuntimeError):
    pass


class Principal(BaseModel):
    user_id: str
    role: Literal["admin", "user", "local"] = "user"
    expires_at: float | None = None


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def mint_signed_token(
    user_id: str,
    secret: str,
    role: Literal["admin", "user"] = "user",
    ttl_seconds: float = 3600.0,
    now: float | None = None,
) -> str:
    """Create a compact HMAC-SHA256 signed bearer token (`v1.<payload>.<sig>`)."""
    ts = time.time() if now is None else now
    payload = {"sub": user_id, "role": role, "exp": ts + ttl_seconds}
    body = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64u_encode(
        hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    )
    return f"v1.{body}.{sig}"


@dataclass
class QuotaConfig:
    max_active_runs_per_user: int = 3
    max_requests_per_window: int = 60
    window_seconds: float = 60.0
    max_goal_chars: int = 16_000
    max_input_chars: int = 256_000
    max_ws_message_bytes: int = 300_000
    max_custom_goals: int = 25


def _parse_env_tokens(raw: str) -> dict[str, Principal]:
    tokens: dict[str, Principal] = {}
    raw = raw.strip()
    if not raw:
        return tokens
    if raw.startswith("{"):
        data = json.loads(raw)
        if isinstance(data, dict):
            for tok, meta in data.items():
                if isinstance(meta, str):
                    tokens[tok] = Principal(user_id=meta, role="user")
                elif isinstance(meta, dict) and "user_id" in meta:
                    tokens[tok] = Principal.model_validate(meta)
        return tokens
    for pair in raw.split(","):
        if ":" in pair:
            tok, uid = pair.split(":", 1)
            tok, uid = tok.strip(), uid.strip()
            if tok and uid:
                tokens[tok] = Principal(user_id=uid, role="user")
    return tokens


@dataclass
class RunAccessEntry:
    run_id: str
    owner_id: str
    status: str = "running"
    result: dict[str, Any] | None = None
    artifacts: dict[str, ArtifactRecord] = field(default_factory=dict)
    cancel_fn: Callable[[], None] | None = None
    escalation_manager: Any = None


class AccessController:
    """Authenticates requests, enforces origin/quotas, and scopes run ownership."""

    def __init__(
        self,
        require_auth: bool | None = None,
        tokens: dict[str, Principal] | None = None,
        signing_secret: str | None = None,
        allowed_origins: list[str] | None = None,
        quotas: QuotaConfig | None = None,
    ) -> None:
        self._require_auth_override = require_auth
        self._static_tokens = tokens
        self._signing_secret = signing_secret
        self._allowed_origins = allowed_origins
        self.quotas = quotas or QuotaConfig()
        self._lock = threading.Lock()
        self._runs: dict[str, RunAccessEntry] = {}
        self._active_per_user: dict[str, int] = defaultdict(int)
        self._rate_windows: dict[str, deque[float]] = defaultdict(deque)

    def auth_required(self) -> bool:
        if self._require_auth_override is not None:
            return self._require_auth_override
        if self._static_tokens:
            return True
        if os.getenv("SENTINEL_API_TOKENS", "").strip():
            return True
        return (
            os.getenv("SENTINEL_REQUIRE_AUTH", "0") == "1"
            or os.getenv("SENTINEL_SHARED_DEPLOYMENT", "0") == "1"
        )

    def _tokens_map(self) -> dict[str, Principal]:
        if self._static_tokens is not None:
            return self._static_tokens
        return _parse_env_tokens(os.getenv("SENTINEL_API_TOKENS", ""))

    def _secret(self) -> str:
        if self._signing_secret is not None:
            return self._signing_secret
        return os.getenv("SENTINEL_AUTH_SECRET", "").strip()

    def is_origin_allowed(self, origin: str | None, fallback_origins: list[str]) -> bool:
        if not origin:
            return True
        allowed = self._allowed_origins if self._allowed_origins is not None else fallback_origins
        return origin.rstrip("/") in {o.rstrip("/") for o in allowed}

    def authenticate(self, raw_token: str | None, now: float | None = None) -> Principal:
        ts = time.time() if now is None else now
        token = (raw_token or "").strip()
        if not token:
            if self.auth_required():
                raise AuthError("Authentication required", status_code=401)
            return Principal(user_id="local", role="local")

        tokens = self._tokens_map()
        if token in tokens:
            p = tokens[token]
            if p.expires_at is not None and ts > p.expires_at:
                raise AuthError("Credential expired", status_code=401)
            return p

        secret = self._secret()
        if secret and token.startswith("v1."):
            parts = token.split(".")
            if len(parts) == 3:
                _, body, sig = parts
                expected = _b64u_encode(
                    hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
                )
                if hmac.compare_digest(sig, expected):
                    try:
                        payload = json.loads(_b64u_decode(body).decode("utf-8"))
                        exp = payload.get("exp")
                        if exp is not None and ts > float(exp):
                            raise AuthError("Credential expired", status_code=401)
                        sub = str(payload.get("sub") or payload.get("user_id") or "").strip()
                        role = str(payload.get("role") or "user")
                        if sub and role in ("admin", "user"):
                            return Principal(
                                user_id=sub,
                                role=role,  # type: ignore[arg-type]
                                expires_at=float(exp) if exp else None,
                            )
                    except AuthError:
                        raise
                    except Exception:
                        pass
        raise AuthError("Invalid credentials", status_code=401)

    def check_rate_limit(self, user_id: str, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.quotas.window_seconds
        with self._lock:
            dq = self._rate_windows[user_id]
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= self.quotas.max_requests_per_window:
                raise QuotaExceededError("Rate limit exceeded for user")
            dq.append(ts)

    def reserve_active_run(self, user_id: str) -> None:
        self.check_rate_limit(user_id)
        with self._lock:
            cur = self._active_per_user[user_id]
            if cur >= self.quotas.max_active_runs_per_user:
                raise QuotaExceededError("Active run quota exceeded for user")
            self._active_per_user[user_id] = cur + 1

    def release_active_run(self, user_id: str) -> None:
        with self._lock:
            cur = self._active_per_user.get(user_id, 0)
            self._active_per_user[user_id] = max(0, cur - 1)

    def register_run(
        self,
        run_id: str,
        owner_id: str,
        cancel_fn: Callable[[], None] | None = None,
        escalation_manager: Any = None,
    ) -> RunAccessEntry:
        with self._lock:
            entry = RunAccessEntry(
                run_id=run_id,
                owner_id=owner_id,
                cancel_fn=cancel_fn,
                escalation_manager=escalation_manager,
            )
            self._runs[run_id] = entry
            return entry

    def update_run(
        self,
        run_id: str,
        status: str | None = None,
        result: dict[str, Any] | None = None,
        artifacts: dict[str, ArtifactRecord] | None = None,
    ) -> None:
        with self._lock:
            entry = self._runs.get(run_id)
            if not entry:
                return
            if status is not None:
                entry.status = status
            if result is not None:
                entry.result = result
            if artifacts:
                entry.artifacts.update(artifacts)

    def authorize_run(self, run_id: str, principal: Principal) -> RunAccessEntry:
        validate_safe_id(run_id, "run_id")
        with self._lock:
            entry = self._runs.get(run_id)
        if entry is None:
            raise AuthError("Run not found", status_code=404)
        if principal.role != "admin" and entry.owner_id != principal.user_id:
            raise AuthError("Forbidden: run owned by another user", status_code=403)
        return entry

    def get_artifact(self, run_id: str, artifact_id: str, principal: Principal) -> ArtifactRecord:
        validate_safe_id(artifact_id, "artifact_id")
        entry = self.authorize_run(run_id, principal)
        for rec in entry.artifacts.values():
            if rec.artifact_id == artifact_id:
                return rec
        raise AuthError("Artifact not found", status_code=404)

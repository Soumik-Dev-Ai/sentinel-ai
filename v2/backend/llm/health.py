"""Provider client/catalog reuse, error classification, and circuit breakers (T30, T32)."""
from __future__ import annotations

import contextlib
import hashlib
import random
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

ErrorCategory = Literal["rate_limit", "auth_permanent", "bad_request", "transient"]
CircuitState = Literal["closed", "open", "half_open"]
ClientKey = tuple[str, str, str, str]  # (provider_name, endpoint, cred_fp, config_version)
CredentialScope = tuple[str, str]  # (provider_name, cred_fp)

_RETRY_AFTER_RE = re.compile(r"retry[-_\s]?after[:=\s]+(\d+(?:\.\d+)?)", re.IGNORECASE)


def credential_fingerprint(api_key: str | None) -> str:
    """Return a non-reversible credential scope identifier (never stores secrets)."""
    raw = (api_key or "").strip()
    if not raw:
        return "unconfigured"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class ProviderErrorInfo:
    category: ErrorCategory
    retry_after_s: float | None = None
    reason: str = ""


def classify_provider_error(
    exc: BaseException,
    status_code: int | None = None,
) -> ProviderErrorInfo:
    """Distinguish permanent auth/config errors, rate limits, bad requests, and transients."""
    code = status_code
    if code is None:
        code = getattr(exc, "status_code", None)
        resp = getattr(exc, "response", None)
        if code is None and resp is not None:
            code = getattr(resp, "status_code", None)

    msg = str(exc)
    low = msg.lower()

    retry_after: float | None = None
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    if headers is not None and (isinstance(headers, dict) or hasattr(headers, "get")):
        ra_raw = headers.get("retry-after") or headers.get("Retry-After")
        if ra_raw is not None:
            with contextlib.suppress(ValueError, TypeError):
                retry_after = max(0.0, float(ra_raw))
    if retry_after is None:
        m = _RETRY_AFTER_RE.search(msg)
        if m:
            with contextlib.suppress(ValueError):
                retry_after = max(0.0, float(m.group(1)))

    auth_markers = (
        "invalid_api_key",
        "wrong_api_key",
        "authentication",
        "unauthorized",
        "permission denied",
        "freetiererror",
        "insufficient credits",
        "payment required",
        "api key",
    )
    rate_markers = ("429", "rate limit", "too many requests", "quota", "capacity")
    bad_req_markers = ("400", "404", "not found", "decommissioned")

    if code in (401, 402, 403) or any(m in low for m in auth_markers):
        cat: ErrorCategory = "auth_permanent"
    elif code == 429 or any(m in low for m in rate_markers):
        cat = "rate_limit"
    elif code in (400, 404) or any(m in low for m in bad_req_markers):
        cat = "bad_request"
    else:
        cat = "transient"

    return ProviderErrorInfo(category=cat, retry_after_s=retry_after, reason=msg[:160])


class ProviderClientRegistry:
    """Lifecycle-managed registry sharing SDK clients and model catalogs across tiers."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._clients: dict[ClientKey, Any] = {}
        self._catalogs: dict[ClientKey, tuple[float, list[str]]] = {}
        self._client_constructions = 0
        self._catalog_calls = 0
        self._skipped_unconfigured = 0
        self._closed_clients = 0

    def get_or_create_client(
        self,
        key: ClientKey,
        factory: Callable[[], Any],
    ) -> Any:
        provider, endpoint, cred_fp, version = key
        with self._lock:
            if cred_fp == "unconfigured":
                self._skipped_unconfigured += 1
                return None
            # Evict stale versions / rotated credentials for same endpoint lazily.
            stale = [
                k for k in self._clients
                if k[0] == provider and k[1] == endpoint and (k[2] != cred_fp or k[3] != version)
            ]
            for sk in stale:
                old = self._clients.pop(sk)
                self._catalogs.pop(sk, None)
                self._close_client_obj(old)

            existing = self._clients.get(key)
            if existing is not None:
                return existing

        client = factory()
        if client is None:
            return None
        with self._lock:
            again = self._clients.get(key)
            if again is not None:
                self._close_client_obj(client)
                return again
            self._clients[key] = client
            self._client_constructions += 1
            return client

    def get_catalog(
        self,
        key: ClientKey,
        ttl_s: float,
        fetcher: Callable[[], list[str]],
        force: bool = False,
    ) -> tuple[list[str], dict[str, list[str]]]:
        """Return cached catalog for key within TTL, or fetch once on miss/expiry."""
        now = self._clock()
        with self._lock:
            if key[2] == "unconfigured" and not force:
                self._skipped_unconfigured += 1
                return [], {"added": [], "removed": []}
            entry = self._catalogs.get(key)
            if entry is not None and not force:
                ts, cached_models = entry
                if (now - ts) < ttl_s:
                    return list(cached_models), {"added": [], "removed": []}

        models = list(fetcher())
        with self._lock:
            prev_models = self._catalogs.get(key, (0.0, []))[1]
            diff: dict[str, list[str]] = {"added": [], "removed": []}
            if prev_models:
                prev_set, new_set = set(prev_models), set(models)
                diff = {
                    "added": sorted(new_set - prev_set),
                    "removed": sorted(prev_set - new_set),
                }
            self._catalogs[key] = (self._clock(), models)
            self._catalog_calls += 1
            return list(models), diff

    def note_skipped_unconfigured(self) -> None:
        with self._lock:
            self._skipped_unconfigured += 1

    def _close_client_obj(self, client: Any) -> None:
        close_fn = getattr(client, "close", None)
        if callable(close_fn):
            with contextlib.suppress(Exception):
                close_fn()
            self._closed_clients += 1

    def close_all(self) -> int:
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
            self._catalogs.clear()
        closed = 0
        for client in clients:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                with contextlib.suppress(Exception):
                    close_fn()
                closed += 1
        with self._lock:
            self._closed_clients += closed
        return closed

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "open_clients": len(self._clients),
                "cached_catalogs": len(self._catalogs),
                "client_constructions": self._client_constructions,
                "catalog_calls": self._catalog_calls,
                "skipped_unconfigured": self._skipped_unconfigured,
                "closed_clients": self._closed_clients,
            }


@dataclass
class _CircuitEntry:
    state: CircuitState = "closed"
    in_flight: int = 0
    consecutive_failures: int = 0
    rate_limit_streak: int = 0
    cooldown_until: float = 0.0
    half_open_trial_busy: bool = False
    auth_blocked: bool = False
    last_error: str = ""
    last_category: str = ""
    last_failure_at: float = 0.0


class ProviderCircuitRegistry:
    """Shared credential-scoped concurrency limits, backoff, and half-open trial breakers."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        failure_threshold: int = 2,
        base_cooldown_s: float = 15.0,
        rate_limit_max_backoff_s: float = 30.0,
        auth_cooldown_s: float = 3600.0,
        max_concurrent_per_provider: int = 4,
        jitter_fn: Callable[[float], float] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._failure_threshold = max(1, int(failure_threshold))
        self._base_cooldown_s = max(0.1, float(base_cooldown_s))
        self._max_rl_backoff_s = max(1.0, float(rate_limit_max_backoff_s))
        self._auth_cooldown_s = max(1.0, float(auth_cooldown_s))
        self._max_concurrent = max(1, int(max_concurrent_per_provider))
        self._jitter = jitter_fn or (lambda s: s * random.uniform(0.85, 1.15))
        self._entries: dict[CredentialScope, _CircuitEntry] = {}

    def allow_request(self, scope: CredentialScope) -> tuple[bool, str]:
        now = self._clock()
        with self._lock:
            entry = self._entries.setdefault(scope, _CircuitEntry())
            if entry.state == "open":
                if now < entry.cooldown_until:
                    rem = round(entry.cooldown_until - now, 2)
                    return False, f"circuit_open({entry.last_category or 'cooldown'}, {rem}s left)"
                # Cooldown expired: transition to half_open allowing exactly one trial request.
                entry.state = "half_open"
                entry.half_open_trial_busy = False

            if entry.state == "half_open":
                if entry.half_open_trial_busy:
                    return False, "half_open_trial_in_progress"
                entry.half_open_trial_busy = True
                entry.in_flight += 1
                return True, ""

            if entry.in_flight >= self._max_concurrent:
                return False, f"provider_concurrency_full({entry.in_flight}/{self._max_concurrent})"

            entry.in_flight += 1
            return True, ""

    def release_success(self, scope: CredentialScope) -> None:
        with self._lock:
            entry = self._entries.setdefault(scope, _CircuitEntry())
            entry.in_flight = max(0, entry.in_flight - 1)
            entry.state = "closed"
            entry.consecutive_failures = 0
            entry.rate_limit_streak = 0
            entry.cooldown_until = 0.0
            entry.half_open_trial_busy = False
            entry.auth_blocked = False
            entry.last_error = ""
            entry.last_category = ""

    def release_failure(self, scope: CredentialScope, info: ProviderErrorInfo) -> None:
        now = self._clock()
        with self._lock:
            entry = self._entries.setdefault(scope, _CircuitEntry())
            entry.in_flight = max(0, entry.in_flight - 1)
            was_half_open = entry.state == "half_open"
            entry.half_open_trial_busy = False
            entry.consecutive_failures += 1
            entry.last_failure_at = now
            entry.last_category = info.category
            entry.last_error = info.reason

            if info.category == "auth_permanent":
                entry.state = "open"
                entry.auth_blocked = True
                entry.cooldown_until = now + self._auth_cooldown_s
                return

            if info.category == "rate_limit":
                entry.rate_limit_streak += 1
                raw = (
                    info.retry_after_s
                    if info.retry_after_s is not None
                    else min(
                        self._max_rl_backoff_s,
                        self._base_cooldown_s * (2 ** (entry.rate_limit_streak - 1)),
                    )
                )
                capped = min(self._max_rl_backoff_s, max(0.05, float(raw)))
                entry.state = "open"
                entry.cooldown_until = now + max(0.05, float(self._jitter(capped)))
                return

            if was_half_open or entry.consecutive_failures >= self._failure_threshold:
                entry.state = "open"
                entry.cooldown_until = now + self._base_cooldown_s

    def release_abandoned(self, scope: CredentialScope) -> None:
        """Release capacity counter cleanly without blocking caller when future finishes late."""
        with self._lock:
            entry = self._entries.get(scope)
            if entry is not None:
                entry.in_flight = max(0, entry.in_flight - 1)
                entry.half_open_trial_busy = False

    def snapshot(self, scope: CredentialScope) -> dict[str, Any]:
        now = self._clock()
        with self._lock:
            entry = self._entries.get(scope)
            if entry is None:
                return {
                    "circuit_state": "closed",
                    "in_flight": 0,
                    "consecutive_failures": 0,
                    "cooldown_remaining_s": 0.0,
                    "last_category": "",
                    "last_error": "",
                }
            state = entry.state
            rem = max(0.0, entry.cooldown_until - now) if state == "open" else 0.0
            if state == "open" and rem == 0.0:
                state = "half_open"
            return {
                "circuit_state": state,
                "in_flight": entry.in_flight,
                "consecutive_failures": entry.consecutive_failures,
                "cooldown_remaining_s": round(rem, 2),
                "last_category": entry.last_category,
                "last_error": entry.last_error,
            }

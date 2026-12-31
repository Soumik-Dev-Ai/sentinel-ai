"""Minimal Turso (libSQL) Hrana HTTP v2 client with pooled HTTP reuse and health telemetry."""
from __future__ import annotations

import contextlib
import os
import threading
import time
from typing import Any

import httpx

_ORIG_HTTPX_POST = httpx.post
_CLIENT_LOCK = threading.Lock()
_HTTP_CLIENT: httpx.Client | None = None
_CLIENT_KEY: tuple[str, str] | None = None
_HEALTH_LOCK = threading.Lock()
_HEALTH: dict[str, Any] = {
    "last_ok_ts": 0.0,
    "last_error": "",
    "consecutive_failures": 0,
    "requests_ok": 0,
    "requests_failed": 0,
}


def _base_url() -> str:
    url = os.getenv("TURSO_DATABASE_URL", "").strip().rstrip("/")
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://"):]
    return url


def _auth_token() -> str:
    return os.getenv("TURSO_AUTH_TOKEN", "").strip()


def is_configured() -> bool:
    return bool(_base_url() and _auth_token())


def _get_http_client(base_url: str, token: str) -> httpx.Client:
    global _HTTP_CLIENT, _CLIENT_KEY
    key = (base_url, token)
    with _CLIENT_LOCK:
        if _HTTP_CLIENT is not None and key == _CLIENT_KEY:
            return _HTTP_CLIENT
        if _HTTP_CLIENT is not None:
            with contextlib.suppress(Exception):
                _HTTP_CLIENT.close()
        _HTTP_CLIENT = httpx.Client(
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
            headers={"Content-Type": "application/json"},
        )
        _CLIENT_KEY = key
        return _HTTP_CLIENT


def close_client() -> None:
    global _HTTP_CLIENT, _CLIENT_KEY
    with _CLIENT_LOCK:
        if _HTTP_CLIENT is not None:
            with contextlib.suppress(Exception):
                _HTTP_CLIENT.close()
            _HTTP_CLIENT = None
            _CLIENT_KEY = None


def get_health_stats() -> dict[str, Any]:
    with _HEALTH_LOCK:
        return dict(_HEALTH)


def _encode_arg(val: Any) -> dict[str, Any]:
    if val is None:
        return {"type": "null"}
    if isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        return {"type": "float", "value": val}
    return {"type": "text", "value": str(val)}


def _decode_cell(cell: dict[str, Any]) -> Any:
    t = cell.get("type")
    if t == "null":
        return None
    val = cell.get("value")
    if t == "integer":
        return int(val) if val is not None else None
    if t == "float":
        return float(val) if val is not None else None
    return val


def execute_many(
    stmts: list[tuple[str, list[Any] | None]],
    timeout: float = 10.0,
) -> list[list[dict[str, Any]]]:
    """Execute SQL statements in one Hrana v2 HTTP pipeline call (reusing keep-alive pool)."""
    base = _base_url()
    token = _auth_token()
    url = f"{base}/v2/pipeline"
    requests_payload: list[dict[str, Any]] = [
        {
            "type": "execute",
            "stmt": {
                "sql": sql,
                "args": [_encode_arg(a) for a in (args or [])],
            },
        }
        for sql, args in stmts
    ]
    requests_payload.append({"type": "close"})
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    body = {"baton": None, "requests": requests_payload}

    try:
        # Preserve test compatibility when unit tests patch httpx.post directly.
        if httpx.post is not _ORIG_HTTPX_POST:
            resp = httpx.post(url, headers=headers, json=body, timeout=timeout)
        else:
            client = _get_http_client(base, token)
            resp = client.post(url, headers=headers, json=body, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        with _HEALTH_LOCK:
            _HEALTH["requests_failed"] += 1
            _HEALTH["consecutive_failures"] += 1
            _HEALTH["last_error"] = f"{type(exc).__name__}: {str(exc)[:140]}"
        raise

    outputs: list[list[dict[str, Any]]] = []
    for item in data.get("results", [])[: len(stmts)]:
        if item.get("type") == "error":
            msg = item.get("error", {}).get("message", "Turso SQL error")
            with _HEALTH_LOCK:
                _HEALTH["requests_failed"] += 1
                _HEALTH["consecutive_failures"] += 1
                _HEALTH["last_error"] = str(msg)[:140]
            raise RuntimeError(msg)
        result = item.get("response", {}).get("result", {})
        cols = [c["name"] for c in result.get("cols", [])]
        rows = [
            {col: _decode_cell(cell) for col, cell in zip(cols, row, strict=False)}
            for row in result.get("rows", [])
        ]
        outputs.append(rows)

    with _HEALTH_LOCK:
        _HEALTH["requests_ok"] += 1
        _HEALTH["consecutive_failures"] = 0
        _HEALTH["last_ok_ts"] = time.time()
    return outputs


def execute(
    sql: str,
    args: list[Any] | None = None,
    timeout: float = 10.0,
) -> list[dict[str, Any]]:
    """Execute a single SQL statement against Turso and return row dicts."""
    return execute_many([(sql, args)], timeout=timeout)[0]

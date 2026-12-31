"""Tests for the FastAPI REST and WebSocket endpoints using TestClient (T56)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from backend.server import server as srv


def test_ws_validation_errors_and_ping_pong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise /ws/run invalid JSON, empty goal, and REST endpoints without sleeping."""
    monkeypatch.setattr(srv, "EVAL_DIR", tmp_path / "eval_reports")
    client = TestClient(srv.app)

    # REST health, metrics, alerts, history, evaluations
    assert client.get("/health").json()["status"] == "ok"
    assert "counters" in client.get("/api/metrics").json()
    assert isinstance(client.get("/api/alerts").json(), list)
    assert isinstance(client.get("/api/history").json(), list)
    assert client.get("/api/evaluations").json() == []
    assert client.get("/api/evaluations/..invalid!").status_code == 400
    assert client.get("/api/evaluations/missing_run_1").json()["error"] == "Not found"
    assert client.get("/api/runs/missing_run_1").status_code == 404
    assert client.get("/api/providers/health").status_code == 200

    # WS invalid JSON
    with client.websocket_connect("/ws/run") as ws:
        ws.send_text("{not valid json")
        ev = ws.receive_json()
        assert ev["type"] == "error"
        assert "Invalid JSON" in ev["message"]

    # WS non-object JSON
    with client.websocket_connect("/ws/run") as ws:
        ws.send_text("[1, 2, 3]")
        ev2 = ws.receive_json()
        assert ev2["type"] == "error"

    # WS missing goal
    with client.websocket_connect("/ws/run") as ws:
        ws.send_json({"type": "start", "goal": "   "})
        ev3 = ws.receive_json()
        assert ev3["type"] == "error"
        assert "Goal is required" in ev3["message"]


def test_ws_timeout_when_client_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise initial WebSocket receive TimeoutError path immediately without sleeping."""
    import asyncio

    async def _instant_timeout(coro: Any, *args: Any, **kwargs: Any) -> str:
        coro.close()
        raise TimeoutError()

    monkeypatch.setattr(asyncio, "wait_for", _instant_timeout)
    client = TestClient(srv.app)
    with client.websocket_connect("/ws/run") as ws:
        ev = ws.receive_json()
        assert ev["type"] == "error"
        assert "Timeout" in ev["message"]

import os
import tempfile
from pathlib import Path
from typing import Any

import pytest

from backend.llm.contracts import Provider, Reply

# Establish isolation before importing application configuration.
_ISOLATION = tempfile.TemporaryDirectory(prefix="sentinel_tests_")
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["HOME"] = _ISOLATION.name
os.environ["USERPROFILE"] = _ISOLATION.name
for _key in list(os.environ):
    if _key.endswith(("_API_KEY", "_AUTH_TOKEN")) or _key == "TURSO_DATABASE_URL":
        os.environ.pop(_key, None)


@pytest.fixture(autouse=True)
def deny_external_network(monkeypatch):
    import socket

    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def guarded(original):
        def connect(sock, address):
            if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
                return original(sock, address)
            raise RuntimeError("External network disabled in offline tests")

        return connect

    monkeypatch.setattr(socket.socket, "connect", guarded(original_connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guarded(original_connect_ex))
    original_resolve = socket.getaddrinfo

    def resolve(host, *args, **kwargs):
        if host not in ("localhost", "127.0.0.1", "::1", None):
            raise RuntimeError("External DNS disabled in offline tests")
        return original_resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


os.environ["ANSI_COLORS_DISABLE"] = "1"


class MockProvider(Provider):
    def __init__(self, replies: list[dict[str, Any]]):
        self._replies = replies
        self._idx = 0
        self.calls: list[dict[str, Any]] = []

    @property
    def name(self) -> str:
        return "mock"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        stream_callback: Any = None,
    ) -> Reply:
        self.calls.append({"messages": messages, "tools": tools, "schema": response_schema})
        if self._idx >= len(self._replies):
            raise IndexError(f"No more mock replies at index {self._idx}")
        raw = self._replies[self._idx]
        self._idx += 1
        return Reply(
            thought=raw["thought"],
            action=raw.get("action"),
            finish_reason=raw.get("finish_reason", "stop"),
            usage=raw.get("usage", {}),
        )

    def set_replies(self, replies: list[dict[str, Any]]) -> None:
        self._replies = replies
        self._idx = 0


@pytest.fixture
def tmp_workspace() -> Path:
    with tempfile.TemporaryDirectory(prefix="sca_") as td:
        yield Path(td)


@pytest.fixture
def mock_provider() -> MockProvider:
    return MockProvider([])


def pytest_sessionfinish(session, exitstatus) -> None:
    from backend.memory.vector_store import _close_all_open_stores

    _close_all_open_stores()

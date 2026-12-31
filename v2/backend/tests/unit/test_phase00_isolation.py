import os
import socket

import pytest

from backend.tools.test_run import RunTestsTool


def test_external_network_is_denied():
    with pytest.raises(RuntimeError, match="External DNS"):
        socket.getaddrinfo("example.com", 443)
    with socket.socket() as client, pytest.raises(RuntimeError, match="External network"):
        client.connect(("192.0.2.1", 443))


def test_profile_has_no_credentials():
    assert os.environ["PYTHON_DOTENV_DISABLED"] == "1"
    assert "sentinel_tests_" in os.environ["USERPROFILE"]
    assert not any(k.endswith(("_API_KEY", "_AUTH_TOKEN")) for k in os.environ)


def test_parent_path_cannot_launch_pytest(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("subprocess must not start for an outside path")

    monkeypatch.setattr("subprocess.run", unexpected)
    result = RunTestsTool(tmp_path).invoke({"path": "../"})
    assert result["ok"] is False


def test_internal_absolute_path_is_supported(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    monkeypatch.setattr("subprocess.run", lambda *a, **k: CompletedProcess(a, 0, "1 passed", ""))
    result = RunTestsTool(tmp_path).invoke({"path": str(tmp_path / "test_example.py")})
    assert result["result"]["tests_passed"] is True

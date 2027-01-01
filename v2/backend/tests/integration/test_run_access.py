"""Integration tests for T18: auth, origins, quotas, run/artifact ownership, and redaction."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.execution.workspace import ArtifactRecord
from backend.server import server as srv
from backend.server.access import AccessController, QuotaConfig, mint_signed_token, redact_text


def _setup_secure_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, dict[str, str]]:
    secret = "phase02-test-hmac-secret-123456"
    access = AccessController(
        require_auth=True,
        signing_secret=secret,
        allowed_origins=["http://localhost:5173"],
        quotas=QuotaConfig(max_active_runs_per_user=1, max_requests_per_window=40),
    )
    monkeypatch.setattr(srv, "_access", lambda: access)
    monkeypatch.setattr(srv, "EVAL_DIR", tmp_path / "eval_runs")
    monkeypatch.setattr(srv, "EVAL_STATE_FILE", tmp_path / "eval_runs" / "eval_state.json")
    (tmp_path / "eval_runs").mkdir(parents=True, exist_ok=True)

    tokens = {
        "alice": mint_signed_token("alice", secret, role="user", ttl_seconds=3600),
        "bob": mint_signed_token("bob", secret, role="user", ttl_seconds=3600),
        "admin": mint_signed_token("admin", secret, role="admin", ttl_seconds=3600),
        "expired": mint_signed_token("alice", secret, role="user", ttl_seconds=-10),
    }
    return TestClient(srv.app), tokens


def test_websocket_artifact_history_is_public_and_download_is_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise real persistence serialization and the terminal WebSocket frame."""
    client, tokens = _setup_secure_app(tmp_path, monkeypatch)
    private = tmp_path / "private-storage.txt"
    private.write_bytes(b"42")
    digest = hashlib.sha256(b"42").hexdigest()
    record = ArtifactRecord("sum42", "sum.txt", 2, digest, private)
    previous = ArtifactRecord("earlier", "old.txt", 2, digest, private)
    meta = {"artifact_id": "sum42", "path": "sum.txt", "byte_count": 2, "sha256": digest}
    outcome = {"artifact_records": {"sum.txt": record}, "artifacts": {"sum.txt": meta}}
    steps = [{"resolved": True, "outcome": outcome}]

    def scripted_run(self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        old = {"outcome": {"artifact_records": {"old.txt": previous}}}
        self._attempt_history = [
            {"attempt": 1, "stage": "coder"},
            {"attempt": 1, "stage": "executor", "execution": old["outcome"]},
            {
                "attempt": 2, "path_id": "P2", "subtask_id": "S1",
                "stage": "coder", "execution": outcome,
            },
        ]
        self._path_history = [
            {"path_id": "P1", "subtasks": [old]},
            {"path_id": "P2", "subtasks": steps},
        ]
        return {"success": True, "subtasks": steps, "output_artifacts": {"sum.txt": meta}}

    monkeypatch.setattr(srv.MultiAgentPipeline, "_run", scripted_run)
    monkeypatch.setattr(srv.db_store, "_DB_PATH", tmp_path / "history.db")
    monkeypatch.setattr(srv.db_store, "_ensure_turso", lambda: False)
    alice = {"Authorization": f"Bearer {tokens['alice']}"}
    bob = {"Authorization": f"Bearer {tokens['bob']}"}
    with client.websocket_connect("/ws/run", headers=alice) as ws:
        ws.send_json({"type": "start", "mode": "multi", "goal": "sum"})
        while True:
            event = ws.receive_json()
            assert event["type"] not in {"storage_error", "error"}
            if event["type"] == "completed":
                break
    saved = srv.db_store.get_run(event["run_id"], owner_id="alice")
    assert saved is not None
    result = event["result"]
    assert result["status"] == "succeeded"
    attempts = result["attempt_history"]
    assert json.loads(saved["metadata"])["result"]["attempt_history"] == attempts
    assert "execution" not in attempts[0]
    assert attempts[1]["execution"] == {}
    assert attempts[2]["execution"] == {"artifacts": {"sum.txt": meta}}
    assert result["path_history"][1]["subtasks"] == result["subtasks"]
    assert result["output_artifacts"]["sum.txt"] == meta
    assert outcome["artifact_records"]["sum.txt"] is record
    base = f"/api/runs/{event['run_id']}"
    detail = client.get(base, headers=alice)
    assert detail.json()["artifacts"] == [meta]
    for data in (saved["metadata"], json.dumps(event), detail.text):
        assert "artifact_records" not in data and "storage_path" not in data
        assert private.name not in data
    url = f"{base}/artifacts/sum42"
    assert client.get(url, headers=alice).content == b"42"
    assert client.get(url, headers=bob).status_code == 403


def test_http_auth_ownership_artifacts_escalation_cancel_and_eval_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, tokens = _setup_secure_app(tmp_path, monkeypatch)
    access = srv._access()

    # Unauthenticated & expired requests denied.
    assert client.get("/api/history").status_code == 401
    assert (
        client.get(
            "/api/history", headers={"Authorization": f"Bearer {tokens['expired']}"}
        ).status_code
        == 401
    )
    assert (
        client.get("/api/history", headers={"Authorization": "Bearer garbage"}).status_code == 401
    )

    # Disallowed Origin rejected cleanly.
    assert (
        client.get(
            "/api/history",
            headers={
                "Authorization": f"Bearer {tokens['alice']}",
                "Origin": "https://evil.example.com",
            },
        ).status_code
        == 403
    )

    # Non-admin denied active provider probes.
    assert (
        client.get(
            "/api/providers/health?active=true",
            headers={"Authorization": f"Bearer {tokens['alice']}"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/api/providers/health?active=false",
            headers={"Authorization": f"Bearer {tokens['alice']}"},
        ).status_code
        == 200
    )

    # Register Alice's run with artifact, escalation manager, and cancel hook.
    art_path = tmp_path / "artifact_out.txt"
    art_path.write_bytes(b"SECRET_ALICE_ARTIFACT")
    art_rec = ArtifactRecord(
        artifact_id="art123abc456def",
        path="out/result.txt",
        byte_count=len(b"SECRET_ALICE_ARTIFACT"),
        sha256="a" * 64,
        storage_path=art_path,
    )

    answered: list[tuple[str, str]] = []
    cancelled: list[bool] = []

    class _FakeEscalation:
        def answer(self, esc_id: str, ans: str) -> bool:
            answered.append((esc_id, ans))
            return True

    access.register_run(
        "run-alice-1",
        owner_id="alice",
        cancel_fn=lambda: cancelled.append(True),
        escalation_manager=_FakeEscalation(),
    )
    access.update_run(
        "run-alice-1",
        status="succeeded",
        result={"run_id": "run-alice-1", "status": "succeeded"},
        artifacts={"out/result.txt": art_rec},
    )

    # Cross-user access denied (403) across details, artifacts, escalation, cancel.
    bob_h = {"Authorization": f"Bearer {tokens['bob']}"}
    alice_h = {"Authorization": f"Bearer {tokens['alice']}"}
    admin_h = {"Authorization": f"Bearer {tokens['admin']}"}

    assert client.get("/api/runs/run-alice-1", headers=bob_h).status_code == 403
    assert (
        client.get(
            f"/api/runs/run-alice-1/artifacts/{art_rec.artifact_id}", headers=bob_h
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/runs/run-alice-1/escalation",
            headers=bob_h,
            json={"escalation_id": "esc-1", "answer": "hijack"},
        ).status_code
        == 403
    )
    assert client.post("/api/runs/run-alice-1/cancel", headers=bob_h).status_code == 403

    # Owner and admin authorized; opaque artifact download returns bytes + nosniff.
    r_details = client.get("/api/runs/run-alice-1", headers=alice_h)
    assert r_details.status_code == 200
    assert r_details.json()["owner_id"] == "alice"
    assert client.get("/api/runs/run-alice-1", headers=admin_h).status_code == 200

    r_art = client.get(f"/api/runs/run-alice-1/artifacts/{art_rec.artifact_id}", headers=alice_h)
    assert r_art.status_code == 200
    assert r_art.content == b"SECRET_ALICE_ARTIFACT"
    assert r_art.headers.get("x-content-type-options") == "nosniff"

    r_esc = client.post(
        "/api/runs/run-alice-1/escalation",
        headers=alice_h,
        json={"escalation_id": "esc-1", "answer": "proceed"},
    )
    assert r_esc.status_code == 200 and r_esc.json()["accepted"] is True
    assert answered == [("esc-1", "proceed")]

    r_can = client.post("/api/runs/run-alice-1/cancel", headers=alice_h)
    assert r_can.status_code == 200 and cancelled == [True]

    # Traversal / unknown run IDs rejected safely.
    assert client.get("/api/runs/nonexistent-run", headers=alice_h).status_code == 404
    assert (
        client.post(
            "/api/evaluations/run",
            headers=alice_h,
            json={"custom_goals": [{"id": "../evil", "spec": "x"}]},
        ).status_code
        == 400
    )

    # /api/history owner filtering via patched db.store functions.
    import backend.db.store as store_mod

    fake_rows = [
        {"run_id": "r-a", "owner_id": "alice", "goal": "alice-goal", "success": True},
        {"run_id": "r-b", "owner_id": "bob", "goal": "bob-goal", "success": True},
    ]
    monkeypatch.setattr(
        store_mod,
        "list_runs",
        lambda limit=20, offset=0, owner_id=None: [
            r for r in fake_rows if owner_id is None or r["owner_id"] == owner_id
        ],
    )
    alice_hist = client.get("/api/history", headers=alice_h).json()
    assert [r["run_id"] for r in alice_hist] == ["r-a"]
    bob_hist = client.get("/api/history", headers=bob_h).json()
    assert [r["run_id"] for r in bob_hist] == ["r-b"]
    admin_hist = client.get("/api/history", headers=admin_h).json()
    assert [r["run_id"] for r in admin_hist] == ["r-a", "r-b"]

    # Evaluation run report isolation.
    alice_eval_dir = tmp_path / "eval_runs" / "eval_alice"
    alice_eval_dir.mkdir(parents=True)
    (alice_eval_dir / "summary.json").write_text(
        '{"run_name": "eval_alice", "owner_id": "alice", "timestamp": 100}',
        encoding="utf-8",
    )
    assert [
        r["run_name"] for r in client.get("/api/evaluations", headers=alice_h).json()
    ] == ["eval_alice"]
    assert client.get("/api/evaluations", headers=bob_h).json() == []
    assert client.get("/api/evaluations/eval_alice", headers=bob_h).status_code == 403
    assert client.get("/api/evaluations/eval_alice", headers=alice_h).status_code == 200


def test_websocket_auth_origin_size_quota_and_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, tokens = _setup_secure_app(tmp_path, monkeypatch)
    access = srv._access()

    # Unauthenticated WS rejected cleanly with 4401.
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/run"):
        pass

    # Disallowed WS origin rejected cleanly.
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(
            f"/ws/run?token={tokens['alice']}",
            headers={"Origin": "https://attacker.invalid"},
        ),
    ):
        pass

    # Active-run quota exhaustion blocks Alice's second concurrent run BEFORE workspace creation.
    access.reserve_active_run("alice")
    try:
        with client.websocket_connect(
            f"/ws/run?token={tokens['alice']}",
            headers={"Origin": "http://localhost:5173"},
        ) as ws:
            ws.send_json({"type": "start", "goal": "hello", "mode": "multi"})
            msg: dict[str, Any] = ws.receive_json()
            assert msg["type"] == "error"
            assert "quota" in msg["message"].lower()
    finally:
        access.release_active_run("alice")

    # Oversized goal rejected cleanly.
    with client.websocket_connect(
        f"/ws/run?token={tokens['alice']}",
        headers={"Origin": "http://localhost:5173"},
    ) as ws:
        ws.send_json({"type": "start", "goal": "x" * 20_000, "mode": "multi"})
        err_msg = ws.receive_json()
        assert err_msg["type"] == "error"
        assert "exceeds" in err_msg["message"].lower()

    # Secret and traceback redaction check.
    raw = (
        "Failed with Authorization Bearer abcdef123456 and api_key=sk-proj-secret123456 "
        "in C:\\Users\\admin\\secrets\\app.py\n"
        "Traceback (most recent call last):\n  File \"x.py\", line 1\nRuntimeError: boom"
    )
    red = redact_text(raw)
    assert "abcdef123456" not in red
    assert "sk-proj-secret123456" not in red
    assert "C:\\Users\\admin" not in red
    assert "Traceback (most recent call last)" not in red

"""Integration & unit tests for Phase 10 (T56-T61: coverage, Docker/env, ops, recovery)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from backend.db import store as db_store
from backend.db.migrate_memory import create_backup, restore_backup
from backend.db.store import StorageWriteError
from backend.llm.cohere_provider import CohereProvider
from backend.llm.gemini_provider import GeminiProvider
from backend.llm.local_provider import LocalOllamaProvider
from backend.llm.together_provider import TogetherProvider
from backend.memory.vector_store import VectorStore
from backend.orchestrator.coder import Coder
from backend.server import server as srv
from backend.telemetry.tracing import OperationalTelemetry, agent_span

V2_ROOT = Path(__file__).resolve().parents[3]
REPO_ROOT = V2_ROOT.parent


def test_packaging_docker_env_and_hygiene_contracts() -> None:
    """T57, T58, T59: Validate Dockerfiles, .env.example, README, and non-test root main.py."""
    dockerfile = (V2_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "npm ci" in dockerfile
    assert "npm run build" in dockerfile
    assert "USER appuser" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "PORT" in dockerfile
    assert "REQUIREMENTS" not in dockerfile

    worker = (V2_ROOT / "Dockerfile.worker").read_text(encoding="utf-8")
    assert "USER 65534:65534" in worker
    assert "gcc" in worker and "golang-go" in worker and "rustup" in worker
    assert "uvicorn" not in worker

    dockerignore = (V2_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert ".env" in dockerignore
    assert "*.db" in dockerignore

    env_ex = (V2_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "gsk-placeholder" in env_ex
    assert "eyJhbGciOi" not in env_ex  # Never ship live JWT/DB tokens
    assert "PORT=8000" in env_ex

    root_main = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
    assert "def test_" not in root_main

    for readme_path in (REPO_ROOT / "README.md", V2_ROOT / "README.md"):
        txt = readme_path.read_text(encoding="utf-8")
        assert "localhost:9000" not in txt
        assert "8000" in txt
        assert "app.py" in txt


def test_operational_telemetry_redaction_alerts_and_exporter_resilience(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T60: Trigger all 5 alert families, verify prompt redaction, survive exporter failure."""
    tel = OperationalTelemetry()
    delivered: list[dict[str, Any]] = []

    def _bad_sink(rec: dict[str, Any]) -> None:
        raise RuntimeError("exporter down")

    tel.register_sink(delivered.append)
    tel.register_sink(_bad_sink)

    with agent_span(
        "coder",
        subtask_id="S1",
        run_id="run-ops-1",
        prompt="SENSITIVE_PROMPT_TEXT",
        goal="SENSITIVE_GOAL_TEXT",
        stage="generation",
    ) as span:
        attrs = getattr(span, "attributes", {}) or {}
        assert "prompt" not in attrs
        assert "goal" not in attrs

    tel.set_queue_state(queue_depth=20, active_jobs=4, high_watermark=16)
    tel.record_stage_latency("generation", 42.5)
    tel.record_first_token(12.0)
    tel.record_run_outcome(
        run_id="run-ops-1",
        status="failed",
        verification="failed",
        cost_usd=0.02,
        has_unknown_cost=True,
        retries=1,
    )
    tel.emit_alert("spend_rejection", run_id="run-ops-1", detail="Budget exhausted")
    tel.emit_alert(
        "storage_failure",
        run_id="run-ops-1",
        detail="Disk write failed gsk_abcdef1234567890abcdef1234",
    )
    tel.emit_alert("provider_degraded", run_id="run-ops-1", detail="Groq 429 cooldown")

    snap = tel.snapshot()
    assert snap["queue_depth"] == 20
    assert snap["stage_latency_avg_ms"]["generation"] == 42.5
    assert snap["first_token_avg_ms"] == 12.0
    assert snap["counters"]["unknown_cost_runs"] == 1
    assert snap["counters"]["verification_failures"] == 1
    assert snap["counters"]["spend_rejections"] == 1
    assert snap["counters"]["storage_failures"] == 1
    assert snap["counters"]["provider_degraded"] == 1
    assert snap["counters"]["exporter_errors"] >= 5

    families = {a["family"] for a in snap["recent_alerts"]}
    assert {
        "queue_pressure",
        "spend_rejection",
        "storage_failure",
        "provider_degraded",
        "verification_regression",
    } <= families
    # Secret key redacted in alert detail
    assert "gsk_abcdef1234567890abcdef1234" not in json.dumps(snap)

    monkeypatch.setattr("backend.server.server.get_operational_telemetry", lambda: tel)
    client = TestClient(srv.app)
    assert client.get("/api/metrics").json()["counters"]["spend_rejections"] == 1
    assert len(client.get("/api/alerts").json()) >= 5


def test_release_recovery_rehearsal_store_and_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T61: Rehearse interrupted job cleanup, storage restore, and owner-scoped history."""
    db_file = tmp_path / "sentinel.db"
    monkeypatch.setattr(db_store, "_DB_PATH", db_file)

    # Seed interrupted eval job -> recover cleanly so claim_eval_job succeeds
    db_store.claim_eval_job("stale-job-1", owner_id="alice", total=2)
    recovered = db_store.recover_interrupted_eval_jobs()
    assert recovered == 1
    new_job = db_store.claim_eval_job("fresh-job-2", owner_id="alice", total=3)
    assert new_job["running"] is True
    db_store.update_eval_job("fresh-job-2", status="completed", progress=3, total=3)
    with pytest.raises(StorageWriteError):
        db_store.update_eval_job("fresh-job-2", expected_revision=999, progress=1)
    job_row = db_store.get_eval_job("fresh-job-2")
    assert job_row is not None and job_row["status"] == "completed"
    assert db_store.get_latest_eval_status()["status"] in ("completed", "interrupted")

    # Insert & retrieve owner-scoped run history
    db_store.insert_run(
        "run-rec-1",
        "Print 55",
        True,
        0.25,
        metadata={"verification": "passed"},
        owner_id="alice",
    )
    fetched = db_store.get_run("run-rec-1")
    assert fetched is not None and fetched["owner_id"] == "alice"
    assert len(db_store.list_runs(owner_id="alice")) == 1
    assert len(db_store.list_runs(owner_id="bob")) == 0

    # Memory snapshot backup -> corruption -> verified restore
    mem_dir = tmp_path / "mem_live"
    vs = VectorStore(persist_dir=mem_dir, owner_id="alice")
    vs.add(
        kind="solved",
        goal="Compute Fibonacci",
        summary="fib(10)=55",
        success=True,
        owner_id="alice",
        verification_status="passed",
    )
    vs.close()

    backup_dir = tmp_path / "mem_bak"
    t0 = time.monotonic()
    create_backup(mem_dir, backup_dir)
    # Simulate corruption on primary store
    (mem_dir / "vectors.sqlite").write_bytes(b"CORRUPTED")
    restore_backup(backup_dir, mem_dir)
    recovery_s = time.monotonic() - t0
    assert recovery_s < 5.0

    restored = VectorStore(persist_dir=mem_dir, owner_id="alice")
    assert restored.count(owner_id="alice") == 1
    restored.close()


def test_providers_and_coder_parser_offline_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    """T56: Exercise optional provider constructors and Coder parser polyglot fallback paths."""
    # LocalOllamaProvider unavailable fast fail
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")),
    )
    lp = LocalOllamaProvider()
    assert lp.name == "local"
    with pytest.raises(RuntimeError, match="unavailable"):
        lp._ensure_client()

    tp = TogetherProvider(api_key="")
    assert tp.name == "together"
    gp = GeminiProvider(api_key="")
    assert gp.name == "gemini"

    # Coder parser paths: markdown python, C, Go, Rust, JS, broken newline JSON
    coder = Coder()
    assert coder._infer_fname_lang("rust", "") == ("main.rs", "rust")
    assert coder._infer_fname_lang("unknown", "#include <stdio.h>") == ("main.c", "c")
    assert coder._infer_fname_lang("unknown", "package main") == ("main.go", "go")
    assert coder._infer_fname_lang("unknown", "fn main() {}") == ("main.rs", "rust")

    md = coder._parse_coder_reply("```python\nprint(55)\n```")
    assert md is not None and md["filename"] == "main.py"

    fenced = coder._parse_coder_reply(
        'text {"filename": "a.py", "code": "print(1)", "rationale": "r"} tail'
    )
    assert fenced is not None and fenced["filename"] == "a.py"
    assert coder._parse_coder_reply("") is None


def test_cohere_and_server_eval_validation_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T56: Exercise CohereProvider offline HTTP branches & FastAPI eval/run CRUD checks."""
    monkeypatch.setattr(CohereProvider, "_last_call_time", 0.0)
    cp = CohereProvider(api_key="co-key-1234567890")
    cp._fallback_models = ["command-r-08-2024"]

    class _Resp:
        def __init__(self, status_code: int, body: dict[str, Any]) -> None:
            self.status_code = status_code
            self._body = body

        def json(self) -> dict[str, Any]:
            return self._body

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class _Sess:
        def __init__(self, seq: list[_Resp]) -> None:
            self.seq = list(seq)

        def get(self, *a: Any, **k: Any) -> _Resp:
            return _Resp(200, {"models": [{"name": "command-r-plus", "endpoints": ["chat"]}]})

        def post(self, *a: Any, **k: Any) -> _Resp:
            return self.seq.pop(0)

    cp._session = _Sess(  # type: ignore[assignment]
        [
            _Resp(404, {}),
            _Resp(
                200,
                {
                    "text": "hello",
                    "meta": {"billed_units": {"input_tokens": 5, "output_tokens": 3}},
                },
            ),
        ]
    )
    streamed: list[Any] = []
    rep = cp.chat(
        [
            {"role": "system", "content": "sys"},
            {"role": "assistant", "content": "prev"},
            {"role": "user", "content": "hi"},
        ],
        stream_callback=lambda *a: streamed.append(a),
        call_id="c1",
    )
    assert rep.thought == "hello"
    assert cp._fetch_models() == ["command-r-plus"]

    cp._session = _Sess([_Resp(429, {})])  # type: ignore[assignment]
    monkeypatch.setattr(CohereProvider, "_last_call_time", 0.0)
    with pytest.raises(RuntimeError, match="429"):
        cp.chat([{"role": "user", "content": "hi"}])

    with pytest.raises(TimeoutError):
        cp.chat([{"role": "user", "content": "hi"}], deadline_monotonic=time.monotonic() - 1.0)

    # Server eval listing, detail retrieval, and run control endpoints
    eval_dir = tmp_path / "eval_srv"
    run_sub = eval_dir / "eval_100"
    run_sub.mkdir(parents=True)
    (run_sub / "summary.json").write_text(
        json.dumps({"run_name": "eval_100", "timestamp": 100, "owner_id": "local"}),
        encoding="utf-8",
    )
    (run_sub / "g1_with_sc.json").write_text(json.dumps({"goal_id": "g1"}), encoding="utf-8")
    monkeypatch.setattr(srv, "EVAL_DIR", eval_dir)

    client = TestClient(srv.app)
    listed = client.get("/api/evaluations").json()
    assert len(listed) == 1
    det = client.get("/api/evaluations/eval_100").json()
    assert len(det["detailed_runs"]) == 1
    bad_req = client.post(
        "/api/evaluations/run",
        json={"custom_goals": [{"id": "g1", "spec": ""}]},
    )
    assert bad_req.status_code == 400
    assert client.post("/api/runs/missing_1/cancel").status_code == 404
    assert (
        client.post(
            "/api/runs/missing_1/escalation",
            json={"escalation_id": "e1", "answer": "ok"},
        ).status_code
        == 404
    )

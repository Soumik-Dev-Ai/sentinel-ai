"""Integration tests for T14 (attempt staging & outputs) and T15 (isolation & env sanitization)."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from backend.execution.worker import (
    DockerWorkerBackend,
    ExecutionPolicy,
    ExecutionService,
    IsolationPolicy,
    SubprocessWorkerBackend,
    probe_runtime_capabilities,
)
from backend.execution.workspace import WorkspaceManifest, WorkspaceStager


def _local_policy(require_isolation: bool = False) -> ExecutionPolicy:
    return ExecutionPolicy(isolation=IsolationPolicy(require_isolation=require_isolation))


def _service(tmp_path: Path) -> tuple[ExecutionService, WorkspaceStager]:
    stager = WorkspaceStager(
        staging_root=tmp_path / "_staging",
        artifacts_root=tmp_path / "_artifacts",
    )
    return ExecutionService(stager=stager, isolated_backend=SubprocessWorkerBackend()), stager


def test_staging_preserves_imports_inputs_and_declared_outputs_only(tmp_path: Path) -> None:
    ws = tmp_path / "ws_project"
    (ws / "utils").mkdir(parents=True)
    (ws / "data").mkdir()
    (ws / "config.py").write_text("BONUS = 0\n", encoding="utf-8")
    (ws / "utils" / "__init__.py").write_text("", encoding="utf-8")
    (ws / "utils" / "math_ops.py").write_text(
        "def sum_csv(text: str) -> int:\n    return sum(int(x) for x in text.strip().split(','))\n",
        encoding="utf-8",
    )
    (ws / "main.py").write_text(
        "import pathlib\n"
        "import config\n"
        "from utils.math_ops import sum_csv\n"
        "raw_nums = pathlib.Path('data/nums.csv').read_text(encoding='utf-8')\n"
        "total = sum_csv(raw_nums) + config.BONUS\n"
        "pathlib.Path('out').mkdir(exist_ok=True)\n"
        "pathlib.Path('out/stats.txt').write_text(str(total), encoding='utf-8')\n"
        "pathlib.Path('debug.tmp').write_text('undeclared', encoding='utf-8')\n"
        "print(f'SUM={total}')\n",
        encoding="utf-8",
    )
    (ws / "data" / "nums.csv").write_text("2,3,5\n", encoding="utf-8")
    (ws / "in.json").write_text("[1, 2, 3, 4]\n", encoding="utf-8")

    service, stager = _service(tmp_path)
    manifest = WorkspaceManifest(
        run_id="run-A",
        attempt_id="att-1",
        runtime="python",
        entry_point="main.py",
        sources=["config.py", "utils/__init__.py", "utils/math_ops.py", "main.py"],
        inputs=["data/nums.csv", "in.json"],
        outputs=["out/stats.txt"],
    )
    res = service.execute_workspace(ws, manifest, policy=_local_policy(False))

    assert res.ok is True
    assert "SUM=10" in res.stdout
    assert "out/stats.txt" in res.artifacts
    assert "debug.tmp" not in res.artifacts
    rec = res.artifacts["out/stats.txt"]
    assert rec.storage_path is not None and rec.storage_path.read_bytes() == b"10"
    assert not stager.attempt_dir(manifest).exists()

    # Verify concurrent/separate run B produces distinct isolated artifacts without collision.
    ws_b = tmp_path / "ws_b"
    (ws_b / "data").mkdir(parents=True)
    (ws_b / "main.py").write_text((ws / "main.py").read_text(encoding="utf-8"), encoding="utf-8")
    (ws_b / "config.py").write_text("BONUS = 0\n", encoding="utf-8")
    (ws_b / "utils").mkdir()
    (ws_b / "utils" / "__init__.py").write_text("", encoding="utf-8")
    (ws_b / "utils" / "math_ops.py").write_text(
        (ws / "utils" / "math_ops.py").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (ws_b / "data" / "nums.csv").write_text("7,8\n", encoding="utf-8")
    manifest_b = WorkspaceManifest(
        run_id="run-B",
        attempt_id="att-1",
        runtime="python",
        entry_point="main.py",
        sources=["config.py", "utils/__init__.py", "utils/math_ops.py", "main.py"],
        inputs=["data/nums.csv"],
        outputs=["out/stats.txt"],
    )
    res_b = service.execute_workspace(ws_b, manifest_b, policy=_local_policy(False))
    assert res_b.ok is True
    assert res_b.artifacts["out/stats.txt"].storage_path is not None
    assert res_b.artifacts["out/stats.txt"].storage_path.read_bytes() == b"15"
    assert rec.storage_path.read_bytes() == b"10"


def test_json_input_explicit_entry_point_beats_newer_file_and_retry_isolation(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws_json"
    ws.mkdir()
    (ws / "target.py").write_text(
        "import json, pathlib\n"
        "nums = json.loads(pathlib.Path('in.json').read_text(encoding='utf-8'))\n"
        "evens = [x for x in nums if x % 2 == 0]\n"
        "pathlib.Path('out').mkdir(exist_ok=True)\n"
        "pathlib.Path('out/evens.json').write_text(json.dumps(evens), encoding='utf-8')\n",
        encoding="utf-8",
    )
    time.sleep(0.02)
    (ws / "newer_distractor.py").write_text(
        "raise RuntimeError('wrong entry!')\n", encoding="utf-8"
    )
    (ws / "in.json").write_text("[1, 2, 3, 4]\n", encoding="utf-8")

    service, _ = _service(tmp_path)
    att1 = WorkspaceManifest(
        run_id="run-retry",
        attempt_id="att-1",
        entry_point="target.py",
        sources=["target.py", "newer_distractor.py"],
        inputs=["in.json"],
        outputs=["out/evens.json"],
    )
    res1 = service.execute_workspace(ws, att1, policy=_local_policy(False))
    assert res1.ok is True
    art1 = res1.artifacts["out/evens.json"].storage_path
    assert art1 is not None and json.loads(art1.read_text(encoding="utf-8")) == [2, 4]

    # Attempt 2 writes nothing; stale out/evens.json from attempt 1 must NOT appear in attempt 2.
    (ws / "target.py").write_text("print('noop')\n", encoding="utf-8")
    att2 = att1.model_copy(update={"attempt_id": "att-2"})
    res2 = service.execute_workspace(ws, att2, policy=_local_policy(False))
    assert res2.ok is True
    assert "out/evens.json" not in res2.artifacts
    assert art1.read_bytes() == b"[2, 4]"


def test_sanitized_env_strips_host_secrets_in_child_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value-123456")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "eyJhbGciOiJFZERTQSJ9.abc.def")
    monkeypatch.setenv("SENTINEL_API_TOKENS", "tok:alice")

    ws = tmp_path / "ws_env"
    ws.mkdir()
    (ws / "env_check.py").write_text(
        "import os, json\n"
        "keys = ('OPENAI_API_KEY', 'TURSO_AUTH_TOKEN', 'SENTINEL_API_TOKENS')\n"
        "leaks = [k for k in keys if k in os.environ]\n"
        "print(json.dumps({'leaks': leaks, 'nousersite': os.environ.get('PYTHONNOUSERSITE')}))\n",
        encoding="utf-8",
    )
    service, _ = _service(tmp_path)
    manifest = WorkspaceManifest(
        run_id="run-env",
        attempt_id="att-1",
        entry_point="env_check.py",
        sources=["env_check.py"],
    )
    res = service.execute_workspace(ws, manifest, policy=_local_policy(False))
    assert res.ok is True
    payload = json.loads(res.stdout)
    assert payload["leaks"] == []
    assert payload["nousersite"] == "1"


def test_require_isolation_refuses_host_fallback_and_docker_flags_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws_iso"
    ws.mkdir()
    (ws / "main.py").write_text("print('should not run on host')\n", encoding="utf-8")

    class _UnavailableDocker(DockerWorkerBackend):
        def probe(self, policy: IsolationPolicy):  # type: ignore[override]
            from backend.execution.worker import IsolationProbe

            return IsolationProbe(False, "unavailable", "daemon down")

    stager = WorkspaceStager(tmp_path / "s1", tmp_path / "a1")
    strict_service = ExecutionService(stager=stager, isolated_backend=_UnavailableDocker())
    manifest = WorkspaceManifest(
        run_id="r-iso",
        attempt_id="a1",
        entry_point="main.py",
        sources=["main.py"],
    )
    refused = strict_service.execute_workspace(ws, manifest, policy=_local_policy(True))
    assert refused.ok is False
    assert refused.stage == "isolation"
    assert refused.reason == "isolation_unavailable"
    assert refused.isolation_enforced is False
    assert refused.exit_code == 126

    # Verify DockerWorkerBackend builds locked-down flags when docker is mocked available.
    captured_cmds: list[list[str]] = []

    def _fake_subproc_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="27.0.0\n", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_subproc_run)
    docker_backend = DockerWorkerBackend(docker_bin="docker")
    docker_service = ExecutionService(
        stager=WorkspaceStager(tmp_path / "s2", tmp_path / "a2"),
        isolated_backend=docker_backend,
    )
    iso_res = docker_service.execute_workspace(ws, manifest, policy=_local_policy(True))
    assert iso_res.ok is True
    assert iso_res.isolation_mode == "container"
    assert iso_res.isolation_enforced is True

    docker_run = next(c for c in captured_cmds if "run" in c)
    assert "--network" in docker_run and docker_run[docker_run.index("--network") + 1] == "none"
    assert "--read-only" in docker_run
    assert "--cap-drop=ALL" in docker_run
    assert "--security-opt=no-new-privileges" in docker_run
    assert "--user" in docker_run and docker_run[docker_run.index("--user") + 1] == "65534:65534"
    assert not any("OPENAI_API_KEY" in tok for tok in docker_run)

    # Probe helper sees python ready.
    caps = probe_runtime_capabilities(include_versions=False)
    assert caps["python"].available is True

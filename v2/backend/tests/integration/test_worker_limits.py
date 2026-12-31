"""Integration tests for T16 (limits/cancellation/reaping) and T17 (unified tool routing)."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from backend.execution.limits import MonotonicDeadline, ResourceLimits, run_bounded_process
from backend.execution.worker import (
    ExecutionPolicy,
    ExecutionService,
    IsolationPolicy,
    SubprocessWorkerBackend,
    probe_runtime_capabilities,
)
from backend.execution.workspace import WorkspaceManifest, WorkspaceStager
from backend.memory.vector_store import VectorStore
from backend.orchestrator.base import AgentContext, EventBus
from backend.orchestrator.cost import CostTracker
from backend.orchestrator.executor import Executor
from backend.orchestrator.pipeline import MultiAgentPipeline
from backend.scripts.agent_cli import run_agent
from backend.tools.code_exec import RunPythonTool
from backend.tools.polyglot_sandbox import PolyglotSandboxTool
from backend.tools.spec_check import SpecCheckTool
from backend.tools.test_run import RunTestsTool


def _service(tmp_path: Path) -> ExecutionService:
    return ExecutionService(
        stager=WorkspaceStager(tmp_path / "_stg", tmp_path / "_art"),
        isolated_backend=SubprocessWorkerBackend(),
    )


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import subprocess

        res = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in (res.stdout or "")
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_controlled_timeout_and_noisy_output_cap(tmp_path: Path) -> None:
    ws = tmp_path / "ws_limits"
    ws.mkdir()
    (ws / "spin.py").write_text(
        "import time\nwhile True:\n    time.sleep(0.05)\n", encoding="utf-8"
    )
    (ws / "noisy.py").write_text("print('A' * 50000, flush=True)\n", encoding="utf-8")

    service = _service(tmp_path)
    spin_manifest = WorkspaceManifest(
        run_id="r-to", attempt_id="a1", entry_point="spin.py", sources=["spin.py"]
    )
    t_pol = ExecutionPolicy(
        isolation=IsolationPolicy(require_isolation=False),
        resource_limits=ResourceLimits(wall_timeout_s=0.4),
    )
    t_res = service.execute_workspace(ws, spin_manifest, policy=t_pol)
    assert t_res.status == "timed_out"
    assert t_res.exit_code == 124
    assert t_res.reason == "timeout"
    assert t_res.cleanup_ok is True
    assert t_res.elapsed_seconds < 3.0

    noisy_manifest = WorkspaceManifest(
        run_id="r-noisy", attempt_id="a1", entry_point="noisy.py", sources=["noisy.py"]
    )
    n_pol = ExecutionPolicy(
        isolation=IsolationPolicy(require_isolation=False),
        resource_limits=ResourceLimits(wall_timeout_s=5.0, max_output_bytes=2048),
    )
    n_res = service.execute_workspace(ws, noisy_manifest, policy=n_pol)
    assert n_res.ok is False
    assert n_res.stdout_truncated is True
    assert len(n_res.stdout.encode("utf-8")) <= 2048
    assert n_res.reason == "output_limit_exceeded"


def test_cancellation_reaps_entire_process_tree(tmp_path: Path) -> None:
    ws = tmp_path / "ws_cancel"
    ws.mkdir()
    pid_file = tmp_path / "child_pid.txt"
    (ws / "spawner.py").write_text(
        "import subprocess, sys, time, pathlib\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid), encoding='utf-8')\n"
        "print('SPAWNED', flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )

    service = _service(tmp_path)
    cancel_ev = threading.Event()
    manifest = WorkspaceManifest(
        run_id="r-cancel", attempt_id="a1", entry_point="spawner.py", sources=["spawner.py"]
    )
    pol = ExecutionPolicy(
        isolation=IsolationPolicy(require_isolation=False),
        resource_limits=ResourceLimits(wall_timeout_s=15.0),
    )

    def _trigger_cancel() -> None:
        deadline = time.monotonic() + 5.0
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.1)
        cancel_ev.set()

    killer = threading.Thread(target=_trigger_cancel, daemon=True)
    killer.start()
    res = service.execute_workspace(ws, manifest, policy=pol, cancel_event=cancel_ev)
    killer.join(timeout=2.0)

    assert res.status == "cancelled"
    assert res.exit_code == 130
    assert res.reason == "cancelled"
    assert res.cleanup_ok is True
    assert pid_file.exists()
    grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
    time.sleep(0.2)
    assert _pid_alive(grandchild_pid) is False


def test_shared_compile_run_deadline_and_missing_runtime_refusal(tmp_path: Path) -> None:
    dl = MonotonicDeadline(0.25)
    time.sleep(0.12)
    assert 0.0 < dl.remaining() < 0.22
    res = run_bounded_process(
        ["python", "-c", "import time; time.sleep(1)"],
        cwd=tmp_path,
        env=dict(os.environ),
        limits=ResourceLimits(wall_timeout_s=0.25),
        deadline=dl,
    )
    assert res.exit_code == 124
    assert res.limit_reason == "timeout"

    # Unavailable runtime refuses cleanly (never falls back to host python).
    caps = probe_runtime_capabilities(include_versions=False)
    service = _service(tmp_path)
    pol = ExecutionPolicy(
        isolation=IsolationPolicy(require_isolation=False),
        resource_limits=ResourceLimits(wall_timeout_s=30.0, cpu_seconds=30),
    )
    ws = tmp_path / "ws_poly"
    ws.mkdir()

    for lang, filename, src in [
        ("javascript", "main.js", "console.log('js-ok')\n"),
        ("c", "main.c", "#include <stdio.h>\nint main(){puts(\"c-ok\");return 0;}\n"),
        ("cpp", "main.cpp", "#include <iostream>\nint main(){std::cout<<\"cpp-ok\";return 0;}\n"),
        ("go", "main.go", 'package main\nimport "fmt"\nfunc main(){fmt.Println("go-ok")}\n'),
        ("rust", "main.rs", "fn main(){println!(\"rs-ok\");}\n"),
    ]:
        (ws / filename).write_text(src, encoding="utf-8")
        m = WorkspaceManifest(
            run_id=f"r-{lang}",
            attempt_id="a1",
            runtime=lang,  # type: ignore[arg-type]
            entry_point=filename,
            sources=[filename],
        )
        r = service.execute_workspace(ws, m, policy=pol)
        if caps[lang].available:  # type: ignore[index]
            assert r.ok is True
            assert f"{lang[:2]}-ok" in r.stdout or "ok" in r.stdout
        else:
            assert r.ok is False
            assert r.stage == "capability"
            assert r.runtime_available is False
            assert r.reason == f"runtime_unavailable:{lang}"


def test_compile_error_vs_runtime_error_separation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import backend.execution.worker as worker_mod
    from backend.execution.limits import BoundedProcessResult
    from backend.execution.worker import RuntimeCapability

    ws = tmp_path / "ws_c"
    ws.mkdir()
    (ws / "main.c").write_text("int main(){return 0;}\n", encoding="utf-8")

    caps = probe_runtime_capabilities(include_versions=False)
    caps["c"] = RuntimeCapability(runtime="c", available=True, executable="gcc")
    monkeypatch.setattr(
        worker_mod, "probe_runtime_capabilities", lambda include_versions=False: caps
    )

    calls: list[list[str]] = []

    def _compile_fails(cmd: list[str], **kwargs: Any) -> BoundedProcessResult:
        calls.append(list(cmd))
        return BoundedProcessResult(
            exit_code=1, stdout="", stderr="syntax error", elapsed_seconds=0.05
        )

    monkeypatch.setattr(worker_mod, "run_bounded_process", _compile_fails)
    svc = _service(tmp_path)
    pol = ExecutionPolicy(
        isolation=IsolationPolicy(require_isolation=False),
        resource_limits=ResourceLimits(wall_timeout_s=30.0, cpu_seconds=30),
    )
    manifest = WorkspaceManifest(
        run_id="r-c", attempt_id="a1", runtime="c", entry_point="main.c", sources=["main.c"]
    )
    comp_res = svc.execute_workspace(ws, manifest, policy=pol)
    assert comp_res.ok is False
    assert comp_res.stage == "compilation"
    assert comp_res.error_type == "CompileError"
    assert comp_res.reason == "compile_error"
    assert len(calls) == 1

    calls.clear()

    def _compile_ok_run_fails(cmd: list[str], **kwargs: Any) -> BoundedProcessResult:
        calls.append(list(cmd))
        if len(calls) == 1:
            return BoundedProcessResult(exit_code=0, stdout="", stderr="", elapsed_seconds=0.1)
        return BoundedProcessResult(exit_code=2, stdout="", stderr="boom", elapsed_seconds=0.1)

    monkeypatch.setattr(worker_mod, "run_bounded_process", _compile_ok_run_fails)
    run_res = svc.execute_workspace(
        ws, manifest.model_copy(update={"attempt_id": "a2"}), policy=pol
    )
    assert run_res.ok is False
    assert run_res.stage == "runtime"
    assert run_res.error_type == "RuntimeError"
    assert run_res.reason == "runtime_error"
    assert len(calls) == 2


def test_tools_executor_pipeline_and_cli_use_unified_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SENTINEL_REQUIRE_ISOLATION", "0")
    (tmp_path / "ok.py").write_text("print('tool-ok')\n", encoding="utf-8")
    (tmp_path / "test_sample.py").write_text(
        "def test_one(): assert 1 + 1 == 2\n", encoding="utf-8"
    )

    py_out = RunPythonTool(workspace=tmp_path).invoke({"path": "ok.py"})
    assert py_out["ok"] is True
    assert "tool-ok" in py_out["result"]["stdout"]

    bad_py = RunPythonTool(workspace=tmp_path).invoke({"path": "../outside.py"})
    assert bad_py["ok"] is False

    test_out = RunTestsTool(workspace=tmp_path).invoke({"path": "test_sample.py"})
    assert test_out["ok"] is True
    assert test_out["result"]["tests_passed"] is True

    poly_out = PolyglotSandboxTool(workspace=tmp_path).invoke(
        {"language": "python", "code": "print('poly-ok')"}
    )
    assert poly_out["ok"] is True
    assert "poly-ok" in poly_out["result"]["stdout"]

    spec_out = SpecCheckTool(workspace=tmp_path).invoke(
        {
            "file_path": "ok.py",
            "expected_exit_code": 0,
            "expected_stdout_contains": "tool-ok",
        }
    )
    assert spec_out["ok"] is True
    assert spec_out["result"]["passed"] is True

    class _FakeRouter:
        def generate_with_fallback(self, **kwargs: Any) -> dict[str, Any]:
            return {}

    # Guardrail still blocks unsafe source in Executor before execution.
    (tmp_path / "bad.py").write_text("import os\nos.system('echo hi')\n", encoding="utf-8")
    ctx = AgentContext(
        run_id="r-exec",
        goal="g",
        acceptance=[],
        workspace=tmp_path,
        router=_FakeRouter(),  # type: ignore[arg-type]
        bus=EventBus(),
        cost=CostTracker(),
        memory=VectorStore(persist_dir=tmp_path / "exec_mem"),
    )
    blocked = Executor().run(ctx, filename="bad.py")
    assert blocked["ok"] is False
    assert blocked["reason"] == "safety_violation"

    # MultiAgentPipeline honors explicit subtask filename over newer workspace distractor.
    ws_pipe = tmp_path / "ws_pipe"
    ws_pipe.mkdir()
    (ws_pipe / "target.py").write_text(
        "import pathlib\n"
        "pathlib.Path('out').mkdir(exist_ok=True)\n"
        "pathlib.Path('out/res.txt').write_text('42', encoding='utf-8')\n"
        "print('TARGET_RAN')\n",
        encoding="utf-8",
    )
    time.sleep(0.02)
    (ws_pipe / "newer.py").write_text(
        "raise RuntimeError('must not run newer')\n", encoding="utf-8"
    )

    pipe = MultiAgentPipeline(
        router=_FakeRouter(),
        memory=VectorStore(persist_dir=tmp_path / "mem"),
        bus=EventBus(),
        execution_service=_service(tmp_path),
        execution_policy=ExecutionPolicy(isolation=IsolationPolicy(require_isolation=False)),
    )
    pctx = AgentContext(
        run_id="r-pipe",
        goal="run target",
        acceptance=[],
        workspace=ws_pipe,
        router=_FakeRouter(),  # type: ignore[arg-type]
        bus=pipe.bus,
        cost=CostTracker(),
        memory=pipe.memory,
    )
    outs, aborted = pipe._execute_subtasks(
        pctx,
        plan={"chosen_path": {"id": "P1"}},
        subtasks=[
            {
                "id": "S1",
                "desc": "Run target",
                "agent": "executor",
                "filename": "target.py",
                "outputs": ["out/res.txt"],
            }
        ],
        workspace=ws_pipe,
        goal="run target",
        overall_start=time.time(),
    )
    assert aborted is False
    assert outs[0]["resolved"] is True
    assert "out/res.txt" in pctx.scratch["output_artifacts"]

    # CLI run_agent wires ExecutionService into all execution tools and executes cleanly.
    import backend.scripts.agent_cli as cli_mod

    class _FakeRunner:
        def __init__(self, router: Any, tools: list[Any], **kwargs: Any) -> None:
            self.tools = {t.name: t for t in tools}

        def run(self, goal: Any, plan_descs: list[str]) -> Any:
            self.tools["write_file"].invoke({"path": "cli_out.py", "content": "print('cli-ok')\n"})
            exec_res = self.tools["run_python"].invoke({"path": "cli_out.py"})
            assert exec_res["ok"] is True and "cli-ok" in exec_res["result"]["stdout"]
            return type(
                "_Mem",
                (),
                {
                    "executed": [],
                    "corrections": [],
                    "final_output": "done",
                    "unresolvable": [],
                    "active_subtask": None,
                    "to_metrics": lambda self: {
                        "steps": 1,
                        "self_corrections": 0,
                        "provider_switches": 0,
                        "unresolvable_count": 0,
                    },
                },
            )()

    monkeypatch.setattr(cli_mod, "LLMRouter", lambda: type("_R", (), {"_providers": []})())
    monkeypatch.setattr(cli_mod, "AgentRunner", _FakeRunner)
    cli_ws = tmp_path / "cli_ws"
    cli_res = run_agent(goal_spec="print hi", workspace_dir=str(cli_ws))
    assert cli_res["success"] is True
    assert "cli_out.py" in cli_res["generated_code"]

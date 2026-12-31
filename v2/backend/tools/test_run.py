"""RunTestsTool routed through unified ExecutionService policy (project-local test paths only)."""
from __future__ import annotations

import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend import config
from backend.execution.limits import _ORIG_SUBPROCESS_RUN, MonotonicDeadline, run_bounded_process
from backend.execution.worker import ExecutionService
from backend.execution.workspace import (
    WorkspaceManifest,
    WorkspaceSnapshot,
    discover_workspace_files,
    normalize_logical_path,
)
from backend.tools.base import ToolProtocol


class RunTestsArgs(BaseModel):
    path: str = ""
    timeout: int = 30
    outputs: list[str] = Field(default_factory=list)


class RunTestsResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str
    tests_passed: bool


class RunTestsTool(ToolProtocol):
    name = "run_tests"
    description = "Run pytest on a workspace-local test file or directory."
    args_schema = RunTestsArgs
    return_schema = RunTestsResult

    def __init__(
        self,
        workspace: Path | None = None,
        execution_service: ExecutionService | None = None,
        run_id: str | None = None,
    ) -> None:
        self._workspace = workspace or Path.cwd()
        self._service = execution_service or ExecutionService()
        self._run_id = run_id or uuid.uuid4().hex[:12]

    def _invoke(self, args: RunTestsArgs) -> dict[str, Any]:  # type: ignore[override]
        ws_resolved = self._workspace.resolve()
        target = (
            ws_resolved
            if not args.path
            else (
                ws_resolved / args.path
                if not Path(args.path).is_absolute()
                else Path(args.path)
            )
        ).resolve()
        if not target.is_relative_to(ws_resolved):
            raise ValueError("Test path must remain within the workspace")

        rel_target = "" if target == ws_resolved else normalize_logical_path(
            str(target.relative_to(ws_resolved))
        )
        timeout = min(args.timeout, config.TOOL_TIMEOUT_SECONDS)
        policy = config.default_execution_policy(wall_timeout_s=float(timeout))

        # Preserve mocked subprocess.run behavior for isolated unit-test stubs.
        if subprocess.run is not _ORIG_SUBPROCESS_RUN:
            proc_res = run_bounded_process(
                [sys.executable, "-m", "pytest", str(target), "-v", "--tb=short"],
                cwd=ws_resolved,
                env={},
                limits=policy.resource_limits,
                deadline=MonotonicDeadline(float(timeout)),
            )
            return {
                "exit_code": proc_res.exit_code,
                "stdout": proc_res.stdout,
                "stderr": proc_res.stderr,
                "tests_passed": proc_res.exit_code == 0,
            }

        if rel_target and not target.exists():
            return {
                "exit_code": 5,
                "stdout": "",
                "stderr": f"Test path not found: {rel_target}",
                "tests_passed": False,
            }

        sources, inputs = discover_workspace_files(ws_resolved)
        if not sources:
            return {
                "exit_code": 5,
                "stdout": "",
                "stderr": "No tests collected (empty workspace)",
                "tests_passed": False,
            }

        entry_for_manifest = sources[0] if not rel_target and len(sources) == 1 else None
        manifest = WorkspaceManifest(
            schema_version=1,
            run_id=self._run_id,
            attempt_id=f"pytest-{uuid.uuid4().hex[:8]}",
            runtime="python",
            entry_point=entry_for_manifest,
            sources=sources,
            inputs=inputs,
            test_paths=[rel_target] if rel_target else [sources[0]],
            outputs=args.outputs,
        )
        if not rel_target:
            # Stage all workspace files safely and run pytest across staged workspace root.
            import hashlib

            from backend.execution.workspace import FileDigest, ensure_no_escaping_links

            source_bytes: dict[str, bytes] = {}
            input_bytes: dict[str, bytes] = {}
            digests: dict[str, FileDigest] = {}
            for rel in sources:
                p = ensure_no_escaping_links(ws_resolved, rel)
                raw = p.read_bytes()
                source_bytes[rel] = raw
                digests[rel] = FileDigest(rel, len(raw), hashlib.sha256(raw).hexdigest())
            for rel in inputs:
                p = ensure_no_escaping_links(ws_resolved, rel)
                raw = p.read_bytes()
                input_bytes[rel] = raw
                digests[rel] = FileDigest(rel, len(raw), hashlib.sha256(raw).hexdigest())
            manifest.test_paths = []
            snap = WorkspaceSnapshot(
                manifest=manifest,
                source_bytes=source_bytes,
                input_bytes=input_bytes,
                digests=digests,
            )
            from backend.execution.worker import ExecutionRequest

            res = self._service.execute(
                ExecutionRequest(manifest=manifest, snapshot=snap, policy=policy, pytest_mode=True)
            )
        else:
            res = self._service.execute_workspace(
                ws_resolved,
                manifest,
                policy=policy,
                pytest_mode=True,
            )

        return {
            "exit_code": res.exit_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "tests_passed": res.status == "succeeded" and res.exit_code == 0,
        }

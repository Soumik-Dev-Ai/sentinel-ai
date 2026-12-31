"""RunPythonTool routed through unified ExecutionService policy."""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend import config
from backend.execution.worker import ExecutionService
from backend.execution.workspace import build_manifest_from_workspace, normalize_logical_path
from backend.tools.base import ToolProtocol, resolve_safe_path


class RunPythonArgs(BaseModel):
    path: str
    timeout: int = 30
    outputs: list[str] = Field(default_factory=list)


class RunPythonResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str


class RunPythonTool(ToolProtocol):
    name = "run_python"
    description = "Run a Python file inside the isolated workspace worker."
    args_schema = RunPythonArgs
    return_schema = RunPythonResult

    def __init__(
        self,
        workspace: Path | None = None,
        execution_service: ExecutionService | None = None,
        run_id: str | None = None,
    ) -> None:
        self._workspace = workspace or Path.cwd()
        self._service = execution_service or ExecutionService()
        self._run_id = run_id or uuid.uuid4().hex[:12]

    def _invoke(self, args: RunPythonArgs) -> dict[str, Any]:  # type: ignore[override]
        full = resolve_safe_path(self._workspace, args.path)
        if not full.exists():
            return {"exit_code": 127, "stdout": "", "stderr": f"File not found: {full}"}

        norm_entry = normalize_logical_path(str(full.relative_to(self._workspace.resolve())))
        timeout = min(args.timeout, config.TOOL_TIMEOUT_SECONDS)
        policy = config.default_execution_policy(wall_timeout_s=float(timeout))
        manifest = build_manifest_from_workspace(
            self._workspace,
            run_id=self._run_id,
            attempt_id=f"py-{uuid.uuid4().hex[:8]}",
            runtime="python",
            entry_point=norm_entry,
            outputs=args.outputs,
            limits=policy.manifest_limits,
        )
        res = self._service.execute_workspace(self._workspace, manifest, policy=policy)
        return {
            "exit_code": res.exit_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
        }

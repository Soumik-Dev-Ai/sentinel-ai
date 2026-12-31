"""PolyglotSandboxTool routed through unified ExecutionService policy."""
from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend import config
from backend.execution.worker import (
    EXT_RUNTIME_MAP,
    RUNTIME_SPECS,
    ExecutionRequest,
    ExecutionService,
)
from backend.execution.workspace import (
    FileDigest,
    RuntimeName,
    WorkspaceManifest,
    WorkspaceSnapshot,
    build_manifest_from_workspace,
    normalize_logical_path,
)
from backend.tools.base import ToolProtocol, resolve_safe_path

LANGUAGE_CONFIGS: dict[str, dict[str, Any]] = {
    "c": {
        "extension": "main.c",
        "compile_cmd": "gcc -Wall -Wextra -O2 {src} -o {bin} -pthread -lm",
        "run_cmd": "{bin}",
        "timeout": 12,
    },
    "cpp": {
        "extension": "main.cpp",
        "compile_cmd": "g++ -std=c++20 -Wall -Wextra -O2 {src} -o {bin} -pthread",
        "run_cmd": "{bin}",
        "timeout": 12,
    },
    "rust": {
        "extension": "main.rs",
        "compile_cmd": "rustc -O {src} -o {bin}",
        "run_cmd": "{bin}",
        "timeout": 15,
    },
    "go": {
        "extension": "main.go",
        "compile_cmd": "go build -o {bin} {src}",
        "run_cmd": "{bin}",
        "timeout": 15,
    },
    "python": {
        "extension": "main.py",
        "compile_cmd": None,
        "run_cmd": "python3 {src}",
        "timeout": 15,
    },
    "javascript": {
        "extension": "main.js",
        "compile_cmd": None,
        "run_cmd": "node {src}",
        "timeout": 10,
    },
}

EXT_MAP: dict[str, str] = dict(EXT_RUNTIME_MAP)


def _normalize_runtime(language: str) -> RuntimeName:
    lang = language.lower().strip()
    if lang in ("js", "node"):
        return "javascript"
    if lang in RUNTIME_SPECS:
        return lang
    return "python"


class PolyglotRunArgs(BaseModel):
    path: str | None = None
    code: str | None = None
    language: str | None = None
    timeout: int = 15
    outputs: list[str] = Field(default_factory=list)


class PolyglotRunResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str
    stage: str = "runtime"
    error_type: str | None = None


class PolyglotSandboxTool(ToolProtocol):
    name = "polyglot_sandbox"
    description = "Run C, C++, Rust, Go, Python, or JS inside the isolated polyglot worker."
    args_schema = PolyglotRunArgs
    return_schema = PolyglotRunResult

    def __init__(
        self,
        workspace: Path | None = None,
        execution_service: ExecutionService | None = None,
        run_id: str | None = None,
    ) -> None:
        self._workspace = workspace or Path.cwd()
        self._service = execution_service or ExecutionService()
        self._run_id = run_id or uuid.uuid4().hex[:12]

    def run(
        self,
        code: str,
        language: str = "python",
        custom_filename: str | None = None,
        timeout: int | None = None,
        outputs: list[str] | None = None,
    ) -> dict[str, Any]:
        runtime = _normalize_runtime(language)
        spec = RUNTIME_SPECS[runtime]
        cfg = LANGUAGE_CONFIGS[runtime]
        effective_timeout = float(min(timeout or cfg["timeout"], config.TOOL_TIMEOUT_SECONDS))
        policy = config.default_execution_policy(wall_timeout_s=effective_timeout)
        filename = normalize_logical_path(custom_filename or spec.default_entry)

        raw_bytes = code.encode("utf-8")
        digest = FileDigest(filename, len(raw_bytes), hashlib.sha256(raw_bytes).hexdigest())
        manifest = WorkspaceManifest(
            schema_version=1,
            run_id=self._run_id,
            attempt_id=f"poly-{uuid.uuid4().hex[:8]}",
            runtime=runtime,
            entry_point=filename,
            sources=[filename],
            inputs=[],
            test_paths=[],
            outputs=list(outputs or []),
        )
        snap = WorkspaceSnapshot(
            manifest=manifest,
            source_bytes={filename: raw_bytes},
            input_bytes={},
            digests={filename: digest},
        )
        res = self._service.execute(
            ExecutionRequest(manifest=manifest, snapshot=snap, policy=policy)
        )
        return res.to_tool_dict()

    def _invoke(self, args: PolyglotRunArgs) -> dict[str, Any]:  # type: ignore[override]
        if args.code:
            return self.run(
                code=args.code,
                language=args.language or "python",
                timeout=args.timeout,
                outputs=args.outputs,
            )
        if not args.path:
            return {
                "exit_code": 1,
                "stdout": "",
                "stderr": "Neither code nor path provided",
                "stage": "runtime",
                "error_type": "ValueError",
            }
        full = resolve_safe_path(self._workspace, args.path)
        if not full.exists():
            return {
                "exit_code": 127,
                "stdout": "",
                "stderr": f"File not found: {full}",
                "stage": "runtime",
                "error_type": "FileNotFoundError",
            }
        rel = normalize_logical_path(str(full.relative_to(self._workspace.resolve())))
        runtime = _normalize_runtime(args.language or EXT_MAP.get(full.suffix.lower(), "python"))
        effective_timeout = float(min(args.timeout, config.TOOL_TIMEOUT_SECONDS))
        policy = config.default_execution_policy(wall_timeout_s=effective_timeout)
        manifest = build_manifest_from_workspace(
            self._workspace,
            run_id=self._run_id,
            attempt_id=f"poly-{uuid.uuid4().hex[:8]}",
            runtime=runtime,
            entry_point=rel,
            outputs=args.outputs,
            limits=policy.manifest_limits,
        )
        res = self._service.execute_workspace(self._workspace, manifest, policy=policy)
        return res.to_tool_dict()

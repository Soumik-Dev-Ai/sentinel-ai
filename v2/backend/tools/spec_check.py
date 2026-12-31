"""SpecCheckTool routed through unified ExecutionService policy."""
from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from backend import config
from backend.execution.worker import ExecutionRequest, ExecutionService
from backend.execution.workspace import (
    FileDigest,
    WorkspaceManifest,
    build_manifest_from_workspace,
    normalize_logical_path,
    snapshot_workspace,
)
from backend.tools.base import ToolProtocol, resolve_safe_path


class SpecCheckArgs(BaseModel):
    file_path: str
    expected_exit_code: int = 0
    expected_stdout_contains: str | None = None
    expected_stdout_equals: str | None = None
    numeric_expected: float | None = None
    tolerance: float = 1e-6
    function_name: str | None = None
    expected_return: Any = None
    artifact_path: str | None = None


class SpecCheckResult(BaseModel):
    passed: bool
    checks: list[str]
    failures: list[str]


class SpecCheckTool(ToolProtocol):
    name = "spec_check"
    description = "Validate output against acceptance spec inside the isolated worker."
    args_schema = SpecCheckArgs
    return_schema = SpecCheckResult

    def __init__(
        self,
        workspace: Path | None = None,
        execution_service: ExecutionService | None = None,
        run_id: str | None = None,
    ) -> None:
        self._workspace = workspace or Path.cwd()
        self._service = execution_service or ExecutionService()
        self._run_id = run_id or uuid.uuid4().hex[:12]

    def _invoke(self, args: SpecCheckArgs) -> dict[str, Any]:  # type: ignore[override]
        checks: list[str] = []
        failures: list[str] = []

        try:
            full = resolve_safe_path(self._workspace, args.file_path)
        except ValueError as exc:
            return {"passed": False, "checks": [], "failures": [str(exc)]}

        if not full.exists():
            return {
                "passed": False,
                "checks": [],
                "failures": [f"file not found: {args.file_path}"],
            }

        rel = normalize_logical_path(str(full.relative_to(self._workspace.resolve())))
        policy = config.default_execution_policy(wall_timeout_s=15.0)

        need_run = any(
            x is not None
            for x in (
                args.expected_stdout_contains,
                args.expected_stdout_equals,
                args.numeric_expected,
                args.artifact_path,
            )
        )
        if need_run:
            from backend.verification.checks import evaluate_acceptance
            from backend.verification.spec import AcceptanceSpec, VerificationCheckSpec

            spec_checks: list[VerificationCheckSpec] = []
            if args.expected_stdout_contains is not None:
                checks.append(f"stdout contains {args.expected_stdout_contains!r}")
                spec_checks.append(
                    VerificationCheckSpec(
                        kind="stdout_contains",
                        name="stdout_contains",
                        expected=args.expected_stdout_contains,
                    )
                )
            if args.expected_stdout_equals is not None:
                checks.append(f"stdout equals {args.expected_stdout_equals!r}")
                spec_checks.append(
                    VerificationCheckSpec(
                        kind="stdout_equals",
                        name="stdout_equals",
                        expected=args.expected_stdout_equals,
                    )
                )
            if args.numeric_expected is not None:
                checks.append(f"numeric {args.numeric_expected} (+/- {args.tolerance})")
                spec_checks.append(
                    VerificationCheckSpec(
                        kind="numeric_tolerance",
                        name="numeric_tolerance",
                        expected=args.numeric_expected,
                        tolerance=args.tolerance,
                    )
                )
            manifest = build_manifest_from_workspace(
                self._workspace,
                run_id=self._run_id,
                attempt_id=f"spec-{uuid.uuid4().hex[:8]}",
                runtime="python",
                entry_point=rel,
                outputs=[args.artifact_path] if args.artifact_path else [],
                limits=policy.manifest_limits,
            )
            res = self._service.execute_workspace(self._workspace, manifest, policy=policy)
            if res.status == "timed_out":
                failures.append("subprocess timed out")
            else:
                if res.exit_code != args.expected_exit_code:
                    failures.append(f"exit {res.exit_code} != expected {args.expected_exit_code}")
                spec = AcceptanceSpec(
                    checks=spec_checks,
                    expected_outputs=[args.artifact_path] if args.artifact_path else [],
                )
                rep = evaluate_acceptance(
                    spec,
                    exec_ok=res.ok,
                    exit_code=res.exit_code,
                    stdout=res.stdout,
                    stderr=res.stderr,
                    workspace=self._workspace,
                    artifacts=res.artifacts,
                    execution_service=self._service,
                    policy=policy,
                    run_id=self._run_id,
                )
                for ev in rep.checks:
                    if ev.status == "failed" and ev.reason != "nonzero_exit":
                        failures.append(f"{ev.name}: expected {ev.expected}, got {ev.observed}")

        if args.function_name and args.expected_return is not None:
            checks.append(f"function {args.function_name} returns {args.expected_return!r}")
            probe_name = f"_spec_probe_{uuid.uuid4().hex[:8]}.py"
            probe_code = (
                "import importlib.util as iu\n"
                f"spec = iu.spec_from_file_location('mod', {rel!r})\n"
                "mod = iu.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                f"fn = getattr(mod, {args.function_name!r}, None)\n"
                f"print('OK' if fn and fn() == {args.expected_return!r} else 'FAIL')\n"
            ).encode()

            base_manifest = build_manifest_from_workspace(
                self._workspace,
                run_id=self._run_id,
                attempt_id=f"probe-{uuid.uuid4().hex[:8]}",
                runtime="python",
                entry_point=rel,
                limits=policy.manifest_limits,
            )
            snap = snapshot_workspace(self._workspace, base_manifest, limits=policy.manifest_limits)
            snap.source_bytes[probe_name] = probe_code
            snap.digests[probe_name] = FileDigest(
                probe_name, len(probe_code), hashlib.sha256(probe_code).hexdigest()
            )
            probe_manifest = WorkspaceManifest(
                schema_version=1,
                run_id=self._run_id,
                attempt_id=base_manifest.attempt_id,
                runtime="python",
                entry_point=probe_name,
                sources=[*base_manifest.sources, probe_name],
                inputs=base_manifest.inputs,
                test_paths=[],
                outputs=[],
            )
            snap.manifest = probe_manifest
            res = self._service.execute(
                ExecutionRequest(manifest=probe_manifest, snapshot=snap, policy=policy)
            )
            if res.status == "timed_out":
                failures.append("subprocess timed out")
            elif res.exit_code != 0:
                failures.append(f"probe exited {res.exit_code}: {res.stderr.strip()[:200]}")
            elif "OK" not in res.stdout:
                failures.append(f"{args.function_name} check failed: {res.stdout.strip()[:200]}")

        return {"passed": len(failures) == 0, "checks": checks, "failures": failures}

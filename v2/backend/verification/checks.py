"""Pure deterministic verifiers and centralized verification gating (T20, T21)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend import config
from backend.execution.worker import ExecutionPolicy, ExecutionRequest, ExecutionService
from backend.execution.workspace import (
    ArtifactRecord,
    FileDigest,
    ManifestValidationError,
    WorkspaceManifest,
    WorkspaceSnapshot,
    discover_workspace_files,
    ensure_no_escaping_links,
    normalize_logical_path,
    snapshot_workspace,
)
from backend.run_contracts import Status
from backend.verification.spec import AcceptanceSpec, VerificationCheckSpec

FailureStage = Literal[
    "setup",
    "syntax",
    "compilation",
    "logic",
    "missing_evidence",
    "external",
    "verification",
]

_NUMBER_RE = re.compile(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")


class AssertionEvidence(BaseModel):
    """Structured per-check outcome with expected, observed, and failure reason."""

    model_config = ConfigDict(strict=True)

    name: str
    kind: str
    status: Literal["passed", "failed", "inconclusive", "skipped"]
    expected: str
    observed: str
    reason: str
    trusted: bool = True


class VerificationReport(BaseModel):
    """Aggregate independent verification verdict across all acceptance rules."""

    model_config = ConfigDict(strict=True)

    schema_version: int = 1
    verification: Literal["unverified", "passed", "failed"]
    requires_human_review: bool = False
    spec_digest: str
    reason: str | None = None
    failure_stage: FailureStage | None = None
    checks: list[AssertionEvidence] = Field(default_factory=list)
    passed_count: int = 0
    failed_count: int = 0
    inconclusive_count: int = 0


def _read_target_bytes(
    target: str,
    workspace: Path | None,
    artifacts: Mapping[str, ArtifactRecord | dict[str, Any]],
) -> tuple[bytes | None, str | None]:
    """Safely read target bytes from published artifacts first, then workspace."""
    try:
        rel = normalize_logical_path(target)
    except ManifestValidationError as exc:
        return None, f"invalid_path:{exc}"

    if rel in artifacts:
        rec = artifacts[rel]
        storage_path = (
            rec.storage_path
            if isinstance(rec, ArtifactRecord)
            else (
                Path(rec["storage_path"])
                if isinstance(rec, dict) and rec.get("storage_path")
                else None
            )
        )
        if storage_path is not None and storage_path.exists():
            return storage_path.read_bytes(), None

    if workspace is None:
        return None, "missing_workspace"
    try:
        resolved = ensure_no_escaping_links(workspace, rel)
    except ManifestValidationError as exc:
        return None, str(exc)
    if not resolved.exists() or not resolved.is_file():
        return None, "file_not_found"
    return resolved.read_bytes(), None


def _decode_bytes(raw: bytes, encoding: str) -> tuple[str | None, str | None]:
    try:
        return raw.decode(encoding).replace("\r\n", "\n"), None
    except UnicodeDecodeError as exc:
        return None, f"decode_error:{exc.reason}"


def check_input_files(spec: AcceptanceSpec, workspace: Path | None) -> list[AssertionEvidence]:
    results: list[AssertionEvidence] = []
    for rel in spec.input_files:
        raw, err = _read_target_bytes(rel, workspace, {})
        if raw is None:
            results.append(
                AssertionEvidence(
                    name=f"input:{rel}",
                    kind="input_presence",
                    status="failed",
                    expected=f"readable input '{rel}'",
                    observed=err or "missing",
                    reason="missing_input",
                    trusted=True,
                )
            )
        else:
            results.append(
                AssertionEvidence(
                    name=f"input:{rel}",
                    kind="input_presence",
                    status="passed",
                    expected=f"readable input '{rel}'",
                    observed=f"{len(raw)} bytes",
                    reason="ok",
                    trusted=True,
                )
            )
    return results


def check_expected_outputs(
    spec: AcceptanceSpec,
    workspace: Path | None,
    artifacts: Mapping[str, ArtifactRecord | dict[str, Any]],
) -> list[AssertionEvidence]:
    results: list[AssertionEvidence] = []
    for rel in spec.expected_outputs:
        raw, err = _read_target_bytes(rel, workspace, artifacts)
        if raw is None or len(raw) == 0:
            reason = "empty_artifact" if raw == b"" else "missing_artifact"
            results.append(
                AssertionEvidence(
                    name=f"output:{rel}",
                    kind="file_exists",
                    status="failed",
                    expected=f"non-empty artifact '{rel}'",
                    observed=err or "empty",
                    reason=reason,
                    trusted=True,
                )
            )
        else:
            results.append(
                AssertionEvidence(
                    name=f"output:{rel}",
                    kind="file_exists",
                    status="passed",
                    expected=f"artifact '{rel}'",
                    observed=f"{len(raw)} bytes",
                    reason="ok",
                    trusted=True,
                )
            )
    return results


def _run_text_or_data_check(
    chk: VerificationCheckSpec,
    stdout: str,
    exit_code: int,
    workspace: Path | None,
    artifacts: Mapping[str, ArtifactRecord | dict[str, Any]],
) -> AssertionEvidence:
    if chk.kind == "stdout_contains":
        exp = str(chk.expected or "")
        if not stdout.strip():
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=repr(exp),
                observed="<empty>",
                reason="empty_output",
            )
        passed = exp in stdout
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="passed" if passed else "failed",
            expected=repr(exp),
            observed=stdout.strip()[:200],
            reason="ok" if passed else "stdout_mismatch",
        )

    if chk.kind == "stdout_equals":
        exp = str(chk.expected or "").strip()
        obs = stdout.replace("\r\n", "\n").strip()
        if not obs and exp:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=repr(exp),
                observed="<empty>",
                reason="empty_output",
            )
        passed = obs == exp
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="passed" if passed else "failed",
            expected=repr(exp),
            observed=repr(obs[:200]),
            reason="ok" if passed else "stdout_mismatch",
        )

    if chk.kind == "numeric_tolerance":
        exp_val = float(chk.expected)
        source_txt = stdout
        if chk.target:
            raw, err = _read_target_bytes(chk.target, workspace, artifacts)
            if raw is None:
                return AssertionEvidence(
                    name=chk.name,
                    kind=chk.kind,
                    status="failed",
                    expected=str(exp_val),
                    observed=err or "missing",
                    reason="missing_artifact",
                )
            decoded, dec_err = _decode_bytes(raw, chk.encoding)
            if decoded is None:
                return AssertionEvidence(
                    name=chk.name,
                    kind=chk.kind,
                    status="failed",
                    expected=str(exp_val),
                    observed=dec_err or "decode_error",
                    reason="encoding_error",
                )
            source_txt = decoded
        if not source_txt.strip():
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=str(exp_val),
                observed="<empty>",
                reason="empty_output",
            )
        matches = _NUMBER_RE.findall(source_txt)
        if not matches:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=str(exp_val),
                observed=source_txt.strip()[:120],
                reason="non_numeric_output",
            )
        obs_val = float(matches[-1])
        ok_num = abs(obs_val - exp_val) <= chk.tolerance
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="passed" if ok_num else "failed",
            expected=f"{exp_val} (+/- {chk.tolerance})",
            observed=str(obs_val),
            reason="ok" if ok_num else "numeric_mismatch",
        )

    if chk.kind == "file_exists":
        target = chk.target or ""
        raw, err = _read_target_bytes(target, workspace, artifacts)
        passed = raw is not None
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="passed" if passed else "failed",
            expected=f"file '{target}'",
            observed=f"{len(raw)} bytes" if raw is not None else (err or "missing"),
            reason="ok" if passed else "missing_artifact",
        )

    if chk.kind in ("file_contains", "file_equals"):
        target = chk.target or ""
        raw, err = _read_target_bytes(target, workspace, artifacts)
        if raw is None:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=repr(chk.expected),
                observed=err or "missing",
                reason="missing_artifact",
            )
        decoded, dec_err = _decode_bytes(raw, chk.encoding)
        if decoded is None:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=repr(chk.expected),
                observed=dec_err or "decode_error",
                reason="encoding_error",
            )
        exp = str(chk.expected or "")
        passed = decoded.rstrip("\r\n") == exp if chk.kind == "file_equals" else exp in decoded
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="passed" if passed else "failed",
            expected=repr(exp),
            observed=decoded.strip()[:200],
            reason="ok" if passed else "file_content_mismatch",
        )

    if chk.kind == "json_match":
        source_txt = stdout
        if chk.target:
            raw, err = _read_target_bytes(chk.target, workspace, artifacts)
            if raw is None:
                return AssertionEvidence(
                    name=chk.name,
                    kind=chk.kind,
                    status="failed",
                    expected=json.dumps(chk.expected),
                    observed=err or "missing",
                    reason="missing_artifact",
                )
            decoded, dec_err = _decode_bytes(raw, chk.encoding)
            if decoded is None:
                return AssertionEvidence(
                    name=chk.name,
                    kind=chk.kind,
                    status="failed",
                    expected=json.dumps(chk.expected),
                    observed=dec_err or "decode_error",
                    reason="encoding_error",
                )
            source_txt = decoded
        try:
            parsed = json.loads(source_txt)
        except Exception as exc:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=json.dumps(chk.expected),
                observed=f"invalid_json:{type(exc).__name__}",
                reason="invalid_json",
            )
        cur: Any = parsed
        if chk.key_path:
            for seg in chk.key_path.split("."):
                if isinstance(cur, dict) and seg in cur:
                    cur = cur[seg]
                else:
                    return AssertionEvidence(
                        name=chk.name,
                        kind=chk.kind,
                        status="failed",
                        expected=f"{chk.key_path}={chk.expected!r}",
                        observed=f"missing_key:{seg}",
                        reason="missing_key",
                    )
        if chk.expected is not None and cur != chk.expected:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=json.dumps(chk.expected),
                observed=json.dumps(cur)[:200],
                reason="json_mismatch",
            )
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="passed",
            expected=json.dumps(chk.expected),
            observed=json.dumps(cur)[:200],
            reason="ok",
        )

    if chk.kind == "csv_match":
        target = chk.target or "output.csv"
        raw, err = _read_target_bytes(target, workspace, artifacts)
        if raw is None:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=f"csv '{target}'",
                observed=err or "missing",
                reason="missing_artifact",
            )
        decoded, dec_err = _decode_bytes(raw, chk.encoding)
        if decoded is None:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=f"csv '{target}'",
                observed=dec_err or "decode_error",
                reason="encoding_error",
            )
        rows = list(csv.DictReader(io.StringIO(decoded)))
        if not rows:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected="non-empty CSV rows",
                observed="0 rows",
                reason="empty_csv",
            )
        headers = list(rows[0].keys())
        if chk.column and chk.column not in headers:
            return AssertionEvidence(
                name=chk.name,
                kind=chk.kind,
                status="failed",
                expected=f"column '{chk.column}'",
                observed=f"columns={headers}",
                reason="missing_column",
            )
        if chk.expected is not None:
            obs_target: Any = [r.get(chk.column) for r in rows] if chk.column else rows
            if obs_target != chk.expected:
                return AssertionEvidence(
                    name=chk.name,
                    kind=chk.kind,
                    status="failed",
                    expected=repr(chk.expected),
                    observed=repr(obs_target)[:200],
                    reason="csv_mismatch",
                )
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="passed",
            expected=f"column '{chk.column}'" if chk.column else "valid CSV",
            observed=f"{len(rows)} rows, columns={headers}",
            reason="ok",
        )

    if chk.kind == "natural_language":
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="inconclusive",
            expected=str(chk.expected or ""),
            observed="natural-language rule cannot be machine-verified",
            reason="requires_human_review",
            trusted=False,
        )

    return AssertionEvidence(
        name=chk.name,
        kind=chk.kind,
        status="inconclusive",
        expected=repr(chk.expected),
        observed="unsupported check",
        reason="unsupported_check",
        trusted=False,
    )


def _run_import_check(
    chk: VerificationCheckSpec,
    workspace: Path | None,
    execution_service: ExecutionService | None,
    policy: ExecutionPolicy | None,
    run_id: str,
) -> AssertionEvidence:
    if workspace is None or not workspace.exists():
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="failed",
            expected=str(chk.target or ""),
            observed="missing_workspace",
            reason="missing_workspace",
        )
    target = str(chk.target or "").strip()
    if not target:
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="failed",
            expected="non-empty import target",
            observed="empty",
            reason="invalid_import_target",
        )
    if ":" in target:
        mod_name, attr_name = target.split(":", 1)
        code = (
            f"import importlib\n"
            f"m = importlib.import_module({mod_name!r})\n"
            f"assert hasattr(m, {attr_name!r}), f'missing attr {attr_name}'\n"
            f"print('IMPORT_OK')\n"
        )
    else:
        code = f"import importlib\nimportlib.import_module({target!r})\nprint('IMPORT_OK')\n"

    svc = execution_service or ExecutionService()
    pol = policy or config.default_execution_policy(wall_timeout_s=10.0)
    try:
        sources, inputs = discover_workspace_files(workspace)
        probe_name = f"_verify_import_{uuid.uuid4().hex[:8]}.py"
        probe_bytes = code.encode()
        base_manifest = WorkspaceManifest(
            run_id=run_id,
            attempt_id=f"imp-{uuid.uuid4().hex[:8]}",
            runtime="python",
            entry_point=sources[0] if sources else probe_name,
            sources=sources,
            inputs=inputs,
        )
        if sources:
            snap = snapshot_workspace(workspace, base_manifest, limits=pol.manifest_limits)
        else:
            snap = WorkspaceSnapshot(manifest=base_manifest)
        snap.source_bytes[probe_name] = probe_bytes
        snap.digests[probe_name] = FileDigest(
            probe_name, len(probe_bytes), hashlib.sha256(probe_bytes).hexdigest()
        )
        probe_manifest = base_manifest.model_copy(
            update={"entry_point": probe_name, "sources": [*sources, probe_name]}
        )
        snap.manifest = probe_manifest
        res = svc.execute(ExecutionRequest(manifest=probe_manifest, snapshot=snap, policy=pol))
    except Exception as exc:
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="failed",
            expected=target,
            observed=str(exc),
            reason="import_staging_error",
        )

    ok_imp = res.ok and "IMPORT_OK" in res.stdout
    err_detail = (res.stderr.strip() or res.reason or "import_failed")[:200]
    return AssertionEvidence(
        name=chk.name,
        kind=chk.kind,
        status="passed" if ok_imp else "failed",
        expected=f"import {target}",
        observed="IMPORT_OK" if ok_imp else err_detail,
        reason="ok" if ok_imp else (res.reason or "import_failed"),
    )


def _run_pytest_check(
    chk: VerificationCheckSpec,
    spec: AcceptanceSpec,
    workspace: Path | None,
    execution_service: ExecutionService | None,
    policy: ExecutionPolicy | None,
    run_id: str,
) -> AssertionEvidence:
    if workspace is None or not workspace.exists():
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="failed",
            expected="pytest passes >= 1 test",
            observed="missing_workspace",
            reason="missing_workspace",
        )
    svc = execution_service or ExecutionService()
    pol = policy or config.default_execution_policy(wall_timeout_s=20.0)
    try:
        ws_sources, ws_inputs = discover_workspace_files(workspace)
        attempt_id = f"vtest-{uuid.uuid4().hex[:8]}"
        if chk.trusted_source == "hidden_fixture" or spec.hidden_tests_dir:
            hidden_dir = Path(str(chk.target or spec.hidden_tests_dir))
            if not hidden_dir.exists() or not hidden_dir.is_dir():
                return AssertionEvidence(
                    name=chk.name,
                    kind=chk.kind,
                    status="failed",
                    expected=f"hidden tests dir '{hidden_dir}'",
                    observed="missing hidden tests directory",
                    reason="missing_hidden_tests",
                )
            h_sources, h_inputs = discover_workspace_files(hidden_dir)
            test_files = [r for r in h_sources if r.endswith(".py")]
            if not test_files:
                return AssertionEvidence(
                    name=chk.name,
                    kind=chk.kind,
                    status="failed",
                    expected="at least one hidden test file",
                    observed="0 test files",
                    reason="zero_tests_collected",
                )
            base_manifest = WorkspaceManifest(
                run_id=run_id,
                attempt_id=attempt_id,
                runtime="python",
                entry_point=ws_sources[0] if ws_sources else None,
                sources=ws_sources,
                inputs=ws_inputs,
            )
            snap = (
                snapshot_workspace(workspace, base_manifest, limits=pol.manifest_limits)
                if (ws_sources or ws_inputs)
                else WorkspaceSnapshot(manifest=base_manifest)
            )
            hidden_test_paths: list[str] = []
            for h_rel in h_sources:
                p = ensure_no_escaping_links(hidden_dir, h_rel)
                raw = p.read_bytes()
                staged_rel = normalize_logical_path(f"__hidden_tests/{h_rel}")
                if staged_rel in snap.source_bytes or staged_rel in snap.input_bytes:
                    raise ManifestValidationError(f"Hidden test collision: {staged_rel}")
                snap.source_bytes[staged_rel] = raw
                snap.digests[staged_rel] = FileDigest(
                    staged_rel, len(raw), hashlib.sha256(raw).hexdigest()
                )
                hidden_test_paths.append(staged_rel)
            for h_in in h_inputs:
                p = ensure_no_escaping_links(hidden_dir, h_in)
                raw = p.read_bytes()
                staged_in = normalize_logical_path(f"__hidden_tests/{h_in}")
                snap.input_bytes[staged_in] = raw
                snap.digests[staged_in] = FileDigest(
                    staged_in, len(raw), hashlib.sha256(raw).hexdigest()
                )
            manifest = base_manifest.model_copy(
                update={
                    "entry_point": None,
                    "sources": [*ws_sources, *hidden_test_paths],
                    "inputs": [*ws_inputs],
                    "test_paths": [hidden_test_paths[0]]
                    if len(hidden_test_paths) == 1
                    else ["__hidden_tests"],
                }
            )
            snap.manifest = manifest
            res = svc.execute(
                ExecutionRequest(manifest=manifest, snapshot=snap, policy=pol, pytest_mode=True)
            )
        else:
            rel_test = normalize_logical_path(str(chk.target)) if chk.target else ""
            if rel_test and rel_test not in ws_sources:
                return AssertionEvidence(
                    name=chk.name,
                    kind=chk.kind,
                    status="failed",
                    expected=f"pytest '{rel_test}' passes >= 1 test",
                    observed=f"missing test file '{rel_test}'",
                    reason="missing_test_file",
                )
            manifest = WorkspaceManifest(
                run_id=run_id,
                attempt_id=attempt_id,
                runtime="python",
                sources=ws_sources,
                inputs=ws_inputs,
                test_paths=[rel_test] if rel_test else [],
            )
            res = svc.execute_workspace(workspace, manifest, policy=pol, pytest_mode=True)
    except Exception as exc:
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="failed",
            expected="pytest passes >= 1 test",
            observed=str(exc),
            reason="pytest_staging_error",
        )

    combined = f"{res.stdout}\n{res.stderr}".lower()
    if res.exit_code == 5 or "collected 0 items" in combined or "no tests ran" in combined:
        return AssertionEvidence(
            name=chk.name,
            kind=chk.kind,
            status="failed",
            expected="pytest collects and passes >= 1 test",
            observed="collected 0 items",
            reason="zero_tests_collected",
        )
    passed = res.ok and res.exit_code == 0
    return AssertionEvidence(
        name=chk.name,
        kind=chk.kind,
        status="passed" if passed else "failed",
        expected="pytest exit_code=0",
        observed=f"exit={res.exit_code}: {(res.stdout or res.stderr).strip()[:200]}",
        reason="ok" if passed else (res.reason or "tests_failed"),
    )


def evaluate_acceptance(
    spec: AcceptanceSpec,
    *,
    exec_ok: bool,
    exit_code: int,
    stdout: str,
    stderr: str,
    workspace: Path | None = None,
    artifacts: Mapping[str, ArtifactRecord | dict[str, Any]] | None = None,
    execution_service: ExecutionService | None = None,
    policy: ExecutionPolicy | None = None,
    run_id: str = "verify",
) -> VerificationReport:
    """Run all independent deterministic checks over execution outputs and artifacts."""
    arts = artifacts or {}
    checks: list[AssertionEvidence] = []

    checks.extend(check_input_files(spec, workspace))
    if any(c.reason == "missing_input" for c in checks):
        return VerificationReport(
            verification="failed",
            requires_human_review=False,
            spec_digest=spec.spec_digest,
            reason="missing_input",
            failure_stage="setup",
            checks=checks,
            passed_count=sum(1 for c in checks if c.status == "passed"),
            failed_count=sum(1 for c in checks if c.status == "failed"),
            inconclusive_count=0,
        )

    checks.extend(check_expected_outputs(spec, workspace, arts))

    if not exec_ok or exit_code != 0:
        checks.append(
            AssertionEvidence(
                name="execution_exit",
                kind="execution_exit",
                status="failed",
                expected="exit_code=0 and clean execution",
                observed=f"exec_ok={exec_ok}, exit_code={exit_code}, stderr={stderr.strip()[:160]}",
                reason="nonzero_exit",
                trusted=True,
            )
        )

    for chk in spec.checks:
        if chk.kind == "import_check":
            ev = _run_import_check(chk, workspace, execution_service, policy, run_id)
        elif chk.kind == "pytest_pass":
            ev = _run_pytest_check(chk, spec, workspace, execution_service, policy, run_id)
        else:
            ev = _run_text_or_data_check(chk, stdout, exit_code, workspace, arts)
        checks.append(ev)

    passed_n = sum(1 for c in checks if c.status == "passed")
    failed_n = sum(1 for c in checks if c.status == "failed")
    inconc_n = sum(1 for c in checks if c.status == "inconclusive")

    if failed_n > 0:
        first_fail = next(c for c in checks if c.status == "failed")
        stage: FailureStage = (
            "setup"
            if first_fail.reason in ("missing_input", "missing_hidden_tests", "missing_workspace")
            else "logic"
        )
        return VerificationReport(
            verification="failed",
            requires_human_review=False,
            spec_digest=spec.spec_digest,
            reason=first_fail.reason,
            failure_stage=stage,
            checks=checks,
            passed_count=passed_n,
            failed_count=failed_n,
            inconclusive_count=inconc_n,
        )

    if inconc_n or not any(c.status == "passed" and c.kind != "input_presence" for c in checks):
        # Empty requirements or natural-language-only requirements cannot become verified.
        return VerificationReport(
            verification="unverified",
            requires_human_review=inconc_n > 0,
            spec_digest=spec.spec_digest,
            reason="requires_human_review" if inconc_n > 0 else "no_deterministic_checks",
            failure_stage=None,
            checks=checks,
            passed_count=passed_n,
            failed_count=failed_n,
            inconclusive_count=inconc_n,
        )

    return VerificationReport(
        verification="passed",
        requires_human_review=inconc_n > 0,
        spec_digest=spec.spec_digest,
        reason="ok",
        failure_stage=None,
        checks=checks,
        passed_count=passed_n,
        failed_count=failed_n,
        inconclusive_count=inconc_n,
    )


def gate_run_outcome(
    *,
    exec_ok: bool,
    exec_status: Status,
    report: VerificationReport,
    spec: AcceptanceSpec,
    human_approved: bool | None = None,
) -> tuple[Status, Literal["unverified", "passed", "failed"], str | None]:
    """Centralized T21 decision gate separating execution outcome from verification."""
    if exec_status in ("cancelled", "timed_out"):
        verif: Literal["unverified", "passed", "failed"] = (
            "failed" if report.failed_count > 0 else "unverified"
        )
        return exec_status, verif, exec_status

    if report.spec_digest != spec.spec_digest:
        return "failed", "failed", "acceptance_spec_mismatch"

    if report.verification == "failed":
        return "failed", "failed", f"verification_failed:{report.reason or 'check'}"

    if report.requires_human_review and human_approved is False:
        return "failed", "failed", "human_review_rejected"

    if not exec_ok:
        return "failed", "unverified", "required_work_failed"

    if report.requires_human_review and not human_approved:
        return "succeeded", "unverified", "requires_human_review"
    if report.verification == "passed":
        return "succeeded", "passed", None

    # Empty or natural-language-only requirements keep verification="unverified".
    return "succeeded", "unverified", None

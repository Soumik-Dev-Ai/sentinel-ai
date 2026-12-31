"""Isolated execution service, runtime capability probing, and worker backends."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from backend.execution.limits import (
    BoundedProcessResult,
    MonotonicDeadline,
    ResourceLimits,
    run_bounded_process,
)
from backend.execution.workspace import (
    ArtifactRecord,
    ManifestLimits,
    ManifestValidationError,
    RuntimeName,
    WorkspaceManifest,
    WorkspaceSnapshot,
    WorkspaceStager,
    snapshot_workspace,
)

IsolationMode = Literal["container", "subprocess", "unavailable"]


@dataclass(frozen=True)
class RuntimeSpec:
    runtime: RuntimeName
    default_entry: str
    compile_binary: str | None
    run_binary: str | None
    apply_rlimit_as: bool = True

    def build_compile_cmd(
        self, src_rel: str, bin_name: str, compiler_path: str
    ) -> list[str] | None:
        if not self.compile_binary:
            return None
        if self.runtime == "c":
            return [
                compiler_path,
                "-Wall",
                "-Wextra",
                "-O2",
                src_rel,
                "-o",
                bin_name,
                "-pthread",
                "-lm",
            ]
        if self.runtime == "cpp":
            return [
                compiler_path,
                "-std=c++20",
                "-Wall",
                "-Wextra",
                "-O2",
                src_rel,
                "-o",
                bin_name,
                "-pthread",
            ]
        if self.runtime == "rust":
            return [compiler_path, "-O", src_rel, "-o", bin_name]
        if self.runtime == "go":
            return [compiler_path, "build", "-o", bin_name, src_rel]
        return None


RUNTIME_SPECS: dict[RuntimeName, RuntimeSpec] = {
    "python": RuntimeSpec("python", "main.py", None, "python", apply_rlimit_as=True),
    "javascript": RuntimeSpec("javascript", "main.js", None, "node", apply_rlimit_as=False),
    "c": RuntimeSpec("c", "main.c", "gcc", None, apply_rlimit_as=True),
    "cpp": RuntimeSpec("cpp", "main.cpp", "g++", None, apply_rlimit_as=True),
    "go": RuntimeSpec("go", "main.go", "go", None, apply_rlimit_as=False),
    "rust": RuntimeSpec("rust", "main.rs", "rustc", None, apply_rlimit_as=False),
}

EXT_RUNTIME_MAP: dict[str, RuntimeName] = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".c": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".go": "go",
    ".rs": "rust",
}


@dataclass(frozen=True)
class RuntimeCapability:
    runtime: RuntimeName
    available: bool
    executable: str | None = None
    version: str | None = None
    reason: str | None = None


def _probe_version(binary: str, flag: str = "--version") -> str | None:
    try:
        arg = "version" if Path(binary).stem.lower() == "go" else flag
        proc = subprocess.run(
            [binary, arg],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0:
            return None
        line = (proc.stdout or proc.stderr or "").strip().splitlines()
        return line[0][:120] if line else None
    except Exception:
        return None


def probe_runtime_capabilities(
    include_versions: bool = False,
) -> dict[RuntimeName, RuntimeCapability]:
    """Inspect supported runtime binaries on the current worker host."""
    caps: dict[RuntimeName, RuntimeCapability] = {}
    for name, spec in RUNTIME_SPECS.items():
        if name == "python":
            exe: str | None = sys.executable
        else:
            target_bin = spec.compile_binary or spec.run_binary
            exe = shutil.which(target_bin) if target_bin else None
        if not exe:
            caps[name] = RuntimeCapability(
                runtime=name,
                available=False,
                reason=f"runtime_unavailable:{name}",
            )
            continue
        ver = _probe_version(exe) if (include_versions or name == "rust") else None
        if name == "rust" and ver is None:
            caps[name] = RuntimeCapability(
                runtime=name,
                available=False,
                reason=f"runtime_unavailable:{name}",
            )
            continue
        caps[name] = RuntimeCapability(
            runtime=name,
            available=True,
            executable=exe,
            version=ver if include_versions else None,
        )
    return caps


def build_sanitized_env(scratch_dir: Path, runtime: RuntimeName | None = None) -> dict[str, str]:
    """Construct a minimal credential-free environment scoped to scratch_dir."""
    scratch_str = str(scratch_dir)
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": scratch_str,
        "TMP": scratch_str,
        "TEMP": scratch_str,
        "TMPDIR": scratch_str,
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if os.name == "nt":
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC"):
            val = os.environ.get(key)
            if val:
                env[key] = val
    if runtime == "go" or runtime is None:
        go_cache = str(scratch_dir / "gocache")
        Path(go_cache).mkdir(parents=True, exist_ok=True)
        env["GOMAXPROCS"] = "1"
        env["CGO_ENABLED"] = "0"
        env["GOCACHE"] = go_cache
        env["GOTMPDIR"] = scratch_str
    if runtime == "rust":
        for key, subdir in (
            ("RUSTUP_HOME", ".rustup"),
            ("CARGO_HOME", ".cargo"),
            ("RUSTUP_TOOLCHAIN", ""),
        ):
            val = os.environ.get(key)
            if val:
                env[key] = val
            elif subdir:
                candidate = Path.home() / subdir
                if candidate.is_dir():
                    env[key] = str(candidate)
    return env


class IsolationPolicy(BaseModel):
    model_config = ConfigDict(strict=True)
    require_isolation: bool = True
    allow_network: bool = False
    worker_image: str = Field(
        default_factory=lambda: os.getenv("SENTINEL_WORKER_IMAGE", "sentinel-worker:latest")
    )
    container_user: str = "65534:65534"


class ExecutionPolicy(BaseModel):
    model_config = ConfigDict(strict=True)
    isolation: IsolationPolicy = Field(default_factory=IsolationPolicy)
    resource_limits: ResourceLimits = Field(default_factory=ResourceLimits)
    manifest_limits: ManifestLimits = Field(default_factory=ManifestLimits)


@dataclass
class ExecutionRequest:
    manifest: WorkspaceManifest
    snapshot: WorkspaceSnapshot
    policy: ExecutionPolicy = field(default_factory=ExecutionPolicy)
    pytest_mode: bool = False
    cancel_event: threading.Event | None = None


@dataclass
class ExecutionResult:
    status: Literal["succeeded", "failed", "cancelled", "timed_out"]
    exit_code: int
    stdout: str
    stderr: str
    stage: Literal[
        "validation", "isolation", "capability", "compilation", "runtime", "timeout", "cancelled"
    ]
    error_type: str | None = None
    reason: str | None = None
    elapsed_seconds: float = 0.0
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    cleanup_ok: bool = True
    isolation_mode: IsolationMode = "unavailable"
    isolation_enforced: bool = False
    runtime_available: bool = True
    artifacts: dict[str, ArtifactRecord] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == "succeeded" and self.exit_code == 0

    def to_tool_dict(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "stage": self.stage,
            "error_type": self.error_type,
            "reason": self.reason,
            "elapsed_seconds": self.elapsed_seconds,
            "stdout_truncated": self.stdout_truncated,
            "stderr_truncated": self.stderr_truncated,
            "cleanup_ok": self.cleanup_ok,
            "isolation_mode": self.isolation_mode,
            "isolation_enforced": self.isolation_enforced,
            "runtime_available": self.runtime_available,
            "artifacts": {
                k: {
                    "artifact_id": v.artifact_id,
                    "path": v.path,
                    "byte_count": v.byte_count,
                    "sha256": v.sha256,
                }
                for k, v in self.artifacts.items()
            },
        }


def _classify_exit_error(exit_code: int, limit_reason: str | None) -> tuple[str | None, str]:
    if limit_reason == "cancelled":
        return "CancelledError", "cancelled"
    if limit_reason == "timeout" or exit_code == 124:
        return "TimeoutError", "timeout"
    if limit_reason == "output_limit_exceeded":
        return "OutputLimitExceeded", "output_limit_exceeded"
    if exit_code in (139, -11, 3221225477):
        return "SegmentationFault (SIGSEGV)", "runtime_error"
    if exit_code in (134, -6, 3221225786):
        return "AssertionFailure / Abort (SIGABRT)", "runtime_error"
    if exit_code != 0:
        return "RuntimeError", "runtime_error"
    return None, "runtime"


@dataclass
class IsolationProbe:
    isolated: bool
    mode: IsolationMode
    detail: str
    identity: str | None = None


class WorkerBackend(Protocol):
    def probe(self, policy: IsolationPolicy) -> IsolationProbe: ...

    def execute_staged(
        self,
        request: ExecutionRequest,
        attempt_dir: Path,
        deadline: MonotonicDeadline,
    ) -> ExecutionResult: ...


class DockerWorkerBackend:
    """Containerized worker enforcing user namespace, network-off, readonly rootfs, and cgroups."""

    def __init__(self, docker_bin: str | None = None) -> None:
        self._docker_bin = docker_bin

    def _bin(self) -> str | None:
        if self._docker_bin:
            return self._docker_bin
        if os.name == "nt":
            return shutil.which("docker.exe") or shutil.which("docker")
        return shutil.which("docker")

    def probe(self, policy: IsolationPolicy) -> IsolationProbe:
        if (
            os.name == "nt"
            and not self._docker_bin
            and not os.getenv("DOCKER_HOST")
            and not os.getenv("DOCKER_CONTEXT")
        ):
            try:
                pipes = set(os.listdir(r"\\.\pipe"))
                if "dockerDesktopLinuxEngine" not in pipes and "docker_engine" not in pipes:
                    return IsolationProbe(False, "unavailable", "local Docker engine is offline")
            except OSError:
                pass
        docker_exe = self._bin()
        if not docker_exe:
            return IsolationProbe(False, "unavailable", "docker binary missing")
        try:
            info = subprocess.run(
                [docker_exe, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if info.returncode != 0:
                return IsolationProbe(False, "unavailable", "docker daemon unreachable")
            img = subprocess.run(
                [docker_exe, "image", "inspect", policy.worker_image],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if img.returncode != 0:
                return IsolationProbe(
                    False, "unavailable", f"worker image missing: {policy.worker_image}"
                )
            return IsolationProbe(
                True,
                "container",
                f"docker {info.stdout.strip()}",
                identity=policy.container_user,
            )
        except Exception as exc:
            return IsolationProbe(
                False, "unavailable", f"docker probe failed: {type(exc).__name__}"
            )

    def _container_cmd(
        self,
        container_name: str,
        attempt_dir: Path,
        policy: IsolationPolicy,
        limits: ResourceLimits,
        inner_cmd: list[str],
    ) -> list[str]:
        docker_exe = self._bin() or "docker"
        net = "bridge" if policy.allow_network else "none"
        cmd = [
            docker_exe,
            "run",
            "--rm",
            "--name",
            container_name,
            "--init",
            "--user",
            policy.container_user,
            "--network",
            net,
            "--read-only",
            "--tmpfs",
            f"/work:rw,exec,nosuid,nodev,size={limits.max_disk_bytes},mode=1777",
            "--cpus",
            str(min(1.0, limits.cpu_seconds / limits.wall_timeout_s)),
            "--ulimit",
            f"cpu={limits.cpu_seconds}:{limits.cpu_seconds}",
            "--shm-size",
            "64k",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit",
            str(limits.max_processes),
            "--memory",
            f"{limits.memory_mb}m",
            "-e",
            "HOME=/work/.scratch",
            "-e",
            "TMPDIR=/work/.scratch",
            "-e",
            "GOCACHE=/work/.scratch/gocache",
            "-e",
            "GOMAXPROCS=1",
            "-e",
            "CGO_ENABLED=0",
            "--workdir",
            "/work",
            "-v",
            f"{attempt_dir.resolve()}:/inputs:ro",
            policy.worker_image,
        ]
        cmd.extend(inner_cmd)
        return cmd

    def _force_remove_container(self, container_name: str) -> None:
        docker_exe = self._bin()
        if not docker_exe:
            return
        with contextlib.suppress(Exception):
            subprocess.run(
                [docker_exe, "rm", "-f", container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )

    def execute_staged(
        self,
        request: ExecutionRequest,
        attempt_dir: Path,
        deadline: MonotonicDeadline,
    ) -> ExecutionResult:
        manifest = request.manifest
        limits = request.policy.resource_limits
        policy = request.policy.isolation
        spec = RUNTIME_SPECS[manifest.runtime]
        raw_id = f"{manifest.run_id}-{manifest.attempt_id}"
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "-", raw_id)[:32].strip("-.") or "job"
        suffix = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:8]
        cname = f"sentinel-w-{safe_id}-{suffix}"
        env = {"PATH": os.environ.get("PATH", "")}

        entry = manifest.entry_point or spec.default_entry
        commands = []
        if request.pytest_mode and manifest.runtime == "python":
            commands.append(
                ["python3", "-m", "pytest", *(manifest.test_paths or ["."]), "-v", "--tb=short"]
            )
        elif spec.compile_binary:
            compile_cmd = spec.build_compile_cmd(entry, "exec.bin", spec.compile_binary)
            if compile_cmd:
                commands.append(compile_cmd)
            commands.append(["./exec.bin"])
        else:
            commands.append([spec.run_binary or "python3", entry])
        max_bytes = request.policy.manifest_limits.max_output_bytes
        args = json.dumps([commands, manifest.outputs, max_bytes])
        # Only the declared files can be returned. The input mount is read-only.
        transport_limits = (
            limits.model_copy(
                update={
                    "max_output_bytes": limits.max_output_bytes + 2 * max_bytes + len(args) + 1024
                }
            )
            if manifest.outputs
            else limits
        )
        result = self._run_container_cmd(
            cname,
            attempt_dir,
            policy,
            transport_limits,
            env,
            ["python3", "-I", "/opt/container_job.py", args],
            deadline,
            request.cancel_event,
        )
        if result.exit_code == 125 and spec.compile_binary:
            result.stage = "compilation"
            result.reason = "compile_error"
        if manifest.outputs and result.ok:
            text, mark, tail = result.stdout.rpartition("\nSENTINEL_OUTPUTS=")
            try:
                if not mark:
                    raise ValueError("missing output frame")
                files = json.loads(tail)
                if not isinstance(files, dict) or set(files) - set(manifest.outputs):
                    raise ValueError("unexpected output")
                for name, value in files.items():
                    data = base64.b64decode(value, validate=True)
                    max_bytes -= len(data)
                    if max_bytes < 0:
                        raise ValueError("oversize")
                    target = attempt_dir / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                result.stdout = text
            except (TypeError, ValueError, OSError) as exc:
                raise ManifestValidationError("invalid worker output") from exc
        if max(len(result.stdout.encode()), len(result.stderr.encode())) > limits.max_output_bytes:
            result.status = "failed"
            result.reason = "output_limit_exceeded"
            result.exit_code = 125
            result.stdout = result.stdout.encode()[: limits.max_output_bytes].decode(
                errors="ignore"
            )
            result.stderr = result.stderr.encode()[: limits.max_output_bytes].decode(
                errors="ignore"
            )
        return result

    def _run_container_cmd(
        self,
        cname: str,
        attempt_dir: Path,
        policy: IsolationPolicy,
        limits: ResourceLimits,
        env: dict[str, str],
        inner_cmd: list[str],
        deadline: MonotonicDeadline,
        cancel_event: threading.Event | None,
    ) -> ExecutionResult:
        full_cmd = self._container_cmd(cname, attempt_dir, policy, limits, inner_cmd)
        try:
            proc_res = run_bounded_process(
                full_cmd,
                cwd=attempt_dir,
                env=env,
                limits=limits,
                deadline=deadline,
                cancel_event=cancel_event,
                apply_address_space_limit=False,
            )
        finally:
            self._force_remove_container(cname)
        return _result_from_bounded(
            proc_res,
            isolation_mode="container",
            isolation_enforced=True,
            elapsed_total=deadline.elapsed(),
        )


class SubprocessWorkerBackend:
    """Scoped restricted local subprocess backend (not container/OS-isolated)."""

    def probe(self, policy: IsolationPolicy) -> IsolationProbe:
        return IsolationProbe(
            isolated=False,
            mode="subprocess",
            detail="local subprocess with stripped env and rlimits only (no container boundary)",
        )

    def execute_staged(
        self,
        request: ExecutionRequest,
        attempt_dir: Path,
        deadline: MonotonicDeadline,
    ) -> ExecutionResult:
        manifest = request.manifest
        limits = request.policy.resource_limits
        if manifest.runtime == "python":
            cap = RuntimeCapability(runtime="python", available=True, executable=sys.executable)
        else:
            cap = probe_runtime_capabilities()[manifest.runtime]
        if not cap.available or not cap.executable:
            return ExecutionResult(
                status="failed",
                exit_code=127,
                stdout="",
                stderr=f"Runtime '{manifest.runtime}' is unavailable in this worker",
                stage="capability",
                error_type="RuntimeUnavailable",
                reason=cap.reason or f"runtime_unavailable:{manifest.runtime}",
                elapsed_seconds=deadline.elapsed(),
                isolation_mode="subprocess",
                isolation_enforced=False,
                runtime_available=False,
            )

        spec = RUNTIME_SPECS[manifest.runtime]
        scratch_dir = Path(tempfile.mkdtemp(prefix="sentinel_scratch_"))
        env = build_sanitized_env(scratch_dir, runtime=manifest.runtime)

        try:
            if request.pytest_mode and manifest.runtime == "python":
                target = manifest.test_paths[0] if manifest.test_paths else "."
                cmd = [cap.executable, "-m", "pytest", target, "-v", "--tb=short"]
                res = run_bounded_process(
                    cmd,
                    cwd=attempt_dir,
                    env=env,
                    limits=limits,
                    deadline=deadline,
                    cancel_event=request.cancel_event,
                    apply_address_space_limit=spec.apply_rlimit_as,
                )
                return _result_from_bounded(
                    res,
                    isolation_mode="subprocess",
                    isolation_enforced=False,
                    elapsed_total=deadline.elapsed(),
                )

            bin_name = "exec.exe" if os.name == "nt" else "exec.bin"
            entry = manifest.entry_point or spec.default_entry
            if spec.compile_binary:
                compile_cmd = spec.build_compile_cmd(entry, bin_name, cap.executable)
                if compile_cmd is not None:
                    comp_res = run_bounded_process(
                        compile_cmd,
                        cwd=attempt_dir,
                        env=env,
                        limits=limits,
                        deadline=deadline,
                        cancel_event=request.cancel_event,
                        apply_address_space_limit=spec.apply_rlimit_as,
                    )
                    if comp_res.limit_reason or comp_res.exit_code != 0:
                        out = _result_from_bounded(
                            comp_res,
                            isolation_mode="subprocess",
                            isolation_enforced=False,
                            elapsed_total=deadline.elapsed(),
                        )
                        if comp_res.limit_reason is None:
                            out.stage = "compilation"
                            out.error_type = "CompileError"
                            out.reason = "compile_error"
                        return out
                run_cmd = [str((attempt_dir / bin_name).resolve())]
            else:
                run_cmd = [cap.executable, entry]

            run_res = run_bounded_process(
                run_cmd,
                cwd=attempt_dir,
                env=env,
                limits=limits,
                deadline=deadline,
                cancel_event=request.cancel_event,
                apply_address_space_limit=spec.apply_rlimit_as,
            )
            return _result_from_bounded(
                run_res,
                isolation_mode="subprocess",
                isolation_enforced=False,
                elapsed_total=deadline.elapsed(),
            )
        finally:
            shutil.rmtree(scratch_dir, ignore_errors=True)


def _result_from_bounded(
    res: BoundedProcessResult,
    isolation_mode: IsolationMode,
    isolation_enforced: bool,
    elapsed_total: float,
) -> ExecutionResult:
    err_type, reason = _classify_exit_error(res.exit_code, res.limit_reason)
    if res.limit_reason == "cancelled":
        return ExecutionResult(
            status="cancelled",
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            stage="cancelled",
            error_type=err_type,
            reason=reason,
            elapsed_seconds=elapsed_total,
            stdout_truncated=res.stdout_truncated,
            stderr_truncated=res.stderr_truncated,
            cleanup_ok=res.cleanup_ok,
            isolation_mode=isolation_mode,
            isolation_enforced=isolation_enforced,
        )
    if res.limit_reason == "timeout":
        return ExecutionResult(
            status="timed_out",
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            stage="timeout",
            error_type=err_type,
            reason=reason,
            elapsed_seconds=elapsed_total,
            stdout_truncated=res.stdout_truncated,
            stderr_truncated=res.stderr_truncated,
            cleanup_ok=res.cleanup_ok,
            isolation_mode=isolation_mode,
            isolation_enforced=isolation_enforced,
        )
    succeeded = res.exit_code == 0 and res.limit_reason is None
    return ExecutionResult(
        status="succeeded" if succeeded else "failed",
        exit_code=res.exit_code,
        stdout=res.stdout,
        stderr=res.stderr,
        stage="runtime",
        error_type=err_type if not succeeded else None,
        reason=None if succeeded else reason,
        elapsed_seconds=elapsed_total,
        stdout_truncated=res.stdout_truncated,
        stderr_truncated=res.stderr_truncated,
        cleanup_ok=res.cleanup_ok,
        isolation_mode=isolation_mode,
        isolation_enforced=isolation_enforced,
    )


class ExecutionService:
    """Single policy boundary validating manifests, enforcing isolation, staging, and running."""

    def __init__(
        self,
        stager: WorkspaceStager | None = None,
        isolated_backend: WorkerBackend | None = None,
        local_backend: WorkerBackend | None = None,
    ) -> None:
        self.stager = stager or WorkspaceStager()
        self.isolated_backend = isolated_backend or DockerWorkerBackend()
        self.local_backend = local_backend or SubprocessWorkerBackend()

    def probe_isolation(self, policy: IsolationPolicy | None = None) -> IsolationProbe:
        pol = policy or IsolationPolicy()
        iso = self.isolated_backend.probe(pol)
        if iso.isolated:
            return iso
        if pol.require_isolation:
            return iso
        return self.local_backend.probe(pol)

    def execute_workspace(
        self,
        workspace: Path,
        manifest: WorkspaceManifest,
        policy: ExecutionPolicy | None = None,
        pytest_mode: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> ExecutionResult:
        pol = policy or ExecutionPolicy()
        try:
            snap = snapshot_workspace(workspace, manifest, limits=pol.manifest_limits)
        except ManifestValidationError as exc:
            return ExecutionResult(
                status="failed",
                exit_code=1,
                stdout="",
                stderr=str(exc),
                stage="validation",
                error_type="ManifestValidationError",
                reason="manifest_invalid",
            )
        return self.execute(
            ExecutionRequest(
                manifest=snap.manifest,
                snapshot=snap,
                policy=pol,
                pytest_mode=pytest_mode,
                cancel_event=cancel_event,
            )
        )

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        pol = request.policy
        deadline = MonotonicDeadline(pol.resource_limits.wall_timeout_s)
        iso_probe = self.isolated_backend.probe(pol.isolation)

        if iso_probe.isolated:
            backend = self.isolated_backend
        elif pol.isolation.require_isolation or os.getenv("SENTINEL_SHARED_DEPLOYMENT") == "1":
            return ExecutionResult(
                status="failed",
                exit_code=126,
                stdout="",
                stderr=f"Isolated worker required but unavailable: {iso_probe.detail}",
                stage="isolation",
                error_type="IsolationUnavailable",
                reason="isolation_unavailable",
                elapsed_seconds=deadline.elapsed(),
                isolation_mode="unavailable",
                isolation_enforced=False,
            )
        else:
            backend = self.local_backend

        attempt_dir = self.stager.attempt_dir(request.manifest)
        try:
            attempt_dir = self.stager.stage(request.snapshot)
            result = backend.execute_staged(request, attempt_dir, deadline)
            if result.status == "succeeded" and request.manifest.outputs:
                try:
                    result.artifacts = self.stager.collect_outputs(
                        attempt_dir, request.manifest, limits=pol.manifest_limits
                    )
                except ManifestValidationError as exc:
                    result.status = "failed"
                    result.exit_code = 1
                    result.error_type = "OutputValidationError"
                    result.reason = "output_invalid"
                    result.stderr = f"{result.stderr}\n{exc}".strip()
            return result
        except ManifestValidationError as exc:
            return ExecutionResult(
                status="failed",
                exit_code=1,
                stdout="",
                stderr=str(exc),
                stage="validation",
                error_type="ManifestValidationError",
                reason="manifest_invalid",
                elapsed_seconds=deadline.elapsed(),
                isolation_mode=iso_probe.mode,
                isolation_enforced=iso_probe.isolated,
            )
        finally:
            self.stager.cleanup(attempt_dir)

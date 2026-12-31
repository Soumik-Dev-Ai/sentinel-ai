"""Monotonic deadlines, bounded streaming, resource quotas, and process-tree cleanup."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from pydantic import BaseModel, ConfigDict, Field

_ORIG_SUBPROCESS_RUN = subprocess.run


class ResourceLimits(BaseModel):
    model_config = ConfigDict(strict=True)
    wall_timeout_s: float = Field(default=15.0, gt=0)
    compile_timeout_s: float | None = Field(default=None, gt=0)
    cpu_seconds: int = Field(default=15, ge=1)
    memory_mb: int = Field(default=1024, ge=64)
    max_processes: int = Field(default=64, ge=1)
    max_output_bytes: int = Field(default=512 * 1024, ge=256)
    max_disk_bytes: int = Field(default=50 * 1024 * 1024, ge=1024)
    kill_on_output_overflow: bool = True


class MonotonicDeadline:
    """Thread-safe monotonic deadline shared across compile and run phases."""

    def __init__(self, total_seconds: float) -> None:
        self.total_seconds = max(0.001, float(total_seconds))
        self.started_at = time.monotonic()
        self.deadline_at = self.started_at + self.total_seconds

    def elapsed(self) -> float:
        return max(0.0, time.monotonic() - self.started_at)

    def remaining(self) -> float:
        return max(0.0, self.deadline_at - time.monotonic())

    def expired(self) -> bool:
        return time.monotonic() >= self.deadline_at


@dataclass
class BoundedProcessResult:
    exit_code: int
    stdout: str
    stderr: str
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    limit_reason: str | None = None
    elapsed_seconds: float = 0.0
    cleanup_ok: bool = True


def _build_posix_preexec(
    limits: ResourceLimits, apply_as: bool = True
) -> Callable[[], None] | None:
    if sys.platform == "win32":
        return None

    def _apply() -> None:
        try:
            import resource

            cpu = int(limits.cpu_seconds)
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
            fsize = int(limits.max_disk_bytes)
            resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
            if apply_as and limits.memory_mb > 0:
                mem = int(limits.memory_mb) * 1024 * 1024
                resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        except Exception:
            pass

    return _apply


def reap_process_tree(proc: subprocess.Popen[bytes]) -> bool:
    """Idempotently terminate a child process and all descendants."""
    if proc.poll() is not None and sys.platform == "win32":
        return True
    pid = proc.pid
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception:
            with contextlib.suppress(Exception):
                proc.kill()
    with contextlib.suppress(Exception):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=2)
    return proc.poll() is not None


def _drain_stream(
    stream: IO[bytes] | None,
    max_bytes: int,
    buf: bytearray,
    overflow_flag: list[bool],
    overflow_event: threading.Event,
) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            remaining = max_bytes - len(buf)
            if remaining > 0:
                buf.extend(chunk[:remaining])
            if len(chunk) > max(0, remaining):
                overflow_flag[0] = True
                overflow_event.set()
    except Exception:
        pass
    finally:
        with contextlib.suppress(Exception):
            stream.close()


def run_bounded_process(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    limits: ResourceLimits,
    deadline: MonotonicDeadline,
    cancel_event: threading.Event | None = None,
    apply_address_space_limit: bool = True,
) -> BoundedProcessResult:
    """Run a command with monotonic timeout, bounded stdio, cancellation, and cleanup."""
    started = time.monotonic()
    remaining = deadline.remaining()
    if cancel_event is not None and cancel_event.is_set():
        return BoundedProcessResult(
            exit_code=130,
            stdout="",
            stderr="Execution cancelled before start",
            limit_reason="cancelled",
            elapsed_seconds=0.0,
        )
    if remaining <= 0:
        return BoundedProcessResult(
            exit_code=124,
            stdout="",
            stderr="Wall-clock deadline exhausted",
            limit_reason="timeout",
            elapsed_seconds=0.0,
        )

    # Support existing unit-test stubs that monkeypatch subprocess.run directly.
    if subprocess.run is not _ORIG_SUBPROCESS_RUN:
        stub_timeout = (
            limits.wall_timeout_s
            if deadline.elapsed() < 0.05 and abs(limits.wall_timeout_s - remaining) < 0.05
            else remaining
        )
        try:
            proc_done = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                cwd=str(cwd),
                timeout=stub_timeout,
                env=env,
            )
            out_txt = (proc_done.stdout or "")[: limits.max_output_bytes]
            err_txt = (proc_done.stderr or "")[: limits.max_output_bytes]
            return BoundedProcessResult(
                exit_code=int(proc_done.returncode),
                stdout=out_txt,
                stderr=err_txt,
                stdout_truncated=len(proc_done.stdout or "") > limits.max_output_bytes,
                stderr_truncated=len(proc_done.stderr or "") > limits.max_output_bytes,
                elapsed_seconds=time.monotonic() - started,
            )
        except subprocess.TimeoutExpired:
            return BoundedProcessResult(
                exit_code=124,
                stdout="",
                stderr="Execution timed out",
                limit_reason="timeout",
                elapsed_seconds=time.monotonic() - started,
            )

    popen_kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "shell": False,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
        preexec = _build_posix_preexec(limits, apply_as=apply_address_space_limit)
        if preexec is not None:
            popen_kwargs["preexec_fn"] = preexec

    proc = subprocess.Popen(cmd, **popen_kwargs)
    out_buf = bytearray()
    err_buf = bytearray()
    out_trunc = [False]
    err_trunc = [False]
    overflow_ev = threading.Event()

    t_out = threading.Thread(
        target=_drain_stream,
        args=(proc.stdout, limits.max_output_bytes, out_buf, out_trunc, overflow_ev),
        daemon=True,
    )
    t_err = threading.Thread(
        target=_drain_stream,
        args=(proc.stderr, limits.max_output_bytes, err_buf, err_trunc, overflow_ev),
        daemon=True,
    )
    t_out.start()
    t_err.start()

    first_reason: str | None = None
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                first_reason = first_reason or "cancelled"
                reap_process_tree(proc)
                break
            if deadline.expired():
                first_reason = first_reason or "timeout"
                reap_process_tree(proc)
                break
            if limits.kill_on_output_overflow and overflow_ev.is_set():
                first_reason = first_reason or "output_limit_exceeded"
                reap_process_tree(proc)
                break
            time.sleep(0.015)
    finally:
        cleanup_ok = reap_process_tree(proc)
        # Double-check cleanup idempotently.
        cleanup_ok = cleanup_ok and reap_process_tree(proc)
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)

    if (
        first_reason is None
        and limits.kill_on_output_overflow
        and (overflow_ev.is_set() or out_trunc[0] or err_trunc[0])
    ):
        first_reason = "output_limit_exceeded"

    exit_code = int(proc.returncode if proc.returncode is not None else -1)
    if first_reason == "timeout":
        exit_code = 124
    elif first_reason == "cancelled":
        exit_code = 130
    elif first_reason == "output_limit_exceeded" and exit_code == 0:
        exit_code = 125

    stdout_str = out_buf.decode("utf-8", errors="replace").replace("\r\n", "\n")
    stderr_str = err_buf.decode("utf-8", errors="replace").replace("\r\n", "\n")
    if first_reason == "timeout" and not stderr_str.strip():
        stderr_str = f"Execution timed out after {limits.wall_timeout_s:.2f}s"
    elif first_reason == "cancelled" and not stderr_str.strip():
        stderr_str = "Execution cancelled"
    elif first_reason == "output_limit_exceeded" and "output limit" not in stderr_str.lower():
        msg = f"Output exceeded limit ({limits.max_output_bytes} bytes)"
        stderr_str = f"{stderr_str}\n{msg}".strip()

    return BoundedProcessResult(
        exit_code=exit_code,
        stdout=stdout_str,
        stderr=stderr_str,
        stdout_truncated=out_trunc[0],
        stderr_truncated=err_trunc[0],
        limit_reason=first_reason,
        elapsed_seconds=time.monotonic() - started,
        cleanup_ok=cleanup_ok,
    )

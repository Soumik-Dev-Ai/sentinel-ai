"""Executor agent — runs staged workspace artifacts through the unified ExecutionService."""
from __future__ import annotations

import contextlib
import re
import uuid
from pathlib import Path
from typing import Any

from backend import config
from backend.execution.worker import EXT_RUNTIME_MAP, ExecutionPolicy, ExecutionService
from backend.execution.workspace import build_manifest_from_workspace, normalize_logical_path
from backend.orchestrator.base import Agent, AgentContext, fail, ok


class Executor(Agent):
    name = "executor"
    human_label = "Executor"

    TRACEBACK_ERROR_RE = re.compile(
        r"^\s*(?P<file>.+?)[:\s]+line\s+(?P<line>\d+)\s*[:\s]*(?P<reason>.+)$"
    )
    GCC_ERROR_RE = re.compile(
        r"(?P<file>[^:\s\n]+):(?P<line>\d+):(?:\d+:)?\s*(?:fatal\s+)?error:\s*(?P<msg>.+)",
        re.IGNORECASE,
    )
    EXCEPTION_RE = re.compile(
        r"^(?P<exc>[A-Z]\w*(?:Error|Exception|Warning)[: ]*)",
        re.MULTILINE,
    )
    SYNTAX_RE = re.compile(
        r"(File .+?, line \d+)\n(?:\s+\^|.+?)\n(.*?):(?!:).*?$",
        re.MULTILINE | re.DOTALL,
    )

    def __init__(
        self,
        strict: bool = False,
        execution_service: ExecutionService | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> None:
        super().__init__()
        self._strict = strict
        self._execution_service = execution_service or ExecutionService()
        self._policy = policy

    def run(self, ctx: AgentContext, **kw: Any) -> dict[str, Any]:
        raw_filename = str(kw.get("filename") or ctx.path_to_file or "main.py")
        test_mode = bool(kw.get("test_mode", False))
        node_id = kw.get("node_id") or f"exec_{raw_filename}"
        declared_outputs = list(kw.get("outputs") or ctx.scratch.get("declared_outputs") or [])
        attempt_id = str(kw.get("attempt_id") or f"exec-{uuid.uuid4().hex[:8]}")

        try:
            filename = normalize_logical_path(raw_filename)
        except ValueError as exc:
            self.add_graph_node(
                ctx,
                node_id=node_id,
                label=f"▶ Run: {raw_filename}",
                agent="executor",
                status="error",
                parent=kw.get("parent_node"),
            )
            return fail("invalid_entry_point", details=str(exc))

        ctx.bus.emit("agent_started", agent=self.name, label=f"Running: {filename}")
        self.add_graph_node(
            ctx,
            node_id=node_id,
            label=f"▶ Run: {filename}",
            agent="executor",
            status="active",
            parent=kw.get("parent_node"),
        )

        # --- Safety guardrails ---
        from backend.safety.guardrails import scan as safety_scan

        ws_path = Path(ctx.workspace)
        code_path = ws_path / filename
        if code_path.exists():
            source = code_path.read_text(encoding="utf-8", errors="replace")
            violations = safety_scan(source)
            critical = [v for v in violations if v.severity == "critical"]
            if critical:
                ctx.bus.emit(
                    "terminal_line",
                    text=f"[SAFETY] BLOCKED {filename}: {len(critical)} critical violation(s): "
                    + ", ".join(f"L{v.line}: {v.pattern}" for v in critical[:3]),
                    line_type="error",
                )
                self.update_graph_node(
                    ctx, node_id, status="error", meta={"safety_violations": len(critical)}
                )
                return fail(
                    "safety_violation",
                    violations=[v.to_dict() for v in critical],
                )

        if not code_path.exists() and not test_mode:
            self.update_graph_node(ctx, node_id, status="rejected", meta={"exit_code": 127})
            ctx.bus.emit(
                "code_executed",
                ok=False,
                filename=filename,
                exit_code=127,
                stdout="",
                stderr=f"Entry file not found: {filename}",
            )
            return ok(
                filename=filename,
                exit_code=127,
                stdout="",
                stderr=f"Entry file not found: {filename}",
                parsed_traceback=None,
                success=False,
                node_id=node_id,
            )

        detected_lang = kw.get("language") or EXT_RUNTIME_MAP.get(
            Path(filename).suffix.lower(), "python"
        )
        policy = kw.get("policy") or self._policy or config.default_execution_policy()
        test_path_raw = kw.get("test_path")
        test_paths = [normalize_logical_path(str(test_path_raw))] if test_path_raw else []

        service = ctx.scratch.get("execution_service") or self._execution_service
        cancel_event = kw.get("cancel_event") or ctx.scratch.get("cancel_event")

        try:
            manifest = build_manifest_from_workspace(
                ws_path,
                run_id=ctx.run_id,
                attempt_id=attempt_id,
                runtime=detected_lang,
                entry_point=filename if not (test_mode and test_paths) else None,
                test_paths=test_paths if test_mode else [],
                outputs=declared_outputs,
                limits=policy.manifest_limits,
            )
            exec_res = service.execute_workspace(
                ws_path,
                manifest,
                policy=policy,
                pytest_mode=bool(test_mode and detected_lang == "python"),
                cancel_event=cancel_event,
            )
        except Exception as exc:
            self.update_graph_node(ctx, node_id, status="error")
            ctx.bus.emit(
                "code_executed",
                ok=False,
                filename=filename,
                error_type="manifest_or_worker_error",
                details=str(exc),
            )
            return fail("tool_invocation_failed", details=str(exc))

        exit_code = exec_res.exit_code
        stdout = exec_res.stdout
        stderr = exec_res.stderr
        ok_exec = (
            exec_res.status == "succeeded"
            and exit_code == 0
            and (
                test_mode
                or not stderr.strip()
                or ("Traceback" not in stderr and "Error:" not in stderr and "FAILED" not in stderr)
            )
        )
        parsed = self._parse_traceback(stderr) if stderr.strip() else None

        artifacts_meta = {
            k: {
                "artifact_id": v.artifact_id,
                "path": v.path,
                "byte_count": v.byte_count,
                "sha256": v.sha256,
            }
            for k, v in exec_res.artifacts.items()
        }

        ctx.bus.emit(
            "code_executed",
            ok=ok_exec,
            filename=filename,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            parsed_traceback=parsed,
            artifacts=artifacts_meta,
            isolation_mode=exec_res.isolation_mode,
            isolation_enforced=exec_res.isolation_enforced,
            limit_reason=exec_res.reason,
        )
        ctx.bus.emit(
            "terminal_line",
            text=f"[EXEC] {'PASS' if ok_exec else 'FAIL'} {filename} exit={exit_code}",
            line_type="success" if ok_exec else "error",
        )
        if stdout.strip():
            ctx.bus.emit("terminal_line", text=f"[EXEC stdout]\n{stdout[:1500]}", line_type="info")
        if stderr.strip():
            ctx.bus.emit("terminal_line", text=f"[EXEC stderr]\n{stderr[:1500]}", line_type="error")

        self.update_graph_node(
            ctx,
            node_id,
            status="success" if ok_exec else "rejected",
            meta={"exit_code": exit_code},
        )
        ctx.bus.emit("agent_finished", agent=self.name, status="ok" if ok_exec else "fail")

        return ok(
            filename=filename,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            parsed_traceback=parsed,
            success=ok_exec,
            node_id=node_id,
            artifacts=artifacts_meta,
            artifact_records=exec_res.artifacts,
            isolation_mode=exec_res.isolation_mode,
            isolation_enforced=exec_res.isolation_enforced,
            runtime_available=exec_res.runtime_available,
            limit_reason=exec_res.reason,
            cleanup_ok=exec_res.cleanup_ok,
        )

    # ---------- traceback parsing ----------

    def _parse_traceback(self, stderr: str) -> dict[str, Any] | None:
        if not stderr.strip():
            return None

        match_exc = list(self.EXCEPTION_RE.finditer(stderr))
        exception = match_exc[-1].group("exc").strip().rstrip(":") if match_exc else ""
        line: int | None = None

        lowered = stderr.lower()
        if any(sig in lowered for sig in ("segmentation fault", "sigsegv", "0xc0000005")):
            kind = "logic"
            exception = "SegmentationFault"
            demands = "full_rewrite"
        elif any(sig in lowered for sig in ("sigabrt", "assertion failed", "assertion error")):
            kind = "logic"
            exception = "AssertionError"
            demands = "full_rewrite"
        elif not exception and self.GCC_ERROR_RE.search(stderr):
            gcc_m = self.GCC_ERROR_RE.search(stderr)
            kind = "syntax"
            exception = "CompileError"
            demands = "line_patch"
            if gcc_m:
                with contextlib.suppress(Exception):
                    line = int(gcc_m.group("line"))
        else:
            kind = "unknown"
            demands = "none"
            if exception:
                if exception.endswith("SyntaxError"):
                    kind = "syntax"
                    demands = "line_patch"
                elif exception in {
                    "TimeoutError",
                    "ConnectionError",
                    "ConnectionRefusedError",
                    "OSError",
                    "IOError",
                    "FileNotFoundError",
                } or exception.lower().endswith("timeouterror"):
                    kind = "external"
                    demands = "backoff"
                elif exception in {
                    "AssertionError",
                    "ValueError",
                    "TypeError",
                    "IndexError",
                    "KeyError",
                    "ZeroDivisionError",
                    "AttributeError",
                } or "Error" in exception or "Exception" in exception:
                    kind = "logic"
                    demands = "full_rewrite"

        if line is None:
            file_line_search = None
            for m in self.TRACEBACK_ERROR_RE.finditer(stderr):
                file_line_search = m
            if file_line_search:
                try:
                    line = int(file_line_search.group("line"))
                except Exception:
                    line = None

        if kind == "syntax" and line is None:
            sm = self.SYNTAX_RE.search(stderr)
            if sm:
                kind = "syntax"
                demands = "line_patch"
                try:
                    found = re.search(r"line (\d+)", sm.group(0))
                    line = int(found.group(1)) if found else None
                except Exception:
                    line = None

        return {
            "kind": kind,
            "exception": exception or "<unknown>",
            "line": line,
            "snippet": stderr.strip().splitlines()[-1][:200] if stderr.strip() else "",
            "demands_strategy": demands,
        }

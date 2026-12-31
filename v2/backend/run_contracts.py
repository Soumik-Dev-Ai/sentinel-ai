"""Versioned outcomes. Execution success does not imply independent verification."""

from __future__ import annotations

import threading
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["pending", "running", "waiting", "succeeded", "failed", "cancelled", "timed_out"]
TERMINAL = {"succeeded", "failed", "cancelled", "timed_out"}


class RunResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: int = 1
    run_id: str
    attempt_id: str | None = None
    status: Status
    success: bool = False
    verification: Literal["unverified", "passed", "failed"] = "unverified"
    verification_report: dict[str, Any] | None = None
    acceptance_digest: str | None = None
    provenance: Literal["live", "simulated", "legacy"] = "live"
    reason: str | None = None
    artifacts: dict[str, str] = Field(default_factory=dict)
    output_artifacts: dict[str, Any] = Field(default_factory=dict)
    timing: dict[str, Any] = Field(default_factory=dict)
    usage: dict[str, Any] = Field(default_factory=dict)


def normalize_result(raw: dict[str, Any], run_id: str | None = None) -> dict[str, Any]:
    data = dict(raw)
    current = data.get("schema_version") == 1
    data.setdefault("run_id", run_id or "legacy")
    data.setdefault("status", "succeeded" if data.get("success") is True else "failed")
    data["success"] = data["status"] == "succeeded"
    if "provenance" not in data:
        data["provenance"] = "live" if current else "legacy"
    verif = data.get("verification")
    if verif not in ("unverified", "passed", "failed"):
        verif = "unverified"
    if not current and data.get("provenance") == "legacy" and "verification_report" not in data:
        verif = "unverified"
    data["verification"] = verif
    data.setdefault("artifacts", data.get("generated_code") or {})
    data.setdefault("output_artifacts", {})
    data.setdefault("usage", data.get("metrics") or {})
    return RunResult.model_validate(data).model_dump()


def extract_canonical_evidence(raw: dict[str, Any]) -> dict[str, Any]:
    """Produce one consistent evidence view for CLI, HTML, Workspace, and Evaluation Lab."""
    norm = normalize_result(raw, raw.get("run_id"))
    report = norm.get("verification_report") or {}
    checks = report.get("checks") if isinstance(report, dict) else []
    failed_assertions = [
        {
            "name": c.get("name", "?"),
            "expected": c.get("expected", ""),
            "observed": c.get("observed", ""),
            "reason": c.get("reason", ""),
        }
        for c in (checks or [])
        if isinstance(c, dict) and c.get("status") == "failed"
    ]
    display_status = (
        str(raw["status"])
        if raw.get("status")
        else ("historical" if norm["provenance"] == "legacy" else norm["status"])
    )
    return {
        "schema_version": norm["schema_version"],
        "run_id": norm["run_id"],
        "status": display_status,
        "verification": norm["verification"],
        "provenance": norm["provenance"],
        "reason": norm.get("reason"),
        "acceptance_digest": norm.get("acceptance_digest"),
        "failed_assertions": failed_assertions,
        "checks": checks or [],
        "artifacts": norm.get("output_artifacts") or norm.get("artifacts") or {},
        "generated_code": norm.get("generated_code") or norm.get("artifacts") or {},
        "attempt_history": norm.get("attempt_history") or raw.get("attempt_history") or [],
        "corrections": norm.get("corrections") or raw.get("corrections") or [],
    }


class RunLifecycle:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.status: Status = "pending"
        self._lock = threading.Lock()

    def transition(self, status: Status) -> None:
        with self._lock:
            if self.status in TERMINAL:
                raise ValueError("Run already has a terminal outcome")
            allowed = {
                "pending": {"running", "cancelled", "failed"},
                "running": {"waiting", *TERMINAL},
                "waiting": {"running", *TERMINAL},
            }
            if status not in allowed[self.status]:
                raise ValueError("Invalid run transition")
            self.status = status


class RunEvent(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str
    run_id: str
    attempt_id: str | None = None
    seq: int = Field(ge=1)
    result: RunResult | None = None

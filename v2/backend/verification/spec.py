"""Versioned acceptance specification, rule normalization, and digest integrity checks."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.execution.workspace import normalize_logical_path

VerifyKind = Literal[
    "stdout_contains",
    "stdout_equals",
    "numeric_tolerance",
    "json_match",
    "csv_match",
    "file_exists",
    "file_contains",
    "file_equals",
    "import_check",
    "pytest_pass",
    "natural_language",
]

TrustedSource = Literal["caller", "hidden_fixture", "parsed_rule", "natural_language"]


class AcceptanceIntegrityError(ValueError):
    """Raised when acceptance requirements are modified or omitted mid-run."""


class VerificationCheckSpec(BaseModel):
    """One explicit, typed verification criterion."""

    model_config = ConfigDict(strict=True)

    kind: VerifyKind
    name: str
    target: str | None = None
    expected: Any = None
    tolerance: float = 1e-6
    encoding: str = "utf-8"
    column: str | None = None
    key_path: str | None = None
    required: bool = True
    trusted_source: TrustedSource = "caller"


def _compute_spec_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


class AcceptanceSpec(BaseModel):
    """Canonical versioned acceptance contract carried from ingress through verification."""

    model_config = ConfigDict(strict=True)

    schema_version: int = 1
    raw_rules: list[str] = Field(default_factory=list)
    checks: list[VerificationCheckSpec] = Field(default_factory=list)
    input_files: list[str] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)
    hidden_tests_dir: str | None = None
    spec_digest: str = ""

    @model_validator(mode="after")
    def _populate_and_verify_digest(self) -> AcceptanceSpec:
        computed = _compute_spec_digest(self._digest_payload())
        if not self.spec_digest:
            self.spec_digest = computed
        elif self.spec_digest != computed:
            raise AcceptanceIntegrityError(
                f"Acceptance spec digest mismatch: {self.spec_digest} != {computed}"
            )
        return self

    def _digest_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "raw_rules": self.raw_rules,
            "checks": [c.model_dump(mode="json") for c in self.checks],
            "input_files": self.input_files,
            "expected_outputs": self.expected_outputs,
            "hidden_tests_dir": self.hidden_tests_dir,
        }

    @property
    def has_deterministic_checks(self) -> bool:
        return bool(self.input_files or self.expected_outputs or self.hidden_tests_dir) or any(
            c.kind != "natural_language" for c in self.checks
        )

    @property
    def has_requirements(self) -> bool:
        return bool(self.raw_rules) or self.has_deterministic_checks


_STDOUT_CONTAINS_RE = re.compile(
    r"^(?:stdout\s+contains|output\s+contains|must\s+print)\s*[:=]?\s*(.+)$",
    re.IGNORECASE,
)
_STDOUT_EQUALS_RE = re.compile(
    r"^(?:stdout\s+equals|output\s+equals|expected\s+stdout)\s*[:=]?\s*(.+)$",
    re.IGNORECASE,
)
_FILE_EXISTS_RE = re.compile(
    r"^(?:file\s+exists|artifact\s+exists|must\s+create|must\s+produce)\s*[:=]?\s*(.+)$",
    re.IGNORECASE,
)
_NUMERIC_EQ_RE = re.compile(
    r"^(?:expected\s+number|output\s+number|numeric\s+equals)\s*[:=]?\s*([+-]?\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`"):
        return s[1:-1]
    return s


def _parse_text_rule(rule: str, idx: int) -> VerificationCheckSpec:
    clean = rule.strip()
    m_num = _NUMERIC_EQ_RE.match(clean)
    if m_num:
        return VerificationCheckSpec(
            kind="numeric_tolerance",
            name=f"rule_{idx}_numeric",
            expected=float(m_num.group(1)),
            trusted_source="parsed_rule",
        )
    m_eq = _STDOUT_EQUALS_RE.match(clean)
    if m_eq:
        return VerificationCheckSpec(
            kind="stdout_equals",
            name=f"rule_{idx}_stdout_equals",
            expected=_strip_quotes(m_eq.group(1)),
            trusted_source="parsed_rule",
        )
    m_sub = _STDOUT_CONTAINS_RE.match(clean)
    if m_sub:
        return VerificationCheckSpec(
            kind="stdout_contains",
            name=f"rule_{idx}_stdout_contains",
            expected=_strip_quotes(m_sub.group(1)),
            trusted_source="parsed_rule",
        )
    m_file = _FILE_EXISTS_RE.match(clean)
    if m_file:
        rel = normalize_logical_path(_strip_quotes(m_file.group(1)))
        return VerificationCheckSpec(
            kind="file_exists",
            name=f"rule_{idx}_file_exists",
            target=rel,
            trusted_source="parsed_rule",
        )
    return VerificationCheckSpec(
        kind="natural_language",
        name=f"rule_{idx}_nl",
        expected=clean,
        required=False,
        trusted_source="natural_language",
    )


def _normalize_rel_list(paths: list[str] | None) -> list[str]:
    if not paths:
        return []
    seen: list[str] = []
    for raw in paths:
        text = str(raw).strip()
        if not text:
            continue
        norm = normalize_logical_path(text)
        if norm not in seen:
            seen.append(norm)
    return seen


def compile_acceptance_spec(
    acceptance: list[str] | dict[str, Any] | AcceptanceSpec | None = None,
    inputs: list[str] | None = None,
    outputs: list[str] | None = None,
    hidden_tests_dir: str | None = None,
    trusted_checks: Sequence[dict[str, Any] | VerificationCheckSpec] | None = None,
) -> AcceptanceSpec:
    """Build an immutable digest-verified AcceptanceSpec from any entry point."""
    if isinstance(acceptance, AcceptanceSpec):
        base = acceptance
        raw_rules = list(base.raw_rules)
        parsed_checks = list(base.checks)
        merged_inputs = _normalize_rel_list([*base.input_files, *(inputs or [])])
        merged_outputs = _normalize_rel_list([*base.expected_outputs, *(outputs or [])])
        hidden_dir = hidden_tests_dir if hidden_tests_dir is not None else base.hidden_tests_dir
    elif isinstance(acceptance, dict):
        raw_rules = [str(r).strip() for r in acceptance.get("raw_rules", []) if str(r).strip()]
        raw_checks = acceptance.get("checks", [])
        parsed_checks = [
            c if isinstance(c, VerificationCheckSpec) else VerificationCheckSpec.model_validate(c)
            for c in raw_checks
        ]
        merged_inputs = _normalize_rel_list(
            [*(acceptance.get("input_files") or []), *(inputs or [])]
        )
        merged_outputs = _normalize_rel_list(
            [*(acceptance.get("expected_outputs") or []), *(outputs or [])]
        )
        hidden_dir = (
            hidden_tests_dir if hidden_tests_dir is not None else acceptance.get("hidden_tests_dir")
        )
    else:
        raw_rules = [str(r).strip() for r in (acceptance or []) if isinstance(r, str) and r.strip()]
        parsed_checks = [_parse_text_rule(r, i + 1) for i, r in enumerate(raw_rules)]
        parsed_checks.extend(
            VerificationCheckSpec.model_validate(r)
            for r in acceptance or []
            if not isinstance(r, str)
        )
        merged_inputs = _normalize_rel_list(inputs)
        merged_outputs = _normalize_rel_list(outputs)
        hidden_dir = hidden_tests_dir

    extra_checks: list[VerificationCheckSpec] = []
    for item in trusted_checks or []:
        spec_obj = (
            item
            if isinstance(item, VerificationCheckSpec)
            else VerificationCheckSpec.model_validate(item)
        )
        extra_checks.append(spec_obj)

    all_checks = [*parsed_checks, *extra_checks]
    if hidden_dir and not any(c.kind == "pytest_pass" for c in all_checks):
        all_checks.append(
            VerificationCheckSpec(
                kind="pytest_pass",
                name="hidden_benchmark_tests",
                target=hidden_dir,
                trusted_source="hidden_fixture",
            )
        )

    return AcceptanceSpec(
        schema_version=1,
        raw_rules=raw_rules,
        checks=all_checks,
        input_files=merged_inputs,
        expected_outputs=merged_outputs,
        hidden_tests_dir=hidden_dir,
    )


def verify_spec_integrity(expected_digest: str, spec: AcceptanceSpec) -> None:
    """Reject silent omission or mutation of acceptance requirements."""
    if not expected_digest:
        raise AcceptanceIntegrityError("Missing expected acceptance digest")
    actual = _compute_spec_digest(spec._digest_payload())
    if actual != expected_digest or spec.spec_digest != expected_digest:
        raise AcceptanceIntegrityError(
            f"Acceptance requirements tampered or dropped: expected {expected_digest}, got {actual}"
        )

"""Unit tests for T19 (AcceptanceSpec) and T20 (deterministic checks & tool support)."""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.execution.worker import ExecutionPolicy, ExecutionService, IsolationPolicy
from backend.execution.workspace import ArtifactRecord, WorkspaceStager
from backend.tools.spec_check import SpecCheckTool
from backend.verification.checks import evaluate_acceptance, gate_run_outcome
from backend.verification.spec import (
    AcceptanceIntegrityError,
    AcceptanceSpec,
    VerificationCheckSpec,
    compile_acceptance_spec,
    verify_spec_integrity,
)


def _local_svc(tmp_path: Path) -> tuple[ExecutionService, ExecutionPolicy]:
    svc = ExecutionService(stager=WorkspaceStager(tmp_path / "_stg", tmp_path / "_art"))
    pol = ExecutionPolicy(isolation=IsolationPolicy(require_isolation=False))
    return svc, pol


def test_acceptance_spec_digest_and_integrity_protection() -> None:
    spec = compile_acceptance_spec(
        ["stdout contains OK", "Must handle empty input"],
        inputs=["data/in.csv"],
        outputs=["out/res.txt"],
    )
    assert len(spec.spec_digest) == 64
    verify_spec_integrity(spec.spec_digest, spec)

    mutated = AcceptanceSpec(
        raw_rules=["stdout contains OK"],
        checks=[spec.checks[0]],
        input_files=spec.input_files,
        expected_outputs=spec.expected_outputs,
    )
    with pytest.raises(AcceptanceIntegrityError):
        verify_spec_integrity(spec.spec_digest, mutated)


def test_empty_and_nl_only_acceptance_never_become_verified(tmp_path: Path) -> None:
    empty_spec = compile_acceptance_spec([])
    assert not empty_spec.has_deterministic_checks
    empty_rep = evaluate_acceptance(
        empty_spec, exec_ok=True, exit_code=0, stdout="42", stderr="", workspace=tmp_path
    )
    assert empty_rep.verification == "unverified"
    assert empty_rep.requires_human_review is False

    nl_spec = compile_acceptance_spec(["Write clean modular Python code"])
    nl_rep = evaluate_acceptance(
        nl_spec, exec_ok=True, exit_code=0, stdout="42", stderr="", workspace=tmp_path
    )
    assert nl_rep.verification == "unverified"
    assert nl_rep.requires_human_review is True
    status, verif, _ = gate_run_outcome(
        exec_ok=True, exec_status="succeeded", report=nl_rep, spec=nl_spec, human_approved=False
    )
    assert status == "failed" and verif == "failed"


def test_deterministic_checks_positive_and_negative_matrix(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    svc, pol = _local_svc(tmp_path)

    # 1. 42 vs 55 numeric mismatch
    spec_55 = compile_acceptance_spec(
        trusted_checks=[VerificationCheckSpec(kind="numeric_tolerance", name="sum_55", expected=55)]
    )
    rep_42 = evaluate_acceptance(
        spec_55, exec_ok=True, exit_code=0, stdout="42\n", stderr="", workspace=ws
    )
    assert rep_42.verification == "failed"
    assert rep_42.checks[0].reason == "numeric_mismatch"
    assert rep_42.checks[0].observed == "42.0"

    # 2. Correct 55 passes
    rep_55 = evaluate_acceptance(
        spec_55, exec_ok=True, exit_code=0, stdout="Result: 55\n", stderr="", workspace=ws
    )
    assert rep_55.verification == "passed"

    # 3. Missing CSV input fails as setup
    spec_missing_in = compile_acceptance_spec(inputs=["missing.csv"])
    rep_in = evaluate_acceptance(
        spec_missing_in, exec_ok=True, exit_code=0, stdout="", stderr="", workspace=ws
    )
    assert rep_in.verification == "failed"
    assert rep_in.failure_stage == "setup"
    assert rep_in.reason == "missing_input"

    # 4. Wrong CSV column
    (ws / "out.csv").write_text("id,wrong_col\n1,10\n", encoding="utf-8")
    spec_col = compile_acceptance_spec(
        trusted_checks=[
            VerificationCheckSpec(kind="csv_match", name="col", target="out.csv", column="score")
        ]
    )
    rep_col = evaluate_acceptance(
        spec_col, exec_ok=True, exit_code=0, stdout="", stderr="", workspace=ws
    )
    assert rep_col.verification == "failed"
    assert rep_col.checks[0].reason == "missing_column"

    # 5. Empty output vs expected stdout & missing artifact & nonzero exit
    spec_eq = compile_acceptance_spec(["stdout equals done"], outputs=["missing_out.txt"])
    rep_empty = evaluate_acceptance(
        spec_eq, exec_ok=False, exit_code=1, stdout="  ", stderr="boom", workspace=ws
    )
    reasons = {c.reason for c in rep_empty.checks}
    assert {"missing_artifact", "nonzero_exit", "empty_output"} <= reasons

    # 6. Zero tests collected fails cleanly
    (ws / "test_empty.py").write_text("x = 1\n", encoding="utf-8")
    spec_zero_tests = compile_acceptance_spec(
        trusted_checks=[
            VerificationCheckSpec(kind="pytest_pass", name="tests", target="test_empty.py")
        ]
    )
    rep_zero = evaluate_acceptance(
        spec_zero_tests,
        exec_ok=True,
        exit_code=0,
        stdout="",
        stderr="",
        workspace=ws,
        execution_service=svc,
        policy=pol,
    )
    assert rep_zero.verification == "failed"
    assert rep_zero.checks[0].reason == "zero_tests_collected"


def test_valid_multifile_with_hidden_tests_outside_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "pkg").mkdir(parents=True)
    (ws / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (ws / "pkg" / "calc.py").write_text(
        "def fib(n: int) -> int:\n"
        "    a, b = 0, 1\n"
        "    for _ in range(n):\n"
        "        a, b = b, a + b\n"
        "    return a\n",
        encoding="utf-8",
    )
    (ws / "out.json").write_text('{"fib_10": 55}', encoding="utf-8")

    art_file = tmp_path / "published_csv.csv"
    art_file.write_text("n,val\n10,55\n", encoding="utf-8")
    art_rec = ArtifactRecord(
        artifact_id="art_csv_1",
        path="res.csv",
        byte_count=art_file.stat().st_size,
        sha256="b" * 64,
        storage_path=art_file,
    )

    hidden_dir = tmp_path / "hidden_suite"
    hidden_dir.mkdir()
    (hidden_dir / "test_hidden_fib.py").write_text(
        "from pkg.calc import fib\n"
        "def test_fib_10():\n"
        "    assert fib(10) == 55\n",
        encoding="utf-8",
    )

    svc, pol = _local_svc(tmp_path)
    spec = compile_acceptance_spec(
        outputs=["res.csv"],
        hidden_tests_dir=str(hidden_dir),
        trusted_checks=[
            VerificationCheckSpec(kind="import_check", name="imp", target="pkg.calc:fib"),
            VerificationCheckSpec(
                kind="json_match",
                name="json_val",
                target="out.json",
                key_path="fib_10",
                expected=55,
            ),
            VerificationCheckSpec(
                kind="csv_match",
                name="csv_val",
                target="res.csv",
                column="val",
                expected=["55"],
            ),
        ],
    )
    rep = evaluate_acceptance(
        spec,
        exec_ok=True,
        exit_code=0,
        stdout="55\n",
        stderr="",
        workspace=ws,
        artifacts={"res.csv": art_rec},
        execution_service=svc,
        policy=pol,
        run_id="r-hidden",
    )
    assert rep.verification == "passed"
    assert rep.failed_count == 0
    assert not (ws / "__hidden_tests").exists()

    # SpecCheckTool numeric check delegates cleanly.
    (ws / "num.py").write_text("print('ans = 55.0')\n", encoding="utf-8")
    out = SpecCheckTool(workspace=ws, execution_service=svc).invoke(
        {"file_path": "num.py", "numeric_expected": 55.0}
    )
    assert out["ok"] is True and out["result"]["passed"] is True

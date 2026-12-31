"""Independent acceptance specification and deterministic verification engine."""
from backend.verification.checks import (
    AssertionEvidence,
    VerificationReport,
    evaluate_acceptance,
    gate_run_outcome,
)
from backend.verification.spec import (
    AcceptanceIntegrityError,
    AcceptanceSpec,
    TrustedSource,
    VerificationCheckSpec,
    VerifyKind,
    compile_acceptance_spec,
    verify_spec_integrity,
)

__all__ = [
    "AcceptanceIntegrityError",
    "AcceptanceSpec",
    "AssertionEvidence",
    "TrustedSource",
    "VerificationCheckSpec",
    "VerificationReport",
    "VerifyKind",
    "compile_acceptance_spec",
    "evaluate_acceptance",
    "gate_run_outcome",
    "verify_spec_integrity",
]

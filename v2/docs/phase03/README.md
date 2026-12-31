# Phase 03 Evidence Record — Verify Task Correctness Independently (`T19`–`T23`)

## Scope
Implemented all Phase 03 tasks locally inside `v2/`:
- **T19 (`backend/verification/spec.py`, `backend/server/server.py`, `backend/eval_suite.py`, `app.py`, `backend/ai_agent/runner.py`, `frontend/src/hooks/useAgentSocket.ts`)**:
  - Added versioned `AcceptanceSpec`, `VerificationCheckSpec`, `compile_acceptance_spec`, and SHA-256 `verify_spec_integrity` (`AcceptanceIntegrityError`).
  - Forwarded identical acceptance rules, declared inputs, declared outputs, and hidden tests directories across WebSocket `/ws/run`, evaluation runner (`eval_suite.py`), and Gradio (`app.py`, also fixing `bus.subscribe(on_event)` 1-arg subscription). Empty or natural-language-only specs remain `unverified`, never silently `passed`.
- **T20 (`backend/verification/checks.py`, `backend/tools/spec_check.py`)**:
  - Added deterministic verifiers with structured `AssertionEvidence` (`expected`, `observed`, `reason`): `input_presence`, `stdout_contains`, `stdout_equals`, `numeric_tolerance`, `file_exists`, `file_contains`, `json_match`, `csv_match`, `import_check`, `pytest_pass` (failing explicitly on `zero_tests_collected`), and hidden benchmark test execution in isolated staging outside generated `workspace`.
  - Updated `SpecCheckTool` to delegate numeric tolerance, exact stdout, and artifact checks through `evaluate_acceptance`.
- **T21 (`backend/verification/checks.py`, `backend/orchestrator/pipeline.py`, `backend/ai_agent/runner.py`, `backend/ai_agent/working_memory.py`)**:
  - Added centralized `gate_run_outcome(...)` separating execution outcome (`succeeded`/`failed`) from verification verdict (`passed`/`failed`/`unverified`).
  - Gated `VectorStore` `"solved"` writes strictly behind `status == "succeeded" and verification == "passed"`, storing `verification="passed"`, `provenance="live"`, and `spec_digest` metadata while keeping broken intermediate attempts out of `solved` memory.
- **T22 (`backend/orchestrator/retry.py`, `backend/orchestrator/pipeline.py`)**:
  - Extended `FailureCategory` (`SETUP`, `INVALID_OUTPUT`) and `Strategy.ABORT`; routed verification assertion failures with exact `expected`/`observed` evidence; halted missing input fixtures immediately as `setup_error` (`0` LLM calls); added source+input+failure fingerprinting (`_failure_fingerprint`) to break identical failing loops cleanly; removed trailing `time.sleep` backoff after the last retry attempt.
- **T23 (`backend/run_contracts.py`, `backend/reporter/viewer_cli.py`, `backend/reporter/viewer_html.py`, `frontend/src/types/multiagent.ts`, `frontend/src/hooks/useAgentSocket.ts`, `frontend/src/components/AgentWorkspace.tsx`, `frontend/src/components/EvaluationLab.tsx`, `frontend/src/App.tsx`)**:
  - Added `extract_canonical_evidence(...)` normalizing `status`, `verification`, `provenance` (`live`/`simulated`/`legacy` `"historical"`), `failed_assertions`, `artifacts`, and language-tagged source files.
  - Escaped all HTML-rendered report fields cleanly (`html.escape`) in `viewer_html.py`, aligned CLI/HTML/Workspace/Evaluation Lab verification & failed assertion reporting, and replaced hardcoded Python code fences with extension-mapped languages.

## Reproduction
Run from `v2/` inside `.phase00-clean`:
```powershell
cd "c:\Users\user\projects\self correcting multi agent\v2"
.phase00-clean\Scripts\python.exe -m pytest backend/tests/unit/test_verification_checks.py backend/tests/integration/test_verification_pipeline.py -v
.phase00-clean\Scripts\python.exe backend/scripts/check_lint_budget.py
.phase00-clean\Scripts\ruff.exe check backend/verification backend/run_contracts.py backend/orchestrator/retry.py backend/orchestrator/pipeline.py backend/tools/spec_check.py backend/ai_agent/working_memory.py backend/ai_agent/runner.py backend/reporter/viewer_cli.py backend/reporter/viewer_html.py backend/eval_suite.py backend/server/server.py backend/tests/unit/test_verification_checks.py backend/tests/integration/test_verification_pipeline.py
.phase00-clean\Scripts\python.exe -m mypy --follow-imports=silent backend/verification backend/run_contracts.py backend/orchestrator/retry.py backend/tools/spec_check.py backend/reporter/viewer_cli.py backend/reporter/viewer_html.py backend/eval_suite.py
.phase00-clean\Scripts\python.exe -m mypy backend
.phase00-clean\Scripts\python.exe -m pytest backend/tests --ignore=backend/tests/e2e/test_real_providers.py --cov=backend --cov-report=term-missing --durations=10
$env:HEVA_E2E="1"; .phase00-clean\Scripts\python.exe -m pytest backend/tests/e2e/test_e2e_runner.py -v
cd frontend; npm run build
uv run --no-project --with playwright python tests/test_run_lifecycle.py  # against 127.0.0.1:5175
```

## Result
- **Phase 03 suite**: **8 passed** (`test_verification_checks.py` 4, `test_verification_pipeline.py` 4) in 7.50s (and verified in final full run after final edit).
- **Full offline backend suite**: **266 passed, 6 skipped**, 0 failures in 51.85s ([`pytest-offline.txt`](pytest-offline.txt)); coverage rose to **82.06%** (up from 78.28% in Phase 01 and 79.93% in Phase 02; `working_memory.py` 100%, `viewer_cli.py` 100%, `viewer_html.py` 100%, `run_contracts.py` 99%, `eval_suite.py` 90%, `verification/spec.py` 89%, `retry.py` 88%, `pipeline.py` 87%).
- **Scripted E2E (`HEVA_E2E=1`)**: **1 passed** in 0.77s (`test_e2e_runner.py`, [`pytest-e2e.txt`](pytest-e2e.txt)).
- **Lint & Types**:
  - `check_lint_budget.py`: **0 regressions** ([`lint-budget-check.txt`](lint-budget-check.txt)).
  - Targeted `ruff check` across all Phase 03 production & test files: **All checks passed** (0 errors).
  - `mypy --follow-imports=silent` on all 9 Phase 03 modules: **0 errors**. Global `mypy backend`: **55 errors across 12 files** (down from 81 in 16 files; [`mypy.txt`](mypy.txt)).
- **Frontend**: `tsc && vite build` passed in 1.45s; Playwright `test_run_lifecycle.py` passed all lifecycle assertions.
- **Boundary**: `git status --short v1` remained empty (`v1/` untouched).

## Efficiency & Recovery Notes
- Missing declared input files abort prior to planning/coding (`0` LLM calls burned).
- Identical failing attempts terminate early on duplicate source+input+failure fingerprint (`P1` stopped in 2 attempts instead of running all 5 retries).
- Final-attempt transient failures skip trailing `time.sleep` backoff.

## Rollback & Unresolved Risks
- **Coverage floor (`85%`)**: Total offline coverage reached **82.06%**; remaining gaps are primarily legacy LLM providers (`cohere`, `gemini`, `local`, `together`, `opencode`) and unmocked Gradio UI server paths slated for subsequent phases.
- **Rollback**: All Phase 03 changes reside uncommitted in `v2/` (independent of `v1/`). If verifier components are disabled or unavailable, `gate_run_outcome` keeps outcomes marked `unverified` and never grants automatic credit or writes to `"solved"` memory.

## Handoff
- **Next eligible task**: **[T24 · Track the full run lifecycle](../roadmap/plan.md#t24)** (Phase 04).
- **Exact first check**: Instrument monotonic stage timestamps across WebSocket queue wait, initialization, ToT planning, LLM attempts, verification, and persistence without double-counting overlapping spans.

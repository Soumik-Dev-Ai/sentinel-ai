# Phase 02 Evidence Record — Isolate Execution and Preserve Task Files (`T13`–`T18`)

## Scope
Implemented all Phase 02 tasks locally inside `v2/`:
- **T13 (`backend/execution/workspace.py`)**: Strict `WorkspaceManifest` validation, POSIX logical path normalization, traversal/drive/UNC/NUL rejection, symlink & Windows junction rejection (`ensure_no_escaping_links`), case-insensitive path collision rejection, file/total/depth bounds (`ManifestLimits`), and TOCTOU re-stat/SHA-256 verification (`snapshot_workspace`).
- **T14 (`backend/execution/workspace.py`)**: Per-run/per-attempt staging (`WorkspaceStager`) preserving sibling imports and declared inputs, Windows/Docker-safe filesystem segment sanitization (`_fs_segment`), retry isolation (no stale outputs across attempts), atomic declared-output publishing to `artifacts_root`, and idempotent readonly cleanup (`onexc`).
- **T15 (`backend/execution/worker.py`)**: Unified `ExecutionService` with runtime capability probing (`probe_runtime_capabilities`), credential-stripped `build_sanitized_env`, `DockerWorkerBackend` (`--network=none`, `--user=65534:65534`, `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit`, `--memory`), `SubprocessWorkerBackend`, and fail-closed `require_isolation=True` enforcement (`reason="isolation_unavailable"`, `exit_code=126`, no host fallback).
- **T16 (`backend/execution/limits.py`)**: `MonotonicDeadline` shared across compile and run phases, bounded stdio capture with overflow termination even on burst exits (`exit_code=125`, `reason="output_limit_exceeded"`), controlled timeouts (`exit_code=124`), mid-run cancellation (`exit_code=130`), process-tree reaping (`taskkill /F /T` on Windows, `killpg` + `rlimit` on POSIX), and compile-vs-runtime stage separation.
- **T17 (`backend/tools/*`, `backend/orchestrator/executor.py`, `backend/orchestrator/pipeline.py`, `backend/scripts/agent_cli.py`, `backend/eval_suite.py`, `backend/eval/run_eval.py`, `app.py`)**: Routed `RunPythonTool`, `RunTestsTool`, `PolyglotSandboxTool`, `SpecCheckTool`, `Executor`, `MultiAgentPipeline`, CLI, Eval, and Gradio through `ExecutionService` + `WorkspaceManifest`, prioritizing explicit `entry_point`/`filename` over workspace file mtimes and storing `output_artifacts` separately from `generated_code`.
- **T18 (`backend/server/access.py`, `backend/server/server.py`, `backend/db/schema.sql`, `backend/db/store.py`, `frontend/src/hooks/useAgentSocket.ts`, `frontend/src/services/evalApi.ts`, `frontend/src/services/agentBridge.ts`)**: Bearer/HMAC token auth, allowed `Origin` checks, per-user active-run & rate quotas before workspace creation, owner-scoped run/escalation/cancel/opaque-artifact/history/evaluation endpoints, admin-gated active provider probes, secret & traceback redaction (`redact_text`), and optional frontend token forwarding.

## Reproduction
All checks run from `v2/` using the locked `.phase00-clean` environment (Python 3.12.0, Windows 11):
```powershell
cd "c:\Users\user\projects\self correcting multi agent\v2"
.phase00-clean\Scripts\python.exe -m pytest backend/tests/unit/test_workspace_manifest.py backend/tests/integration/test_worker_staging.py backend/tests/integration/test_worker_limits.py backend/tests/integration/test_run_access.py -v
.phase00-clean\Scripts\python.exe backend/scripts/check_lint_budget.py
.phase00-clean\Scripts\ruff.exe check backend/execution backend/server/access.py backend/server/server.py backend/tools backend/db/store.py backend/orchestrator/executor.py backend/orchestrator/pipeline.py backend/tests/unit/test_workspace_manifest.py backend/tests/integration/test_worker_staging.py backend/tests/integration/test_worker_limits.py backend/tests/integration/test_run_access.py
.phase00-clean\Scripts\python.exe -m mypy --follow-imports=silent backend/execution backend/server/access.py backend/tools/code_exec.py backend/tools/test_run.py backend/tools/polyglot_sandbox.py backend/tools/spec_check.py backend/orchestrator/executor.py backend/config.py backend/db/store.py
.phase00-clean\Scripts\python.exe -m mypy backend
.phase00-clean\Scripts\python.exe -m pytest backend/tests --ignore=backend/tests/e2e/test_real_providers.py --cov=backend --cov-report=term-missing --durations=10
$env:HEVA_E2E="1"; .phase00-clean\Scripts\python.exe -m pytest backend/tests/e2e/test_e2e_runner.py -v
cd frontend; npm run build
uv run --no-project --with playwright python tests/test_run_lifecycle.py  # against vite preview/dev on 127.0.0.1:5175
```

## Result
- **Phase 02 targeted suite**: **29 passed** (`test_workspace_manifest.py` 18, `test_worker_staging.py` 4, `test_worker_limits.py` 5, `test_run_access.py` 2) in 10.43s.
- **Full offline backend suite**: **258 passed, 6 skipped**, 0 test failures ([`pytest-offline.txt`](pytest-offline.txt)). Overall statement coverage rose from **78.28%** (Phase 01) to **79.93%** (below `fail_under=85` in `pyproject.toml` due to legacy untested LLM providers/UI evals; Phase 02 modules achieved 79%–100% statement coverage).
- **E2E scripted (`HEVA_E2E=1`)**: **1 passed** in 0.44s (`test_e2e_runner.py`).
- **Lint & Types**:
  - `check_lint_budget.py`: **0 regressions** (`regressions: {}`) ([`lint-budget-check.txt`](lint-budget-check.txt)).
  - Targeted Ruff across all Phase 02 production & test files (`backend/execution`, `backend/server`, `backend/tools`, `backend/db/store.py`, `backend/orchestrator/executor.py`, `backend/orchestrator/pipeline.py`, new tests): **0 errors** (only 5 pre-existing `MODEL_TIERS` lines in `backend/config.py`).
  - `mypy --follow-imports=silent` on all 12 Phase 02 modules: **0 errors**. Global `mypy backend`: **56 errors across 13 files** (down from 81 in 16 files at Phase 01 exit) ([`mypy.txt`](mypy.txt)).
- **Frontend**: `tsc && vite build` passed in 1.38s; Playwright `test_run_lifecycle.py` passed all lifecycle/StrictMode/manual-retry/demo-exit checks.
- **Isolation boundary**: `git status --short v1` remained empty (`v1/` untouched).

### Host Runtime Capability Probe (Windows Host)
- `python`: available (`Python 3.12.0`)
- `javascript`: available (`v24.16.0`)
- `c` (`gcc`): unavailable (`runtime_unavailable:c`)
- `cpp` (`g++`): unavailable (`runtime_unavailable:cpp`)
- `go` (`go`): unavailable (`runtime_unavailable:go`)
- `rust` (`rustc`): unavailable (`runtime_unavailable:rust`)
- Container daemon (`docker`): Docker CLI installed, daemon unreachable on this host (`isolated=False, mode="unavailable"`). Docker container flags and `require_isolation=True` refusal were verified with mocked Docker subprocess responses; native live container execution requires a Linux/Docker worker host.

## Efficiency
- Eliminated duplicate execution subprocess wrappers across 4 tools and `Executor` by consolidating into `ExecutionService` + `WorkspaceStager`.
- Fast-path test feedback caught Windows `:` path restrictions in `attempt_id`, CRLF stdout normalization, and burst-output exit race in `limits.py` before full-suite runs.

## Recovery & Unresolved Risks
- **Container & Compiled Languages**: Live Docker execution (`--network=none`, POSIX `rlimit` cgroup/AS caps) and native C/C++/Go/Rust compilation could not run directly on this Windows host where Docker Desktop daemon and native toolchains are stopped/absent. Keep `SENTINEL_REQUIRE_ISOLATION=1` in shared deployments and validate against a provisioned Linux/Docker image in CI/T57.
- **Coverage Floor (`85%`)**: Total backend coverage is **79.93%**; remaining uncovered modules belong to legacy LLM providers (`eval_suite.py`, `cohere_provider.py`, `gemini_provider.py`, `local_provider.py`, `together_provider.py`), which belong to Phase 03/06 work.
- **Rollback**: Changes are isolated inside `v2/` uncommitted working tree (`git checkout -- v2/` restores baseline `7c3056a`, though Phase 00/01 work would also need preserving if stashed separately via patch).

## Handoff
- **Next eligible task**: **[T19 · Preserve acceptance requirements](../roadmap/plan.md#t19)** (Phase 03).
- **Exact first check**: Verify WebSocket `/ws/run`, evaluation runner, and `app.py` forward structured `acceptance` criteria end-to-end into `Pipeline` verification before running Phase 03 tests.

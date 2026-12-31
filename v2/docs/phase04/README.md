# Phase 04 Evidence Report — Bound Work, Cost, and Cancellation (T24–T29)

## Scope
- **Tasks:** `T24` (full monotonic run lifecycle), `T25` (pre-spend budget reservation & atomic concurrency), `T26` (explicit usage & cost provenance), `T27` (end-to-end cancellation propagation), `T28` (bounded admission pools & coalescing WS queues), `T29` (transactional SQLite/Turso `eval_jobs` state & paginated history).
- **Host / Environment:** Windows, isolated `v2/.phase00-clean` (Python 3.12.0), Node v24.16.0 / Vite v8.1.4. `v1/` untouched (`git status --short v1` empty).
- **Key Files Added / Modified:**
  - `backend/telemetry/lifecycle.py` — `RunLifecycleTracker`, `LIFECYCLE_STAGES`, non-overlapping `_merge_interval_duration`, run-scoped counters, cancel-ack & resource-release timestamps.
  - `backend/orchestrator/cost.py` — `BudgetExceededError`, `BudgetReservation`, `PRICING_VERSION = "2026-12-v1"`, atomic `CostTracker.reserve(..., clamp=...)`, idempotent `reconcile(call_id, ...)`, explicit `usage_provenance` (`measured`/`estimated`/`unknown`) and `cost_status` (`known_paid`/`known_free`/`unknown`).
  - `backend/llm/contracts.py`, `backend/llm/openai_provider.py`, `backend/llm/router.py` — Usage provenance + `cached_tokens` extraction, thread-isolated `event_sink`, `cancel_event`, and `deadline_monotonic` polling inside `LLMRouter.chat()`.
  - `backend/orchestrator/base.py`, `backend/orchestrator/pipeline.py`, `backend/orchestrator/escalation.py`, `backend/ai_agent/runner.py`, `backend/eval_suite.py`, `backend/run_contracts.py` — Pre-spend token/cost/wall reservations, stage-span timing, interruptible backoff & escalation waits (`0.05s` polling slices), preservation of `budget_exhausted` / `user_cancelled` reasons across `gate_run_outcome`, and structured `RunResult.timing`.
  - `backend/server/jobs.py`, `backend/server/server.py` — `BoundedJobPools` isolating interactive vs eval workers with `CapacityExceededError`, `BoundedEventQueue` (stream delta coalescing + critical event reservation + bounded terminal log retention), non-blocking `async def health()`, off-loop router/pipeline construction, and disconnect-triggered cancellation.
  - `backend/db/schema.sql`, `backend/db/store.py` — `eval_jobs` table + runtime indexes, `claim_eval_job`, optimistic revision-checked `update_eval_job`, startup `recover_interrupted_eval_jobs`, `StorageWriteError`/`EvalAlreadyRunningError`, and paginated `list_runs(..., include_metadata=False)`.
  - `backend/tests/integration/test_run_lifecycle_and_budget.py`, `backend/tests/integration/test_cancellation_and_queues.py` — 11 new integration tests covering `T24`–`T29`.

## Verification Results (Post-Final-Edit)
- **Focused Phase 04 integration suite:**
  - Command: `.phase00-clean\Scripts\python.exe -m pytest backend/tests/integration/test_run_lifecycle_and_budget.py backend/tests/integration/test_cancellation_and_queues.py -v`
  - Result: **`11 passed in 4.18s`** (exit `0`).
- **Full offline test suite & coverage** (saved in [pytest.txt](pytest.txt)):
  - Command: `.phase00-clean\Scripts\python.exe -m pytest backend/tests --ignore=backend/tests/e2e/test_real_providers.py --cov=backend --cov-report=term-missing --durations=10` (threshold run + final `--cov-fail-under=0` after final edit)
  - Result: **`277 passed, 6 skipped in 49.50s`**, **81.82% total coverage** (rounded `82%`; below `85.0%` release gate).
- **Scripted E2E (`HEVA_E2E=1`)** (saved in [e2e_runner.txt](e2e_runner.txt)):
  - Command: `$env:HEVA_E2E="1"; .phase00-clean\Scripts\python.exe -m pytest backend/tests/e2e/test_e2e_runner.py -v --no-cov`
  - Result: **`1 passed in 0.64s`** (exit `0`).
- **Lint & Static Type Checks** (saved in [mypy.txt](mypy.txt)):
  - `python backend/scripts/check_lint_budget.py`: **exit `0`**, `0` regressions vs baseline budget (`F401: 15`, `SIM105: 3`).
  - `ruff check` on new Phase 04 files & `F821,F401` on `server.py`: **`All checks passed!`** (exit `0`).
  - `mypy --follow-imports=silent` on all 12 Phase 04 modules: **`Success: no issues found in 12 source files`** (exit `0`).
  - Global `mypy backend`: **40 errors across 8 files** (down from 55 across 12 files in Phase 03).
- **Frontend Build & Playwright Edge Harness:**
  - `npm run build` in `v2/frontend`: **passed in 1.49s** (`tsc && vite build`, exit `0`).
  - `uv run --no-project --with playwright python tests/test_run_lifecycle.py` (Edge headless against Vite `127.0.0.1:5175`): **exit `0`** (verified single strict-mode start, disconnect state, manual retry, stale-event ignore, explicit demo label).

## Remaining Risks & Open Debt
- Total offline test coverage (`81.82%`) remains below the `85.0%` target threshold.
- `40` pre-existing `mypy` errors remain in non-Phase-04 modules (`vector_store.py`, `openai_provider.py`, `router.py`, etc.).
- 6 container/compiler tests (`Docker`, host `gcc`/`g++`/`go`/`rustc`) remain skipped on this Windows host until Linux/Docker provisioning (Phase 10).
- Live provider API spend, hosted remote Turso concurrency, and CI workflow runs remain outside offline scope.

## Rollback Notes
- All Phase 04 behavior is additive behind `CostTracker` limits (defaulting to unconstrained when unset), `BoundedJobPools` in `app.state.jobs`, and SQLite/Turso `eval_jobs` tables created via `CREATE TABLE IF NOT EXISTS` (no destructive column drops). Reverting to `T23` requires no schema down-migration.

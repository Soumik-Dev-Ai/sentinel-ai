# Phase 08 Evidence Report — Reduce Unnecessary Model Calls (T45–T49)

## Scope
- **Tasks:** `T45` (planner/behavior alignment & deterministic execution deduplication with explicit `force_rerun`/`nondeterministic`/`side_effecting` override), `T46` (auditable complexity classification & `simple`/`moderate`/`complex` routing with escalation fallback), `T47` (budget-first prompt compression & deduplication preserving leading/trailing constraints and latest failures verbatim), `T48` (verified-only SQLite WAL `SolutionCache` keyed by owner/project/arm/inputs/runtime/deps/verifier/policy with mandatory revalidation & singleflight coalescing), `T49` (safe overlapped review schedule vs sequential control with pre-exec safety gate and tentative output discard on review failure).
- **Host / Environment:** Windows, isolated `v2/.phase00-clean` (Python 3.12.0), Node v24.16.0 / Vite v8.1.4. `v1/` untouched (`V1_CHANGED:0`), `HEAD` at `7c3056a2e47bca47585a03a427688f45b174b9cd`.
- **Key Files Added / Modified:**
  - `backend/orchestrator/orchestrator.py`, `backend/orchestrator/schemas.py` — Aligned `EXEC_PLAN_PROMPT` to sequential single-owner subtasks without contradictory trailing `executor` examples; added `Subtask` flags (`force_rerun`, `nondeterministic`, `side_effecting`) and `classify_task_complexity()`.
  - `backend/ai_agent/working_memory.py`, `backend/orchestrator/coder.py`, `backend/orchestrator/critic.py` — Added `compress_prompt_context()` preserving constraints verbatim while deduplicating recall lines and summarizing older failures under explicit token/char budgets.
  - `backend/memory/solution_cache.py` — Added SQLite WAL `SolutionCache` with strict composite hashing, TTL expiry, `rejected_unverified` enforcement, `run_singleflight` concurrent-miss coalescing, `record_false_hit`, and adaptation-only `semantic_candidates()`.
  - `backend/orchestrator/pipeline.py`, `backend/config.py`, `backend/eval_suite.py` — Integrated deterministic execution deduplication (`_compute_execution_dedup_key`), direct `simple`/`moderate` routing + ToT escalation fallback, `SolutionCache` lookup + revalidation, safe `"overlapped"` schedule concurrent dispatch + tentative-artifact discard on Critic rejection, and `pipeline_config` passthrough for paired benchmarks.
  - `backend/tests/integration/test_phase08_optimization.py` — 5 integration tests covering `T45`–`T49`.

## Verification Results (Post-Final-Edit)
- **Focused Phase 08 integration suite (`test_phase08_optimization.py`):** `5 passed in 7.89s`.
  - Covers `T45` (`execution_dedup_hits == 1`, `worker_invocations == 2` with `force_rerun=True`, cache invalidation on changed input), `T46` (`simple` 1 model call, `moderate` 2 model calls, `complex` 4 calls, first-pass simple failure escalation to Critic + repair), `T47` (verbatim preservation of leading/trailing constraints & acceptance rules with smaller compressed prompt), `T48` (`0` model calls on revalidated exact hit, cross-owner/verifier/TTL isolation, adaptation-only semantic candidates, tampered-entry `false_hits` recovery, `concurrent_coalesced` singleflight), and `T49` (overlapped latency < sequential latency, tentative output discard on Critic rejection, pre-execution safety block before dispatch).
- **Full offline test suite & coverage** (saved in [pytest.txt](pytest.txt)):
  - **`297 passed, 6 skipped in 76.37s`**, **`83%` total coverage** (`8230 stmts, 1375 miss`; `working_memory.py` `99%`, `solution_cache.py` `92%`, `orchestrator.py` `92%`, `critic.py` `92%`, `schemas.py` `96%`, `pipeline.py` `90%`, `eval_suite.py` `90%`; global still below `85%` release gate).
- **Scripted E2E (`HEVA_E2E=1`)** (saved in [e2e_runner.txt](e2e_runner.txt)): `1 passed in 1.11s` (`E2E_EXIT:0`).
- **Lint & Static Type Checks** (saved in [mypy.txt](mypy.txt)):
  - `python backend/scripts/check_lint_budget.py`: **exit `0`**, `0` regressions (`E501` reduced further to `55`).
  - `ruff check` on Phase 08 modified/added modules & tests (`working_memory.py`, `solution_cache.py`, `orchestrator.py`, `schemas.py`, `pipeline.py`, `eval_suite.py`, `test_phase08_optimization.py`): **`All checks passed!`** (`exit 0`).
  - `mypy --strict --follow-imports=silent` on all 9 Phase 08 core modules: **`Success: no issues found in 9 source files`** (`exit 0`).
  - Global `mypy backend`: **`1 error in 1 file`** across `74` checked files (`backend/llm/together_provider.py:16`, pre-existing).
- **Frontend Build & Playwright Edge Harness** (saved in [frontend_build.txt](frontend_build.txt)):
  - `npm run build` (`tsc && vite build`): exited `0` (`BUILD_EXIT:0`).
  - `uv run --no-project --with playwright python tests/test_run_lifecycle.py` (Edge headless on `127.0.0.1:5175`): exited `0` (`PW_EXIT:0`).

## Remaining Risks & Open Debt
- Total offline test coverage (`83%`) remains below the `85%` release gate (addressed in Phase 10 `T56`).
- `1` pre-existing `mypy` error remains (`backend/llm/together_provider.py:16`, missing `config.TOGETHER_API_KEY`).
- 6 Docker/native-compiler tests remain skipped on Windows until Phase 10 provisioning; live provider trials remain outside offline scope.
- Conservative routing (`COMPLEXITY_ROUTING_ENABLED`), cache (`SOLUTION_CACHE_ENABLED`), and overlapped review (`REVIEW_SCHEDULE="sequential"`) remain safely opt-in until validated against live paired runs.

## Rollback Notes
- All Phase 08 optimizations are independently gated via `config.py` / `PIPELINE_DEFAULTS` (`execution_dedup_enabled`, `complexity_routing_enabled`, `context_compression_enabled`, `solution_cache_enabled`, `review_schedule`). Disabling any flag cleanly reverts to full sequential ToT orchestration without bypassing independent verification or budget limits.

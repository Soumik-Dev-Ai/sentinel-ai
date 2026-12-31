# Phase 07 Evidence Report — Rebuild the Evaluation Benchmark (T40–T44)

## Scope
- **Tasks:** `T40` (versioned suite registry & duplicate/missing-requirement validation), `T41` (trusted fixtures with known-good vs known-bad pairs and setup-error separation), `T42` (ON/OFF isolation, paired ordering, and no uncounted OFF ToT fallback), `T43` (raw trace rollup preserving crash elapsed time, unknown-cost flags, and frontend metric parity), `T44` (paired comparison baseline with serial control vs bounded parallel workers).
- **Host / Environment:** Windows, isolated `v2/.phase00-clean` (Python 3.12.0), Node v24.16.0 / Vite v8.1.4. `v1/` untouched (`V1_CHANGED:0`), `HEAD` at `7c3056a2e47bca47585a03a427688f45b174b9cd`.
- **Key Files Added / Modified:**
  - `backend/eval/registry.py` — Versioned `BenchmarkTask` & `SuiteValidationError`; registers `default_10`, `historical_12` (explicitly labeled `"reconstructed"` / `"historical_preserved"`), `polyglot_18`, and `legacy_yaml_3`, plus `check_polyglot_sources()` confirming byte-for-byte SHA-256 parity between `backend/eval/polyglot_benchmark_suite.json` and `polyglot_benchmark_suite.json`.
  - `backend/eval/fixtures.py` — Deterministic `TRUSTED_FIXTURES` (`csv_stats`, `word_count`, `named_json`, `linked_list`, `import_chain`, `error_recovery`, `js_stream`) verified through `ExecutionService.execute_workspace`, `compile_acceptance_spec(trusted_checks=...)`, `evaluate_acceptance`, and `gate_run_outcome`.
  - `backend/orchestrator/pipeline.py` — Disables ToT fallback replanning and subtask retries (`max_retries = 1`) whenever `self_correction_enabled` is `False`.
  - `backend/eval_suite.py` — Isolated per-run workspace & `VectorStore(owner_id=f"{owner_id}:{pair_id}", eval_arm=arm_label)`, seeded balanced ON/OFF ordering (`balance_order`, `seed`), monotonic `elapsed_seconds` retained on exceptions, raw `usage`/`cost_verified`/`provider_switches`/`fixture_digest` rollup (`recompute_summary_from_traces`, `regenerate_summary_from_dir`, `compare_paired_runs`), and configurable `max_workers`.
  - `backend/eval/metrics.py` & `frontend/src/components/EvaluationLab.tsx` — Align trace rollup fields (`elapsed_seconds`, `total_tokens`, `cost_total_usd`, `has_unknown_cost`) and render explicit `Verified`, `Elapsed`, and `unknown` cost in Evaluation Lab summary cards.
  - `backend/tests/integration/test_benchmark_harness.py` — 5 integration tests covering `T40`–`T44`.

## Verification Results (Post-Final-Edit)
- **Focused Phase 07 + verification pipeline integration tests (`test_benchmark_harness.py`, `test_verification_pipeline.py`):** `9 passed in 30.57s`.
  - Covers `default_10` (10), `historical_12` (12), `polyglot_18` (18), `legacy_yaml_3` (3), synchronized polyglot SHA-256, `SuiteValidationError`, good/bad/missing-input separation across `TRUSTED_FIXTURES`, paired ON/OFF comparability with zero OFF ToT fallback, crash elapsed retention + `"unknown"` cost rollup + `regenerate_summary_from_dir`, and identical serial (`max_workers=1`) vs bounded parallel (`max_workers=3`) verified outcomes.
- **Full offline test suite & coverage** (saved in [pytest.txt](pytest.txt)):
  - **`292 passed, 6 skipped in 109.75s`**, **`83%` total coverage** (`7750 stmts, 1339 miss`; `backend/eval_suite.py` `90%`, `backend/orchestrator/pipeline.py` `89%`, still below `85%` global release gate).
- **Scripted E2E (`HEVA_E2E=1`)** (saved in [e2e_runner.txt](e2e_runner.txt)): `1 passed in 2.33s` (`E2E_EXIT:0`).
- **Lint & Static Type Checks** (saved in [mypy.txt](mypy.txt)):
  - `python backend/scripts/check_lint_budget.py`: **exit `0`**, `0` regressions (`E501` reduced to `61`).
  - `ruff check` on all Phase 07 modules & tests: **`All checks passed!`** (`exit 0`).
  - `mypy --strict --follow-imports=silent` on `registry.py`, `fixtures.py`, `metrics.py`, `eval_suite.py`, `pipeline.py`: **`Success: no issues found in 5 source files`** (`exit 0`).
  - Global `mypy backend`: **`1 error in 1 file`** across `73` checked files (`backend/llm/together_provider.py:16`, pre-existing).
- **Frontend Build & Playwright Edge Harness** (saved in [frontend_build.txt](frontend_build.txt)):
  - `npm run build` (`tsc && vite build`): exited `0` (`built in 3.92s`).
  - `uv run --no-project --with playwright python tests/test_run_lifecycle.py` (Edge headless on `127.0.0.1:5175`): exited `0` (`PW_EXIT:0`).

## Remaining Risks & Open Debt
- Total offline test coverage (`83%`) remains below the `85%` release gate.
- `1` pre-existing `mypy` error remains (`backend/llm/together_provider.py:16`, missing `config.TOGETHER_API_KEY`).
- 6 Docker/native-compiler tests remain skipped on Windows until Phase 10 provisioning; live provider evaluation (`test_real_providers.py`) was not executed offline.
- `historical_12` non-preserved tasks (`goal_1`–`goal_10`) remain explicitly labeled `"reconstructed"` because original specs were absent from `v1`/`v2` archives.

## Rollback Notes
- All suites remain versioned (`1.0.0`) with deterministic `fixture_digest` and `acceptance_digest` fields; invalid runs can be isolated and `regenerate_summary_from_dir()` recomputes `summary.json` directly from raw JSON traces.

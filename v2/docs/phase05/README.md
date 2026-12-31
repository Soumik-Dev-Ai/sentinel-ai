# Phase 05 Evidence Report — Control Provider Latency and Reliability (T30–T33)

## Scope
- **Tasks:** `T30` (reuse configured provider clients & catalogs across tiers), `T31` (single request deadline across discovery/SDK/fallback + no retry multiplication + late response quarantine), `T32` (credential-scoped concurrency ceilings, backoff with jitter, half-open trial breakers), `T33` (streaming deltas with call IDs, partial stream isolation, explicit non-streaming fallback, passive health safety).
- **Host / Environment:** Windows, isolated `v2/.phase00-clean` (Python 3.12.0), Node v24.16.0 / Vite v8.1.4. `v1/` untouched (`git status --short v1` count `0`).
- **Key Files Added / Modified:**
  - `backend/llm/health.py` — Added `ProviderClientRegistry` (keyed by `(provider, endpoint, cred_fp, config_version)` with key-rotation eviction and `close_all()`), `classify_provider_error` (`rate_limit`/`auth_permanent`/`bad_request`/`transient` + `Retry-After` parsing), and `ProviderCircuitRegistry` (shared credential scopes across all 3 tiers, injectable clock/jitter, concurrency cap, and single-trial `half_open` transitions).
  - `backend/config.py` — Added `PROVIDER_MAX_CONCURRENT`, `PROVIDER_CIRCUIT_FAILURE_THRESHOLD`, `PROVIDER_RATE_LIMIT_MAX_BACKOFF_S`, and `PROVIDER_CONFIG_VERSION`.
  - `backend/llm/openai_provider.py`, `backend/llm/opencode_provider.py`, `backend/llm/cohere_provider.py`, `backend/llm/gemini_provider.py` — Shared client/catalog reuse, skipped remote discovery for unconfigured credentials, `max_retries=0`, bounded discovery/SDK timeouts, removal of blocking sleeps (`time.sleep(2)` / `6s` Cohere throttle checked against remaining deadline), active `stream=True` + `stream_options={"include_usage": True}` delta delivery with `call_id` + cancellation/deadline checks, explicit non-streaming fallback, and `ttft_s` reporting.
  - `backend/llm/router.py` — Immutable per-request candidate snapshot, shared `ProviderClientRegistry` & `ProviderCircuitRegistry` integration, `close()` lifecycle cleanup, single `deadline_monotonic` enforcement across discovery & attempts, guarded stream wrapper suppressing post-timeout chunks, per-attempt `attempt_call_id` isolation, `late_responses`/`abandoned_in_flight` telemetry, and passive no-chat `probe_providers`.
  - `backend/server/server.py` — Thread-safe `_shared_router()` reuse across WS & HTTP handlers, `lifespan` router cleanup via `.close()`, and secret redaction across `providers` list entries in `/api/providers/health`.
  - `backend/tests/integration/test_provider_reliability.py` — Integration suite covering `T30`–`T33`.

## Verification Results (Post-Final-Edit)
- **Focused Phase 05 reliability suite:**
  - Command: `.phase00-clean\Scripts\python.exe -m pytest backend/tests/integration/test_provider_reliability.py -v --no-cov`
  - Result: **`4 passed in 2.55s`** (exit `0`).
- **Full offline test suite & coverage** (saved in [pytest.txt](pytest.txt)):
  - Command: `.phase00-clean\Scripts\python.exe -m pytest backend/tests --ignore=backend/tests/e2e/test_real_providers.py --cov=backend --cov-report=term-missing --cov-fail-under=0 --durations=10`
  - Result: **`281 passed, 6 skipped in 52.36s`**, **82.20% total coverage** (`6978 stmts, 1242 miss`; rounded `82%`, below `85.0%` release gate).
- **Scripted E2E (`HEVA_E2E=1`)** (saved in [e2e_runner.txt](e2e_runner.txt)):
  - Command: `$env:HEVA_E2E="1"; .phase00-clean\Scripts\python.exe -m pytest backend/tests/e2e/test_e2e_runner.py -v --no-cov`
  - Result: **`1 passed in 0.72s`** (exit `0`).
- **Lint & Static Type Checks** (saved in [mypy.txt](mypy.txt)):
  - `python backend/scripts/check_lint_budget.py`: **exit `0`**, `0` regressions vs baseline budget (`E501` reduced further to `66`).
  - `ruff check` on all Phase 05 files: **`All checks passed!`** (exit `0`).
  - `mypy --follow-imports=silent` on all 8 Phase 05 core modules: **`Success: no issues found in 8 source files`** (exit `0`).
  - Global `mypy backend`: **8 errors in 2 files** across `72` checked files (down from `40` in Phase 04 and `81` in Phase 01).
- **Frontend Build & Playwright Edge Harness:**
  - `npm run build` in `v2/frontend`: **passed in 1.54s** (`tsc && vite build`, exit `0`).
  - `uv run --no-project --with playwright python tests/test_run_lifecycle.py` (Edge headless against Vite `127.0.0.1:5175`): **exit `0`**.

## Remaining Risks & Open Debt
- Total offline test coverage (`82.20%`) remains below the `85.0%` release threshold.
- `8` pre-existing `mypy` errors remain outside Phase 05 (`backend/memory/vector_store.py`, `backend/llm/together_provider.py`).
- 6 container/compiler tests (`Docker`, host `gcc`/`g++`/`go`/`rustc`) remain skipped on Windows until Phase 10 Linux/Docker provisioning.
- Live external LLM provider integration (`test_real_providers.py`) stays outside offline test scope.

## Rollback Notes
- Disabling circuit/client caching reverts cleanly to constructing independent provider instances or pinning one known-good provider list in `config.MODEL_TIERS` while preserving the single request deadline and `CostTracker` limits.

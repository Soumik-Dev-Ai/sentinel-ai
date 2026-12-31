# Sentinel AI V2 Release & Recovery Runbook (T59, T61)

## Phase 10.5 review

Read [the corrective report](phase10.5/README.md) before any release. Keep shared deployments authenticated and isolated. Configure a private identity secret and approved origins outside source control. Never expose the Docker socket to generated code. Where worker infrastructure is unavailable, disable execution and return an explicit unavailable result. Use the root workflow image job to check the actual worker before promotion.

## Release Gates
1. `ruff check backend` == `0` errors (`python backend/scripts/check_lint_budget.py` with `{}` budget).
2. `mypy backend` == `0` errors across all source files under strict config.
3. Offline `pytest` + coverage >= `85%` (`pyproject.toml` `fail_under = 85`) with zero unexcused skips.
4. `HEVA_E2E=1 pytest backend/tests/e2e/test_e2e_runner.py` passes.
5. Frontend `npm ci && npm run build` exits `0` (`dist/index.html` initial JS + modulepreloads < `150 KB` gzipped) and Edge Playwright suites (`tests/test_run_lifecycle.py`, `tests/test_phase09_ui.py`) pass.
6. Multi-stage `Dockerfile` (API + `frontend/dist`, non-root UID `1000`) and `Dockerfile.worker` (isolated toolchain runner, UID `65534`, zero API secrets) validate without tracking `.env` or runtime DBs.

## Generated vs Historical Artifacts (`T59`)
- **Generated / Ignored (must leave `git status` clean):** `.coverage`, `coverage.json`, `eval/reports/`, `reports/`, `*.db`, `*.sqlite*`, `frontend/dist/`, `frontend/node_modules/`, temporary `*.log`/`*.pid`/`*.err` files.
- **Root Placeholder (`main.py`):** Kept explicitly non-pytest (`entry_point_info`) pointing to `v2/` entrypoints.
- **Historical & Versioned Evidence (retained verbatim):** `v1/` (untouched historical v1.0 archive), `v2/docs/phase00/`–`v2/docs/phase10/`, `v2/local_test_report/`, `v2/docs/BENCHMARK_REPORT.md`, `v2/backend/eval/polyglot_benchmark_suite.json`.

## Rollback & Recovery Procedure
1. **Bad Worker Rollout:** Revert `SENTINEL_WORKER_IMAGE` to the prior pinned digest (or set `SENTINEL_REQUIRE_ISOLATION=0` only in local dev) and disable optional execution routes (`SENTINEL_COMPLEXITY_ROUTING=0`, `SENTINEL_SOLUTION_CACHE=0`, `SENTINEL_REVIEW_SCHEDULE=sequential`).
2. **Storage Outage / Corrupt Memory Index:** Verify backup integrity and restore with `backend.db.migrate_memory.restore_backup(backup_dir, target_dir)` (SHA-256 verified), then run `recover_interrupted_eval_jobs()` and `recompute_summary_from_traces()`.
3. **Provider Degradation:** Verify `/api/providers/health`; unhealthy circuits isolate automatically without blocking healthy backup tiers or `/health`.

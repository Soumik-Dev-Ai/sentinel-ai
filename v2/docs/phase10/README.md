# Phase 10 Evidence Report — Harden Packaging, Quality and Release Checks (T55–T61)

## Scope
- **Tasks:** `T55` (closed all Ruff lint & strict `mypy` debt to `0`, ratcheted `docs/phase00/lint-budget.json` to `{}`), `T56` (replaced permanently skipped `test_server_ws.py` stub and closed offline coverage gaps cleanly past the `85%` gate without excluding any code), `T57` (multi-stage `Dockerfile` from lockfile `npm ci && npm run build` with UID `1000`, `HEALTHCHECK`, `$PORT`; isolated `Dockerfile.worker` with polyglot compilers & UID `65534`; tight `.dockerignore` & `render.yaml`), `T58` (updated `.env.example`, root `README.md`, `v2/README.md` with Python 3.12 / Node 24 / port `8000` local / `$PORT` or `7860` container / FastAPI vs Gradio entrypoints), `T59` (non-test root `main.py`, hardened `.gitignore` rules for generated DBs/reports/coverage, retention policy in `docs/RELEASE.md`), `T60` (bounded redacted `OperationalTelemetry`, `/api/metrics`, `/api/alerts`, prompt/secret redaction, exporter downtime resilience, `docs/OPERATIONS.md`), `T61` (rehearsed backup/restore, interrupted job cleanup, provider & worker refusal checks, tightened CI workflow `.github/workflows/sentinel-ci.yml`).
- **Host / Environment:** Windows, isolated `v2/.phase00-clean` (Python 3.12.0), Node v24.16.0 / Vite v8.1.4, Microsoft Edge headless via Playwright. `v1/` untouched (`V1_CHANGED:0`), `HEAD` at `7c3056a2e47bca47585a03a427688f45b174b9cd`.
- **Key Files Added / Modified:**
  - `v2/backend/config.py`, `v2/backend/llm/*_provider.py`, `v2/backend/ai_agent/*`, `v2/backend/orchestrator/*`, `v2/backend/safety/guardrails.py`, `v2/docs/phase00/lint-budget.json`, `v2/.pre-commit-config.yaml` — Zero Ruff & zero strict mypy findings across all 74 backend source files; zero-debt pre-commit hooks.
  - `v2/backend/telemetry/tracing.py`, `v2/backend/server/server.py`, `v2/docs/OPERATIONS.md` — Bounded, redacted OTel + `/api/metrics` + `/api/alerts` supporting all 5 alert families (`queue_pressure`, `spend_rejection`, `storage_failure`, `provider_degraded`, `verification_regression`) without exposing prompts or secrets and surviving sink failures.
  - `v2/Dockerfile`, `v2/Dockerfile.worker`, `v2/.dockerignore`, `v2/render.yaml`, `v2/.env.example`, `v2/README.md`, `README.md`, `main.py`, `.gitignore`, `v2/.gitignore`, `v2/docs/RELEASE.md`, `.github/workflows/sentinel-ci.yml`.
  - `v2/backend/tests/unit/test_server_ws.py`, `v2/backend/tests/integration/test_phase10_release_and_ops.py`.

## Verification Results (Post-Final-Edit)
- **Lint & Type Checks** (saved in [mypy.txt](mypy.txt)):
  - `python backend/scripts/check_lint_budget.py`: **exit `0`**, `counts: {}`, `regressions: {}`.
  - `ruff check backend`: **`All checks passed!`** (`0` errors across backend & tests).
  - `mypy backend`: **`Success: no issues found in 74 source files`** (`exit 0`).
- **Full Offline Pytest + Enforced Coverage Gate (`--cov-fail-under=85`)** (saved in [pytest.txt](pytest.txt)):
  - **`304 passed, 5 skipped in 87.46s`**, **`85.43%` total coverage** (`8333 stmts, 1214 miss` -> `Required test coverage of 85% reached`). All 5 remaining skips are host toolchain skips for unavailable native `gcc`/`node` in `test_merciless_e2e.py` / `test_polyglot_sandbox.py`.
- **Scripted E2E (`HEVA_E2E=1`)** (saved in [e2e_runner.txt](e2e_runner.txt)): `1 passed in 1.74s` (`E2E_EXIT:0`).
- **Frontend Production Build & Playwright Edge Suites** (saved in [frontend_build.txt](frontend_build.txt)):
  - `npm run build` (`tsc && vite build`): exited `0`.
  - `tests/test_run_lifecycle.py`: exited `0` (`LIFECYCLE_EXIT:0`).
  - `tests/test_phase09_ui.py`: exited `0` (`P9_UI_EXIT:0`, `65,201` initial JS gzipped bytes, `36` virtualized DOM rows for 10,000 fragments).
- **Secrets & V1 Isolation Check:** Zero `.env` secrets tracked (`git ls-files`); `git status --short v1` count `0` (`V1_CHANGED:0`).

## Remaining Risks & Open External Checks
- **Docker Container Image Build/Run (`T57` live image stage):** Docker Desktop daemon was not running on the local Windows host (`DOCKER_DAEMON:False`); container build & live container smoke remain unexecuted locally and require a Linux/Docker runner.
- **Hosted CI Workflow (`T05`):** Updated `.github/workflows/sentinel-ci.yml` locally; hosted GitHub Actions execution still requires pushing and verifying on GitHub Actions.
- **Native Toolchain Execution (`gcc`/`g++`/`rustc`/`go`):** Covered cleanly inside `Dockerfile.worker`, skipped on the Windows host without local compilers installed.

## Rollback Notes
- All container, CI, ops telemetry, and `.gitignore` updates are additive or cleanly reversible; disable optional flags via `.env` defaults (`SENTINEL_REQUIRE_AUTH=0`, `SENTINEL_REQUIRE_ISOLATION=0`) or revert worker image digest per `docs/RELEASE.md`.

# Phase 00 implementation evidence

Baseline commit is 7c3056a. V1 is unchanged. Phase 01 has not started.

## Task results

- T01 preserves checksums for the 24 historical runs and their summary, recalculates reported counts and elapsed times, and labels the README and benchmark report as unverified. Original traces and report contents remain available.
- T02 establishes a disposable test home before importing application configuration, strips provider and Turso credentials, disables dotenv, and blocks external socket connections and DNS. Loopback remains available for Windows asyncio and local test clients. RunTestsTool rejects resolved paths outside its workspace, including parent traversal. Four regression tests cover isolation and path containment. This fixture is test isolation, not an OS sandbox for arbitrary child programs.
- T03 reduces the real Python timeout to one second and verifies the pytest timeout cap using a controlled subprocess stub. The former home-directory discovery case now rejects without starting pytest.
- T04 makes pyproject authoritative, declares missing runtime imports and provides UI, execution and development extras. uv.lock pins the resolved graph and requirements.txt is its hashed all-extras export. A separate .phase00-clean environment installed 101 compatible packages and passed the suite. Resolution updated the existing V2 virtual environment to the new lock as well.
- T05 installs a root GitHub workflow with explicit V2 working directories, a blocking offline test job, a frontend clean build and separately published advisory coverage, lint and type reports. The 85% release threshold is unchanged. No ignored live script or secrets are required. The local hook invokes V2 tests from the repository root. Hosted GitHub execution awaits a push and was not performed here.
- T06 adds repeatable local-memory reload/query, provider call-count, 10,000-event EventBus and workspace-size fixtures. Both repetitions passed. These are small offline fixtures, not a production load test or a substitute for the larger memory scaling benchmark in Phase 06.

## Verification

The locked existing environment passed 189 tests with six skips in 33.64 seconds. After adding isolation regressions, the separately created environment passed 193 tests with six skips in 41.03 seconds. The additional scripted E2E test passed separately. Three performance fixtures passed twice. Coverage was 74.70% before the additional fixtures, which correctly fails the unchanged 85% release requirement. An existing unawaited embedding-coroutine warning remains visible.

The frontend completed npm ci and the TypeScript/Vite production build. Main JS remains about 163.48 KB gzipped. npm reported four advisories affecting nanoid, postcss, source-map-js and vite, including one critical severity report. The exact dependency paths and advisory metadata are retained in npm-audit.json. No automatic dependency fix was applied.

Historical hashes were rechecked after implementation. Git diff for V1 is empty. The lockfile resolves newer dependencies than the prior virtual environment. Live provider interoperability, hosted CI and Linux native compiler execution are not established by these Windows offline results.

## Reproduce

From V2, install uv 0.11.19 and run `uv sync --locked --all-extras --python 3.12`. Run `uv run pytest backend/tests --ignore=backend/tests/e2e/test_real_providers.py --durations=10` for assertions. Run the same command with `--cov=backend --cov-report=json` to measure coverage separately. The coverage invocation currently fails its release threshold.

Run `uv run pytest backend/tests/performance --durations=10` twice for the fixtures. Run `uv run ruff check backend` and `uv run mypy` for the known static debt. From frontend, run `npm ci` and `npm run build`. No actual API calls are required.

Regenerate requirements with `uv export --all-extras --no-emit-project --format requirements-txt --output-file requirements.txt`. Runtime deployment can choose extras explicitly with uv. The compatibility requirements export intentionally includes every extra.

## Remaining verification limitations

Coverage, lint and typing are advisory during baseline capture. The offline assertions and production build are blocking. A per-rule Ruff regression budget is now enforced. Hosted CI execution remains unverified until a push. Performance fixtures cover the fixed small workload; five repetitions of the former slow cases were added to timeout-repetitions.txt. Expanded memory scaling remains scheduled for Phase 06. The hosted workflow must still be observed on the repository service.

# Sentinel AI V2 implementation plan

**Phase 10.5 · Corrective implementation and verification · [Release gates](#phase-105) still open · Phase 11 on hold**

Use the [checklist](todo.md) for progress and the [phase index](#phase-index) for sequencing. The original audit used commit `7c3056a`. At handoff HEAD still points there. Changes through Phase 10.5 include uncommitted and untracked files. A checkout of that commit alone lacks this work. Keep the repository copy under `v2/docs/roadmap/` and the workspace planning documents synchronized when both are available. If they diverge, reconcile against source and saved evidence before checking boxes.

<a id="start-here"></a>

## Start here

| State | Evidence and implications |
|---|---|
| 00 · T01–T06 implemented locally | `v2/docs/phase00/README.md` records 193 passed, six skipped, separate scripted E2E and repeated performance fixtures. The original coverage measurement was 74.70% before additional fixtures. T05 hosted workflow execution still needs a run on the repository service. |
| 01 · T07–T12 implemented locally | `v2/docs/phase01/README.md` records 226 passed, six skipped, one warning in 49.65 s with coverage. The subsequent focused run passed 33 tests including three added report cases. The scripted E2E passed separately. These counts overlap. Edge with a fake socket and the frontend production build passed. |
| Current debt | Coverage 78.28% fails 85%. Ruff per-rule budget passed. Strict mypy still reports 81 errors across 16 files. Track Windows FAISS diagnostics, the unawaited embedding warning, four Phase 00 npm advisories and large chunks. Main JS measured 163.15 KB gzip. Recheck current versions before acting. |
| 02 · T13–T18 local | Manifest validation, attempt staging, `ExecutionService`, resource limits, unified tool/pipeline/CLI routing, and API/WS auth+quotas pass on local Windows (`Python 3.12`, `Node v24.16.0`; 29 new tests + 258/258 offline tests pass). Docker container execution and native C/C++/Go/Rust host execution remain unavailable/open on this Windows host until provisioned on Linux/Docker. Evidence in `v2/docs/phase02/README.md`. |
| 03 · T19–T23 local | Acceptance spec propagation & digest integrity (`WebSocket`, `eval_suite`, `app.py`), deterministic verification (`numeric_tolerance`, `csv_match`, `json_match`, `import_check`, `pytest_pass` with hidden-test isolation), centralized gating (`gate_run_outcome` blocking unverified `solved` memory writes), targeted recovery (`SETUP` abort, fingerprint loop stop, no trailing sleep), and canonical escaped viewers/UI pass (`266 passed, 6 skipped`, 82.06% cov, 0 Ruff errors on Phase 03 modules, 0 strict mypy issues on Phase 03 modules, frontend build + Playwright pass). Evidence in `v2/docs/phase03/README.md`. |
| 04 · T24–T29 local | Full monotonic lifecycle & non-overlapping span accounting (`lifecycle.py`), pre-spend token/USD/wall reservation & idempotent reconciliation (`cost.py`), usage/cost provenance (`measured`/`estimated`/`unknown` and `known_paid`/`known_free`/`unknown`), end-to-end cancellation propagation across LLM/backoff/escalation/WS disconnect, bounded interactive/eval worker pools & coalescing WS queues (`jobs.py`), non-blocking `/health`, and transactional `eval_jobs` state with crash recovery & paginated history (`store.py`) pass locally (`11` new Phase 04 tests pass; `277 passed, 6 skipped` offline suite, 81.82% cov; `HEVA_E2E=1` pass; `0` Ruff regressions; `0` strict mypy issues across all 12 Phase 04 core modules and global mypy debt down to `40`; frontend `npm run build` + Edge Playwright pass). Evidence in `v2/docs/phase04/README.md`. |
| 05 · T30–T33 local | Credential/endpoint-scoped `ProviderClientRegistry` reusing clients & catalogs across tiers while skipping unconfigured providers (`health.py`), unified request deadlines with `max_retries=0`, late-stream suppression & separate late-response counters (`openai_provider.py`, `opencode_provider.py`, `cohere_provider.py`, `router.py`), fake-clock-tested `ProviderCircuitRegistry` with 429 backoff/auth trips/half-open single trials/concurrency caps, live streaming deltas + non-streaming fallback + passive no-chat health probes + shared server router lifecycle (`server.py`) pass locally (`4` new Phase 05 tests pass; `281 passed, 6 skipped` offline suite, 82.20% cov; `HEVA_E2E=1` pass; `0` Ruff regressions; `0` strict mypy issues across all 8 Phase 05 modules and global mypy debt down to `8` errors across `2` files; frontend `npm run build` + Edge Playwright pass). Evidence in `v2/docs/phase05/README.md`. |
| 06 · T34–T39 local | Partitioned `owner_id`/`project_id`/`eval_arm`/provenance memory identity (`schema.sql`, `vector_store.py`), SHA-256 backup + resumable checkpoint/quarantine migration (`migrate_memory.py`), 256-dim shape validation & embedder-space isolation, transactional SQLite WAL + `PRAGMA data_version` two-writer sync + `vector_blob` warm reload (`4.628 ms` median insert at 5,000 entries vs `< 10 ms` target), pooled `httpx.Client` Turso client (`turso.py`) with lock-free outbox batching & reconciliation, and single-embed scoped recall with expiry/deletion bounds (`coder.py`, `pipeline.py`) pass locally (`6` new Phase 06 tests & `37/37` integration tests pass; `287 passed, 6 skipped` offline suite, 82.39% cov; `HEVA_E2E=1` pass; `0` Ruff regressions; `0` strict mypy issues across all 6 Phase 06 core modules and global mypy debt down to `1` pre-existing error across `73` files; frontend build + Edge Playwright pass). Evidence in `v2/docs/phase06/README.md`. |
| 07 · T40–T44 local | Versioned suite registry (`default_10`, explicit `"reconstructed"`/`"historical_preserved"` `historical_12`, `polyglot_18`, `legacy_yaml_3`) & SHA-256 polyglot parity (`registry.py`), `TRUSTED_FIXTURES` verified via `ExecutionService.execute_workspace` + `evaluate_acceptance` (`fixtures.py`), strict OFF no-ToT-fallback isolation (`pipeline.py`, per-run `VectorStore` + balanced seeded ordering in `eval_suite.py`), raw crash-elapsed / unknown-cost rollups (`eval_suite.py`, `metrics.py`, `EvaluationLab.tsx`), and serial vs bounded parallel baseline (`test_benchmark_harness.py`) pass locally (`9/9` Phase 07 + verification pipeline integration tests pass; `292 passed, 6 skipped` offline suite, 83% cov; `HEVA_E2E=1` pass; `0` Ruff regressions; `0` strict mypy issues across 5 Phase 07 files and `1` pre-existing error globally; frontend `npm run build` + Edge Playwright pass). Evidence in `v2/docs/phase07/README.md`. |
| 08 · T45–T49 local | Aligned `EXEC_PLAN_PROMPT` & `Subtask` schema flags (`force_rerun`, `nondeterministic`, `side_effecting`) with single-owner sequential subtasks (`orchestrator.py`, `schemas.py`), added content/input/policy-keyed execution deduplication (`pipeline.py`), auditable `classify_task_complexity` + `simple`/`moderate`/`complex` routing with ToT escalation fallback (`orchestrator.py`, `pipeline.py`, `config.py`), budget-first `compress_prompt_context` preserving leading/trailing constraints & acceptance verbatim (`working_memory.py`, `coder.py`, `critic.py`), SQLite WAL `SolutionCache` with owner/input/verifier/TTL isolation, mandatory revalidation, and `run_singleflight` concurrent miss coalescing (`solution_cache.py`), and safe overlapped review schedule with pre-execution safety checks and tentative output discard on Critic rejection (`pipeline.py`) pass locally (`5/5` Phase 08 tests pass in `7.89s`; `297 passed, 6 skipped` offline suite, `83%` cov; `HEVA_E2E=1` pass; `0` Ruff regressions; `0` strict mypy issues across 9 Phase 08 files and `1` pre-existing error globally; frontend `npm run build` + Edge Playwright pass). Evidence in `v2/docs/phase08/README.md`. |
| 09 · T50–T54 local | Unified HTTP/WS config (`transport.ts`), `/api`/`/health`/`/ws` Vite proxy (`vite.config.ts`), `cancelRun()` & stale-socket sequence guards + animation-frame stream batching + virtualized `TerminalBox` (`useAgentSocket.ts`, `AgentWorkspace.tsx`), non-duplicated canonical per-file source blocks & on-demand export (`pipeline.py`, `AgentWorkspace.tsx`), lazy route & 3D chunk splitting reaching `65,199` bytes gzipped initial JS (`App.tsx`, `HeroSection.tsx`, `GlassIntro.tsx`, `index.html`, `favicon.svg`), and idle-backoff polling + `375px` responsive Evaluation Lab & Telemetry (`EvaluationLab.tsx`, `TelemetryDashboard.tsx`) pass (`npm run build` exit `0`; Edge Playwright `test_run_lifecycle.py` & `test_phase09_ui.py` exit `0`; `297 passed, 6 skipped` offline backend suite, `83%` cov; `HEVA_E2E=1` pass; `0` Ruff regressions & `0` strict mypy errors on `pipeline.py`). Evidence in `v2/docs/phase09/README.md`. |
| 10 · T55–T61 local | Closed all Ruff (`0` errors, `lint-budget.json` `{}`) and strict `mypy` (`0` errors across `74` backend files; `together_provider` `TOGETHER_API_KEY` added in `config.py`), replaced permanent `test_server_ws.py` skip and closed coverage gaps cleanly to **`85.43%`** (`304 passed, 5 skipped`, `--cov-fail-under=85` passed), split multi-stage `Dockerfile` (UID `1000`, `npm ci && npm run build`, `HEALTHCHECK`, `$PORT`) and polyglot `Dockerfile.worker` (UID `65534`, zero API secrets), tightened `.dockerignore` / `.gitignore` / `.env.example` / root `main.py` / `README.md` / `.github/workflows/sentinel-ci.yml`, added bounded redacted `OperationalTelemetry` + `/api/metrics` + `/api/alerts` (`tracing.py`, `server.py`, `docs/OPERATIONS.md`), and verified backup/restore & job recovery rehearsal (`docs/RELEASE.md`, `test_phase10_release_and_ops.py`; `HEVA_E2E=1` pass; `npm run build` + Edge Playwright suites pass). Docker daemon build & hosted GitHub Actions CI remain external/daemon-blocked on this Windows host. Evidence in `v2/docs/phase10/README.md`. |
| 10.5 · corrective review | See the independent review and current gate decisions in v2/docs/phase10.5/README.md. Earlier phase summaries describe historical local results. |
| 11–12 · planned | Start T62 only after review of the Phase 10.5 exit evidence. |

### Operating instructions for the next agent

1. Confirm the requested phase and stop boundary. Inspect repository instructions, `git status --short --untracked-files=all`, `git rev-parse HEAD` and the applicable phase reports. Record starting changes separately. Preserve user edits and previous work. Leave V1 alone, including its tests, formatting and dependencies. Keep V2 commands scoped to V2.
2. Verify that `backend/run_contracts.py`, `backend/orchestrator/schemas.py`, `backend/tests/unit/test_phase01.py`, `backend/tests/unit/test_phase01_server.py`, `uv.lock` and the root CI workflow are present. If missing, locate the implementation snapshot before building on its interfaces. Never reset a dirty working tree to the audit commit.
3. Read the requested phase, dependencies, acceptance cases, rollback and [verification protocol](#verification). Trace callers through public entry points, storage and clients. Treat proposed paths as design suggestions. Reuse an existing boundary if it already enforces the same rules. Record differences between the plan and actual code.
4. For each task, capture a minimal failing case or baseline measurement. Decide the expected result before implementation. Implement one working path through the affected layers, then exercise failure, cancellation, retry and compatibility where applicable. Use disposable data, scripted providers, controlled clocks and synthetic identities. Keep paid calls and deployment separate.
5. Run focused checks after each change. At each checklist checkpoint, exercise the user flow and inspect raw output. At phase exit run the applicable full checks below, compare with the starting state and review the diff. A mock proves the interface only. Record missing runtime evidence as blocked or unverified. Keep failed cases visible.
6. Save evidence under `v2/docs/phaseNN/`, update both documents and report before entering another phase. Check a task only when its implementation and applicable acceptance evidence agree. Separate locally completed work from pending external checks. If a required check fails, fix it or identify the exact remaining dependency and continue independent work in scope.

### Contracts inherited from Phase 01

- `backend/run_contracts.py` defines schema version 1. Keep run ID stable across events, attempts and persisted results. Preserve attempt identity when available and increasing socket sequence. Allow pending → running → waiting → running and a single terminal outcome. Supported terminal values are `succeeded`, `failed`, `cancelled` and `timed_out`. Reject later completion, including callbacks after cancellation.
- Execution success currently leaves verification `unverified`. Keep `passed` and `failed` verification separate from execution and retain `live`, `legacy` and `simulated` provenance. Never infer correctness from output text, critic approval or a zero exit code. Version any incompatible change and test old stored results through both report readers.
- Preserve local planner and critic validation, one bounded planner repair per invalid stage, attempt and path histories and separate correction counts. Interactive review can use the third attempt after two low-confidence failures. Refusal, expiry and cancellation must remain distinct. Evaluations run without human waits.
- Keep the browser’s explicit demo, manual retry and stale-event protection. Existing cancellation is cooperative at stage boundaries. Verify worker termination separately. Preserve existing source artifacts and append typed metadata compatibly if a worker delivers binary outputs. Never place binary data or absolute host paths in the current string-valued source map.

### Evidence record to copy into each phase report

| Field | Required content |
|---|---|
| Scope | Phase and task IDs, starting revision and local changes, files changed, decisions and assumptions |
| Reproduction | Fixture ID and digest, runtime and lock versions, command, working directory, flags, expected failure and observed baseline |
| Result | Actual outcome, reason, attempts, verification, relevant artifact digests, command exit code, counts, skips and redacted log links |
| Efficiency | Same-fixture before/after samples, cache conditions, median and variation, costs including failures, unknowns and regressions |
| Recovery | Failure injection, cleanup evidence, rollback action and observed restore result or explicit untested status |
| Handoff | Passed and blocked criteria, unresolved risks, decision needed, next eligible task and exact first check |

## Scope and decisions

- V2 is the active product. Root-level work is limited to V2 onboarding, CI, ignore rules and clarifying the placeholder launcher. Preserve V1 as historical evidence. Its undefined `config` in `v1/backend/eval_suite.py` belongs in a separate legacy maintenance decision.
- Treat the current system as a controlled development environment. Keep untrusted public execution disabled until isolated workers, access control and cancellation are verified. A subprocess timeout and static source scan alone do not establish isolation.
- Keep FastAPI as the API and WebSocket entry point, React as the primary UI and Gradio as a separately tested optional entry point. Maintain a compatibility reader for legacy reports. Avoid running two independent implementations of the same policies.
- Prefer a managed local queue and transactional SQLite memory first. Turso remains an optional storage backend. A remote queue, larger vector index or learned routing policy must earn adoption through evidence. No new vendor or paid service is assumed.
- Never use generated tests alone as the acceptance authority. A trusted harness owns the expected results. A task with no reliable automated check may be marked for review. It must not silently receive verified status.
- Keep implementation, data migration and release approval separate. This document authorizes no file removal, production migration, provider spending, deployment, account change or V1 archival.

## Evidence to preserve

| Area | Audit observation | How to use it |
|---|---|---|
| Backend | 189 V2 offline tests passed, five skipped, plus one separately run scripted test. Coverage 74.73% against 85%. Evaluation suite 0%, server 50%, coder 46%. | Keep assertions, coverage and skipped-runtime status separate. The first offline run took 103.52 seconds. |
| Quality | 411 Ruff findings and 81 mypy errors in 19 files. Installed Python dependency consistency passed. | Freeze tool versions and compare consistently. A passing installed environment does not prove a fresh install works. |
| Semantics | The pipeline accepted 42 when 55 was required. The saved CSV run lacked its input. A sibling input file disappeared in the current worker. | Retain these as mandatory regression cases. |
| Lifecycle | A cancelled mock job completed after its socket closed and left a workspace. A timed-out fake provider kept working. The API shared four workers. | Test both acknowledgement and actual resource release. |
| Cost | Requested limits of 44 tokens and $0.01 were initialized as 200,000 tokens and $5. Missing usage could read as zero. | Use the small limits as a repeatable failure fixture. No live spend is required. |
| Memory | Two local writers left one record. An injected 1,536-dimensional response failed insertion into the 256-dimensional index. | Test atomicity, recovery and vector compatibility. |
| UI | Both TypeScript checks and production builds passed. Main JS was 521.11 KB minified and 163.48 KB gzipped. Optional Spline and physics chunks were 571.42 and 733.92 KB gzipped. | Compare initial route bytes separately from deferred transfers. Verify interactions in a browser. |
| Repository | 1,241 tracked files, 926 report-related JSON files, 77 identical Python files and 18 identical frontend TS, TSX or CSS files across versions. About 257 MB of virtual environment and 116 MB of frontend dependencies locally. | Preserve useful evidence. Local package caches are a lower priority than runtime behavior. |
| V1 comparison | 155 offline assertions passed, one skipped, one separate scripted test passed, coverage 70.16%. | Use only for comparison. Its code and release process stay outside V2 implementation. |

### Historical benchmark

The audit read all 24 records in `v2/local_test_report/eval_1791864368/`. These are recorded outcomes, with no fresh live provider run. They are unsuitable as the release baseline until independently checked.

| Recorded measure | Correction off | Correction on |
|---|---:|---:|
| Reported completions | 9/12 | 12/12 |
| Mean elapsed | 48.22 s | 79.11 s |
| Median elapsed | 42.85 s | 67.09 s |
| Total elapsed | 578.59 s | 949.30 s |
| Corrections recorded | 0 | 8 |
| Mean recorded steps | 2.75 | 2.75 |

Average time increased about 64.1%. Missing inputs, unresolved subtasks, zero-correction improvements and omitted cost fields prevent attributing the full difference to self-correction. Retain the original figures with that caveat. Do not use the README's dollar estimates as a verified baseline.

### Local memory microbenchmark

| Existing entries | Median load | Median add |
|---:|---:|---:|
| 0 | 0.51 ms | 3.89 ms |
| 100 | 11.16 ms | 4.81 ms |
| 1,000 | 71.58 ms | 26.97 ms |
| 5,000 | 210.38 ms | 126.47 ms |

Synthetic short records, local embeddings, FAISS enabled, five initializations and seven additions per size. No live embedding latency was measured. Repeat these conditions first, then assess longer records, contention and remote storage separately.

## Delivery sequence

| Milestone | Phases | What becomes possible |
|---|---|---|
| A · Trust the result | 00–03 | Isolated task execution, correct inputs, independent checks and truthful failure states |
| B · Bound the work | 04–06 | Cancellable jobs, enforceable budgets, bounded providers and durable memory |
| C · Measure and improve | 07–09 | Reproducible comparisons, adaptive orchestration and a responsive workspace |
| D · Release V2 | 10 | Clean installation, reproducible packaging, tested rollback and operational visibility |
| E · Scale selectively | 11–12 | Parallel scheduling, checkpoint recovery and evidence-based policy experiments |

**Scheduling.** The order below is the recommended implementation sequence. A phase prerequisite applies to its exit gate. Explicit task dependencies allow earlier independent work. Start UI contract work after T07, worker design after T13, billing instrumentation after T24 and quality cleanup after T05. Provider reliability and memory work can proceed independently once their shared prerequisites are stable. Keep schema changes and event-contract changes under one coordinated review each. Do not wait for advanced experiments to release an otherwise verified V2.

**Effort.** Treat each task as a reviewable change. The checklist gives relative scope, affected paths and dependencies. Split language matrices, migration batches, cross-module cleanup and new infrastructure into separate changes for each independent unit. Re-estimate after Phase 00 from actual clean-install and test results. No team capacity, hosting service or delivery deadline was specified.

<a id="phase-index"></a>

## Phase index

| Phase | Tasks | Prerequisite phases |
|---|---|---|
| [00 · Reproduce the baseline safely](#phase-00) | T01–T06 | None |
| [01 · Make every outcome truthful](#phase-01) | T07–T12 | 00 |
| [02 · Isolate execution and preserve task files](#phase-02) | T13–T18 | 00, 01 |
| [03 · Verify task correctness independently](#phase-03) | T19–T23 | 01, 02 |
| [04 · Bound work, cost and cancellation](#phase-04) | T24–T29 | 01, 02, 03 |
| [05 · Control provider latency and reliability](#phase-05) | T30–T33 | 04 |
| [06 · Make memory incremental and durable](#phase-06) | T34–T39 | 02, 03, 04 |
| [07 · Rebuild the evaluation benchmark](#phase-07) | T40–T44 | 03, 04, 05, 06 |
| [08 · Reduce unnecessary model calls](#phase-08) | T45–T49 | 05, 06, 07 |
| [09 · Improve the frontend experience](#phase-09) | T50–T54 | 01, 04, 05 |
| [10 · Harden packaging, quality and release checks](#phase-10) | T55–T61 | 00–09 for release, begin maintenance in 00 |
| [10.5 · Correct audit findings](#phase-105) | R01–R07 | 00–10 |
| [11 · Schedule independent work and resume interrupted runs](#phase-11) | T62–T66 | 08, 10, 10.5 |
| [12 · Learn from verified outcomes](#phase-12) | T67–T70 | 07, 08, 10, 11 for rollout |

The tasks use paths relative to `v2/` unless marked as root. S means localized, M spans a small group of modules and Batch must be split into independent changes. Proposed files and directories are illustrative. The [checklist](todo.md) contains the intermediate checkpoints.

<a id="phase-00"></a>

## Phase 00 · Reproduce the baseline safely

Recreate the audited state on a clean checkout, isolate tests from real data and establish what can be trusted before refactoring.

**Prerequisites** — None

<a id="t01"></a>

### T01 · Freeze the evidence

Record commit, platform, runtime versions, toolchains, suite IDs, test flags, skips and fixture checksums. Mark the 100% and dollar claims as historical and unverified. Keep the 24 raw records unchanged.

**Regression procedure** — Recalculate totals from the preserved 24 records and compare digests against docs/phase00/historical-baseline.json. Keep discrepancies as annotations beside evidence.

**Acceptance test** — Recompute both 12-task summaries offline. Flag the missing CSV, failed subtasks and missing cost fields without altering their recorded values.

**Scope** — S · **Depends on** — None  
**Likely paths** — `README.md`, `local_test_report/eval_1791864368/`, `docs/BENCHMARK_REPORT.md`

<a id="t02"></a>

### T02 · Contain test discovery

Use a temporary home, storage root and workspace for tests. Disable dotenv, outbound calls and real providers by default. Replace the home-directory pytest target with a disposable fixture and reject test paths outside the run.

**Regression procedure** — Inspect backend/tests/conftest.py before adding fixtures. Exercise a temporary profile with synthetic credentials and confirm external calls and outside discovery are blocked.

**Acceptance test** — Run the path tests from a clean temporary profile. Confirm no user-home discovery, remote calls or persistent writes outside the fixture.

**Scope** — M · **Depends on** — None  
**Likely paths** — `backend/tests/conftest.py`, `backend/tests/unit/test_test_run.py`, `backend/tools/test_run.py`

<a id="t03"></a>

### T03 · Shorten timeout tests

Inject short deadlines or a fake clock for cap assertions. Keep a short real child-process timeout test and check exit status and cleanup explicitly.

**Regression procedure** — Keep one real timeout with a short controlled duration. Use a stub for the cap calculation and recheck observed durations against timeout-repetitions.txt.

**Acceptance test** — Compare the slowest ten tests across five runs. The two audited 30-second cases should take under five seconds combined on the reference runner.

**Scope** — S · **Depends on** — T02  
**Likely paths** — `backend/tests/unit/test_code_exec.py`, `backend/tests/unit/test_test_run.py`, `backend/tests/unit/test_router.py`

<a id="t04"></a>

### T04 · Make the installation reproducible

Use Python 3.12 as the baseline. Make pyproject authoritative, declare direct imports such as requests, NumPy, FAISS and OpenTelemetry, and separate UI, execution and development extras. Generate pinned inputs for supported environments. Retain pytest where the execution worker needs it.

**Regression procedure** — Resolve from pyproject.toml and uv.lock in a fresh environment. Check the exported requirements and import each enabled extra separately.

**Acceptance test** — Install in a fresh environment without the existing virtual environment. Run pip check, import each entry point, install frontend dependencies from the lockfile and build.

**Scope** — Batch · **Depends on** — T01  
**Likely paths** — `pyproject.toml`, `requirements.txt`, `uv.lock`, `frontend/package-lock.json`

<a id="t05"></a>

### T05 · Restore repository-level CI

Move workflow discovery to the repository root with explicit v2 and v2/frontend working directories. Correct src and test paths. Replace the ignored test_apis.py dependency with a tracked opt-in test. Publish coverage, lint, types and build results separately.

**Regression procedure** — Inspect the root workflow triggers, working directories and advisory versus blocking jobs. Attach a hosted run ID and clean-checkout result when one exists.

**Acceptance test** — Inspect a clean-checkout workflow run. Pull requests need no secrets. Fail on new regressions, retain the 85% release threshold and report existing debt explicitly.

**Scope** — M · **Depends on** — T02, T04  
**Likely paths** — `root .github/workflows/sentinel-ci.yml`, `.github/workflows/sentinel-ci.yml`, `.pre-commit-config.yaml`

<a id="t06"></a>

### T06 · Capture repeatable performance fixtures

Record mock provider latencies and call counts, workspace size, synthetic memory populations, WebSocket event volume and production chunk sizes. Capture cold and warm samples separately.

**Regression procedure** — Reproduce the same corpus, provider responses, event count and workspace inputs. Save raw observations and verify that no fixture changes user history.

**Acceptance test** — Repeat the same fixture set twice. Save raw observations with environment details and verify that synthetic data is absent from user history.

**Scope** — M · **Depends on** — T01, T02  
**Likely paths** — `backend/tests/performance/`, `backend/tests/e2e/test_merciless_e2e.py`, `frontend/package.json`

**Phase exit** — A fresh contributor can run a credential-free check and see the same known failures. Preserve the original traces and a separate record of discrepancies.

**Rollback** — Keep new checks advisory while capturing the baseline. Disable live jobs and retain the original evidence if tooling behaves differently.

<a id="phase-01"></a>

## Phase 01 · Make every outcome truthful

Define one run result used by the pipeline, legacy runner, UI and reports. Fix error paths before optimizing the happy path.

**Prerequisites** — 00. See individual task dependencies for independent starting points.

<a id="t07"></a>

### T07 · Specify result and event contracts

Define run ID, attempt ID, event sequence, outcome, verification status, reason, artifacts, timing and usage. Distinguish pending, running, waiting, succeeded, failed, cancelled and timed out. Track simulated and legacy provenance separately.

**Regression procedure** — Round-trip the result through normalization, persistence and a report reader. Test a terminal event followed by a conflicting event and inspect socket sequence.

**Acceptance test** — Round-trip sample payloads from both versions. Unknown historical verification stays unknown and duplicate terminal transitions are rejected.

**Scope** — M · **Depends on** — T01  
**Likely paths** — `backend/run_contracts.py`, `backend/orchestrator/base.py`, `frontend/src/types/multiagent.ts`

<a id="t08"></a>

### T08 · Fix coder recovery

Pass the actual attempt number into the coder. Convert empty, truncated or malformed output into structured recoverable errors. Preserve useful diagnostics without echoing sensitive content.

**Regression procedure** — Trace the attempt from the pipeline through coder parsing. Keep diagnostics bounded and verify the exact number of provider calls on exhaustion.

**Acceptance test** — Return an empty response followed by valid code. Observe a counted retry and no NameError. Exhaust the retry cap and verify a clean failure.

**Scope** — S · **Depends on** — T07  
**Likely paths** — `backend/orchestrator/coder.py`, `backend/orchestrator/pipeline.py`, `backend/tests/unit/test_multiagent_pipeline.py`

<a id="t09"></a>

### T09 · Validate planner and critic responses

Validate objects, scores, booleans, roles, filenames and unique task IDs. Use provider structured output where supported with local validation for every provider. Reject empty plans. An unreadable critic response must never imply approval.

**Regression procedure** — Test provider schema support both enabled and disabled. Reject malformed local data in both cases and assert that an invalid verdict never calls the executor.

**Acceptance test** — Test invalid JSON, valid JSON strings, arrays, wrong numeric types, missing tasks, conflicting verdicts and an approved valid response. Check bounded repair then explicit failure.

**Scope** — M · **Depends on** — T07  
**Likely paths** — `backend/orchestrator/orchestrator.py`, `backend/orchestrator/critic.py`, `backend/orchestrator/pipeline.py`, `backend/orchestrator/schemas.py`

<a id="t10"></a>

### T10 · Unify terminal behavior

Propagate explicit status across both execution modes. Remove truthy-output success tests. Preserve failed paths and attempts in history, resolve only required outcomes and distinguish attempts from corrected subtasks.

**Regression procedure** — Compare the terminal payload with the saved record and rendered report for each runner. Retain every failed path even if a later path succeeds.

**Acceptance test** — Reproduce an exhausted provider chain, no action, failed fallback, user cancellation and a successful retry. Assert consistent terminal status in API and reports.

**Scope** — M · **Depends on** — T07, T08, T09  
**Likely paths** — `backend/ai_agent/runner.py`, `backend/server/server.py`, `backend/eval/metrics.py`, `backend/orchestrator/pipeline.py`

<a id="t11"></a>

### T11 · Separate demo mode from live work

Replace automatic simulated success with visible failure and manual retry. Make demos explicit and labelled. Suppress duplicate starts and stale events when leaving the workspace or opening Evaluation Lab.

**Regression procedure** — Use frontend/tests/test_run_lifecycle.py against a local Vite server. Count start messages, switch goals, inject stale events and inspect the explicit demo label.

**Acceptance test** — Disconnect before and after the first event, then reconnect. No demo starts, no task is resubmitted without intent and a failed completion remains failed.

**Scope** — S · **Depends on** — T07, T10  
**Likely paths** — `frontend/src/hooks/useAgentSocket.ts`, `frontend/src/services/agentBridge.ts`, `frontend/src/components/AgentWorkspace.tsx`, `frontend/src/App.tsx`

<a id="t12"></a>

### T12 · Make escalation reachable

Align the threshold with available attempts. Reserve one bounded opportunity to use an answer, and model refusal, expiry and cancellation separately. An evaluation must never wait indefinitely for a human.

**Regression procedure** — Drive the review manager with scripted answers and a short deadline. Verify that late answers cannot resume work or extend the original attempt cap.

**Acceptance test** — Simulate repeated low confidence with default settings, an answer, timeout, dismissal and a late answer. Confirm one escalation, bounded retries and correct terminal states.

**Scope** — S · **Depends on** — T08, T09, T10  
**Likely paths** — `backend/orchestrator/escalation.py`, `backend/orchestrator/pipeline.py`, `frontend/src/components/HumanReviewModal.tsx`

**Phase exit** — A failed provider, invalid response, cancelled job or disconnected browser cannot become a successful run. One terminal event is emitted per run.

**Rollback** — Keep a reader for old results and map ambiguous history to unverified. Never restore automatic simulation or infer success from output text.

<a id="phase-02"></a>

## Phase 02 · Isolate execution and preserve task files

Run generated code and tests in disposable workers with a complete, scoped workspace. Keep public access disabled until isolation and access controls pass.

**Prerequisites** — 00, 01. See individual task dependencies for independent starting points.

### Phase 02 implementation order and example

Start T13 with pure validation and fixture construction. Build T14 staging and T15 worker isolation against the same request format. Integrate both before T16. Route adapters through that boundary in T17 and exercise access policy in T18. Keep disabled runtimes visible. A fake worker can test orchestration while a real worker is unavailable. Leave isolation evidence open until enforcement is observed.

**Current call sites to inspect** — `backend/orchestrator/executor.py` selects RunTestsTool or PolyglotSandboxTool. Inspect direct subprocess calls in `backend/tools/code_exec.py`, `test_run.py` and `polyglot_sandbox.py`. Trace workspace creation, source writes and final file discovery in the pipeline, coder and legacy tools. Check both the API and optional entry points for bypasses. Run the existing unit tests for code execution, file I/O, pytest, polyglot tools and WebSockets before editing.

**Proposed internal manifest example** — Generate IDs and resolve file references on the server. This example describes a fixture after admission. Keep host paths, user identity, worker image and enforcement settings outside client-controlled fields.

```json
{
  "schema_version": 1,
  "run_id": "fixture-run",
  "attempt_id": "fixture-attempt-1",
  "runtime": "python",
  "entry_point": "main.py",
  "sources": ["main.py", "pkg/__init__.py", "pkg/utils.py", "pkg/config.py"],
  "inputs": ["data/values.csv"],
  "test_paths": [],
  "outputs": ["out/stats.txt"]
}
```

Bind each source and input to an immutable byte count and digest before copying. Keep trusted expected values outside the writable job. Use a fresh directory per attempt. Create only approved output parents. Return execution status, exit code when available, bounded streams, truncation flags, reason, elapsed time, cleanup outcome and retained artifact references with byte counts and digests. Map worker failures to the existing run contract at one boundary. Do not add new terminal states without a schema migration.

| Fixture | Stimulus | Evidence required |
|---|---|---|
| Import and CSV | main imports utils, which imports config. Read CSV with header value and rows 2, 3, 5. Write the sum as ASCII digits. | After worker disposal, out/stats.txt contains exactly two bytes, 10. An undeclared debug file stays absent from retained outputs. |
| Retry and concurrency | Attempt one writes 10. Attempt two omits its output. Concurrent run B uses rows 7 and 8. | No stale output in attempt two. B retains 15. Attempt one remains readable to its owner. |
| JSON and text | Filter [1,2,3,4] to even numbers. Separately read input.txt with a nested sibling import. | Decode retained JSON as [2,4]. Compare text bytes with the fixture and check the explicit entry point wins over a newer file. |
| Validation | Omit a declared input, duplicate a logical name, exceed a configured limit by one byte or substitute an escaping link. | Reject before launching. Record a safe reason, zero worker starts and no outside writes. Test the exact limit too. |
| Runtime and cleanup | Trigger a controlled timeout, compiler failure, noisy output, cancellation and unavailable worker. | Bounded logs and a single terminal outcome. Confirm job resources disappear and unavailable isolation never launches locally. |
| Ownership | A starts a job. B tries to observe, answer, cancel and retrieve it. Repeat as A. | Deny B without leaking data. Verify normal owner operations and inspect redacted logs. |

Suggested new test modules under `backend/tests/` include `unit/test_workspace_manifest.py`, `integration/test_worker_staging.py`, `integration/test_worker_limits.py` and `integration/test_run_access.py`. Record enabled, unavailable and untested runtimes separately in `docs/phase02/README.md`. Include worker host, isolation mechanism, enforced limits, actual process cleanup evidence and remaining host-specific gaps.

<a id="t13"></a>

### T13 · Define the workspace manifest

Define approved inputs, generated files, explicit entry point, test paths and output allowlist. Preserve nested paths and relative imports. Validate resolved paths and project size before staging.

**Implementation steps** — Build a pure validator before touching execution. Accept only server-owned run and attempt roots. Normalize logical relative names once, reject absolute, drive, UNC, parent, empty and colliding names, and enforce file count, depth, per-file and aggregate byte limits. Validate entry point and test paths against the declared files. Reject symlinks, junctions and escaping resolution at read and write time. Test case-insensitive collisions and a changed file between validation and staging.

**Acceptance test** — Round-trip a nested project, input.txt, named CSV and output directory. Reject outside paths, links leaving the workspace, ambiguous entry points and oversized input.

**Scope** — S · **Depends on** — T07  
**Likely paths** — `backend/tools/file_io.py`, `backend/tools/base.py`, `proposed backend/execution/workspace.py`

<a id="t14"></a>

### T14 · Replace single-file staging

Stage a complete per-run workspace. Select declared entry points instead of the latest modified file. Copy back declared outputs only, before disposing of the worker. Preserve source versions across corrections.

**Implementation steps** — Snapshot approved inputs and generated sources into a fresh attempt directory. Preserve relative paths and verify copied bytes against the snapshot. Keep immutable source revisions outside the worker. Collect only declared regular outputs after the process stops, recheck limits and containment, then publish atomically under run and attempt IDs. Discard partial outputs on failure and clean staging in a finally block. Test a retry with stale output from attempt one.

**Acceptance test** — Run sibling imports, config → utils → main, CSV → stats.txt and JSON → filtered JSON. Confirm artifacts exist after worker exit and no files leak into another run.

**Scope** — M · **Depends on** — T13  
**Likely paths** — `backend/tools/polyglot_sandbox.py`, `backend/orchestrator/executor.py`, `backend/orchestrator/pipeline.py`

<a id="t15"></a>

### T15 · Introduce an isolated execution service

Separate execution from the credential-bearing API. Use disposable restricted workers with a minimal environment, non-root identity, controlled mounts, no network by default and a separate policy for approved network fixtures. Keep source scanning as an extra check.

**Implementation steps** — Define a narrow request and response boundary, then implement one real Python worker first. Probe isolation features at startup. Use an allowlisted runtime image and fixed argument vectors, a restricted identity, private scratch space and no host credentials or control sockets. Return an explicit unavailable outcome if required enforcement is absent. Compare observed worker identity, mounts and network policy with the requested policy on the actual target host.

**Acceptance test** — Verify worker identity, mounts and environment using synthetic markers. Confirm no provider credentials are passed and unavailable isolation blocks execution.

**Scope** — Batch · **Depends on** — T13  
**Likely paths** — `proposed backend/execution/worker.py`, `proposed worker image definition`, `backend/tools/polyglot_sandbox.py`, `backend/safety/guardrails.py`

<a id="t16"></a>

### T16 · Enforce resource and cleanup limits

Enforce wall time, CPU, memory, process count, output size and disk quotas across compile and run. Replace the unused limit helper with enforced controls. Bound stdout and stderr while reading. Terminate the entire job and clean up on every exit.

**Implementation steps** — Start a monotonic deadline before compilation and carry only its remaining time into execution. Apply job-wide quotas before launch. Stream bounded stdout and stderr concurrently, mark truncation, terminate the job tree and reap it on cancellation or overrun. Preserve the first stop reason. Run cleanup twice and verify no live descendants, leftover mounts or temporary workspaces.

**Acceptance test** — Exercise controlled timeout, noisy output, compiler failure and cancellation fixtures. Record limit reasons, bounded memory use and zero surviving job processes.

**Scope** — M · **Depends on** — T14, T15  
**Likely paths** — `proposed backend/execution/limits.py`, `backend/tools/polyglot_sandbox.py`, `proposed backend/execution/worker.py`

<a id="t17"></a>

### T17 · Route all execution paths through the same policy

Apply the same worker and workspace rules to legacy Python, pytest, polyglot execution, CLI and Gradio. Allow only project-local test paths. Declare supported compiler versions and explicit runtime availability.

**Implementation steps** — Inventory all process creation sites. Replace direct launch in RunPythonTool, RunTestsTool and PolyglotSandboxTool with adapters to the same service. Route Executor, AgentRunner, evaluation, CLI and Gradio through them. Define a capability table per language for compiler, runtime, entry point, version and limits. Exercise missing tools explicitly and verify that a worker outage never triggers a host fallback.

**Acceptance test** — Run pass, failure and timeout fixtures for Python, JavaScript, C, C++, Go and Rust on provisioned workers. Missing runtimes are unavailable, never counted as successful.

**Scope** — Batch · **Depends on** — T15, T16  
**Likely paths** — `backend/tools/code_exec.py`, `backend/tools/test_run.py`, `backend/orchestrator/executor.py`, `backend/scripts/agent_cli.py`, `app.py`

<a id="t18"></a>

### T18 · Protect API and run ownership

Require identity on shared deployments, restrict origins and WebSocket access, scope history and artifacts by owner and authorize human responses. Add per-user quotas, input limits and restricted provider probes. Validate custom goal IDs and use server-generated file identifiers.

**Implementation steps** — Derive the principal from the authenticated connection. Check ownership before enqueue, subscription, read, download, answer and cancellation. Validate request size, origin and quotas before expensive initialization. Use opaque IDs and redact error payloads. Run a two-user HTTP and socket matrix including reconnect, expired credentials, unauthorized review, quota exhaustion and owner success.

**Acceptance test** — Test two synthetic users, denied cross-user reads, rejected excess work and allowed owner access. Verify logs, errors and traces contain no credentials or raw stack traces.

**Scope** — Batch · **Depends on** — T07, T15  
**Likely paths** — `backend/server/server.py`, `proposed backend/server/access.py`, `backend/config.py`, `frontend/src/services/evalApi.ts`

**Phase exit** — A Python import chain and CSV task succeed with their real fixtures. Isolation limits, cleanup and access controls pass for every enabled execution path.

**Rollback** — Disable affected runtimes or return a clear execution-unavailable state. Never fall back to running untrusted code in the API process.

<a id="phase-03"></a>

## Phase 03 · Verify task correctness independently

Separate execution, review and verification. A process that exits normally can still produce the wrong answer.

**Prerequisites** — 01, 02. See individual task dependencies for independent starting points.

<a id="t19"></a>

### T19 · Preserve acceptance requirements

Carry acceptance rules, input filenames and expected outputs from each entry point through the entire run. Define trusted verifier types and keep hidden benchmark tests outside generated code.

**Implementation steps** — Capture a versioned acceptance specification at ingress. Carry a digest through planning, fallback and evaluation. Compare the original requirements before each verification and reject silent omissions.

**Acceptance test** — Send the same goal through WebSocket, evaluation and Gradio. Assert identical requirements arrive at verification. Empty requirements cannot silently become verified.

**Scope** — S · **Depends on** — T07, T13  
**Likely paths** — `backend/server/server.py`, `backend/eval_suite.py`, `app.py`, `backend/orchestrator/pipeline.py`, `frontend/src/hooks/useAgentSocket.ts`

<a id="t20"></a>

### T20 · Implement deterministic checks

Check declared stdout, numeric tolerances, structured outputs, file presence, file contents, imports and trusted tests as applicable. Report each assertion with expected and observed evidence. Treat natural-language-only tasks as requiring review if no reliable check exists.

**Implementation steps** — Implement pure checkers over captured results and declared artifacts. Set explicit comparison modes, tolerances and encoding. Return per-check expected, observed and reason fields. Treat missing evidence and zero collected tests as inconclusive or failed according to the declared requirement.

**Acceptance test** — Test 42 versus 55, correct 55, missing CSV, wrong column, empty output, missing artifact, nonzero exit, zero tests collected and a valid multi-file solution.

**Scope** — M · **Depends on** — T14, T17, T19  
**Likely paths** — `backend/tools/spec_check.py`, `proposed backend/verification/checks.py`, `backend/orchestrator/executor.py`

<a id="t21"></a>

### T21 · Gate the final result and memory

Require an eligible run, required checks and any mandatory review to pass before declaring verified success. Do not store unverified code as solved. Clearly handle intentionally broken intermediate examples and superseded failures.

**Implementation steps** — Centralize the decision before emitting completion, writing solved memory or incrementing benchmark credit. Exercise all combinations of execution failure, verifier failure, unknown and pass. Retain independent execution status for historical readers.

**Acceptance test** — Replay a critic-approved wrong output, a rejected correct output and a deliberately broken then corrected Fibonacci example. Confirm the final evidence and memory provenance.

**Scope** — M · **Depends on** — T10, T20  
**Likely paths** — `backend/orchestrator/pipeline.py`, `backend/ai_agent/self_evaluator.py`, `backend/memory/vector_store.py`, `backend/reporter/logger.py`

<a id="t22"></a>

### T22 · Use check failures for targeted recovery

Distinguish setup errors, missing inputs, invalid model output, logic errors, compilation failures and transient provider failures. Retry the responsible stage with concise evidence. Stop identical ineffective attempts and avoid sleeping after the last attempt.

**Implementation steps** — Map each failed assertion to its responsible stage. Fingerprint the source, inputs and failure to detect loops. Pass only relevant evidence into repair and stop when budget or useful changes are exhausted.

**Acceptance test** — Inject each category. Missing fixtures stop as setup errors, logic errors trigger bounded changes, and repeated identical output escalates or stops.

**Scope** — S · **Depends on** — T12, T21  
**Likely paths** — `backend/orchestrator/retry.py`, `backend/recovery/taxonomy.py`, `backend/orchestrator/coder.py`, `backend/orchestrator/pipeline.py`

<a id="t23"></a>

### T23 · Present evidence to the user

Show execution status, verification result, failed assertion, artifacts and recovery history. Mark legacy records as historical and unverified. Keep one canonical source payload with correct language labels.

**Implementation steps** — Render one canonical result across workspace, evaluation, CLI and HTML. Compare actual output from each reader for the same failed, historical and verified fixtures. Escape user content.

**Acceptance test** — Compare the same successful, failed and historical records in the workspace, Evaluation Lab and exported reports. Each reports the same outcome.

**Scope** — S · **Depends on** — T21, T22  
**Likely paths** — `frontend/src/components/AgentWorkspace.tsx`, `frontend/src/components/EvaluationLab.tsx`, `backend/reporter/viewer_html.py`, `backend/reporter/viewer_cli.py`

**Phase exit** — Print 42 for a 55 requirement fails even with an approving critic. Missing inputs cannot earn credit. Only verified outputs enter solved memory.

**Rollback** — If a verifier is missing or unavailable, mark the task unverified and retain the evidence. Never grant automatic credit.

<a id="phase-04"></a>

## Phase 04 · Bound work, cost and cancellation

Use the same run lifecycle for interactive work and evaluations. Stop abandoned work and account for every provider attempt.

**Prerequisites** — 01, 02, 03. See individual task dependencies for independent starting points.

<a id="t24"></a>

### T24 · Track the full run lifecycle

Start a monotonic clock at admission. Record queue wait, initialization, planning, model discovery, generation, criticism, execution, backoff, escalation, verification and persistence with stable run and attempt IDs. Keep run-local failure and provider counts.

**Implementation steps** — Timestamp admission, queue, planning, each call, compilation, checks, storage and terminal delivery. Use monotonic durations and wall-clock correlation. Avoid double-counting overlapping spans.

**Acceptance test** — Inject fixed delays into planning, execution and failed alternatives. Compare end-to-end duration with an external timer. Concurrent runs must not inherit each other’s counters.

**Scope** — M · **Depends on** — T07, T10  
**Likely paths** — `backend/orchestrator/pipeline.py`, `backend/orchestrator/base.py`, `backend/telemetry/tracing.py`, `backend/db/store.py`

<a id="t25"></a>

### T25 · Apply configured limits before spending

Merge configuration before building the tracker. Replace the ambiguous evaluation budget key with explicit token, cost, attempt and wall-time limits. Reserve spend before each call and reconcile after it. Bound cumulative fallback and repair costs.

**Implementation steps** — Build the effective configuration before tracker creation. Reserve projected usage atomically before each attempt, including repairs and fallback. Reconcile once by call ID. Test concurrent requests near both limits.

**Acceptance test** — Test 44 tokens and $0.01 independently and together, including planning and retry calls. Reject or clamp requests that exceed remaining capacity and handle concurrent reservations atomically.

**Scope** — M · **Depends on** — T24  
**Likely paths** — `backend/orchestrator/cost.py`, `backend/orchestrator/pipeline.py`, `backend/orchestrator/base.py`, `backend/eval_suite.py`

<a id="t26"></a>

### T26 · Make missing usage explicit

Track measured, estimated and unknown usage separately. Record model, provider, pricing version, failed attempts and cached calls. Estimate missing counts conservatively and distinguish known free models from unknown prices.

**Implementation steps** — Represent known, estimated and unavailable usage explicitly. Attach price version and units. Test partial streaming, missing counters and failed attempts without substituting zero.

**Acceptance test** — Simulate absent usage, zero-priced usage, an unknown model, streamed usage and a failed billable request. Confirm cost records reconcile and unknown cost never appears as verified zero.

**Scope** — M · **Depends on** — T25  
**Likely paths** — `backend/llm/contracts.py`, `backend/llm/openai_provider.py`, `backend/orchestrator/cost.py`, `backend/orchestrator/base.py`

<a id="t27"></a>

### T27 · Propagate cancellation end to end

Use a thread-safe cancellation signal and deadline. Remove queued work, interrupt wait states, stop subprocesses, suppress late results and close workspaces in finally paths. Default interactive disconnects to cancellation. Distinguish acknowledged from completed cancellation.

**Implementation steps** — Propagate a run-scoped cancellation signal and deadline to waits, backoff, provider transport and worker handles. Race cancellation against completion. Measure acknowledgement and actual resource release independently.

**Acceptance test** — Cancel while queued, planning, running code, backing off and waiting for a human. Target P95 acknowledgement below one second. Verify no subsequent model call, memory write or success event.

**Scope** — M · **Depends on** — T12, T16, T24  
**Likely paths** — `backend/server/server.py`, `backend/orchestrator/pipeline.py`, `backend/orchestrator/escalation.py`, `backend/ai_agent/runner.py`, `proposed backend/execution/worker.py`

<a id="t28"></a>

### T28 · Bound admission and event queues

Separate interactive slots from batch evaluations. Bound waiting jobs, buffered events, retained logs and per-owner activity. Move blocking initialization off the event loop. Coalesce stream fragments while preserving errors, approvals and terminal events.

**Implementation steps** — Cap admission and per-run buffering. Coalesce only replaceable updates, preserve ordered final output and reserve delivery for review and terminal events. Test a stalled reader alongside healthy clients.

**Acceptance test** — Run slow-client and concurrent-evaluation tests at capacity and above it. Interactive health checks remain responsive, overflow is explicit and retained work stays within configured limits.

**Scope** — M · **Depends on** — T18, T27  
**Likely paths** — `backend/server/server.py`, `backend/orchestrator/base.py`, `proposed backend/server/jobs.py`

<a id="t29"></a>

### T29 · Persist evaluation state safely

Replace shared JSON read-modify-write state with transactional job records, unique IDs, atomic start claims and stale-job recovery. Paginate history and load trace details on demand. Make runtime indexes match the SQL schema.

**Implementation steps** — Replace shared mutable evaluation state with transactional job records and revision checks. Recover interrupted jobs explicitly. Verify simultaneous starts, restart and owner-scoped reads.

**Acceptance test** — Race two starts, restart during evaluation, request multiple history pages and simulate a storage failure. Confirm no duplicate jobs, permanent busy flag, hidden write error or mixed progress.

**Scope** — M · **Depends on** — T24, T28  
**Likely paths** — `backend/server/server.py`, `backend/eval_suite.py`, `backend/db/store.py`, `backend/db/schema.sql`

**Phase exit** — A cancelled run stops scheduling work and releases resources. The configured 44-token and $0.01 fixture is respected. Queue time, planning, retries and verification are visible.

**Rollback** — Pause admissions, drain active work, reduce concurrency and retain final accounting. Disable providers that cannot meet enforced limits.

<a id="phase-05"></a>

## Phase 05 · Control provider latency and reliability

Give discovery, model selection, transport and fallback a common deadline. Limit repeated calls without weakening validation.

**Prerequisites** — 04. See individual task dependencies for independent starting points.

<a id="t30"></a>

### T30 · Reuse configured provider clients

Create a lifecycle-managed registry keyed by provider endpoint and credential scope. Cache clients and catalogs without sharing request state. Skip unconfigured providers. Avoid constructing duplicate resources for the three model tiers.

**Implementation steps** — Key reusable clients by endpoint, credential identity and configuration version. Bound pools and discovery caches. Invalidate on rotation and close on shutdown. Count client creations across repeated calls.

**Acceptance test** — Simulate seven providers across three tiers. Count constructors, catalog calls and open clients. Confirm missing credentials trigger no discovery and shutdown closes clients.

**Scope** — M · **Depends on** — T24, T26  
**Likely paths** — `backend/llm/router.py`, `backend/config.py`, `backend/llm/openai_provider.py`, `backend/server/server.py`

<a id="t31"></a>

### T31 · Enforce one request deadline

Include model discovery in the deadline. Set connect, read and overall bounds including OpenCode discovery and Cohere requests. Coordinate SDK, model and provider retries. Use cancellable transport where available and quarantine late responses with bounded in-flight work otherwise.

**Implementation steps** — Pass remaining time through discovery, SDK requests, retries and fallback. Prevent nested retry multiplication. Inject a slow response and verify no resource remains busy past the cleanup allowance.

**Acceptance test** — Reproduce delayed discovery and the slow-provider test. Verify no hidden retry multiplication, late stream events or post-timeout updates. Account separately for any remote work that cannot be stopped.

**Scope** — M · **Depends on** — T27, T30  
**Likely paths** — `backend/llm/router.py`, `backend/llm/opencode_provider.py`, `backend/llm/cohere_provider.py`, `backend/llm/openai_provider.py`

<a id="t32"></a>

### T32 · Protect provider capacity

Add per-provider concurrency ceilings, rate control, bounded backoff with jitter and circuit breakers. Share health per credential scope, keep selection immutable per request and distinguish quota, credentials and transient errors.

**Implementation steps** — Limit concurrency by provider and tier. Honor retry timing within budget, use bounded jitter and allow a single recovery probe after cooldown. Verify unrelated providers stay usable.

**Acceptance test** — Use a fake clock to test 429, permanent configuration failure, recovery, cooldown and a single trial request. Verify healthy providers still serve traffic.

**Scope** — M · **Depends on** — T25, T31  
**Likely paths** — `backend/llm/router.py`, `backend/config.py`, `proposed backend/llm/health.py`

<a id="t33"></a>

### T33 · Restore streaming and health reporting

Request streaming on supported transports and forward ordered deltas exactly once. Provide explicit non-streaming behavior elsewhere. Distinguish cached catalog readiness from an active, budgeted probe. Expose redacted failure reasons and observed latency.

**Implementation steps** — Attach call IDs to stream fragments. Handle partial failure without concatenating competing answers. Distinguish cached availability from live probes and measure time to first useful content.

**Acceptance test** — Mock chunked text, tool arguments, cancellation, final usage and a non-streaming fallback. Confirm callbacks fire, costs are counted once and passive probes do not generate paid completions.

**Scope** — S · **Depends on** — T30, T31, T32  
**Likely paths** — `backend/llm/openai_provider.py`, `backend/llm/cohere_provider.py`, `backend/llm/router.py`, `backend/server/server.py`

**Phase exit** — A stalled provider cannot consume the entire service. Fallback stays inside the run budget and failed calls remain observable.

**Rollback** — Switch to a fixed known-good provider order with the same timeouts, quotas and cost checks. Retire unhealthy clients cleanly.

<a id="phase-06"></a>

## Phase 06 · Make memory incremental and durable

Use transactional records as the source of truth and keep FAISS as a rebuildable index. Measure local and remote behavior separately.

**Prerequisites** — 02, 03, 04. See individual task dependencies for independent starting points.

<a id="t34"></a>

### T34 · Define memory identity and boundaries

Partition records by owner, project, evaluation and memory kind. Store provenance, verification status, embedder, dimension, version and a unique content identifier. Index common filters and history timestamps.

**Implementation steps** — Define stable IDs, ownership, namespace, provenance and schema versions for memory records. Separate evaluation arms and user history. Verify identical text across owners stays isolated.

**Acceptance test** — Insert identical records under different owners and duplicate records within one scope. Verify isolation, deduplication and indexed lookups.

**Scope** — M · **Depends on** — T18, T21  
**Likely paths** — `backend/db/schema.sql`, `backend/db/store.py`, `backend/memory/vector_store.py`

<a id="t35"></a>

### T35 · Migrate local history without data loss

Back up JSON and SQLite data. Import old records in resumable batches with stable IDs and unverified provenance. Quarantine malformed rows. Store a migration version and retain source files through rollback rehearsal.

**Implementation steps** — Take a read-only inventory, back up data and migrate a copy in resumable batches. Compare counts, IDs and sampled digests. Retry after interruption and restore the copy before any cutover.

**Acceptance test** — Migrate the same fixture twice, interrupt midway and restore from a snapshot. Reconcile total counts, unique IDs, metadata and quarantine counts with the input.

**Scope** — Batch · **Depends on** — T34  
**Likely paths** — `proposed backend/db/migrate_memory.py`, `backend/db/store.py`, `backend/memory/vector_store.py`

<a id="t36"></a>

### T36 · Align embedding formats

Use an explicit 256-dimensional contract for the current FAISS and Turso schema. Request supported dimensions explicitly. Keep local hash vectors and semantic vectors in distinct versioned spaces. Use the correct endpoint and credential for each embedder.

**Implementation steps** — Record model, dimension, normalization and distance metric per index. Validate vectors before insertion and query. Rebuild incompatible indexes separately and switch only after recall checks.

**Acceptance test** — Inject 256- and 1,536-dimensional responses, unavailable embedding APIs and local fallback. Validate shape before mutating state. No partial row, mixed-space search or FAISS assertion is allowed.

**Scope** — S · **Depends on** — T34  
**Likely paths** — `backend/memory/vector_store.py`, `backend/config.py`, `backend/db/schema.sql`

<a id="t37"></a>

### T37 · Replace whole-file writes

Share a managed index per active namespace with bounded eviction. Use transactional inserts, indexed deduplication, persisted vector batches, incremental FAISS updates and periodic snapshots. Eliminate complete JSON rewrites, full matrix copies and per-run embedding loops.

**Implementation steps** — Commit record changes transactionally and update the derived index incrementally. Recover from a crash between commit and indexing. Measure concurrent writes and reopen time at each corpus size.

**Acceptance test** — Reproduce the two-writer case with separate instances and processes. Benchmark 0, 100, 1,000 and 5,000 entries. Target median local insertion below 10 ms at 5,000 with durable writes enabled.

**Scope** — M · **Depends on** — T35, T36  
**Likely paths** — `backend/memory/vector_store.py`, `backend/db/store.py`, `backend/server/server.py`

<a id="t38"></a>

### T38 · Batch and reconcile remote storage

Reuse HTTP connections, batch database operations, place network calls outside locks and avoid fetching all remote memories per run. Define explicit offline behavior, idempotent replay and conflict handling. Record backend health and write failures.

**Implementation steps** — Use an idempotent outbox with bounded batches and retries. Track acknowledgements per record, replay after outage and reconcile duplicates and deletions without blocking local reads.

**Acceptance test** — Use a mock Turso service for disconnect, delayed response, duplicate delivery and recovery. Reconcile remote and local IDs. Confirm local-only entries remain visible after reconnection.

**Scope** — Batch · **Depends on** — T35, T36, T37  
**Likely paths** — `backend/db/turso.py`, `backend/db/store.py`, `backend/memory/vector_store.py`

<a id="t39"></a>

### T39 · Validate recall quality and retention

Embed a query once for compatible searches. Bound selected results and prompt size. Measure relevance on held-out goals. Apply expiry, deletion and retention rules to records, indexes and cached context. Evaluate approximate indexing only if measured search latency warrants it.

**Implementation steps** — Freeze relevance judgments and namespace filters. Compare recall at fixed K, wrong hits, query latency and retained bytes. Verify deletion reaches indexes and caches.

**Acceptance test** — Compare recall against an exact reference. Verify stale, deleted, unrelated and cross-project entries cannot appear. Capture retrieval time, prompt tokens and verified success with recall enabled and disabled.

**Scope** — S · **Depends on** — T37, T38  
**Likely paths** — `backend/memory/vector_store.py`, `backend/orchestrator/coder.py`, `backend/config.py`

**Phase exit** — Two simultaneous writers retain both records. A warm run never re-embeds the entire corpus. Legacy data can be restored from a verified backup.

**Rollback** — Retain the original snapshot and a write journal until reconciliation completes. Disable recall on corruption, dimension mismatch or namespace uncertainty.

<a id="phase-07"></a>

## Phase 07 · Rebuild the evaluation benchmark

Create a trustworthy baseline before introducing orchestration shortcuts. Measure quality and efficiency on identical work.

**Prerequisites** — 03, 04, 05, 06. See individual task dependencies for independent starting points.

<a id="t40"></a>

### T40 · Register the existing suites

Assign stable suite and task versions to the ten default tasks, the historical twelve and the eighteen polyglot tasks. Identify the legacy YAML suite separately. Resolve duplicated polyglot sources. Recover missing fixtures only with explicit provenance.

**Implementation steps** — Inventory task IDs, suite versions, correction modes and original evidence paths. Validate uniqueness and map historical records without rewriting their outcomes.

**Acceptance test** — Compare IDs, specs, inputs, language and expected outputs. Fail validation for duplicate IDs or missing requirements. Label reconstructed suites separately where the original fixture cannot be recovered.

**Scope** — Batch · **Depends on** — T19, T20  
**Likely paths** — `backend/eval_suite.py`, `backend/eval/goals.yaml`, `backend/eval/polyglot_benchmark_suite.json`, `polyglot_benchmark_suite.json`, `proposed backend/eval/registry.py`

<a id="t41"></a>

### T41 · Build trusted task fixtures

Add externally maintained tests per task, in small batches by language. Include CSV statistics, word counts, named JSON input, linked-list operations, deliberate errors, imports, retries and output artifacts. Keep network behavior deterministic offline.

**Implementation steps** — Package inputs and trusted expected outputs separately. Hash each fixture, run a known solution and a deliberately wrong solution, and check that missing setup cannot earn credit.

**Acceptance test** — For every task run one known-good solution and one deliberately wrong solution. Require no false success in the negative set and no setup failure classified as a solved task.

**Scope** — Batch · **Depends on** — T20, T40  
**Likely paths** — `proposed backend/eval/fixtures/`, `proposed backend/eval/verifiers/`, `backend/tests/integration/`

<a id="t42"></a>

### T42 · Make ON and OFF comparable

Define exactly which repair mechanisms differ. Disable corrective replanning and retries in OFF while retaining equivalent validation. Use independent workspaces, memory snapshots and provider state. Randomize or alternate pair order. Keep warm and cold cache experiments separate.

**Implementation steps** — Pair each task across modes with identical model settings, budgets and independent memory. Balance execution order and persist seed and pair ID. Record all excluded pairs.

**Acceptance test** — Run the same pair in both orders using recorded responses. Verify no information transfer, identical fixtures and no uncounted fallback correction in OFF.

**Scope** — M · **Depends on** — T29, T39, T41  
**Likely paths** — `backend/eval_suite.py`, `backend/eval/run_eval.py`, `backend/orchestrator/pipeline.py`

<a id="t43"></a>

### T43 · Report real cost and elapsed time

Retain model IDs, usage provenance, total elapsed time including crashes, stage timings, calls, provider switches, all paths, verification evidence and reasons. Export machine-readable records and readable summaries with denominators.

**Implementation steps** — Derive totals from raw attempt records including setup, fallback and failed jobs. Reconcile per-task totals against suite totals and report missing-price coverage.

**Acceptance test** — Recalculate every summary from raw attempts. A failure after a delay retains that delay. Missing cost is unknown. Verify browser and exported reports agree.

**Scope** — M · **Depends on** — T24, T26, T42  
**Likely paths** — `backend/eval_suite.py`, `backend/eval/metrics.py`, `frontend/src/components/EvaluationLab.tsx`, `proposed docs/BENCHMARK_REPORT.md`

<a id="t44"></a>

### T44 · Establish the comparison baseline

Run fixed offline fixtures, then separately budgeted live trials if authorized. Record repeated paired samples and uncertainty. Add configurable bounded evaluation concurrency after proving run isolation. Keep serial mode as a control.

**Implementation steps** — Freeze benchmark inputs and verifier versions. Publish paired differences, uncertainty and failure categories. Require a new baseline when the harness changes.

**Acceptance test** — Compare serial and bounded execution on the same mock workload. Require identical verified outcomes, no shared-state drift and measured throughput improvement before changing defaults.

**Scope** — Batch · **Depends on** — T33, T43  
**Likely paths** — `backend/eval_suite.py`, `backend/tests/performance/`, `proposed docs/BENCHMARK_REPORT.md`

**Phase exit** — All benchmark tasks have versioned inputs and independent checks. The report can be regenerated from raw records and cannot silently discard setup or verification failures.

**Rollback** — Keep historical report readers and versioned schemas. Withdraw invalid comparisons and rerun from clean fixtures.

<a id="phase-08"></a>

## Phase 08 · Reduce unnecessary model calls

Route simple tasks through a shorter path. Keep verification constant across all strategies and measure quality before promoting faster defaults.

**Prerequisites** — 05, 06, 07. See individual task dependencies for independent starting points.

<a id="t45"></a>

### T45 · Remove redundant execution

Make planner examples match actual behavior. Assign one owner for review and execution. Key deterministic execution records by workspace content, entry point, runtime, input, test policy and command. Permit explicit reruns for nondeterministic or side-effecting tasks.

**Implementation steps** — Identify equivalent deterministic executions by source, inputs, runtime and policy digest. Reuse results only within the valid scope and invalidate when any dependency changes.

**Acceptance test** — Count worker invocations on single-file and multi-step plans. Identical deterministic work runs once. Changed input or a required second execution runs again.

**Scope** — S · **Depends on** — T21, T44  
**Likely paths** — `backend/orchestrator/orchestrator.py`, `backend/orchestrator/pipeline.py`, `backend/orchestrator/executor.py`

<a id="t46"></a>

### T46 · Route by task complexity

Use auditable rules for simple, moderate and complex tasks. Direct eligible simple tasks to generation and independent checks. Use review for uncertainty and full planning for complex dependencies. Escalate when a shortcut fails.

**Implementation steps** — Start with conservative eligibility rules and a fixed fallback. Count planning, review, repair and hidden calls. Compare the simple route with full orchestration on the same verified fixtures.

**Acceptance test** — Replay benchmark buckets with routing disabled and enabled. Record quality, attempts, token cost and latency by bucket. Eligible first-pass simple cases should use one or two model calls.

**Scope** — M · **Depends on** — T25, T44, T45  
**Likely paths** — `backend/orchestrator/orchestrator.py`, `backend/orchestrator/pipeline.py`, `backend/config.py`

<a id="t47"></a>

### T47 · Compress context without losing requirements

Preserve task constraints, acceptance rules, changed files, relevant failure evidence and unresolved decisions. Deduplicate history and RAG text. Summarize older observations within explicit token budgets.

**Implementation steps** — Reserve space for requirements, unresolved failures and current code before summarizing history. Test long contexts with a requirement near the beginning and end.

**Acceptance test** — Compare long-retry fixtures before and after compression. Verify every mandatory constraint survives, measured prompt tokens fall and no verified result regresses.

**Scope** — S · **Depends on** — T39, T46  
**Likely paths** — `backend/orchestrator/coder.py`, `backend/orchestrator/critic.py`, `backend/ai_agent/working_memory.py`

<a id="t48"></a>

### T48 · Cache verified solutions safely

Start with exact reuse for immutable verified artifacts. Include owner, problem, input, runtime, dependency, verifier and policy versions. Treat semantic similarity as a candidate for adaptation. Always run current checks and invalidate stale entries.

**Implementation steps** — Key cache entries by owner, task, inputs, runtime, policy and verifier versions. Revalidate hits and reject stale or cross-owner entries. Measure wrong hits separately.

**Acceptance test** — Exercise exact hit, near miss, expired entry, wrong owner, changed input, changed verifier and concurrent misses. Measure hit rate, saved calls and false hits. Never reuse a failed or unverified solution.

**Scope** — M · **Depends on** — T21, T39, T44, T46  
**Likely paths** — `proposed backend/memory/solution_cache.py`, `backend/orchestrator/pipeline.py`, `backend/memory/vector_store.py`

<a id="t49"></a>

### T49 · Compare safe review schedules

Measure sequential review against overlapping review and isolated execution only for eligible, side-effect-free work. Enforce required pre-execution controls before dispatch. Preserve sequential mode for sensitive tasks.

**Implementation steps** — Compare review schedules on paired risk groups. Preserve mandatory safety and independent checks in every arm. Reject schedules with additional false successes.

**Acceptance test** — Synchronize fake stages to prove overlap when enabled. A failed mandatory review rejects the result and discards tentative outputs. Enable only if the paired measurements justify it.

**Scope** — M · **Depends on** — T15, T21, T45  
**Likely paths** — `backend/orchestrator/pipeline.py`, `backend/orchestrator/critic.py`, `backend/orchestrator/executor.py`

**Phase exit** — Eligible simple fixtures need one or two model calls and pass the same tests. No unchanged deterministic execution is repeated without a declared reason.

**Rollback** — Revert to the validated full pipeline and bypass the cache. Continue enforcing independent checks and budget limits.

<a id="phase-09"></a>

## Phase 09 · Improve the frontend experience

Make the UI responsive under long event streams and reduce initial download cost. This phase can proceed alongside memory and evaluation work.

**Prerequisites** — 01, 04, 05. See individual task dependencies for independent starting points.

<a id="t50"></a>

### T50 · Unify transport configuration

Use one configurable API base and matching WebSocket endpoint. Prefer explicit configuration over hard-coded localhost branches. Support same-origin production and one documented development proxy. Expose cancel and distinguish reconnect from restart.

**Implementation steps** — Resolve HTTP and socket URLs from one validated deployment configuration. Test local, reverse-proxied and secure origins, disconnect and explicit retry without exposing credentials.

**Acceptance test** — Test localhost, configured remote base and a reverse proxy. Verify stale connections cannot append to the next run and changing tabs never reruns the old goal.

**Scope** — M · **Depends on** — T11, T18, T27  
**Likely paths** — `frontend/vite.config.ts`, `frontend/src/hooks/useAgentSocket.ts`, `frontend/src/services/evalApi.ts`, `frontend/src/services/agentBridge.ts`

<a id="t51"></a>

### T51 · Control streaming render cost

Batch fragments on a render cadence. Avoid mutating previous state or reparsing an entire growing buffer. Virtualize long terminal histories, retain bounded graph and log windows, and keep the final report separately.

**Implementation steps** — Batch updates at the UI frame boundary and retain bounded windows. Replay 10,000 numbered fragments and compare final text, event order, render count and memory.

**Acceptance test** — Replay 10,000 ordered fragments and a slow client. Compare render commits and memory. Confirm the final text matches the source exactly, with no lost approvals, errors or terminal event.

**Scope** — M · **Depends on** — T28, T33, T50  
**Likely paths** — `frontend/src/hooks/useAgentSocket.ts`, `frontend/src/components/AgentWorkspace.tsx`, `frontend/src/components/ExecutionGraph.tsx`

<a id="t52"></a>

### T52 · Remove duplicate report payloads

Render source once from structured artifacts with correct language and nested paths. Keep old reports readable. Provide text export as a separate presentation step.

**Implementation steps** — Use one canonical artifact reference and lazy detail loading. Measure serialized payload size and verify the displayed language and downloaded content against the source digest.

**Acceptance test** — Capture Python, Rust and multi-file responses. Assert one code block per file, correct language, smaller payload and no repeated source in the displayed report.

**Scope** — S · **Depends on** — T23, T50  
**Likely paths** — `backend/orchestrator/pipeline.py`, `frontend/src/hooks/useAgentSocket.ts`, `frontend/src/components/AgentWorkspace.tsx`

<a id="t53"></a>

### T53 · Split the initial bundle

Lazy-load workspace and Evaluation Lab separately. Keep Spline deferred and provide a reduced-motion, low-power or failed-load fallback. Correct the page metadata and icon. Permit tasks with no extra input when valid.

**Implementation steps** — Measure initial route requests with a cold cache. Defer optional 3D and physics modules until needed. Test reduced motion, failed downloads and low-power fallback.

**Acceptance test** — Build production assets and measure the entry route including preloads. Target less than 150 KB gzipped initial JS. Check network requests and interactivity with 3D enabled, blocked and disabled.

**Scope** — S · **Depends on** — T06, T11  
**Likely paths** — `frontend/src/App.tsx`, `frontend/src/components/HeroSection.tsx`, `frontend/src/components/GlassIntro.tsx`, `frontend/index.html`

<a id="t54"></a>

### T54 · Test dashboard and Evaluation Lab behavior

Back off idle polling, prevent overlapping status requests and stop on unmount. Surface rejected starts, backend errors and unknown costs. Add reproducible browser flow tests for live, demo, failure, review and cancellation states.

**Implementation steps** — Use deterministic local API and socket fixtures at desktop and narrow widths. Track pending requests, timers and starts across navigation, reconnect, review and cancellation.

**Acceptance test** — Run desktop and narrow-screen tests against a local fake API. Switch screens mid-run and verify no orphan timers, duplicate jobs, hidden errors or unlabeled simulated results.

**Scope** — Batch · **Depends on** — T29, T50, T51  
**Likely paths** — `frontend/src/components/EvaluationLab.tsx`, `frontend/src/components/TelemetryDashboard.tsx`, `frontend/package.json`, `proposed frontend/tests/`

**Phase exit** — Production build succeeds. A complete run displays one report, correct source language, stable event order and clear failure or cancellation. Low-power mode remains usable without 3D assets.

**Rollback** — Disable optional visual effects or revert individual rendering optimizations. Preserve the truthful run status and demo separation.

<a id="phase-10"></a>

## Phase 10 · Harden packaging, quality and release checks

Close quality debt, make clean deployment reproducible and restore the offline test suite as a trustworthy gate.

**Prerequisites** — 00–09 for release, begin maintenance in 00. See individual task dependencies for independent starting points.

<a id="t55"></a>

### T55 · Close lint and typing debt by module

Prioritize undefined names, invalid result shapes, missing imports and incorrect optional values. Address typed provider usage, event schemas and server request types. Separate formatting from behavior changes. Track debt by rule and module.

**Implementation steps** — Group diagnostics by rule and module. Fix one module at a time, run its tests and ratchet budgets only after full comparison. Avoid global suppressions.

**Acceptance test** — Run Ruff and configured strict mypy on each batch. Reach zero outstanding findings in the agreed V2 scope without global ignores, coverage exclusions added to improve scores or V1 modifications.

**Scope** — Batch · **Depends on** — T05, T09, T10  
**Likely paths** — `pyproject.toml`, `.pre-commit-config.yaml`, `backend/ in small module batches`

<a id="t56"></a>

### T56 · Close coverage gaps and stabilize test time

Prioritize eval_suite, WebSocket cancellation, malformed model output, recovery, transport and migrations. Replace the permanently skipped timeout stub. Keep toolchain-specific jobs explicit. Track omitted evaluation helpers separately and gradually bring them into coverage.

**Implementation steps** — Rank uncovered branches by user impact. Exercise timeouts, cancellation and persistence failures first. Compare the same coverage denominator and separate platform skips from passing checks.

**Acceptance test** — Require at least 85% measured backend coverage with no narrowed denominator. Publish skips and require critical-path tests to run. Target median offline duration below 45 seconds on the agreed runner.

**Scope** — Batch · **Depends on** — T03, T05, T23, T33, T43  
**Likely paths** — `backend/tests/unit/`, `backend/tests/integration/`, `backend/tests/e2e/`, `pyproject.toml`

<a id="t57"></a>

### T57 · Build reproducible API and worker images

Build the frontend from its lockfile in a separate stage and copy dist explicitly. Keep toolchains and execution test dependencies in the worker, exclude local secrets, data, caches and development tools from API images. Use a documented PORT policy and non-root runtime.

**Implementation steps** — Build API and worker separately from pinned inputs. Inspect runtime identity, installed tools and secret absence. Run health, isolation and unavailable-runtime tests against built images.

**Acceptance test** — Build from a clean checkout without local dist. Verify health, static assets, secure socket upgrade and execution through the worker. Inspect image contents and size. Check readiness fails cleanly when required services are missing.

**Scope** — Batch · **Depends on** — T04, T15, T17, T50, T53  
**Likely paths** — `Dockerfile`, `.dockerignore`, `render.yaml`, `proposed worker image definition`, `frontend/package-lock.json`

<a id="t58"></a>

### T58 · Repair onboarding and deployment instructions

Track a placeholder-only environment example, retain real secret exclusions, align Python and Node versions, document 8000 for local API development, platform PORT or 7860 for the image and remove stale 9000 assumptions. Explain Gradio versus FastAPI launch paths.

**Implementation steps** — Follow the documented steps from a fresh checkout and empty profile. Capture exact prerequisites, configuration names, expected health response and recovery instructions.

**Acceptance test** — Start from clean checkout instructions, check repository links, verify example availability and ensure no actual environment file is tracked.

**Scope** — S · **Depends on** — T05, T50, T57  
**Likely paths** — `root .gitignore`, `.gitignore`, `.env.example`, `README.md`, `root README.md`

<a id="t59"></a>

### T59 · Separate generated and historical files

Mark the root placeholder as a non-test or replace it with documented entry-point guidance. Inventory report JSON, runtime evaluation state, empty database, duplicate generated diagrams and frontend output. Retain curated reproducible fixtures, back up historical artifacts and document retention before any removal.

**Implementation steps** — Classify tracked files by provenance and regeneration cost. Generate a dry-run inventory with hashes and restore locations. Preserve historical evidence and separate any deletion decision.

**Acceptance test** — Compare tracked files before and after a dry run. A normal run leaves Git clean. Verify restored fixtures still reproduce historical reports. Defer V1 archive or deletion to a separate repository decision.

**Scope** — Batch · **Depends on** — T01, T35, T43  
**Likely paths** — `root main.py`, `root .gitignore`, `.gitignore`, `reports/`, `docs/`

<a id="t60"></a>

### T60 · Enable operational dashboards and alerts

Export bounded telemetry for queue depth, stage latency, first token, active jobs, cancellations, provider health, retries, cost, verification and storage failures. Correlate by trace ID. Define alert owners and response steps. Avoid prompt text and unbounded labels.

**Implementation steps** — Define metric units and bounded labels. Correlate run IDs in restricted traces. Inject queue pressure, spend rejection and storage failure and verify alert delivery in a test sink.

**Acceptance test** — Send synthetic normal and failing runs through a local collector. Trigger each alert family, verify redaction and ensure exporter downtime does not stop execution.

**Scope** — M · **Depends on** — T24, T26, T28, T33, T43  
**Likely paths** — `backend/telemetry/tracing.py`, `backend/server/server.py`, `frontend/src/components/TelemetryDashboard.tsx`, `proposed docs/OPERATIONS.md`

<a id="t61"></a>

### T61 · Rehearse release and recovery

Gate packaging on verified tests and benchmark results. Run a staged smoke test, saturation test and restore rehearsal. Separate opt-in live checks from default offline CI. Record image versions, migrations and rollback compatibility.

**Implementation steps** — Rehearse deployment and rollback on disposable data. Compare prior and restored schema, artifact digests, health, owner access and job drain. Record actual recovery duration.

**Acceptance test** — Simulate a bad worker rollout, storage outage and provider slowdown. Verify rollback, preserved history, no unowned work and acceptable recovery metrics before any public release.

**Scope** — Batch · **Depends on** — T48, T49, T52, T54, T55, T56, T57, T58, T59, T60  
**Likely paths** — `root .github/workflows/sentinel-ci.yml`, `proposed docs/RELEASE.md`, `backend/tests/performance/`

**Phase exit** — A clean build, full supported runtime matrix, quality gates and restore rehearsal pass. Publish an evidence bundle before deployment.

**Rollback** — Keep the last verified application and worker images, dependency locks and compatible data snapshot. Disable a failing feature or roll back both application and worker versions.

<a id="phase-105"></a>

## Phase 10.5 · Correct audit findings

Use v2/docs/phase10-review/README.md as the original reproduction record and v2/docs/phase10.5/README.md for current results. The independent review supersedes the original phase exit claims where they disagree. Each R task supplements existing T tasks without renumbering them. Keep historical traces, preserve V1 and stop before T62.

<a id="r01"></a>

### R01 · Restore worker isolation and explicit entry points

**Related work** — T14–T18, T57

Require isolation and authentication on shared hosts. Mount inputs read-only and use private bounded scratch space for compilation, pytest, execution and declared outputs. Reject ambiguity. Keep local development explicit. Test the actual Linux worker with UID 65534, blocked network, read-only inputs, aggregate storage and CPU controls, cancellation, descendant cleanup and retained artifact contents for all enabled runtimes. Refuse execution on unavailable shared workers. Do not disable isolation to roll back.

<a id="r02"></a>

### R02 · Require evidence for verification

**Related work** — T19–T23

Treat input presence as a prerequisite. Keep unresolved criteria unverified and out of solved memory. Retain the input-only, mixed-language, wrong line count and wrong file regressions. Check both direct verification and terminal reports before changing the verifier.

<a id="r03"></a>

### R03 · Enforce request budgets and deadlines

**Related work** — T25–T27, T31–T33

Budget each provider attempt including switches. Propagate completion caps through real provider adapters. Compare observed usage with reserved limits and preserve unknown billing status. Replay the 44-token, $0.01 and immediate-timeout cases. Confirm partial output from different calls stays separate and an already failed future never consumes the poll deadline.

<a id="r04"></a>

### R04 · Restore benchmark integrity and cancellation

**Related work** — T40–T44

Resolve default tasks through the registry, stage named inputs, hash fixture versions and pair by unique identity. Record unavailable costs separately. Stop admission on cancellation and signal active runs. Rebuild comparable baselines from versioned traces. Keep old results separate and require a known-good and known-bad implementation per fixture before promoting benchmark claims.

<a id="r05"></a>

### R05 · Reduce repeated initialization and execution

**Related work** — T34–T39, T45–T49

Reuse the application memory store with scoped reads and writes, drain its durable outbox in the background and close it on shutdown. Reuse only successful deterministic execution with readable source and unchanged policy. Test concurrent owners, warmed repeated requests, outage recovery, changed inputs and forced retries.

<a id="r06"></a>

### R06 · Minimize initial UI transfers

**Related work** — T50–T54

Keep optional 3D off the default network path. Verify that reduced-motion and narrow-screen users can submit tasks, that call IDs distinguish partial streams and that the production entry and preloaded JS stay under 150 KB gzip.

<a id="r07"></a>

### R07 · Rehearse release from a clean checkout

**Related work** — T05, T55–T61

Run lint, typing, coverage, scripted E2E, browser suites and both image jobs on a clean hosted runner. Record compiler versions, image digests and restore results. Measure one warm-up and five comparable uninstrumented runs with median and range on the reference runner. Keep release and Phase 11 on hold if runtime evidence, spending guarantees or safety checks remain unresolved.

**Exit** — All negative regressions pass, verification and cost claims match raw traces, and container, recovery and performance evidence is attached. Record any untested provider or runtime explicitly.

**Rollback** — Disable optional optimizations independently. Preserve verification, owner checks and isolation. Use a known-good worker digest or return unavailable.

<a id="hosted-acceptance"></a>

### Hosted acceptance

**2026-12-31 decision** - Implementation prepared. Hosted evidence pending. The owner controls push and deployment. Keep release and T62 on hold. The previously recorded offline checks do not qualify a new SHA. Use the repository paths below if reading a workspace mirror.

Read the [hosted runbook](../phase10.5/hosted.md) and [agent prompt](../phase10.5/agent-prompt.md) under v2/docs/phase10.5. The manual .github/workflows/sentinel-hosted.yml runs v2/scripts/hosted_release.py. No local application runs, alternate endpoints or automatic deployment. Record observed data per gate, include failures and keep unknowns explicit.

| Gate | Procedure and required evidence | Maps to |
|---|---|---|
| H01 | Freeze reviewed source and attest both deployed builds. Provision isolated runtime, disposable remote data, accounts, limits, monitoring and rollback. | R01, R03, R07 |
| H02 | Run preflight. Require exact revision, distinct owners, denied anonymous access, safe execution policy, worker readiness and zero backlog. | R01, R02 |
| H03 | Run browser and reference. Review six browser/viewport journeys, lazy resources, no orphan polling and matched compact/full status. Save one warm-up and five timed cycles. | R05, R06 |
| H04 | Run reads then soak. Review raw samples, actual throughput, latency limits, remote database path, RSS, outbox recovery and drain. | R05, R07 |
| H05 | Run live then mixed with separate per-run spending approvals. Verify cancellation, two owners, exact output, artifact bytes, isolation and measured billing. | R01-R03, R05 |
| H06 | Run eval-cancel then baseline with fresh approvals. Validate owner checks and cancellation, recompute the ten-pair benchmark from private traces and review failures. | R03, R04 |
| H07 | Attach clean hosted CI, worker enforcement, restore, independent runtime and billing evidence, reference timing and reviewer sign-off. Check the same revision across artifacts. | R01-R07 |

Stop on a failed or ambiguous stage. Cancel only owned work, verify recovery, record the first failure, and require a new approved candidate for fixes. Preserve the original evidence, record any infrastructure gap and review every R and H task before release.

<a id="phase-11"></a>

## Phase 11 · Schedule independent work and resume interrupted runs

Introduce a dependency graph and recoverable state locally before deciding whether to distribute workers.

**Prerequisites** — 08, 10 and the Phase 10.5 exit review for rollout. See individual task dependencies for independent starting points.

<a id="t62"></a>

### T62 · Model task dependencies

Represent task IDs, prerequisites, declared reads and writes, expected outputs and verification requirements. Treat unknown dependencies as sequential. Validate graph shape before execution.

**Implementation steps** — Model explicit dependencies and declared read/write sets. Reject missing nodes and cycles before scheduling. Preserve a deterministic serial order for comparison.

**Acceptance test** — Test chains, independent branches, shared files, missing nodes and cycles. Reject invalid plans and show accurate dependencies.

**Scope** — S · **Depends on** — T45, T46  
**Likely paths** — `backend/orchestrator/orchestrator.py`, `proposed backend/orchestrator/graph.py`, `frontend/src/components/ExecutionGraph.tsx`

<a id="t63"></a>

### T63 · Execute safe independent branches

Use isolated branch contexts, scoped artifact snapshots, capped parallelism and atomic budget reservations. Serialize conflicting writes and merge only verified outputs in a deterministic order. Cancel dependent work after failure.

**Implementation steps** — Schedule only ready, conflict-free nodes within resource and spend limits. Merge outputs deterministically. Compare serial and parallel artifacts and cancel sibling work on fatal failure.

**Acceptance test** — Compare sequential and parallel fixtures using controlled delays. Assert identical outputs, lower elapsed time for independent branches, no budget overruns and no concurrent conflicting writes.

**Scope** — Batch · **Depends on** — T28, T49, T62  
**Likely paths** — `backend/orchestrator/pipeline.py`, `proposed backend/orchestrator/scheduler.py`, `backend/orchestrator/base.py`, `backend/orchestrator/cost.py`

<a id="t64"></a>

### T64 · Checkpoint durable progress

Persist versioned run state, verified node outputs, workspace references, attempts, remaining budgets, pending approvals and idempotency keys after stable transitions. Redact sensitive data and enforce retention.

**Implementation steps** — Persist versioned state, completed node evidence, input digests and outstanding reservations atomically. Simulate interruption on each side of the commit boundary.

**Acceptance test** — Interrupt writes before and after commit. Reopen each checkpoint and prove the previous or latest complete state remains readable, without half-applied changes.

**Scope** — M · **Depends on** — T29, T35, T62  
**Likely paths** — `backend/db/schema.sql`, `backend/db/store.py`, `proposed backend/orchestrator/checkpoints.py`

<a id="t65"></a>

### T65 · Resume safely after interruption

Restore only compatible and authorized checkpoints. Revalidate artifact digests, policies and remaining limits. Reattach event consumers by sequence. Require explicit resolution of ambiguous external effects.

**Implementation steps** — Validate ownership, schema and content hashes before reuse. Invalidate affected descendants. Reconcile uncertain side effects before replay and test duplicate resume requests.

**Acceptance test** — Restart during generation, after a verified task and during human review. Verify no repeated completed work, double billing in the local ledger, event duplication or reset spending limits.

**Scope** — M · **Depends on** — T27, T63, T64  
**Likely paths** — `backend/server/server.py`, `backend/orchestrator/pipeline.py`, `frontend/src/hooks/useAgentSocket.ts`, `proposed backend/orchestrator/checkpoints.py`

<a id="t66"></a>

### T66 · Evaluate a distributed job queue

Introduce a queue interface with a local implementation. Add a durable shared backend only when measured queue delay or restart requirements justify it. Specify leases, heartbeats, fair scheduling, retries, dead letters and idempotent completion.

**Implementation steps** — Measure local queue saturation and recovery first. Compare a disposable distributed prototype including leases, duplicate delivery, operational cost and failure recovery. Keep local scheduling if benefits are inconclusive.

**Acceptance test** — Compare local and distributed operation under the same load. Simulate duplicate delivery and worker loss. Require one terminal record per job and a measured service benefit before promotion.

**Scope** — Batch · **Depends on** — T61, T65  
**Likely paths** — `proposed backend/server/queue.py`, `proposed backend/execution/consumer.py`, `backend/server/server.py`, `proposed docs/OPERATIONS.md`

**Phase exit** — Independent tasks overlap within quotas. Conflicting edits serialize. A recovered run reuses verified work and never silently repeats uncertain side effects.

**Rollback** — Keep the sequential scheduler and local queue available. Freeze incompatible checkpoints for explicit recovery and drain workers before switching.

<a id="phase-12"></a>

## Phase 12 · Learn from verified outcomes

Use observed quality, latency and spend to propose routing and recovery choices. Keep all safety policies independent of learned behavior.

**Prerequisites** — 07, 08, 10, 11 for rollout. See individual task dependencies for independent starting points.

<a id="t67"></a>

### T67 · Build a trustworthy decision dataset

Record task category, provider and model version, failure type, action, actual latency, cost provenance and independently verified outcome. Split by project and time to prevent leakage. Exclude demos, ambiguous history and unverified positive labels.

**Implementation steps** — Include only eligible, consented, verified records. Split by time and task family before tuning. Track provenance and deletion through all derived datasets.

**Acceptance test** — Audit a stratified sample against raw traces. Confirm evaluation tasks cannot enter their own training or tuning set, and deletion propagates to derived records.

**Scope** — S · **Depends on** — T39, T43, T60  
**Likely paths** — `backend/db/schema.sql`, `backend/telemetry/tracing.py`, `proposed backend/eval/policy_data.py`

<a id="t68"></a>

### T68 · Rank eligible models from history

Filter by policy, capabilities, context, health and budget. Rank remaining providers using verified success, latency and cost by task category. Use a minimum sample rule, stale-data expiry and deterministic cold start. Record choice reasons.

**Implementation steps** — Apply eligibility and budget rules before ranking. Replay in shadow mode with no new provider calls. Log the fixed choice, candidate choice and reason for fallback.

**Acceptance test** — Replay held-out runs in shadow mode. Evaluate rare tasks, model changes and a degraded provider. Confirm no disallowed model can be selected and no extra live calls occur during shadow evaluation.

**Scope** — S · **Depends on** — T32, T46, T67  
**Likely paths** — `backend/llm/router.py`, `proposed backend/llm/selection.py`, `backend/config.py`

<a id="t69"></a>

### T69 · Learn which recovery strategy works

Measure conditional recovery success and added cost for bounded actions such as targeted repair, replanning, retry, model change or human review. Preserve hard limits and immutable safety rules. Prefer simple statistics until there is enough evidence for richer models.

**Implementation steps** — Compare strategies within failure categories on held-out data. Include unsuccessful retries and incremental cost. Retain deterministic defaults for sparse or shifted samples.

**Acceptance test** — Use held-out failure traces and controlled injections. Compare verified recovery rate and incremental cost against fixed rules. Sparse data must fall back to defaults.

**Scope** — S · **Depends on** — T22, T67  
**Likely paths** — `backend/orchestrator/retry.py`, `backend/recovery/strategies.py`, `proposed backend/eval/recovery_policy.py`

<a id="t70"></a>

### T70 · Promote policies gradually

Version policies, replay them offline, shadow eligible decisions, then limit initial use to a small approved cohort. Record quality and spend by category. Revert automatically on safety, correctness or budget failures.

**Implementation steps** — Version each policy and its baseline. Define stop thresholds before rollout, rehearse immediate rollback and compare paired quality, cost and latency with uncertainty. Keep the baseline when evidence is insufficient.

**Acceptance test** — Run a rollback drill and publish a paired scorecard with uncertainty. If the benefit is inconclusive, retain the fixed policy and document the result.

**Scope** — Batch · **Depends on** — T61, T66, T68, T69  
**Likely paths** — `backend/config.py`, `backend/telemetry/tracing.py`, `proposed docs/OPERATIONS.md`, `proposed docs/BENCHMARK_REPORT.md`

**Phase exit** — Held-out comparisons show a measurable improvement at equivalent quality. Every decision is explainable, versioned and reversible.

**Rollback** — Switch back to the fixed routing and recovery table. Preserve decision logs and disable online adaptation until the regression is understood.

<a id="verification"></a>

## Verification and release policy

### Measurement protocol

1. Save the commit, OS, hardware class, Python and Node versions, dependency locks, enabled toolchains, model identifiers, pricing version, fixture manifest and cache state with each run. Separate offline simulations, live validation and load tests. Live provider, remote Turso and deployment checks remain future work.
2. Run a warm-up and at least five comparable local repetitions for headline performance numbers. Report sample count, median and variation. Use larger samples for tail latency. For small live suites publish task-level differences and uncertainty. Do not represent a 12-task run as a service-level guarantee.
3. Change one performance factor at a time. Keep the verifier, inputs and budget fixed. Run both cold and warm memory tests. Pair OFF and ON by task and model configuration, balance order, and keep attempts from one side out of the other side's memory.
4. Test normal load, a slow consumer, unavailable provider, database outage, interrupted worker and workload above capacity. Track queued, admitted, rejected and completed work separately. Record peak memory, open connections, child processes and temporary directories after drain.
5. For changes intended to improve performance, promote only when the benefit exceeds measured run-to-run variation and required outputs remain correct. Keep a change log of successful and inconclusive experiments. Mandatory correctness and safety repairs take priority over speed.

### Metrics and decisions

| Measure | Definition or proposed gate |
|---|---|
| Verified success | Independently passed tasks divided by assigned tasks. Publish setup errors, missing evidence and human-reviewed outcomes separately. |
| First-pass success | Verified before repair divided by assigned tasks. Include planning and any hidden model fallbacks in the call count. |
| Recovery success | Initially failed, eligible tasks that subsequently pass divided by eligible initial failures. Record exclusions and costs explicitly. |
| False success | Count independently wrong tasks marked successful. Require zero on the maintained negative regression set. |
| Cost and tokens per verified solution | Include failed attempts and overhead in the numerator. Divide by verified completions. Report unavailable when the denominator is zero. Label missing or estimated usage and report coverage of cost data. |
| Timing | End-to-end median and P95, queue wait, time to first useful event, planning, verification and cancellation-to-stop. Target P95 cancellation acknowledgement below one second. Require evidence that resource release follows. |
| Provider performance | Attempts, failures, switches, timeout rate, model discovery time and late responses by provider and tier. |
| Memory value | Relevant retrievals, cache hit rate, latency, wrong hits and change in verified success compared with recall disabled. Target median durable local add below 10 ms at 5,000 entries. |
| Simplicity | Target one or two calls for eligible simple solutions versus four observed. Avoid repeated deterministic execution. A reduction of 50–75% in calls for eligible cases is a hypothesis, not a promised latency saving. |
| UI and CI | Target initial JavaScript below 150 KB gzip, offline median below 45 seconds on the reference runner, coverage at least 85%, and no unhandled malformed-response fixtures. |

These proposed targets guide decisions. Revisit hardware-dependent thresholds after the first reproducible baseline. A faster failure, missing validation or suppressed test is never a performance improvement.

### Verification commands

Run from `v2/` in the isolated test profile created by T02. Use the pinned environment after T04. Record command status and coverage separately. Use Python 3.12 with `uv sync --locked --all-extras --python 3.12` in a fresh V2 environment. Activate it before running Python commands. Run the assertion suite without coverage first when diagnosing failures. Preserve the release threshold when measuring coverage.

| Purpose | Command or inspection |
|---|---|
| Phase 01 compatibility | `python -m pytest backend/tests/unit/test_phase01.py backend/tests/unit/test_phase01_server.py` |
| Lint regression gate | `python backend/scripts/check_lint_budget.py` |
| Backend dependencies | `python -m pip check` plus fresh environment import checks |
| Focused regression | `python -m pytest backend/tests/unit/test_multiagent_pipeline.py -q` and the specific tests named by each change |
| Offline suite | `python -m pytest backend/tests --ignore=backend/tests/e2e/test_real_providers.py --durations=10 --cov=backend --cov-report=term-missing --cov-fail-under=85` |
| Scripted E2E | Set `HEVA_E2E=1` only for `python -m pytest backend/tests/e2e/test_e2e_runner.py -q` in a credential-free environment. Keep actual provider tests out of this invocation. |
| Static checks | `ruff check --no-cache backend` and `python -m mypy` using the checked-in configuration |
| Frontend | In `v2/frontend/`, run `npm ci` and `npm run build`. For the Edge harness, start `npm run dev -- --host 127.0.0.1 --port 5175` and run `uv run --no-project --with playwright python tests/test_run_lifecycle.py` in a second frontend shell. Stop the test server afterward. |
| Worker and release | Use the Phase 10 clean build and approved staging environment. Verify each supported runtime, unavailable-runtime behavior, UI, health, socket flow, memory migration, backup recovery and rollback. |

### Review and rollback

- Each task needs a focused passing test, the relevant negative case, an explicit compatibility decision and a short evidence record. Add a failing regression before a bug fix. Keep refactors and behavior changes reviewable separately.
- At each checkpoint rerun impacted tests and a representative task from request to terminal result. At a phase boundary run the complete applicable offline suite and production build. Collect lint, type, coverage and performance deltas. Track every exception with an owner and revisit date.
- Rehearse schema migration on a copy. Compare source and destination counts, verify sampled content and restore a backup. Keep previous readers until verification completes. Never erase old evaluation evidence during migration.
- Release in order from an offline fixture run through private staging to limited deployment. Stop promotion on false success, exposure of a private record, uncontrolled execution, budget violations, orphaned jobs or unrecoverable storage discrepancies. Use the phase-specific rollback action.
- Keep model routing, cache use, scheduling and learned policies independently switchable. Isolation, ownership, verification and hard spending controls remain mandatory. Review the evidence with the project owner before public deployment, material infrastructure spending or irreversible cleanup.

## Audit coverage map

| Finding or recommendation | Task IDs |
|---|---|
| Baseline, test scope, slow tests, coverage, lint and type debt | T01–T06, T55–T56 |
| False success, malformed responses, legacy behavior, escalation | T07–T12, T19–T23 |
| Single-file sandbox, missing artifacts, native tools, access and limits | T13–T18 |
| Budget override, usage gaps, omitted timing, cancellation, event pressure and shared evaluation state | T24–T29 |
| Duplicate clients, discovery, stacked timeouts, rate limits, health probes and streaming | T30–T33 |
| Lost writes, vector mismatch, persistence cost, recall and remote storage | T34–T39 |
| Benchmark integrity, isolated comparisons, raw metrics and batch throughput | T40–T44 |
| Duplicate execution, call reduction, context compression, solution reuse and review scheduling | T45–T49 |
| Demo fallback, frontend size, graph and terminal growth, repeated output and connectivity | T11, T50–T54 |
| Dependencies, CI discovery, packaging, documentation, artifacts and V1 preservation | T04–T05, T55–T61 |
| DAG scheduling, checkpoint resume, distributed queue and observability | T60–T66 |
| Model selection, targeted recovery learning, quality and cost optimization | T67–T70 |

## Remaining decisions

The plan assumes V2 remains the product line, Python 3.12 remains the reference runtime, and shared deployments require an authenticated owner. Before provisioning infrastructure, choose the target worker host, identity system, live benchmark spend ceiling, retention period and expected concurrency. Until then, use synthetic identities, disposable local fixtures and offline providers. Confirm V1 archival separately. No architectural decision requires deleting V1.

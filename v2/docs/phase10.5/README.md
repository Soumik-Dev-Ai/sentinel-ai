# Phase 10.5 corrective review

**Disposition — keep Phase 11 and release on hold.** The corrective changes are in the working tree. The Linux worker, remote integrations and reference-runner timing gates still need evidence. No hosted workflow, paid provider call, production migration or deployment was performed.

See the [implementation plan](../roadmap/plan.md#phase-105), [checklist](../roadmap/todo.md#phase-105) and [original findings](../phase10-review/README.md). The original audit and earlier phase reports remain historical records.

## 2026-12-31 hosted release preparation

See the [hosted plan](hosted.md), [copyable prompt](agent-prompt.md), [runner](../../scripts/hosted_release.py) and [workflow](../../../.github/workflows/sentinel-hosted.yml). H01-H07 are pending. The owner will push and publish separately. No application, load, provider or Playwright runs were performed for this revision. Only static checks were run. Previous test counts and benchmarks below are historical.

The new candidate adds deployment revision checks, authenticated policy and worker readiness, queue occupancy, browser subprotocol authentication, shared model pins and price guards, compact evaluation polling, separate stream identities, queued cancellation cleanup, private artifact handles and canonical persisted outcomes. Existing shared clients must migrate off query tokens. Provider and deployment requirements are in H01. No speedup or verified spend is claimed until measured.

## Findings and changes

| ID | Change | Evidence and remaining work |
|---|---|---|
| R01 | Removed modification-time selection. Shared deployment requires authentication and isolation. Docker and Render select shared settings. The worker now runs a command-neutral image, compiles and executes in one job, mounts inputs read-only, and sends only declared artifacts back from bounded tmpfs. CPU, PID, memory, deadline and scratch limits apply. | Local manifest, protocol, malformed frame, cancellation and access tests exercise the Python paths. The Docker Desktop Linux pipe was unavailable. Real UID, filesystem permissions, worker cancellation, resource limits and native runtimes need the Linux job. A deployment without an isolated worker must return unavailable. A trusted local subprocess still cannot provide container guarantees. |
| R02 | Input presence alone cannot verify a solution. Inconclusive requirements with a passing check remain unverified. The final gate also checks the review flag. | Regression cases cover input-only and mixed requirements. A nonempty incorrect file and 30 instead of 3 fail the revised benchmark rules. |
| R03 | Reserve per router attempt, clamp output by token and price limits, send the cap to OpenAI-compatible and Cohere transports, detect reported overages, separate streamed attempts and distinguish completed timeout errors from polling. | Scripted tests cover the 44-token and $0.01 cases and immediate fallback. Prompt counts are estimates. Dynamic model selection, unpriced models, failed transports and providers that ignore caps prevent a guarantee of actual billed cost. A reported overrun fails the attempt after usage has occurred. Require reviewed prices and provider-side hard spend limits before paid operation. |
| R04 | Registry-backed default tasks use revised versioned fixtures, exact outputs and independent arithmetic assertions. Pairing uses pair IDs and compatible fixture/config digests. Missing costs are excluded from cost deltas. Evaluation scheduling admits only available slots and propagates cancellation. | The matrix substitutes scripted output for generation. It is a verifier test, not a model performance result. Default tasks 3, 6 and 8 use deterministic local files. Historical traces are preserved. Establish a new paired baseline before comparing strategies. The cancellation endpoint is process-local and requires the job owner or an administrator. |
| R05 | Interactive requests reuse a managed store and drain its durable outbox in a background thread. Cache lookup bypasses hashing for disabled or forced runs, skips unreadable inputs and excludes failed executions. Policy settings participate in the key. | Scoped local reads, blocked remote simulation and performance samples below. Standalone stores require explicit outbox flushing. Production Turso latency, multi-process behavior and live routing benefits remain unmeasured. |
| R06 | Users opt into the large optional scene. Fragments carry call IDs and code assembly resets across calls. | Both headless Edge harnesses passed. The build measured 65,285 bytes for gzipped entry and preload JavaScript. The 10,000-fragment case rendered 34 rows. Vite still warns about the large deferred Spline chunk. |
| R07 | The root workflow now builds both images, checks API health, runs the worker matrix and both browser harnesses, and includes a manually triggered repeated timing job. The placeholder environment template is eligible for Git. Rust and pytest versions are explicit. | Hosted CI and clean checkout remain unverified. Base image tags and distribution package versions still need immutable release pins. No deployment or public execution approval is implied. |

## Local verification

**Final full run** — 317 passed, 5 skipped in 168.48s (0:02:48). Required test coverage of 85.0% reached. Total coverage: 85.61% Four GCC cases were skipped and the scripted case passed separately. See [test output](backend-summary.txt) and [coverage totals](coverage-summary.json). The 20-example benchmark matrix passed, including the aggregate report assertions.

Windows, Python 3.12, existing locked .phase00-clean environment. Tests excluded live providers. Ruff, lint budget, strict mypy (75 files), TypeScript/Vite and both Edge harnesses passed. The separate scripted E2E passed in 5.69 s. The configured coverage scope excludes scripts and backend/eval. The Windows FAISS import emitted its existing 0xc0000008 diagnostic and the test processes continued.

An earlier instrumented run missed the coverage threshold at 84.99% and exceeded a cancellation timing assertion. Focused tests then passed with the original threshold. The following full run passed 315 tests with five skips and 85.65% coverage before the final arithmetic fixture and cancellation endpoint checks. Run counts overlap.

## Memory measurements

One warm-up and five trials per method on 100 disposable records, with a shared scripted router and two owner-filtered counts. Median pipeline initialization plus scoped counts fell from **44.872 ms to 5.187 ms**. The ranges were 36.299–96.912 ms and 3.759–8.651 ms. A local add completed in 7.562 ms while a simulated remote batch was held open. These timings measure this local operation only. The closed-loop comparison excludes model latency, worker execution and initial cold loading. See [raw samples](memory-samples.json) and the [procedure](memory-procedure.md).

## Historical reproduction and rollback

For historical context only, use the hosted plan for new acceptance. From V2 with the locked environment active, run the commands below. The final command requires the locally built worker image and a working Docker engine.

```powershell
python -m ruff check backend
python backend/scripts/check_lint_budget.py
python -m mypy backend
python -m pytest backend/tests --ignore=backend/tests/e2e/test_real_providers.py --cov=backend --cov-report=json --tb=short -rs --durations=6
python -m backend.scripts.check_worker_image
```

From frontend, run the production build and start Vite on loopback port 5175. Run tests/test_run_lifecycle.py and tests/test_phase09_ui.py using Playwright with Edge. Hosted Linux uses Chromium. For actual image verification use the images job from the root workflow. Keep the offline timing job separate from coverage and compare the same runner and fixtures.

On failure, disable optional reuse and review experiments. Keep the verified-result gate, scoped access and isolation in place. Roll back only to a previously tested image digest. If none exists, return unavailable. Keep existing records and recover from a verified backup according to the release runbook.

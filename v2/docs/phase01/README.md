# Phase 01 — Truthful outcomes

All six tasks T07–T12 are implemented in V2. Phase 02 has not started. V1 has no working-tree diff. Existing Phase 00 changes remain in the working tree; nothing was committed or pushed.

## Delivered

| Task | Implementation and evidence |
| --- | --- |
| T07 | Versioned result and event models define run/attempt identity, sequence, outcome, verification, reason, artifacts, timing and usage. Lifecycle rejects terminal transitions after completion. Legacy records retain unverified verification and legacy provenance. JSON round trips cover results and events. |
| T08 | Coder receives the actual attempt number. Empty/malformed responses consume bounded attempts and finish with an explicit failure when exhausted. Empty output followed by valid code succeeds on attempt two. |
| T09 | Planner paths and tasks validate required shape, nonempty steps, roles, safe relative filenames and unique IDs. Critic validates score types/ranges, booleans and consistent verdicts. One planner repair is allowed; invalid plans fail. Invalid critics cannot authorize execution. Schema-capable routing receives schemas; Cohere opts out and still receives local validation. |
| T10 | Legacy runner, pipeline, WebSocket and evaluation/reporting use explicit outcomes. Provider exhaustion, no action, cancellation and failed fallback cannot report success from nonempty output. All attempted paths and attempts are retained separately from corrected-subtask counts. WebSocket output serializes event sequence and suppresses events after a terminal outcome. |
| T11 | Connection loss shows an error with explicit retry. Simulation is an intentional, labelled demo. StrictMode duplicate starts and stale events are suppressed. Leaving the run screen or opening Evaluation Lab cancels the socket run. Browser tests cover disconnect before/after events, manual retry, stale success and duplicate completion. |
| T12 | Default escalation occurs after two low-confidence failures, leaving the third bounded attempt for the answer. Each subtask gets at most one review per run. Answer, refusal, expiration and cancellation have separate states; late answers are rejected. Unattended/evaluation runs disable human review. |

## Verification

- Full credential-free backend suite: **226 passed, 6 skipped**, one warning, **49.65 seconds**. Includes the performance fixtures. `offline-suite.txt` retains raw results.
- Final Phase 01 focused suite: **33 passed in 2.77 seconds**, including three supplementary event/report round-trip cases added after the full run. All application changes were included in the full run.
- Opt-in scripted legacy E2E: **1 passed in 0.72 seconds** with `HEVA_E2E=1`; no live provider calls.
- Coverage: **78.28%**, up from Phase 00's 74.70%. The unchanged **85% release gate fails**, so the coverage command exits unsuccessfully despite all assertions passing.
- Ruff regression gate: **passed**, no per-rule regressions. Existing lint debt remains.
- Strict mypy: **81 errors in 16 files**, versus Phase 00's 81 errors in 18 files. This is a debt report, not a clean type check.
- Frontend TypeScript/Vite production build: **passed**. Main JS: **519.51 KB / 163.15 KB gzip**. Existing large-chunk warnings remain.
- Headless Edge browser checks: **passed**. Reproducible harness: `frontend/tests/test_run_lifecycle.py`; observed outcomes saved in `browser-results.json`.
- `git diff --check`: passed (only a requirements.txt line-ending notice). V1 diff: empty.

Existing E2E mocks were updated to supply the required critic fields. The malformed-planner case now asserts explicit failure instead of acceptance of an invented fallback plan; the truncated-plan case supplies the bounded repair response. These changes match the new contracts.

## Limits and follow-up

Successful execution remains **unverified** until independent correctness checks arrive in Phase 03. Cancellation prevents later successful completion and stops work at stage boundaries; immediate interruption of an in-flight provider call or child process belongs to Phase 04. This phase does not add the Phase 02 execution isolation layer.

Live provider/schema interoperability and hosted CI were not exercised. Offline mocks establish local validation and routing behavior only. The existing Windows FAISS exception diagnostic and unawaited embedding-coroutine warning are preserved in the raw test output; the test process continued and completed. The six skips remain visible. Existing dependency advisories and large frontend bundles are not resolved by this phase. The full suite time is an observation from one instrumented run, not a performance claim.

## Reproduce

From V2, use the locked `.phase00-clean/Scripts/python.exe` environment or `uv sync --locked --all-extras --python 3.12`:

```powershell
python -m pytest backend/tests --ignore=backend/tests/e2e/test_real_providers.py --cov=backend --cov-report=json --durations=10
python -m pytest backend/tests/unit/test_phase01.py backend/tests/unit/test_phase01_server.py
python backend/scripts/check_lint_budget.py
python -m mypy
$env:HEVA_E2E='1'
python -m pytest backend/tests/e2e/test_e2e_runner.py
```

From frontend, run `npm run build`. For browser checks, start `npm run dev -- --host 127.0.0.1 --port 5175`, then run `uv run --no-project --with playwright python tests/test_run_lifecycle.py` with Microsoft Edge installed. The harness supplies a fake WebSocket; no backend/model is required.

Rollback should be limited to reviewed Phase 01 changes, retaining Phase 00 work and historical data. Keep the legacy-result reader. Do not restore automatic demo fallback or truthy-output success inference.

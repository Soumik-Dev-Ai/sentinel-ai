# Sentinel AI V2 implementation checklist

Read the [Phase 10.5 handoff](plan.md#phase-105). Phases 00–10 have historical local implementation records. Open items below supersede earlier completion claims. Keep Phase 11 on hold until the remaining acceptance evidence is reviewed. See v2/docs/phase10.5/README.md.

- [ ] **T05 hosted verification** — Attach a clean-checkout CI run and inspect job results when available. Local tests alone cannot establish this.
- [ ] **Release readiness** — Track coverage, typing, lint, advisories and supported runtime evidence through Phase 10.

**Scope** — S indicates a localized change, M a change crossing a small set of modules, and Batch a series to split by module, runtime or backend. Each checkpoint includes focused tests, a representative user flow and an evidence review. See the plan for release criteria.


## [Phase 00 · Reproduce the baseline safely](plan.md#phase-00)

- [x] [**T01 · Freeze the evidence**](plan.md#t01) (S) — No dependencies  
  Recompute both 12-task summaries offline. Flag the missing CSV, failed subtasks and missing cost fields without altering their recorded values.
- [x] [**T02 · Contain test discovery**](plan.md#t02) (M) — No dependencies  
  Run the path tests from a clean temporary profile. Confirm no user-home discovery, remote calls or persistent writes outside the fixture.
- [x] [**T03 · Shorten timeout tests**](plan.md#t03) (S) — After T02  
  Compare the slowest ten tests across five runs. The two audited 30-second cases should take under five seconds combined on the reference runner.
- [x] **Checkpoint after T03** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T04 · Make the installation reproducible**](plan.md#t04) (Batch) — After T01  
  Install in a fresh environment without the existing virtual environment. Run pip check, import each entry point, install frontend dependencies from the lockfile and build.
- [x] [**T05 · Restore repository-level CI**](plan.md#t05) (M) — After T02, T04  
  Workflow implemented. Hosted check tracked above. Pull requests need no secrets. Fail on new regressions, retain the 85% release threshold and report existing debt explicitly.
- [x] [**T06 · Capture repeatable performance fixtures**](plan.md#t06) (M) — After T01, T02  
  Repeat the same fixture set twice. Save raw observations with environment details and verify that synthetic data is absent from user history.
- [x] **Phase 00 exit** — A fresh contributor can run a credential-free check and see the same known failures. Preserve the original traces and a separate record of discrepancies.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 01 · Make every outcome truthful](plan.md#phase-01)

- [x] [**T07 · Specify result and event contracts**](plan.md#t07) (M) — After T01  
  Round-trip sample payloads from both versions. Unknown historical verification stays unknown and duplicate terminal transitions are rejected.
- [x] [**T08 · Fix coder recovery**](plan.md#t08) (S) — After T07  
  Return an empty response followed by valid code. Observe a counted retry and no NameError. Exhaust the retry cap and verify a clean failure.
- [x] [**T09 · Validate planner and critic responses**](plan.md#t09) (M) — After T07  
  Test invalid JSON, valid JSON strings, arrays, wrong numeric types, missing tasks, conflicting verdicts and an approved valid response. Check bounded repair then explicit failure.
- [x] **Checkpoint after T09** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T10 · Unify terminal behavior**](plan.md#t10) (M) — After T07, T08, T09  
  Reproduce an exhausted provider chain, no action, failed fallback, user cancellation and a successful retry. Assert consistent terminal status in API and reports.
- [x] [**T11 · Separate demo mode from live work**](plan.md#t11) (S) — After T07, T10  
  Disconnect before and after the first event, then reconnect. No demo starts, no task is resubmitted without intent and a failed completion remains failed.
- [x] [**T12 · Make escalation reachable**](plan.md#t12) (S) — After T08, T09, T10  
  Simulate repeated low confidence with default settings, an answer, timeout, dismissal and a late answer. Confirm one escalation, bounded retries and correct terminal states.
- [x] **Phase 01 exit** — A failed provider, invalid response, cancelled job or disconnected browser cannot become a successful run. One terminal event is emitted per run.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 02 · Isolate execution and preserve task files](plan.md#phase-02)

- [x] [**T13 · Define the workspace manifest**](plan.md#t13) (S) — After T07  
  Round-trip a nested project, input.txt, named CSV and output directory. Reject outside paths, links leaving the workspace, ambiguous entry points and oversized input.
- [x] [**T14 · Replace single-file staging**](plan.md#t14) (M) — After T13  
  Run sibling imports, config → utils → main, CSV → stats.txt and JSON → filtered JSON. Confirm artifacts exist after worker exit and no files leak into another run.
- [x] [**T15 · Introduce an isolated execution service**](plan.md#t15) (Batch) — After T13  
  Verify worker identity, mounts and environment using synthetic markers. Confirm no provider credentials are passed and unavailable isolation blocks execution.
- [x] **Checkpoint after T15** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T16 · Enforce resource and cleanup limits**](plan.md#t16) (M) — After T14, T15  
  Exercise controlled timeout, noisy output, compiler failure and cancellation fixtures. Record limit reasons, bounded memory use and zero surviving job processes.
- [x] [**T17 · Route all execution paths through the same policy**](plan.md#t17) (Batch) — After T15, T16  
  Run pass, failure and timeout fixtures for Python, JavaScript, C, C++, Go and Rust on provisioned workers. Missing runtimes are unavailable, never counted as successful.
- [x] [**T18 · Protect API and run ownership**](plan.md#t18) (Batch) — After T07, T15  
  Test two synthetic users, denied cross-user reads, rejected excess work and allowed owner access. Verify logs, errors and traces contain no credentials or raw stack traces.
- [ ] **Phase 02 exit** — A Python import chain and CSV task succeed with their real fixtures. Isolation limits, cleanup and access controls pass for every enabled execution path.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 03 · Verify task correctness independently](plan.md#phase-03)

- [x] [**T19 · Preserve acceptance requirements**](plan.md#t19) (S) — After T07, T13  
  Send the same goal through WebSocket, evaluation and Gradio. Assert identical requirements arrive at verification. Empty requirements cannot silently become verified.
- [x] [**T20 · Implement deterministic checks**](plan.md#t20) (M) — After T14, T17, T19  
  Test 42 versus 55, correct 55, missing CSV, wrong column, empty output, missing artifact, nonzero exit, zero tests collected and a valid multi-file solution.
- [x] [**T21 · Gate the final result and memory**](plan.md#t21) (M) — After T10, T20  
  Replay a critic-approved wrong output, a rejected correct output and a deliberately broken then corrected Fibonacci example. Confirm the final evidence and memory provenance.
- [x] **Checkpoint after T21** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T22 · Use check failures for targeted recovery**](plan.md#t22) (S) — After T12, T21  
  Inject each category. Missing fixtures stop as setup errors, logic errors trigger bounded changes, and repeated identical output escalates or stops.
- [x] [**T23 · Present evidence to the user**](plan.md#t23) (S) — After T21, T22  
  Compare the same successful, failed and historical records in the workspace, Evaluation Lab and exported reports. Each reports the same outcome.
- [ ] **Phase 03 exit** — Print 42 for a 55 requirement fails even with an approving critic. Missing inputs cannot earn credit. Only verified outputs enter solved memory.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 04 · Bound work, cost and cancellation](plan.md#phase-04)

- [x] [**T24 · Track the full run lifecycle**](plan.md#t24) (M) — After T07, T10  
  Inject fixed delays into planning, execution and failed alternatives. Compare end-to-end duration with an external timer. Concurrent runs must not inherit each other’s counters.
- [x] [**T25 · Apply configured limits before spending**](plan.md#t25) (M) — After T24  
  Test 44 tokens and $0.01 independently and together, including planning and retry calls. Reject or clamp requests that exceed remaining capacity and handle concurrent reservations atomically.
- [x] [**T26 · Make missing usage explicit**](plan.md#t26) (M) — After T25  
  Simulate absent usage, zero-priced usage, an unknown model, streamed usage and a failed billable request. Confirm cost records reconcile and unknown cost never appears as verified zero.
- [x] **Checkpoint after T26** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T27 · Propagate cancellation end to end**](plan.md#t27) (M) — After T12, T16, T24  
  Cancel while queued, planning, running code, backing off and waiting for a human. Target P95 acknowledgement below one second. Verify no subsequent model call, memory write or success event.
- [x] [**T28 · Bound admission and event queues**](plan.md#t28) (M) — After T18, T27  
  Run slow-client and concurrent-evaluation tests at capacity and above it. Interactive health checks remain responsive, overflow is explicit and retained work stays within configured limits.
- [x] [**T29 · Persist evaluation state safely**](plan.md#t29) (M) — After T24, T28  
  Race two starts, restart during evaluation, request multiple history pages and simulate a storage failure. Confirm no duplicate jobs, permanent busy flag, hidden write error or mixed progress.
- [ ] **Phase 04 exit** — A cancelled run stops scheduling work and releases resources. The configured 44-token and $0.01 fixture is respected. Queue time, planning, retries and verification are visible.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 05 · Control provider latency and reliability](plan.md#phase-05)

- [x] [**T30 · Reuse configured provider clients**](plan.md#t30) (M) — After T24, T26  
  Simulate seven providers across three tiers. Count constructors, catalog calls and open clients. Confirm missing credentials trigger no discovery and shutdown closes clients.
- [x] [**T31 · Enforce one request deadline**](plan.md#t31) (M) — After T27, T30  
  Reproduce delayed discovery and the slow-provider test. Verify no hidden retry multiplication, late stream events or post-timeout updates. Account separately for any remote work that cannot be stopped.
- [x] [**T32 · Protect provider capacity**](plan.md#t32) (M) — After T25, T31  
  Use a fake clock to test 429, permanent configuration failure, recovery, cooldown and a single trial request. Verify healthy providers still serve traffic.
- [x] [**T33 · Restore streaming and health reporting**](plan.md#t33) (S) — After T30, T31, T32  
  Mock chunked text, tool arguments, cancellation, final usage and a non-streaming fallback. Confirm callbacks fire, costs are counted once and passive probes do not generate paid completions.
- [ ] **Phase 05 exit** — A stalled provider cannot consume the entire service. Fallback stays inside the run budget and failed calls remain observable.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 06 · Make memory incremental and durable](plan.md#phase-06)

- [x] [**T34 · Define memory identity and boundaries**](plan.md#t34) (M) — After T18, T21  
  Insert identical records under different owners and duplicate records within one scope. Verify isolation, deduplication and indexed lookups.
- [x] [**T35 · Migrate local history without data loss**](plan.md#t35) (Batch) — After T34  
  Migrate the same fixture twice, interrupt midway and restore from a snapshot. Reconcile total counts, unique IDs, metadata and quarantine counts with the input.
- [x] [**T36 · Align embedding formats**](plan.md#t36) (S) — After T34  
  Inject 256- and 1,536-dimensional responses, unavailable embedding APIs and local fallback. Validate shape before mutating state. No partial row, mixed-space search or FAISS assertion is allowed.
- [x] **Checkpoint after T36** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T37 · Replace whole-file writes**](plan.md#t37) (M) — After T35, T36  
  Reproduce the two-writer case with separate instances and processes. Benchmark 0, 100, 1,000 and 5,000 entries. Target median local insertion below 10 ms at 5,000 with durable writes enabled.
- [x] [**T38 · Batch and reconcile remote storage**](plan.md#t38) (Batch) — After T35, T36, T37  
  Use a mock Turso service for disconnect, delayed response, duplicate delivery and recovery. Reconcile remote and local IDs. Confirm local-only entries remain visible after reconnection.
- [x] [**T39 · Validate recall quality and retention**](plan.md#t39) (S) — After T37, T38  
  Compare recall against an exact reference. Verify stale, deleted, unrelated and cross-project entries cannot appear. Capture retrieval time, prompt tokens and verified success with recall enabled and disabled.
- [ ] **Phase 06 exit** — Two simultaneous writers retain both records. A warm run never re-embeds the entire corpus. Legacy data can be restored from a verified backup.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 07 · Rebuild the evaluation benchmark](plan.md#phase-07)

- [x] [**T40 · Register the existing suites**](plan.md#t40) (Batch) — After T19, T20  
  Compare IDs, specs, inputs, language and expected outputs. Fail validation for duplicate IDs or missing requirements. Label reconstructed suites separately where the original fixture cannot be recovered.
- [x] [**T41 · Build trusted task fixtures**](plan.md#t41) (Batch) — After T20, T40  
  For every task run one known-good solution and one deliberately wrong solution. Require no false success in the negative set and no setup failure classified as a solved task.
- [x] [**T42 · Make ON and OFF comparable**](plan.md#t42) (M) — After T29, T39, T41  
  Run the same pair in both orders using recorded responses. Verify no information transfer, identical fixtures and no uncounted fallback correction in OFF.
- [x] **Checkpoint after T42** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T43 · Report real cost and elapsed time**](plan.md#t43) (M) — After T24, T26, T42  
  Recalculate every summary from raw attempts. A failure after a delay retains that delay. Missing cost is unknown. Verify browser and exported reports agree.
- [x] [**T44 · Establish the comparison baseline**](plan.md#t44) (Batch) — After T33, T43  
  Compare serial and bounded execution on the same mock workload. Require identical verified outcomes, no shared-state drift and measured throughput improvement before changing defaults.
- [ ] **Phase 07 exit** — All benchmark tasks have versioned inputs and independent checks. The report can be regenerated from raw records and cannot silently discard setup or verification failures.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 08 · Reduce unnecessary model calls](plan.md#phase-08)

- [x] [**T45 · Remove redundant execution**](plan.md#t45) (S) — After T21, T44  
  Count worker invocations on single-file and multi-step plans. Identical deterministic work runs once. Changed input or a required second execution runs again.
- [x] [**T46 · Route by task complexity**](plan.md#t46) (M) — After T25, T44, T45  
  Replay benchmark buckets with routing disabled and enabled. Record quality, attempts, token cost and latency by bucket. Eligible first-pass simple cases should use one or two model calls.
- [x] [**T47 · Compress context without losing requirements**](plan.md#t47) (S) — After T39, T46  
  Compare long-retry fixtures before and after compression. Verify every mandatory constraint survives, measured prompt tokens fall and no verified result regresses.
- [x] **Checkpoint after T47** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T48 · Cache verified solutions safely**](plan.md#t48) (M) — After T21, T39, T44, T46  
  Exercise exact hit, near miss, expired entry, wrong owner, changed input, changed verifier and concurrent misses. Measure hit rate, saved calls and false hits. Never reuse a failed or unverified solution.
- [x] [**T49 · Compare safe review schedules**](plan.md#t49) (M) — After T15, T21, T45  
  Synchronize fake stages to prove overlap when enabled. A failed mandatory review rejects the result and discards tentative outputs. Enable only if the paired measurements justify it.
- [ ] **Phase 08 exit** — Eligible simple fixtures need one or two model calls and pass the same tests. No unchanged deterministic execution is repeated without a declared reason.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 09 · Improve the frontend experience](plan.md#phase-09)

- [x] [**T50 · Unify transport configuration**](plan.md#t50) (M) — After T11, T18, T27  
  Test localhost, configured remote base and a reverse proxy. Verify stale connections cannot append to the next run and changing tabs never reruns the old goal.
- [x] [**T51 · Control streaming render cost**](plan.md#t51) (M) — After T28, T33, T50  
  Replay 10,000 ordered fragments and a slow client. Compare render commits and memory. Confirm the final text matches the source exactly, with no lost approvals, errors or terminal event.
- [x] [**T52 · Remove duplicate report payloads**](plan.md#t52) (S) — After T23, T50  
  Capture Python, Rust and multi-file responses. Assert one code block per file, correct language, smaller payload and no repeated source in the displayed report.
- [x] **Checkpoint after T52** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T53 · Split the initial bundle**](plan.md#t53) (S) — After T06, T11  
  Build production assets and measure the entry route including preloads. Target less than 150 KB gzipped initial JS. Check network requests and interactivity with 3D enabled, blocked and disabled.
- [x] [**T54 · Test dashboard and Evaluation Lab behavior**](plan.md#t54) (Batch) — After T29, T50, T51  
  Run desktop and narrow-screen tests against a local fake API. Switch screens mid-run and verify no orphan timers, duplicate jobs, hidden errors or unlabeled simulated results.
- [x] **Phase 09 exit** — Production build succeeds. A complete run displays one report, correct source language, stable event order and clear failure or cancellation. Low-power mode remains usable without 3D assets.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 10 · Harden packaging, quality and release checks](plan.md#phase-10)

- [x] [**T55 · Close lint and typing debt by module**](plan.md#t55) (Batch) — After T05, T09, T10  
  Run Ruff and configured strict mypy on each batch. Reach zero outstanding findings in the agreed V2 scope without global ignores, excluding code to improve scores or modifying V1.
- [x] [**T56 · Close coverage gaps and stabilize test time**](plan.md#t56) (Batch) — After T03, T05, T23, T33, T43  
  Require at least 85% measured backend coverage with no narrowed denominator. Publish skips and require critical-path tests to run. Target median offline duration below 45 seconds on the agreed runner.
- [x] [**T57 · Build reproducible API and worker images**](plan.md#t57) (Batch) — After T04, T15, T17, T50, T53  
  Build from a clean checkout without local dist. Verify health, static assets, secure socket upgrade and execution through the worker. Inspect image contents and size. Check readiness fails cleanly when required services are missing.
- [x] **Checkpoint after T57** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T58 · Repair onboarding and deployment instructions**](plan.md#t58) (S) — After T05, T50, T57  
  Start from clean checkout instructions, check repository links, verify example availability and ensure no actual environment file is tracked.
- [x] [**T59 · Separate generated and historical files**](plan.md#t59) (Batch) — After T01, T35, T43  
  Compare tracked files before and after a dry run. A normal run leaves Git clean. Verify restored fixtures still reproduce historical reports. Defer V1 archive or deletion to a separate repository decision.
- [x] **Checkpoint after T59** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [x] [**T60 · Enable operational dashboards and alerts**](plan.md#t60) (M) — After T24, T26, T28, T33, T43  
  Send synthetic normal and failing runs through a local collector. Trigger each alert family, verify redaction and ensure exporter downtime does not stop execution.
- [x] [**T61 · Rehearse release and recovery**](plan.md#t61) (Batch) — After T48, T49, T52, T54, T55, T56, T57, T58, T59, T60  
  Simulate a bad worker rollout, storage outage and provider slowdown. Verify rollback, preserved history, no unowned work and acceptable recovery metrics before any public release.
- [ ] **Phase 10 exit** — A clean build, full supported runtime matrix, quality gates and restore rehearsal pass. Publish an evidence bundle before deployment.
- [x] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

<a id="phase-105"></a>

## [Phase 10.5 · Correct audit findings](plan.md#phase-105)

- [ ] [**R01 · Restore worker isolation and explicit entry points**](plan.md#r01) — T14–T18, T57
  Worker command, isolation defaults and output protocol changed. Linux enforcement evidence pending.
- [x] [**R02 · Require evidence for verification**](plan.md#r02) — T19–T23
- [ ] [**R03 · Enforce request budgets and deadlines**](plan.md#r03) — T25–T27, T31–T33
  Offline caps, early timeout and fallback tests passed. Confirm dynamic prices, usage and provider-side limits before paid use.
- [ ] [**R04 · Restore benchmark integrity and cancellation**](plan.md#r04) — T40–T44
  Revised fixture matrix and cancellation checks implemented. Freeze a new comparable baseline before promotion.
- [ ] [**R05 · Reduce repeated initialization and execution**](plan.md#r05) — T34–T39, T45–T49
  Scoped reuse and blocked remote simulation passed. Validate release workload and live remote behavior separately.
- [x] [**R06 · Minimize initial UI transfers**](plan.md#r06) — T50–T54
- [ ] [**R07 · Rehearse release from a clean checkout**](plan.md#r07) — T05, T55–T61
  Local quality checks recorded. Hosted clean checkout, container matrix and repeated reference timings remain open.

<a id="hosted-acceptance"></a>

### Hosted acceptance

- [x] Prepare protected manual workflow, hosted runner, [runbook](../phase10.5/hosted.md) and [agent prompt](../phase10.5/agent-prompt.md). Static review only.
- [ ] H01 - Owner-published candidate, approved window, targets, credentials, budget, worker and recovery evidence.
- [ ] H02 - preflight on matching UI and API SHA with isolated worker ready.
- [ ] H03 - browser and reference evidence, six journeys and five comparable trials after warm-up.
- [ ] H04 - reads and soak with platform metrics, remote persistence and recovery.
- [ ] H05 - live and mixed with owner isolation, artifact, cancel, drain and billing evidence.
- [ ] H06 - eval-cancel and baseline with trace recomputation and cost reconciliation.
- [ ] H07 - Review all R gates, candidate CI, worker controls, restore and timing. Record evidence URLs and decision.

- [ ] **Phase 10.5 exit** — Review remaining runtime, budget, benchmark and hosted CI evidence before Phase 11.

## [Phase 11 · Schedule independent work and resume interrupted runs](plan.md#phase-11)

- [ ] [**T62 · Model task dependencies**](plan.md#t62) (S) — After T45, T46  
  Test chains, independent branches, shared files, missing nodes and cycles. Reject invalid plans and show accurate dependencies.
- [ ] [**T63 · Execute safe independent branches**](plan.md#t63) (Batch) — After T28, T49, T62  
  Compare sequential and parallel fixtures using controlled delays. Assert identical outputs, lower elapsed time for independent branches, no budget overruns and no concurrent conflicting writes.
- [ ] [**T64 · Checkpoint durable progress**](plan.md#t64) (M) — After T29, T35, T62  
  Interrupt writes before and after commit. Reopen each checkpoint and prove the previous or latest complete state remains readable, without half-applied changes.
- [ ] **Checkpoint after T64** — Run the focused regressions above, inspect the user-visible result and save evidence before continuing.
- [ ] [**T65 · Resume safely after interruption**](plan.md#t65) (M) — After T27, T63, T64  
  Restart during generation, after a verified task and during human review. Verify no repeated completed work, double billing in the local ledger, event duplication or reset spending limits.
- [ ] [**T66 · Evaluate a distributed job queue**](plan.md#t66) (Batch) — After T61, T65  
  Compare local and distributed operation under the same load. Simulate duplicate delivery and worker loss. Require one terminal record per job and a measured service benefit before promotion.
- [ ] **Phase 11 exit** — Independent tasks overlap within quotas. Conflicting edits serialize. A recovered run reuses verified work and never silently repeats uncertain side effects.
- [ ] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

## [Phase 12 · Learn from verified outcomes](plan.md#phase-12)

- [ ] [**T67 · Build a trustworthy decision dataset**](plan.md#t67) (S) — After T39, T43, T60  
  Audit a stratified sample against raw traces. Confirm evaluation tasks cannot enter their own training or tuning set, and deletion propagates to derived records.
- [ ] [**T68 · Rank eligible models from history**](plan.md#t68) (S) — After T32, T46, T67  
  Replay held-out runs in shadow mode. Evaluate rare tasks, model changes and a degraded provider. Confirm no disallowed model can be selected and no extra live calls occur during shadow evaluation.
- [ ] [**T69 · Learn which recovery strategy works**](plan.md#t69) (S) — After T22, T67  
  Use held-out failure traces and controlled injections. Compare verified recovery rate and incremental cost against fixed rules. Sparse data must fall back to defaults.
- [ ] [**T70 · Promote policies gradually**](plan.md#t70) (Batch) — After T61, T66, T68, T69  
  Run a rollback drill and publish a paired scorecard with uncertainty. If the benefit is inconclusive, retain the fixed policy and document the result.
- [ ] **Phase 12 exit** — Held-out comparisons show a measurable improvement at equivalent quality. Every decision is explainable, versioned and reversible.
- [ ] Record test results, build status, unresolved risks and rollback evidence. Review before promotion.

# Independent V2 review through Phase 10

**Decision — hold release and address the correctness and execution blockers before Phase 11.** The working tree contains substantial implementation through T61, including untracked files. HEAD 7c3056a alone does not reproduce this snapshot. This is an independent review of the working tree against the phase exits. It does not certify every task or change the original completion claims.

## What I reran

Windows, Python 3.12 in .phase00-clean, offline providers, no paid calls. The V1 status check returned no changes. No application source, tests, deployment settings or roadmap checkboxes were changed.

| Check | Observed result |
|---|---|
| Locked resolution | uv lock --check --offline with --no-cache passed for 105 packages. No fresh install tested. |
| Backend | 304 passed, 5 skipped in 110.03 s under coverage. Four GCC cases skipped and one opt-in scripted case passed separately. The saved Phase 10 report misclassifies all five as toolchain skips. Windows emitted 0xc0000008 diagnostics during FAISS loading. Both processes exited 0. |
| Coverage | 85.32% against 85%. Existing exclusions include backend/eval and backend/scripts. The benchmark fixture and registry modules need separate reporting. |
| Static | Ruff, per-rule budget and strict mypy passed in configured scope. Mypy checked 74 files. Its configuration excludes tests, scripts and backend/eval. |
| Frontend | TypeScript and production build passed. Existing Edge lifecycle and Phase 09 harnesses passed with a fake socket. Entry and preload JS measured 65,201 gzip bytes, 36 rendered rows for 10,000 fragments. Optional Spline chunk still costs 1,462.79 kB gzip when loaded. |
| Release | Docker Linux daemon unavailable. No live container, native matrix, hosted CI, paid provider, remote Turso or staging recovery certification. |

## Findings and acceptance criteria in repair order

Paths below are relative to v2. Reproductions use the code in [offline probes](probes.md). Static findings describe the wiring observed in source and have not been exercised on deployed infrastructure.

### 1. Blocker — worker launch and shared deployment (T15–T18, T57, T61)

Dockerfile.worker ends with ENTRYPOINT ["python"]. backend/execution/worker.py:366 appends complete commands after the image name, including python3, gcc, node and ./exec.bin at lines 401–435. The image therefore receives commands such as python python3 main.py. The launcher does not override the entry point. Use a command-neutral image or explicitly override the entry point. Prove compilation, execution, pytest and artifact writes under UID 65534 with real mounts. Check directory ownership before launch.

backend/config.py:126–163 sets isolation off by default. Shared mode enables authentication but does not force isolation. render.yaml launches on all interfaces without setting either requirement. backend/execution/worker.py:694–712 selects the local backend when isolation is optional and Docker is unavailable. The API image contains no Docker client. Require authenticated, isolated execution for shared environments and return unavailable when the worker cannot be reached. Keep any trusted local mode explicitly selected. Do not follow the Phase 10 rollback suggestion to disable these controls on shared hosts.

The container command sets memory and PID limits but lacks a job CPU budget and an aggregate quota for the writable /work bind mount. backend/execution/limits.py:65–90 skips local rlimits on Windows, applies per-file size on POSIX and treats a finished parent as proof of cleanup. Test aggregate bytes across multiple files and descendant cleanup after the parent exits. Require evidence from the actual worker. T14 also retains a latest-modified-file fallback at backend/orchestrator/pipeline.py:1045,2035. Reject ambiguous entry points and test with a newer unrelated file.

### 2. Blocker — incorrect verification and benchmark credit (T19–T23, T40–T44)

The verification probe supplied a valid input file with no output or correctness assertion and received passed. A separate run returned passed and requires_human_review together. backend/verification/checks.py:731–815 counts input presence as a pass and allows an inconclusive requirement alongside one pass. The gate at line 848 then accepts it. backend/orchestrator/pipeline.py:366–380 uses this gate to promote solved memory. Separate prerequisites from correctness assertions and require all mandatory criteria to resolve before verified credit, solved memory or cache insertion.

The default benchmark accepted 30 for a three-line count and arbitrary text in spec.md where # Project Spec was required. backend/eval_suite.py:20–112 uses substring and presence checks. The separate trusted fixtures and registry do not drive the default suite. Lines 419–423 stage only input.txt directly. Bind goal IDs to versioned fixtures, stage named files, assert exact numeric values and file contents, then run known-good and deliberately wrong implementations through the actual suite. Recompute the baseline after these fixes.

### 3. Blocker — budget enforcement and cost accounting (T25–T27, T42–T44)

A scripted call with a 44-token limit reserved one token, passed no output cap and recorded 75 tokens. backend/orchestrator/base.py:194–222 discards the reservation result and defaults the output reservation to zero. backend/llm/openai_provider.py:358–374 chooses its own maximum. One reservation wraps the entire router fallback chain. Reserve against each actual provider and model, propagate the allowed completion count into transport, reject insufficient capacity before dispatch and reconcile failed and partial attempts individually. Test both 44 tokens and $0.01 across retries and concurrent calls.

backend/eval_suite.py:214–273 groups by goal ID, allowing repeated pairs to overwrite each other. A known $1 ON arm and unknown OFF arm produced a $1 delta. Pair by unique pair identity and validate fixture/config compatibility, omit unknown deltas with an explicit count and show measured coverage. Cancellation is sampled before pipeline.run at line 483. The scheduling loops at 606–630 continue scheduling. Propagate mid-run cancellation and assert no new admissions after cancellation.

### 4. Major — provider fallback and streaming (T31–T33, T51)

An immediate provider TimeoutError took 0.125 s and 0.329 s with 0.12 s and 0.32 s caps. backend/llm/router.py:361–364 catches the same exception for a poll timeout and an already completed failed future. Check completion separately before reading the result. Test immediate fallback and count polling iterations. backend/orchestrator/base.py:329 emits fragments without an attempt-specific call ID. The browser appends fragments in frontend/src/hooks/useAgentSocket.ts:333–355. Carry call identity and explicitly discard or separate partial text when a provider fails. Test a partial response followed by a successful alternate provider.

### 5. Major — memory and execution efficiency (T34–T39, T45–T49)

The 5,000-record median insertion test passed its 10 ms threshold. The Phase 06 report lists a 2.36 s reopen at that size. backend/server/server.py:429 creates a pipeline per run without passing memory. backend/orchestrator/pipeline.py:215 constructs a new VectorStore, whose constructor calls _load at backend/memory/vector_store.py:295. The bounded manager at line 1286 is absent from this path. Measure consecutive real requests with a seeded disposable store. Reuse stores with explicit owner/project filtering and safe lifecycle management. Confirm no cross-owner recall. Remote writes at lines 767–768 still wait synchronously for a single push. Measure a slow remote with a fake transport and drain the durable outbox outside the request path.

backend/orchestrator/pipeline.py:1831–1876 hashes the workspace even when reuse is disabled or a rerun is forced, and stores failures as well as successes. Lines 119–145 suppress discovery/read errors and use only part of the worker policy. Skip hashing when ineligible, bypass reuse on read errors, include runtime image and relevant enforcement settings and exclude transient worker failures. Verify an identical retry after worker recovery really executes. The opt-in routing, cache and review experiments have no independently established live speedup here.

### 6. Release evidence and reproducibility (T05, T55–T61)

The root workflow checks backend and frontend but does not build and smoke-test either image, run browser checks or execute the worker matrix. Dockerfile.worker installs unpinned pytest and uses a moving Rust installer. The local .env.example is ignored by Git. Supply a reviewed placeholder-only template and verify a clean checkout contains all required files. Pin runtime inputs and attach container and restore evidence before closing the release gate. A single instrumented 110.03 s run cannot establish the roadmap’s sub-45 s median. Run one warm-up and at least five comparable uninstrumented trials on a named runner. Report median and spread separately from coverage.

## Phase disposition

| Phase | Independent assessment |
|---|---|
| 00 · T01–T06 | Local checks reproducible in existing environment. Fresh checkout and hosted CI remain open. |
| 01 · T07–T12 | Local regressions and browser lifecycle pass. Retain explicit demo and terminal protections. |
| 02 · T13–T18 | Reopen entry point, worker, enforcement and shared defaults. |
| 03 · T19–T23 | Reopen verification and solved-memory gate. |
| 04 · T24–T29 | Reopen spend enforcement and evaluation cancellation. |
| 05 · T30–T33 | Reopen immediate timeout and fallback stream identity. |
| 06 · T34–T39 | Local insertion target passed. Repeated initialization and remote latency remain open. |
| 07 · T40–T44 | Reopen fixture integration, false positives and cost pairing. |
| 08 · T45–T49 | Reopen deterministic reuse eligibility. Reassess gains after correcting the benchmark. |
| 09 · T50–T54 | Both browser harnesses passed. Add partial-provider fallback and production network measurements. |
| 10 · T55–T61 | Static and coverage gates passed. Container, clean release and runtime evidence remain open. |

Keep the original phase reports as historical evidence. Recheck these findings with negative regressions before treating the phase exits as complete.

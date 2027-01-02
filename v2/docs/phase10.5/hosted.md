# Phase 10.5 hosted acceptance

For an autonomous campaign use the [single-dispatch instructions](self-service.md). Select full-free or full-rigorous and review the complete workload once. The instructions below cover individual diagnostic runs. Both paths retain the same protected environment, release checks and provider requirements.

**Hold release and Phase 11.** Prepared on 2026-12-31. No hosted run or deployment is recorded here. Use [the protected workflow](../../../.github/workflows/sentinel-hosted.yml), [Python runner](../../scripts/hosted_release.py), [agent prompt](agent-prompt.md) and [checklist](../roadmap/todo.md#hosted-acceptance). The owner will push and deploy the candidate separately. An older production build cannot qualify.

## H01 · Freeze and provision

1. Record the reviewed 40-character Git SHA, clean checkout, lockfile hashes, build job URLs, UTC window, on-call observer, stop authority, provider and host traffic permissions, recovery point, image digests and rollback decision. Include untracked V2 files and both CI workflow files in the owner's review. Never push or deploy on the owner's behalf. Freeze deploys and traffic routing during measurement.
2. Use only https://sentinel-ai-private.vercel.app and https://172.198.142.166.sslip.io with WSS at `/ws/run` on that Azure API. This suite has no URL flag. A change of hosts requires a reviewed change to both the application and the runner. Require an exclusive test window with synthetic data and a disposable remote database. If these hosts serve active users, block the load and write stages until there is isolation and explicit authorization. Never run against localhost, a preview alias, Vite or mocked sockets.
3. Build Vercel from that SHA with `VITE_API_URL` equal to the API and `VITE_WS_URL` omitted or equal to its WSS endpoint. The Vite plugin stamps `VERCEL_GIT_COMMIT_SHA` or `SENTINEL_RELEASE_SHA` as the sentinel-release meta value. The API image accepts `--build-arg SENTINEL_RELEASE_SHA=<sha>`. For a mirror attest the original source SHA from build logs. Compare both with real deployment records. Environment strings alone are insufficient provenance. Use the V2 Docker FastAPI entry point, one process and one replica for these process-local jobs and counters. Keep the UI origin in `SENTINEL_ALLOWED_ORIGINS`.
4. Set `SENTINEL_SHARED_DEPLOYMENT=1`, `SENTINEL_REQUIRE_AUTH=1`, `SENTINEL_REQUIRE_ISOLATION=1` and `SENTINEL_ALLOW_EXEC_NETWORK=0`. A Linux host must support the configured private isolated execution backend and have the reviewed worker image available. The stock API image does not provision a Docker engine. A successful API health check or worker probe does not demonstrate enforcement. If unavailable, record R01 blocked. Never mount an unrestricted host daemon socket, enable subprocess fallback or relax isolation to pass. The separate Gradio execution path is disabled in shared mode.
5. Issue short-lived distinct synthetic credentials with role `user`. HTTP uses Authorization Bearer. Browser sessions use origin-scoped sentinel_token. The WebSocket handshake offers sentinel.v2 and auth.<base64url of UTF-8 token>. Only sentinel.v2 is returned. Verify proxies preserve the protocol and redact Authorization, Sec-WebSocket-Protocol, cookies and query strings. Remove legacy VITE_API_TOKEN, rotate any previously bundled credential and migrate query-token clients before rollout. Do not upload browser state, raw socket frames, HAR, traces, screenshots, user IDs or provider payloads.
6. For every enabled routed provider set `SENTINEL_MODEL_<UPPERCASE_PROVIDER_NAME>` (replace hyphens with underscores) to a reviewed exact model with a current explicit rate in backend/orchestrator/cost.py. Disable unreviewed routes. Verify the provider supports that ID, supplied completion caps and measured usage. Stop on unpriced models or missing usage. Review pricing version, per-run limits and remaining **provider-enforced aggregate hard limit** across accounts, retries, failures, cancellations and benchmark arms. If billing has only alerts, do not run paid stages. The workflow amount records an attestation and cannot enforce external spend. Budget independently for all arms. One run can issue many calls.
7. Configure the **sentinel-hosted** GitHub Environment with required reviewers, protected deployment branches, no bypass and environment secrets `SENTINEL_APPROVED_SHA`, `SENTINEL_TEST_TOKEN_A` and `SENTINEL_TEST_TOKEN_B`. Use a reviewed trusted ref containing the manual workflow. Do not place secrets in dispatch inputs, repo files or commands. Restrict artifact access. Ensure the origin is directly reachable without redirects or a platform login page. No automatic reruns.

## H02–H06 · Execute one stage at a time

In Actions choose **Sentinel V2 hosted acceptance**, Run workflow, the reviewed ref and one stage. Alternatively an authorized agent with GitHub CLI access can use the following from the repository. Only the remote runner generates traffic. Never invoke the Python file directly.

```sh
gh workflow run sentinel-hosted.yml --ref "$REVIEWED_REF" -f stage=preflight
gh run list --workflow sentinel-hosted.yml --event workflow_dispatch --limit 5
gh run view "$RUN_ID" --json headSha,event,status,url
gh run watch "$RUN_ID" --exit-status
gh run download "$RUN_ID" --name "hosted-preflight-$RUN_ID-1" --dir "$EVIDENCE_DIR/$RUN_ID"
```

Select the exact new ID by ref, time and SHA. Replace preflight in both commands for subsequent stages. Review each artifact before advancing. The workflow verifies authorization before installing browsers. A waiting job needs an environment review. A pending job may be queued behind another run in the same concurrency group.

For **live, mixed, eval-cancel and baseline** follow these steps.

1. Verify the external provider cap and remaining funds. Set the protected environment secret `SENTINEL_HARD_LIMIT_USD` to the positive finite USD amount. Set `SENTINEL_APPROVED_SHA` to the full SHA after both services deploy that revision. Keep the two synthetic tokens configured.
2. With owner authorization, dispatch the specific stage with **confirm_paid** checked or add `-f confirm_paid=true` to the dispatch command. The checkbox alone cannot authorize execution.
3. The repository owner must inspect the ref, stage and budget and approve the **sentinel-hosted** deployment in GitHub. No agent may approve it for the owner. The authorization step reads the review history for this exact run using the read-only Actions permission. It requires one matching approved review by the repository owner and binds the result to SHA, stage and run ID. Missing reviews, lookup failures, reruns and unconfirmed budgets stop before any application traffic.
4. The current workflow no longer reads `SENTINEL_PAID_APPROVAL`. Do not rotate a run ID secret while a job waits. Old runs use the original workflow and cannot pick up a fix by rerunning. Retire superseded waiting runs before dispatching the new revision. Keep approval rules and branch restrictions enabled.

If blocked, inspect the authorization step and the error code in hosted-result.json. Resolve a SHA mismatch by checking deployment provenance. For a missing review, check the owner and environment in GitHub. A review lookup error requires checking Actions read access and GitHub availability. Never grant write access or skip authorization. A new paid attempt always needs a new dispatch and review.

| Order | Stage | Workload and decision |
|---|---|---|
| H02 | preflight | Verify both revisions, anonymous 401, separate non-admin owners, shared policy, isolation readiness, idle queues, health, owner status and history. Stop paid work if worker unavailable. With independent authorization read-only diagnostics may still run and must be labelled partial. |
| H03 | browser | Chromium, Firefox and WebKit, each at 1440×900 and 390×844 in separate contexts. Exercise intro, disabled empty and whitespace submission, input editing, simulated label without a socket, close, Lab reports and live status, exit and seven seconds without orphan polling. Check errors and actual API host. Viewports simulate layouts only. |
| H03 | reference | One warm-up plus five timed identical two-user cycles. Each reads health, compact and full status and ten history entries per account. Check matching fields and compare response sizes. Record warm-up, raw timings, median and range. Repeat on the same runner class, region, data and configuration when comparing builds. Keep the CI offline timing series separate. |
| H04 | reads | Staggered closed-loop readers on two accounts with 1.5–4.5 s think time. Target mix 50% compact status, 40% history, 10% health. Ramp 1/30s, 2/45s, 4/60s, 6/90s, recover 2/30s. At most four workload starts per second plus separate gate checks. Record achieved throughput and per-route distributions. |
| H04 | soak | Three readers for ten minutes with the same pacing. Correlate minute samples of RSS, CPU, pool occupancy, database latency and outbox depth from platform monitoring. Confirm recovery after two idle minutes. This bounded rehearsal establishes no maximum capacity claim. |
| H05 | live | Chromium submits one UI task, waits for a real frame, cancels, checks terminal status, back navigation, second-owner denial and pool drain. Then a real browser socket submits a deterministic input-file sum with exact stdout and declared sum.txt. Require live verification, measured tokens, content, length, SHA-256 and denial of cross-owner reads. |
| H05 | mixed | Two simultaneous verified socket tasks with different inputs and outputs plus one browsing session. Validate owner boundaries, streams, persisted results and queue recovery. No additional writes on failure. |
| H06 | eval-cancel | One custom evaluation with up to two arms. Check foreign cancellation denial, owner acknowledgement, same job ID, cancelled state and drain. |
| H06 | baseline | One full default suite of ten goals and twenty arms. Allow up to 35 minutes of polling. Require ten complete pairs with fixture, acceptance and model evidence, no exclusions or unknown-cost pairs. Recompute from private raw traces before freezing this baseline. Pair completeness alone says nothing about quality gains. |

### H06 benchmark protocol

The hosted baseline requests `paired-single-task-v1` explicitly. Use it to compare correction on
and off for the ten canonical tasks. Keep its results separate from earlier planner-inclusive
benchmarks. Interactive runs, ordinary evaluation requests and custom suites retain their planner.

Both arms receive the same full goal, isolated workspace, inputs and acceptance checks. Each uses
one coding subtask with mandatory review, sandbox execution and deterministic verification.
The correction loop owns retries, with one attempt off and up to three on. A failed execution on
a recovery task moves the next draft to repair. The test-file exercise runs through pytest and
retains the independent hidden check. No alternative plan is generated. The per-arm limit remains
180 seconds. Twenty arms use 40–80 coder and critic calls if each draft reaches review.
Check remaining request and token quotas as well as the spending cap.

### Capacity before dispatch

The hosted comparison uses only the configured Groq model for both roles in every arm. Interactive
work keeps its normal failover. Review [your organization limits](https://console.groq.com/settings/limits)
and recent usage before approving. A normal first pass uses 40 completions. Reserve up to 80 for
the baseline alone, plus separate capacity for live tasks and cancellations in a full run. A
successful standalone baseline can deplete the quota needed for a full run immediately afterward.
For a single complete report, reserve a fresh window for `full-rigorous` without a preceding paid
baseline. An isolated `baseline` costs less when validating only the comparison.

The first real completion supplies the first quota snapshot. There is no extra inference probe.
Before each subsequent draft or review, the runner compares the most recent daily request balance
with the planned work remaining, including one draft and one review per later arm. Repairs are
checked again. This check cannot reserve external quota, predict concurrent traffic or determine
remaining daily tokens. Missing headers leave the existing local rate limiter in force.

| Evidence code | Meaning and action |
|---|---|
| `groq_daily_request_shortfall` | Compare `remaining_requests` and `required_requests`. Wait for organization capacity to replenish. |
| `groq_pacing_deadline` | Admission under minute limits could not fit within the allowed wait. Avoid competing workloads and inspect token usage. |
| `groq_http_429` | The provider rejected the request. Inspect `retry_after_s`, remaining requests and token counters, then check the provider console. The failed call remains unverified. |

The Groq response fields refer to [requests per day and tokens per minute](https://console.groq.com/docs/rate-limits).
Reset intervals are snapshots in seconds, rounded up. They do not guarantee the next suite will fit.
The benchmark does not retry a rejected inference or silently use another model.

Inspect `benchmark_issues`, `unstarted_arms` and the paired counts in the stage JSON. A measured
verification failure counts as a negative result. A blocked dispatch, timeout, unmetered request or
incompatible pair stops further scheduling and invalidates the benchmark. No paid retry is automatic.
After a provider incident, confirm capacity. Use only the paid confirmation for `baseline`.
For a complete result, use a fresh `full-rigorous` dispatch with both
confirmations when enough quota remains. Keep evidence from separate dispatches separate.

## Stop and recover

Proposed provisional limits require owner review before dispatch. Any unexpected HTTP response including 429 or 5xx, redirect on the direct API client, timeout, wrong owner, changed revision, UI failure or bad artifact fails its stage. Load workers stop on any read over 5 s. Reject each window if fewer than five samples, p95 above 1500 ms or p99 above 3000 ms. Percentiles use nearest rank. Report counts and raw samples, especially for sparse routes. Do not infer tail capacity from small windows. Require cancellation completion within ten seconds of waiting and a drained pool within the 30 s polling budget. Compare observed click-to-ack and drain times separately. Review real service SLOs and use stricter thresholds if applicable.

Stop immediately for real-user impact, storage fallback, saturation, unexpected egress, unknown spend, failed provider reconciliation or rising backlog. Cancel the workflow with `gh run cancel "$RUN_ID"`. Browser teardown closes sockets. Evaluation cleanup attempts to cancel its own job on handled failure. Forced cancellation or transport loss can leave work running. Inspect the active synthetic job and worker inventory, cancel only matching owned work, verify no new attempts, confirm both counters zero and reconcile bills. Revoke tokens and stage approvals. Preserve redacted evidence, remove only identified test data under the agreed retention procedure and restore the last verified digest if the operator authorizes rollback. No automatic retries or destructive cleanup.

## H07 · Independent evidence before sign-off

- **R01 and R07** Attach clean hosted CI from the candidate, lint, typing, coverage, scripted checks, browser results, image digests, toolchain versions, worker matrix and one warm-up plus five uninstrumented reference trials. CI build checks and the hosted system suite are separate. For the deployed worker collect runtime evidence of unprivileged identity, read-only inputs, network denial, CPU/PID/RAM/tmpfs limits, timeout, cancellation, declared outputs only and zero orphan containers. Verify a disposable backup restore by schema, row counts and hashes. No production restore.
- **R02 and R03** Review known-good and known-bad fixture checks. Match live assertions, source digests and actual artifacts. Confirm 44-token and $0.01 boundaries and immediate timeout behavior from candidate CI. Match model, rate version, measured prompt/completion tokens, provider request IDs, retries and failed or cancelled attempts to the provider ledger. Any gap remains unknown. Never substitute an estimate for verified billing.
- **R04** Preserve immutable versioned trace manifests, configuration, seed, balanced arm order, fixture digests, costs, verification outcomes, exclusions and elapsed times in restricted storage. Recompute with the repository summary function on the hosted runner using the retained traces. Compare against the stored summary and document every failed goal. Keep historical data separate.
- **R05 and R06** Verify actual remote writes and owner-scoped reads in the disposable Turso namespace with platform logs. A 200 can come from SQLite fallback. Verify outbox drain after an operator-controlled interruption on an isolated hosted replica, no duplicates after recovery, cache isolation, memory steady state and cold versus warm timings. Record compressed transfer bytes before Start, lazy bundle requests, browser errors, layout and access checks. Compare with the previous compatible build using identical conditions.
- Preserve each restricted JSON artifact before seven-day expiration. Record SHA, UTC, target, runner and browser versions, window, limits, counts, medians, percentiles, failures, cleanup, evidence URL and reviewer per gate. Missing evidence means BLOCKED. A partial result, CI success or an individual passed stage never authorizes Phase 11. Update the roadmap and checklist together and stop for owner review.

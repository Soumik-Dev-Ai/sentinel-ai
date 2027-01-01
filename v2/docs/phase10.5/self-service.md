# Sentinel V2 · Run a hosted test campaign

The [manual workflow](https://github.com/Soumik-Dev-Ai/sentinel-ai/actions/workflows/sentinel-hosted.yml) drives the deployed Vercel UI and Azure API from GitHub-hosted Ubuntu. Your computer can be offline after approval. The application, browsers and workload never need to run on your machine. The workflow targets only https://sentinel-ai-private.vercel.app and https://172.198.142.166.sslip.io with WSS on the Azure API.

## One-time release setup

The new options appear only after publishing these changes. An existing queued run retains the old workflow. Cancel superseded runs in Actions before starting a new campaign. All stages share one concurrency group.

1. Review the workflow and runner changes. Publish them to main using the normal release process. The following optional PowerShell commands from the repository root stage only this implementation. Keep unrelated staged files, test archives, environment files and keys out of the commit.

~~~powershell
$files = @(
  '.github/workflows/sentinel-ci.yml', '.github/workflows/sentinel-hosted.yml',
  'v2/scripts/hosted_authorization.py', 'v2/scripts/hosted_release.py',
  'v2/scripts/hosted_evidence.py', 'v2/scripts/test_hosted_authorization.py',
  'v2/scripts/test_hosted_evidence.py', 'v2/docs/phase10.5/hosted.md',
  'v2/docs/phase10.5/self-service.md'
)
git add -- $files
git diff --cached --check -- $files
git diff --cached --stat -- $files
git commit -m "Add single-dispatch hosted V2 campaigns and measured evidence" -- $files
git push origin main
git rev-parse HEAD
~~~

2. Wait for V2 checks and Vercel production to succeed. Deploy that exact checkout on the Azure VM through the existing V2 deployment procedure. Verify a clean fast-forward, set only SENTINEL_RELEASE_SHA in /etc/sentinel/v2.env to the deployed SHA and restart sentinel-api during the maintenance window after existing jobs drain. Check both public health and the running revision. Do not relabel an older deployment to pass the check.
3. In [GitHub Environments](https://github.com/Soumik-Dev-Ai/sentinel-ai/settings/environments) keep sentinel-hosted restricted to reviewed branches with owner review. Update SENTINEL_APPROVED_SHA to the same full 40-character SHA. Keep SENTINEL_TEST_TOKEN_A and SENTINEL_TEST_TOKEN_B as separate, non-admin, synthetic users valid for the entire run. Confirm shared isolation and an available worker. Review [H01](hosted.md#h01--freeze-and-provision) for the provider, worker, data and recovery requirements.
4. Reserve an authorized window with no real-user traffic, deploys or unrelated jobs. Use disposable data, check recovery, monitor the Azure service and provider usage, and assign a stop authority. Do not start against a busy production tenant. Both suites use two test identities. If the deployment cannot be isolated, use browser alone until the window is available.

## Run it from the web

1. Go to **Actions → Sentinel V2 hosted acceptance → Run workflow**. Select **main**.
2. Pick exactly one profile below. Check **confirm_window** only after completing the prerequisites.
3. Select **Run workflow**, open the new run and verify its title, commit, budget and intended scope. Select **Review deployments → sentinel-hosted → Approve and deploy** once. One job executes the whole selected profile in order. Individual diagnostic stages remain available.
4. Watch the job summary. A failure stops subsequent stages. The workflow does not deploy, auto-approve or automatically retry paid work. The test step has a 100-minute limit and the job has a 115-minute limit. Forced termination can leave partial evidence.

| Profile | confirm_paid | Planned work |
|---|---|---|
| full-free | Leave off | Preflight, 18 UI journeys, reference timing, three ramps and three 5-minute soak windows. No AI calls. Hosting and Actions charges may apply. |
| full-rigorous | Required | Everything above plus UI cancellation, verified file generation, a completed UI sales task, two overlapping verified requests with a concurrent browsing session, evaluation cancellation and 10 paired benchmark goals. |

For full-rigorous, confirm an actual provider-enforced aggregate hard ceiling and remaining balance across all enabled providers. Set SENTINEL_HARD_LIMIT_USD to the positive finite reviewed amount. This is an attestation only. GitHub cannot set a provider cap. Plan for five interactive starts including cancellation, up to two cancelled evaluation arms and 20 benchmark arms. Each may trigger multiple model calls and retries. If no hard cap exists, use full-free. The repository owner must manually approve this exact dispatch. Paid reruns are blocked. Never retry before reconciling partial charges and remaining work.

## What the tests measure

- Each full suite checks the pinned UI and API releases before and after every stage. It checks two owners, authentication rejection, worker availability, no execution network, idle queues and operational counters. No provider work is expected during the read-only stages.
- Chromium, Firefox and WebKit each get three fresh sessions at both 1440×900 and 390×844. The tests exercise validation, demo isolation, the real evaluation API, returning to the form and seven seconds without leaked polling. Journey duration includes that deliberate wait. Start-visible time is measured separately. These are viewport checks, not physical devices or Core Web Vitals.
- Five timed cycles after warm-up each read health, compact status, full status and history per account. The median describes eight sequential calls. The measured workload is separate.
- Three ramps use 1, 2, 4, 6 and 2 reader loops for 30, 45, 60, 90 and 30 seconds. The soak uses three readers in three 300-second windows with checks between windows. This gives 27 minutes 45 seconds of scheduled read traffic plus startup, browser journeys, pacing and gate overhead. The mix targets 50% status, 40% history and 10% health. Think time is 1.5–4.5 seconds, with at most four workload starts per second. Report actual throughput. This does not establish maximum capacity or six simultaneous AI users.
- Fail on unexpected HTTP status, a read over five seconds, rolling p95 above 1.5 seconds once enough recent requests finish, a window p95 above 1.5 seconds or p99 above three seconds, fewer than five window samples, revision mismatch, unknown spend or operational counter failures. Treat these as provisional acceptance thresholds.
- The paid UI journey checks successful submission through a visible final report and back navigation. It is a completion test. Arithmetic correctness is checked independently by separate real browser WebSocket runs with exact stdout and downloadable file verification, including digest and cross-owner denial. Client overlap cannot establish server parallelism.
- The benchmark pairs self-correction on and off by task, checks matching fixture and acceptance digests and model lists, requires live provenance and measured usage, and independently recounts verified outcomes, rescues and regressions. A completed measurement can show zero or negative change. Ten pairs are descriptive. Do not claim general effectiveness, causal lift or savings from this alone.

## Collect and defend the results

Download **Artifacts → hosted-<profile>-<run ID>-1** before the seven-day expiry. Keep the private ZIP and GitHub run URL together. Inside evidence/ use REPORT.md, summary.json, requests.csv, journeys.csv, per-stage JSON and SHA256SUMS. The root hosted-result.json is the last attempted stage only. Read the overall verdict from the GitHub job and evidence/summary.json. An authorization failure can produce just the root diagnostic.

Check all planned stages, revision, timestamps and counter deltas. Blank window IDs identify control calls excluded from workload latency. Percentiles use individual responses and nearest rank. Use the per-route numbers when describing a specific endpoint. Compare benchmark arms with the private traces and provider ledger. Costs are modeled from token usage and omit cancelled work. Store monitoring evidence for CPU, memory, worker cleanup, database and outbox recovery separately. This suite does not certify infrastructure or replace the independent release review.

Only use the report’s candidate résumé sentence after a complete passing run and independent review. Keep the actual sample size, workload, simulated reader count, p95 units and scope. For AI results state both verified counts out of ten and report the difference in percentage points. Never combine multiple revisions, extrapolate uptime, or count service probes as paid AI completions.

On failure, inspect the first failing stage and redacted location, stop the job if needed, verify both queues and running workers are clear, cancel only owned tasks and reconcile spending before a new dispatch. Check the [recovery procedure](hosted.md#stop-and-recover). Preserve failures alongside successful evidence.

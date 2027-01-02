"""Run via sentinel-hosted.yml only. No fallback targets, mocks or local server."""

import asyncio
import hashlib
import json
import os
import random
import re
import statistics
import time
import traceback
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from hosted_authorization import SUITES, GateError, validate
from hosted_evidence import PAIRED_PROTOCOL, benchmark, benchmark_issues, measured, publish, stats
from playwright.async_api import async_playwright, expect

UI = "https://sentinel-ai-private.vercel.app"
API = "https://172.198.142.166.sslip.io"
WS = API.replace("https:", "wss:") + "/ws/run"
STATUS = "/api/evaluations/status?compact=true"
HISTORY = "/api/history?limit=10"
HEALTH = "/api/health"
env = os.environ
profile = env["STAGE"]
plan = SUITES.get(profile, (profile,))
stage = plan[0]
sha = env["GITHUB_SHA"]
tokens = [env["TOKEN_A"], env["TOKEN_B"]]
clock = time.monotonic


def begin(name):
    global stage, start, samples, report
    require(name in plan, "unauthorized-stage")
    stage = name
    start = clock()
    samples = []
    report = {
        "stage": stage,
        "profile": profile,
        "revision": sha,
        "run": env["GITHUB_RUN_ID"],
        "started": datetime.now(UTC).isoformat(),
        "passed": False,
        "checks": [],
        "samples": samples,
        "windows": [],
    }
    save()


def require(condition, code):
    if not condition:
        raise GateError(code)


def save():
    report["elapsed_s"] = round(clock() - start, 3)
    content = json.dumps(report, indent=2)
    Path("evidence").mkdir(exist_ok=True)
    Path(f"evidence/{stage}.json").write_text(content, encoding="utf8")
    Path("hosted-result.json").write_text(content, encoding="utf8")


def checkpoint(name):
    report["checks"].append(name)
    save()
    print("Passed", name, flush=True)


class Revision(HTMLParser):
    value = None

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "meta" and fields.get("name") == "sentinel-release":
            self.value = fields.get("content")


async def api(path, user=0, *, expected=(200,), body=None, binary=False, label=None, window=None):
    headers = {"Origin": UI, "Cache-Control": "no-cache"}
    if user is not None:
        headers["Authorization"] = "Bearer " + tokens[user]
    t = clock()
    sample = {"at_s": round(t - start, 3), "route": label or path, "status": 0}
    if window is not None:
        sample["window"] = window
    samples.append(sample)
    try:
        if body is not None:
            r = await client.post(API + path, headers=headers, json=body)
        else:
            r = await client.get(API + path, headers=headers)
        sample.update(status=r.status_code, size=len(r.content))
        require(r.status_code in expected, "http-status")
        if r.status_code != 200:
            return None
        if binary:
            return r.content
        data = r.json()
        if path == STATUS:
            require(
                type(data.get("running")) is bool
                and "summary_json" not in data
                and data.get("last_result") is None,
                "poll-contract",
            )
        if path == HISTORY:
            require(isinstance(data, list) and len(data) <= 10, "history-contract")
        if path == HEALTH:
            require(data.get("status") == "ok", "health")
        return data
    finally:
        sample["ms"] = round(1000 * (clock() - t), 2)


async def drain(seconds=30):
    t = clock()
    while True:
        metrics = await api("/api/metrics")
        if all(metrics["jobs"][k + "_active_or_queued"] == 0 for k in ("interactive", "eval")):
            report.setdefault("drain_ms", []).append(round((clock() - t) * 1000))
            return metrics["counters"]
        require(clock() - t < seconds, "queue-not-drained")
        await asyncio.sleep(2)


async def identity():
    r = await client.get(UI + "/", headers={"Cache-Control": "no-cache"})
    parser = Revision()
    parser.feed(r.text)
    require(r.status_code == 200 and parser.value == sha, "ui-revision")
    await api("/api/release", None, expected=(401,))
    people = [await api("/api/release", i) for i in range(2)]
    require(people[0]["owner"] != people[1]["owner"], "distinct-users")
    for p in people:
        require(p["revision"] == sha, "api-revision")
        require(
            p["role"] == "user"
            and p["auth"]
            and p["shared"]
            and p["isolation"]
            and not p["network"],
            "deployment-policy",
        )
    report["worker_ready"] = all(p["worker_ready"] for p in people)
    if profile in SUITES or stage not in ("browser", "reads", "soak", "reference"):
        require(report["worker_ready"], "isolated-worker-unavailable")
    checkpoint("revision-and-policy")


async def reference():
    """One warm-up and five identical read cycles, independent of offline CI timing."""
    trials = []
    for i in range(6):
        began = clock()
        for user in (0, 1):
            await api(HEALTH, user)
            compact = await api(STATUS, user)
            full = await api("/api/evaluations/status", user)
            for field in ("job_id", "status", "running", "progress", "total", "revision"):
                require(compact[field] == full[field], "compact-status-mismatch")
            await api(HISTORY, user)
        elapsed = round(1000 * (clock() - began), 2)
        if i:
            trials.append(elapsed)
        else:
            report["warmup_ms"] = elapsed
        await asyncio.sleep(2)
    report["reference"] = {
        "trials_ms": trials,
        "median_ms": statistics.median(trials),
        "range_ms": [min(trials), max(trials)],
    }
    checkpoint("reference")


async def load():
    rng = random.Random(105)
    lock = asyncio.Lock()
    next_request = clock()
    routes = [STATUS] * 5 + [HISTORY] * 4 + [HEALTH]
    ramp = [(1, 30), (2, 45), (4, 60), (6, 90), (2, 30)]
    windows = [(3, 600)] if stage == "soak" else ramp
    if profile in SUITES:
        windows = [(3, 300)] * 3 if stage == "soak" else ramp * 3
    for users, seconds in windows:
        initial = len(samples)
        began = clock()
        end = began + seconds

        async def reader(i, end=end, initial=initial):
            nonlocal next_request
            await asyncio.sleep(i * 0.35)
            while clock() < end:
                async with lock:
                    due = max(next_request, clock())
                    if due >= end:
                        return
                    await asyncio.sleep(max(0, due - clock()))
                    next_request = clock() + 0.25
                t = clock()
                await api(rng.choice(routes), i % 2, window=len(report["windows"]) + 1)
                require(clock() - t <= 5, "slow-read")
                # Stop early on sustained degradation during the longer windows.
                if len(samples) - initial >= 30:
                    recent = [s["ms"] for s in samples[-30:] if "ms" in s]
                    if len(recent) >= 25:
                        require(stats(recent)["p95_ms"] <= 1500, "rolling-p95-limit")
                await asyncio.sleep(rng.uniform(1.5, 4.5))

        async with asyncio.TaskGroup() as group:
            for i in range(users):
                group.create_task(reader(i))
        window = samples[initial:]
        require(len(window) >= 5, "insufficient-samples")
        elapsed = clock() - began
        summary = stats([item["ms"] for item in window])
        report["windows"].append(
            {
                "users": users,
                "seconds": round(elapsed, 2),
                "achieved_rps": round(len(window) / elapsed, 3),
                "overall": summary,
                "routes": {
                    k: stats([r["ms"] for r in window if r["route"] == k])
                    for k in {item["route"] for item in window}
                },
            }
        )
        save()
        require(summary["p95_ms"] <= 1500 and summary["p99_ms"] <= 3000, "latency-limit")
        await identity()
        await drain(0)
    checkpoint("read-traffic")


async def open_page(browser, user, mobile=False):
    context = await browser.new_context(
        viewport={"width": 390, "height": 844} if mobile else {"width": 1440, "height": 900},
        service_workers="block",
        storage_state={
            "cookies": [],
            "origins": [
                {"origin": UI, "localStorage": [{"name": "sentinel_token", "value": tokens[user]}]}
            ],
        },
    )
    page = await context.new_page()
    page.set_default_timeout(15000)
    failures, sockets, polls = [], [], []
    page.on("pageerror", lambda _: failures.append("js"))
    page.on("websocket", lambda socket: sockets.append(socket))

    def observe(response):
        if response.status >= 400 and response.url.startswith((UI + "/", API + "/")):
            failures.append("http")
        if response.url == API + STATUS:
            polls.append(response.status)

    page.on("response", observe)

    async def guard(route):
        request = route.request
        url = urlsplit(request.url)
        origin = f"{url.scheme}://{url.netloc}"
        if (
            url.scheme != "https"
            or url.hostname in ("localhost", "127.0.0.1", "::1")
            or (request.is_navigation_request() and origin != UI)
            or (request.resource_type in ("fetch", "xhr") and origin not in (API, UI))
            or ("authorization" in request.headers and origin != API)
        ):
            failures.append("unexpected-origin")
            await route.abort()
        else:
            await route.continue_()

    await context.route("**/*", guard)
    t = clock()
    await page.goto(UI + "/", wait_until="domcontentloaded")
    await expect(page.locator('meta[name="sentinel-release"]')).to_have_attribute("content", sha)
    button = page.get_by_role("button", name="Start", exact=True)
    await button.wait_for()
    report.setdefault("start_visible_ms", []).append(round(1000 * (clock() - t)))
    await button.click()
    await page.get_by_role("button", name="Start the Process").wait_for()
    require(not failures and not sockets, "initial-browser-errors")
    return page, failures, sockets, polls


async def journey(browser, mobile):
    began = clock()
    page, failures, sockets, polls = await open_page(browser, int(mobile), mobile)
    submit = page.get_by_role("button", name="Start the Process")
    goal = page.get_by_placeholder(re.compile("recursive Fibonacci"))
    await expect(submit).to_be_disabled()
    await goal.fill("  ")
    await expect(submit).to_be_disabled()
    await goal.fill("Sum a list of integers")
    await page.get_by_placeholder(re.compile("Optional code")).fill("19 23")
    await expect(submit).to_be_enabled()
    await page.get_by_role("button", name="View simulated demo").click()
    await expect(page.get_by_role("heading", name=re.compile("Simulated demo"))).to_be_visible()
    await page.get_by_role("button", name="Close demo").click()
    async with (
        page.expect_response(API + STATUS) as response,
        page.expect_response(API + "/api/evaluations") as listing,
    ):
        await page.get_by_role("button", name="Evaluation Lab").click()
    require((await response.value).ok and (await listing.value).ok, "lab")
    await page.get_by_role("button", name="Exit Lab").click()
    await submit.wait_for()
    count = len(polls)
    await asyncio.sleep(7)
    require(len(polls) == count and not failures and not sockets, "idle-leak")
    await page.context.close()
    report.setdefault("journeys", []).append(
        [
            browser.browser_type.name,
            "390x844" if mobile else "1440x900",
            report["start_visible_ms"][-1],
            round(1000 * (clock() - began)),
        ]
    )
    checkpoint("mobile" if mobile else "desktop")


def safe_id(value):
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value), "identifier")
    return value


async def ownership(run, user, status):
    path = "/api/runs/" + safe_id(run)
    row = await api(path, user, label="own-run")
    require(row["status"] == status, "run-status")
    await api(path, 1 - user, expected=(403, 404), label="other-run")
    other = await api(HISTORY, 1 - user)
    require(all(r.get("run_id") != run for r in other), "history-leak")
    return row


def verified_usage(usage, failures):
    try:
        return measured(usage)
    except GateError:
        report.setdefault("incomplete_usage", []).append({
            k: usage.get(k) if type(usage.get(k)) is int else None
            for k in ("measured_tokens", "unknown_usage_calls", "unknown_cost_calls",
                      "failed_calls", "calls")
        })
        report["incomplete_usage"][-1]["provider_failures"] = [
            code for code in (failures or [])
            if code in ("timeout", "rate_limit", "auth_permanent", "bad_request", "transient")
        ]
        raise


async def form_completion(browser):
    page, failures, sockets, _ = await open_page(browser, 1)
    done = asyncio.get_running_loop().create_future()

    def inspect_frame(raw):
        msg = json.loads(raw)
        if msg["type"] in ("completed", "error", "needs_human_review", "storage_error"):
            if done.done():
                failures.append("extra-terminal")
            else:
                done.set_result(msg)

    page.on("websocket", lambda sock: sock.on("framereceived", inspect_frame))
    await page.get_by_placeholder(re.compile("Optional code")).fill("12 15 18 20 25")
    await page.get_by_placeholder(re.compile("recursive Fibonacci")).fill(
        "Run Python to read daily sales from input.txt and print the total and median."
    )
    began = clock()
    await page.get_by_role("button", name="Start the Process").click()
    event = await asyncio.wait_for(done, 240)
    result = event.get("result") or {}
    require(
        event["type"] == "completed"
        and result.get("status") == "succeeded"
        and result.get("success") is True
        and result.get("provenance") == "live"
        and result.get("run_id") == event.get("run_id"),
        "form-result",
    )
    await page.get_by_role("button", name="Show the Final Output").click()
    await expect(page.get_by_text("Final Report", exact=True).first).to_be_visible()
    elapsed = round(1000 * (clock() - began))
    await page.get_by_role("button", name="Back to Graph").click()
    await expect(page.get_by_role("button", name="Show the Final Output")).to_be_visible()
    require(not failures and len(sockets) == 1 and sockets[0].url == WS, "form-browser")
    await ownership(event["run_id"], 1, "succeeded")
    usage = verified_usage(result["usage"], (result.get("metrics") or {}).get("provider_failures"))
    report["form"] = {"elapsed_ms": elapsed, **usage}
    await page.context.close()
    await drain()
    checkpoint("form-completion")


async def cancel_ui(browser):
    page, failures, sockets, _ = await open_page(browser, 0)
    first = asyncio.Event()
    terminal = asyncio.Event()
    frames = []

    def observe(raw):
        data = json.loads(raw)
        frames.append((data.get("run_id"), data.get("seq"), data.get("type")))
        first.set()
        if data.get("type") == "completed":
            terminal.set()

    page.on("websocket", lambda sock: sock.on("framereceived", observe))
    await page.get_by_placeholder(re.compile("recursive Fibonacci")).fill(
        "Write a Python function computing the median of a list and test three examples."
    )
    await page.get_by_role("button", name="Start the Process").click()
    await asyncio.wait_for(first.wait(), 25)
    require(len(sockets) == 1 and sockets[0].url == WS, "socket-target")
    t = clock()
    await page.get_by_role("button", name="Cancel Run").click()
    await asyncio.wait_for(terminal.wait(), 10)
    report["cancel_ack_ms"] = round(1000 * (clock() - t))
    await expect(page.get_by_role("alert")).to_contain_text(re.compile("cancel", re.I))
    await page.get_by_role("button", name="Back to task").click()
    await page.get_by_role("button", name="Start the Process").wait_for()
    require(
        not failures
        and len(sockets) == 1
        and sum(kind == "completed" for _, _, kind in frames) == 1,
        "cancel-ui",
    )
    await ownership(frames[-1][0], 0, "cancelled")
    await page.context.close()
    await drain()
    checkpoint("cancel-and-release")


# Use the public socket from the deployed page for criteria unavailable in the UI form.
SOCKET = r"""async ([url,payload]) => new Promise(resolve=>{
 const token=localStorage.getItem("sentinel_token");
 const encoded=btoa(String.fromCharCode(...new TextEncoder().encode(token)))
   .replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");
 const s=new WebSocket(url,["sentinel.v2","auth."+encoded]);
 let seq=0,id=null,n=0,first=null,done=false;
 const t=performance.now();
 const fail=code=>{
   if(done) return;
   done=true;clearTimeout(timer);s.close();resolve({failure:code});
 };
 const timer=setTimeout(()=>fail("timeout"),240000);
 s.onopen=()=>{
   if(s.protocol!=="sentinel.v2") return fail("protocol");
   s.send(JSON.stringify(payload));
 };
 s.onerror=()=>fail("transport");
 s.onclose=()=>fail("closed");
 s.onmessage=e=>{
   try {
     const m=JSON.parse(e.data);
     first??=performance.now()-t;
     id??=m.run_id;
     if(m.type==="storage_error") return fail("storage");
     if(m.type==="error") return fail("server");
     if(m.type==="needs_human_review"){
       const failures=m.context_summary?.prior_failures;
       const blocked=Array.isArray(failures)&&failures.some(f=>f?.kind==="safety_violation");
       return fail(blocked?"review-safety":"review");
     }
     if(!id||m.run_id!==id) return fail("identity");
     if(!Number.isInteger(m.seq)||m.seq<=seq) return fail("sequence");
     seq=m.seq;n++;
     if(m.type==="completed"){
       const r=m.result;
       if(!r) return fail("payload");
       done=true;clearTimeout(timer);s.close();
       resolve({id,n,first,elapsed:performance.now()-t,status:r.status,success:r.success,
         provenance:r.provenance,verification:r.verification,checks:r.verification_report?.checks,
         usage:r.usage,run:r.run_id,providerFailures:r.metrics?.provider_failures});
     }
   } catch {fail("payload")}
 };
})"""


async def verified(browser, user, barrier=None):
    page, failures, sockets, _ = await open_page(browser, user)
    answer = "42" if user == 0 else "31"
    request = {
        "type": "start",
        "mode": "multi",
        "goal": "Write and run Python to read the two integers "
        "from input.txt, print only their sum and write that number to sum.txt.",
        "input": "19 23" if user == 0 else "11 20",
        "outputs": ["sum.txt"],
        "acceptance": ["stdout equals " + answer],
    }
    if barrier:
        await asyncio.wait_for(barrier.wait(), timeout=30)
    began = clock()
    result = await page.evaluate(SOCKET, [WS, request])
    ended = clock()
    if "failure" in result:
        code = result["failure"]
        require(
            code in (
                "timeout", "protocol", "transport", "closed", "storage", "server",
                "review", "review-safety", "identity", "sequence", "payload",
            ),
            "live-socket",
        )
        raise GateError("live-socket-" + code)
    require(len(sockets) == 1 and sockets[0].url == WS and not failures, "browser-socket")
    require(result["id"] == result["run"], "live-run-id")
    require(result["provenance"] == "live", "live-provenance")
    if result["status"] != "succeeded" or result["success"] is not True:
        usage = result.get("usage") or {}
        if usage.get("failed_calls") and usage.get("failed_calls") == usage.get("calls"):
            raise GateError("live-all-provider-calls-failed")
        if result.get("verification") == "failed":
            raise GateError("live-verification-failed")
        raise GateError("live-outcome")
    require(result["verification"] == "passed", "live-verification-incomplete")
    require(
        any(
            c["kind"] == "stdout_equals"
            and c["status"] == "passed"
            and c["observed"] == repr(answer)
            for c in result["checks"]
        ),
        "stdout-evidence",
    )
    usage = verified_usage(result["usage"], result.get("providerFailures"))
    row = await ownership(result["id"], user, "succeeded")
    artifact = next(a for a in row["artifacts"] if a["path"] == "sum.txt")
    path = "/api/runs/" + result["id"] + "/artifacts/" + safe_id(artifact["artifact_id"])
    raw = await api(path, user, binary=True, label="own-file")
    require(
        hashlib.sha256(raw).hexdigest() == artifact["sha256"]
        and len(raw) == artifact["byte_count"]
        and raw.strip() == answer.encode(),
        "artifact-integrity",
    )
    await api(path, 1 - user, expected=(403, 404), label="other-file")
    report.setdefault("live", []).append(
        {
            "first_ms": result["first"],
            "start_offset_ms": round((began - start) * 1000),
            "end_offset_ms": round((ended - start) * 1000),
            "elapsed_ms": result["elapsed"],
            "events": result["n"],
            **usage,
        }
    )
    await page.context.close()
    checkpoint("verified-user-" + str(user))


async def evaluation(cancel):
    require(not (await api(STATUS))["running"], "eval-busy")
    body = (
        {
            "custom_goals": [
                {
                    "id": "sum105",
                    "spec": "Write Python to print the sum of 19 and 23.",
                    "acceptance": ["stdout equals 42"],
                }
            ]
        }
        if cancel
        else {"protocol": PAIRED_PROTOCOL}
    )
    job = await api("/api/evaluations/run", body=body)
    require(job["status"] == "started", "eval-start")
    job_id = safe_id(job["job_id"])
    path = "/api/evaluations/" + job_id + "/cancel"
    finished = False
    try:
        if cancel:
            await api(path, 1, body={}, expected=(404,), label="foreign-cancel")
            require(
                (await api(path, body={}, label="cancel"))["status"] == "cancelling", "eval-cancel"
            )
        async with asyncio.timeout(60 if cancel else 2100):
            progress = -1
            while True:
                state = await api(STATUS)
                require(state["job_id"] == job_id, "eval-identity")
                if (
                    not cancel and type(state.get("progress")) is int
                    and state["progress"] > progress
                ):
                    progress = state["progress"]
                    report["evaluation_progress"] = progress
                    save()
                    print("Evaluation progress", progress, flush=True)
                if not state["running"]:
                    finished = True
                    break
                await asyncio.sleep(2 if cancel else 10)
        require(state["status"] == ("cancelled" if cancel else "completed"), "eval-terminal")
        if not cancel:
            full = await api("/api/evaluations/status")
            require(full["job_id"] == job_id, "summary-identity")
            summary = full["last_result"]
            pairs = summary["paired_comparison"]
            rows = summary["runs"]
            report["protocol"] = PAIRED_PROTOCOL
            report["unstarted_arms"] = summary["unstarted_arms"]
            report["benchmark_issues"] = benchmark_issues(rows)
            report["benchmark"] = {
                k: pairs[k]
                for k in (
                    "paired_count",
                    "excluded_count",
                    "unknown_cost_pairs",
                    "both_verified",
                    "both_failed",
                    "rescued_on_vs_off",
                    "regressed_on_vs_off",
                )
            }
            save()
            if report["benchmark_issues"]:
                print("Benchmark stopped", report["benchmark_issues"], flush=True)
                for issue in report["benchmark_issues"]:
                    if issue["quota"].get("stop"):
                        raise GateError(issue["quota"]["stop"])
                raise GateError("incomplete-observation")
            require(
                summary["total_goals"] == 10
                and summary["unstarted_arms"] == 0
                and len(rows) == 20
                and pairs["paired_count"] == 10
                and not pairs["excluded_count"]
                and not pairs["unknown_cost_pairs"]
                and all(
                    r["fixture_digest"]
                    and r["acceptance_digest"]
                    and r["model_ids"]
                    and r["provenance"] == "live"
                    for r in rows
                ),
                "pair-integrity",
            )
            report["paired"] = benchmark(rows, pairs)
        await drain()
        checkpoint("evaluation-cancel" if cancel else "paired-baseline")
    finally:
        if not finished:
            await api(path, body={}, expected=(200, 404), label="cleanup-cancel")


async def main():
    global client
    binding = validate(env)
    require(env.get("REVIEWED_RUN") == binding, "review-binding-mismatch")
    require(all(t and t.strip() == t for t in tokens) and tokens[0] != tokens[1], "credentials")
    async with httpx.AsyncClient(timeout=15, trust_env=False, follow_redirects=False) as client:
        await identity()
        await api(HEALTH)
        before = await drain(0)
        for user in (0, 1):
            require(not (await api(STATUS, user))["running"], "eval-active")
            await api(HISTORY, user)
        checkpoint("idle")
        if stage == "reference":
            await reference()
        elif stage in ("reads", "soak"):
            await load()
        elif stage in ("browser", "live", "mixed"):
            async with async_playwright() as pw:
                engines = (
                    [pw.chromium, pw.firefox, pw.webkit] if stage == "browser" else [pw.chromium]
                )
                for engine in engines:
                    browser = await engine.launch()
                    report.setdefault("engines", []).append([engine.name, browser.version])
                    try:
                        if stage == "browser":
                            for _ in range(3 if profile in SUITES else 1):
                                for mobile in (False, True):
                                    await journey(browser, mobile)
                        elif stage == "live":
                            await cancel_ui(browser)
                            await identity()
                            await verified(browser, 0)
                            if profile == "full-rigorous":
                                await drain()
                                await identity()
                                await form_completion(browser)
                        else:
                            barrier = asyncio.Barrier(2)
                            async with asyncio.TaskGroup() as group:
                                for user in (0, 1):
                                    group.create_task(verified(browser, user, barrier))
                                group.create_task(journey(browser, False))
                            tasks = report["live"]
                            overlap = min(t["end_offset_ms"] for t in tasks) - max(
                                t["start_offset_ms"] for t in tasks
                            )
                            require(len(tasks) == 2 and overlap > 0, "missing-client-overlap")
                            report["client_overlap_ms"] = overlap
                    finally:
                        await browser.close()
        elif stage in ("eval-cancel", "baseline"):
            await evaluation(stage == "eval-cancel")
        after = await drain()
        report["counter_delta"] = {k: after[k] - before[k] for k in before}
        delta = report["counter_delta"]
        require(all(v >= 0 for v in delta.values()), "counter-reset")
        require(delta["unknown_cost_runs"] == 0, "unknown-cost")
        for key in ("storage_failures", "provider_degraded", "spend_rejections", "exporter_errors"):
            require(delta[key] == 0, key)
        if stage in ("reads", "browser", "reference", "soak", "preflight"):
            require(delta["runs_started"] == delta["runs_completed"] == 0, "unexpected-work")
        await identity()
        report["passed"] = True
        checkpoint("final-drain-and-revision")


def execute():
    reports = []
    try:
        for name in plan:
            if profile == "full-rigorous" and name in ("mixed", "eval-cancel", "baseline"):
                # Isolate provider windows between scenarios, outside measured task times.
                print("Waiting 61 seconds before", name, flush=True)
                time.sleep(61)
            begin(name)
            reports.append(report)
            print("Starting", name, flush=True)
            asyncio.run(main())
    except Exception as exc:
        while isinstance(exc, ExceptionGroup):
            exc = exc.exceptions[0]
        report["passed"] = False
        report["error"] = str(exc) if isinstance(exc, GateError) else type(exc).__name__
        report["location"] = [
            f"{frame.name}:{frame.lineno}"
            for frame in traceback.extract_tb(exc.__traceback__)
            if frame.filename == __file__
        ]
        save()
        print("Stopped", stage, report["error"], report["location"])
        raise SystemExit(1) from None
    finally:
        if reports:
            publish(reports, plan, profile)


if __name__ == "__main__":
    execute()

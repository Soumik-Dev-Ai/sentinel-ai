"""Run via sentinel-hosted.yml only. No fallback targets, mocks or local server."""

import asyncio
import hashlib
import json
import math
import os
import random
import re
import statistics
import time
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.async_api import async_playwright, expect

UI = "https://sentinel-ai-private.vercel.app"
API = "https://172.198.142.166.sslip.io"
WS = API.replace("https:", "wss:") + "/ws/run"
STATUS = "/api/evaluations/status?compact=true"
HISTORY = "/api/history?limit=10"
HEALTH = "/api/health"
env = os.environ
stage = env["STAGE"]
sha = env["GITHUB_SHA"]
tokens = [env["TOKEN_A"], env["TOKEN_B"]]
clock = time.monotonic
start = clock()
samples = []
report = {
    "stage": stage,
    "revision": sha,
    "started": datetime.now(UTC).isoformat(),
    "run": env["GITHUB_RUN_ID"],
    "passed": False,
    "checks": [],
    "samples": samples,
    "windows": [],
}


class GateError(Exception):
    pass


def require(condition, code):
    if not condition:
        raise GateError(code)


def save():
    report["elapsed_s"] = round(clock() - start, 3)
    Path("hosted-result.json").write_text(json.dumps(report, indent=2), encoding="utf8")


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


def stats(values):
    ordered = sorted(values)
    return {
        "count": len(values),
        **{f"p{p}_ms": ordered[math.ceil(len(values) * p / 100) - 1] for p in (50, 95, 99)},
        "max_ms": ordered[-1],
    }


async def api(path, user=0, *, expected=(200,), body=None, binary=False, label=None):
    headers = {"Origin": UI, "Cache-Control": "no-cache"}
    if user is not None:
        headers["Authorization"] = "Bearer " + tokens[user]
    t = clock()
    sample = {"at_s": round(t - start, 3), "route": label or path, "status": 0}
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
    if stage not in ("browser", "reads", "soak", "reference"):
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
    for users, seconds in (
        [(3, 600)] if stage == "soak" else [(1, 30), (2, 45), (4, 60), (6, 90), (2, 30)]
    ):
        initial = len(samples)
        began = clock()
        end = began + seconds

        async def reader(i, end=end):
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
                await api(rng.choice(routes), i % 2)
                require(clock() - t <= 5, "slow-read")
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
SOCKET = r"""async ([url,payload]) => new Promise((resolve,reject)=>{
 const token=localStorage.getItem("sentinel_token");
 const encoded=btoa(String.fromCharCode(...new TextEncoder().encode(token)))
   .replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");
 const s=new WebSocket(url,["sentinel.v2","auth."+encoded]);
 let seq=0,id=null,n=0,first=null,done=false;
 const t=performance.now();
 const fail=()=>{clearTimeout(timer);s.close();reject(Error("socket failure"))};
 const timer=setTimeout(fail,240000);
 s.onopen=()=>{if(s.protocol!=="sentinel.v2") return fail();s.send(JSON.stringify(payload))};
 s.onerror=fail;
 s.onclose=()=>{if(!done) fail()};
 s.onmessage=e=>{
   try {
     const m=JSON.parse(e.data);
     first??=performance.now()-t;
     id??=m.run_id;
     if(!id||m.run_id!==id||!Number.isInteger(m.seq)||m.seq<=seq||
        ["error","needs_human_review","storage_error"].includes(m.type)) return fail();
     seq=m.seq;n++;
     if(m.type==="completed"){
       done=true;clearTimeout(timer);s.close();
       const r=m.result;
       resolve({id,n,first,elapsed:performance.now()-t,status:r.status,success:r.success,
         provenance:r.provenance,verification:r.verification,checks:r.verification_report?.checks,
         usage:r.usage,run:r.run_id});
     }
   } catch {fail()}
 };
})"""


async def verified(browser, user):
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
    result = await page.evaluate(SOCKET, [WS, request])
    require(len(sockets) == 1 and sockets[0].url == WS and not failures, "browser-socket")
    require(
        result["id"] == result["run"]
        and result["status"] == "succeeded"
        and result["success"] is True
        and result["provenance"] == "live"
        and result["verification"] == "passed",
        "live-outcome",
    )
    require(
        any(
            c["kind"] == "stdout_equals"
            and c["status"] == "passed"
            and c["observed"] == repr(answer)
            for c in result["checks"]
        ),
        "stdout-evidence",
    )
    usage = result["usage"]
    require(
        usage["cost_verified"]
        and not usage["has_unknown_usage"]
        and not usage["has_unknown_cost"]
        and usage["estimated_tokens"] == 0
        and usage["measured_tokens"] > 0
        and usage["pending_reserved_tokens"] == 0,
        "billing",
    )
    report.setdefault("live", []).append(
        {
            "first_ms": result["first"],
            "elapsed_ms": result["elapsed"],
            "events": result["n"],
            "tokens": usage["measured_tokens"],
            "cost_usd": usage["total_cost_usd"],
        }
    )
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
        else {}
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
            while True:
                state = await api(STATUS)
                require(state["job_id"] == job_id, "eval-identity")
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
            require(
                summary["total_goals"] == 10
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
        await drain()
        checkpoint("evaluation-cancel" if cancel else "paired-baseline")
    finally:
        if not finished:
            await api(path, body={}, expected=(200, 404), label="cleanup-cancel")


async def main():
    global client
    require(
        env.get("GITHUB_ACTIONS") == "true"
        and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and re.fullmatch("[a-f0-9]{40}", sha)
        and env.get("APPROVED_SHA") == sha,
        "approval",
    )
    require(all(t and t.strip() == t for t in tokens) and tokens[0] != tokens[1], "credentials")
    require(
        stage
        in (
            "preflight",
            "browser",
            "reference",
            "reads",
            "soak",
            "live",
            "mixed",
            "eval-cancel",
            "baseline",
        ),
        "stage",
    )
    if stage in ("live", "mixed", "eval-cancel", "baseline"):
        paid_approval = (env.get("PAID_APPROVAL") or "").strip()
        paid_limit = (env.get("HARD_LIMIT_USD") or "").strip()
        require(
            paid_approval == sha + "/" + stage + "/" + env["GITHUB_RUN_ID"]
            and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and bool(paid_limit)
            and float(paid_limit) > 0
            and math.isfinite(float(paid_limit)),
            "paid-approval",
        )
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
                            for mobile in (False, True):
                                await journey(browser, mobile)
                        elif stage == "live":
                            await cancel_ui(browser)
                            await identity()
                            await verified(browser, 0)
                        else:
                            async with asyncio.TaskGroup() as group:
                                for user in (0, 1):
                                    group.create_task(verified(browser, user))
                                group.create_task(journey(browser, False))
                    finally:
                        await browser.close()
        elif stage in ("eval-cancel", "baseline"):
            await evaluation(stage == "eval-cancel")
        after = await drain()
        report["counter_delta"] = {k: after[k] - before[k] for k in before}
        require(report["counter_delta"]["unknown_cost_runs"] == 0, "unknown-cost")
        await identity()
        report["passed"] = True
        checkpoint("final-drain-and-revision")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        while isinstance(exc, ExceptionGroup):
            exc = exc.exceptions[0]
        report["error"] = str(exc) if isinstance(exc, GateError) else type(exc).__name__
        save()
        print("Stopped", report["error"])
        raise SystemExit(1) from None

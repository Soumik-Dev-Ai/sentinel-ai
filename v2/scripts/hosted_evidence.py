"""Redacted measurements from a single hosted dispatch. No network access."""

import csv
import hashlib
import json
import math
import os
import statistics
from pathlib import Path

from hosted_authorization import GateError

PAIRED_PROTOCOL = "paired-single-task-v1"


def quota_evidence(row):
    """Only publish numeric counters and reviewed issue labels."""
    values = row.get("provider_quota") or {}
    fields = (
        "limit_requests", "remaining_requests", "reset_requests_s",
        "limit_tokens", "remaining_tokens", "reset_tokens_s",
        "required_requests", "retry_after_s",
    )
    result = {k: values[k] for k in fields if type(values.get(k)) is int and values[k] >= 0}
    if values.get("stop") in (
        "groq_daily_request_shortfall", "groq_http_429", "groq_pacing_deadline"
    ):
        result["stop"] = values["stop"]
    return result


def benchmark_issues(rows):
    """Keep bounded diagnostics even when the evidence gate rejects a partial run."""
    issues = []
    for row in rows:
        codes = [
            code for code in row.get("provider_failures", [])
            if code in ("timeout", "rate_limit", "auth_permanent", "bad_request", "transient")
        ][:6]
        if row.get("dispatch_blocked"):
            codes.append("dispatch_blocked")
        quota = quota_evidence(row)
        if "stop" in quota:
            codes.append(quota["stop"])
        if not row.get("model_ids"):
            codes.append("no_model")
        elif len(row["model_ids"]) != 1:
            codes.append("mixed_models")
        if row.get("protocol") != PAIRED_PROTOCOL or not row.get("config_digest"):
            codes.append("invalid_protocol")
        status = row.get("status")
        if status in ("timed_out", "cancelled"):
            codes.append(status)
        elif not (
            (status == "succeeded" and row.get("verification") == "passed")
            or (
                status == "failed" and row.get("verification") == "failed"
                and str(row.get("reason")).startswith("verification_failed:")
            )
        ):
            codes.append("incomplete_outcome")
        usage = row.get("usage") or {}
        try:
            measured(usage)
        except GateError:
            codes.append("incomplete_usage")
        if codes:
            goal = row.get("goal_id")
            issues.append({
                "goal": goal if goal in {f"goal_{n}" for n in range(1, 11)} else "unknown",
                "enabled": row.get("self_correction_enabled") is True,
                "codes": codes,
                "quota": quota,
                "measured_tokens": int(usage.get("measured_tokens") or 0),
            })
    return issues


def stats(values):
    ordered = sorted(values)
    if not ordered or not all(math.isfinite(v) and v >= 0 for v in ordered):
        raise GateError("invalid-timing")
    return {
        "count": len(values),
        **{f"p{p}_ms": ordered[math.ceil(len(values) * p / 100) - 1] for p in (50, 95, 99)},
        "max_ms": ordered[-1],
    }


def measured(usage):
    cost = usage.get("total_cost_usd")
    if not (
        usage.get("cost_verified") is True
        and usage.get("has_unknown_usage") is False
        and usage.get("has_unknown_cost") is False
        and usage.get("estimated_tokens") == 0
        and usage.get("pending_reserved_tokens") == 0
        and usage.get("measured_tokens", 0) > 0
        and usage["measured_tokens"] == usage.get("total_tokens")
        and isinstance(cost, (int, float))
        and math.isfinite(cost)
        and cost >= 0
    ):
        raise GateError("incomplete-usage")
    return {"tokens": usage["measured_tokens"], "cost_usd": cost}


def benchmark(rows, counts):
    """Match arms independently so a missing, duplicated or incompatible pair fails closed."""
    if benchmark_issues(rows):
        raise GateError("incomplete-observation")
    if len({r["config_digest"] for r in rows}) != 1:
        raise GateError("unmatched-config")
    if len({r["model_ids"][0] for r in rows}) != 1:
        raise GateError("unmatched-model")
    groups = {}
    evidence = []
    for r in rows:
        key = r["pair_id"]
        arm = r["self_correction_enabled"]
        if not key or type(arm) is not bool or arm in groups.setdefault(key, {}):
            raise GateError("duplicate-or-invalid-arm")
        if not r["model_ids"] or r["provenance"] != "live":
            raise GateError("missing-live-model")
        if r["verification"] == "passed" and not (
            r["status"] == "succeeded" and r["success"] is True
        ):
            raise GateError("inconsistent-verification")
        seconds = r["elapsed_seconds"]
        if not math.isfinite(seconds) or seconds <= 0:
            raise GateError("invalid-arm-duration")
        item = {
            "goal": r["goal_id"],
            "enabled": arm,
            "verified": r["verification"] == "passed",
            "elapsed_s": seconds,
            "fixture_digest": r["fixture_digest"],
            "acceptance_digest": r["acceptance_digest"],
            "models": sorted(r["model_ids"]),
            "quota": quota_evidence(r),
            **measured(r["usage"]),
        }
        groups[key][arm] = item
        evidence.append(item)
    if len(groups) != 10 or len({r["goal"] for r in evidence}) != 10:
        raise GateError("incomplete-goals")
    rescued = regressed = both = neither = 0
    for pair in groups.values():
        if set(pair) != {True, False}:
            raise GateError("incomplete-pair")
        on, off = pair[True], pair[False]
        if any(
            not on[k] or on[k] != off[k]
            for k in ("goal", "fixture_digest", "acceptance_digest", "models")
        ):
            raise GateError("unmatched-fixture-or-model")
        if on["verified"] and off["verified"]:
            both += 1
        elif on["verified"]:
            rescued += 1
        elif off["verified"]:
            regressed += 1
        else:
            neither += 1
    if [both, neither, rescued, regressed] != [
        counts[k]
        for k in ("both_verified", "both_failed", "rescued_on_vs_off", "regressed_on_vs_off")
    ]:
        raise GateError("benchmark-count-mismatch")
    return {
        "arms": evidence,
        "verified_on": both + rescued,
        "verified_off": both + regressed,
        "delta_pp": 10 * (rescued - regressed),
        "tokens": sum(x["tokens"] for x in evidence),
        "cost_usd": round(sum(x["cost_usd"] for x in evidence), 6),
        "mean_arm_s": round(statistics.mean(x["elapsed_s"] for x in evidence), 3),
    }


def workload(reports):
    records = []
    for report in reports:
        for i, w in enumerate(report["windows"], 1):
            rows = [s for s in report["samples"] if s.get("window") == i]
            if (
                not rows
                or any(s["status"] != 200 for s in rows)
                or stats([s["ms"] for s in rows]) != w["overall"]
            ):
                raise GateError("window-evidence-mismatch")
            records.extend(rows)
        if sum(w["overall"]["count"] for w in report["windows"]) != sum(
            "window" in sample for sample in report["samples"]
        ):
            raise GateError("unaccounted-workload")
    if not records:
        return {}
    return {
        "all": stats([s["ms"] for s in records]),
        **{
            path: stats([s["ms"] for s in records if s["route"] == path])
            for path in sorted({s["route"] for s in records})
        },
    }


def publish(reports, plan, profile, directory=Path("evidence")):
    directory.mkdir(exist_ok=True)
    first = reports[0]
    complete = tuple(r["stage"] for r in reports) == tuple(plan) and all(
        r["passed"] and r["revision"] == first["revision"] and r["run"] == first["run"]
        for r in reports
    )
    # Keep complete, same-run traffic windows when a later paid stage fails.
    measured_stages = [
        r for r in reports
        if r["passed"] and r["stage"] in ("reads", "soak")
        and r["run"] == first["run"] and r["revision"] == first["revision"]
    ]
    metrics = workload(measured_stages)
    run_url = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{first['run']}"
    lines = [
        f"# Sentinel V2 · {profile} · {'PASS' if complete else 'INCOMPLETE'}",
        f"Revision {first['revision']} · [Run {first['run']}]({run_url})",
        f"Started {first['started']}",
        "",
        "| Stage | Result | Seconds |",
        "|---|---|---:|",
    ]
    for i, name in enumerate(plan):
        if i >= len(reports):
            lines.append(f"| {name} | NOT RUN | — |")
            continue
        r = reports[i]
        lines.append(f"| {name} | {'PASS' if r['passed'] else 'FAILED'} | {r['elapsed_s']} |")
    lines += ["", "## Observations", ""]
    for r in reports:
        name = r["stage"]
        if r.get("error"):
            lines.append(f"- Stopped in {name} ({r['error']}). See the stage JSON.")
        for diagnostic in r.get("incomplete_usage", []):
            lines.append(
                f"- {name} measured {diagnostic['measured_tokens']} tokens across metered "
                f"calls only. {diagnostic['unknown_usage_calls']} calls lacked usage. "
                "Total usage and cost are unverified."
            )
        if r.get("journeys"):
            times = stats([j[2] for j in r["journeys"]])
            lines.append(f"- Start visible p50 {times['p50_ms']} ms, p95 {times['p95_ms']} ms.")
            lines.append(
                f"- {name} completed {len(r['journeys'])} browser journeys. See journeys.csv "
                "for viewport and start-button timings."
            )
        if "reference" in r:
            lines.append(
                "- Median of five eight-request cycles after warm-up was "
                f"{r['reference']['median_ms']} ms."
            )
        if "cancel_ack_ms" in r:
            lines.append(
                f"- UI cancellation acknowledged in {r['cancel_ack_ms']} ms. Queue checks are "
                "separate."
            )
        if "form" in r:
            lines.append(
                f"- Submitted through UI to visible report in {r['form']['elapsed_ms']} ms. "
                "Completion only, excluded from benchmark accuracy."
            )
        if "client_overlap_ms" in r:
            lines.append(f"- Two client requests overlapped for {r['client_overlap_ms']} ms.")
        if r.get("live"):
            for task in r["live"]:
                lines.append(
                    f"- {name} verified socket task with artifact in {task['elapsed_ms']:.0f} "
                    f"ms, {task['tokens']} measured tokens, USD {task['cost_usd']:.6f} modeled "
                    "cost."
                )
        if "paired" in r:
            p = r["paired"]
            b = r["benchmark"]
            lines += [
                f"- {PAIRED_PROTOCOL} verified {p['verified_on']}/10 with correction and "
                f"{p['verified_off']}/10 without ({p['delta_pp']:+d} percentage points).",
                f"- {b['rescued_on_vs_off']} improved and {b['regressed_on_vs_off']} "
                f"regressed. Mean duration {p['mean_arm_s']} s across 20 arms, {p['tokens']} "
                f"measured tokens, USD {p['cost_usd']:.6f} modeled cost.",
            ]
    lines += [
        "",
        "## Read windows",
        "",
        "| Stage | Readers | Seconds | Req/s | N | p50 ms | p95 ms | p99 ms | Max ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in reports:
        for w in r["windows"]:
            lines.append(
                "| "
                + " | ".join(
                    map(
                        str,
                        [
                            r["stage"],
                            w["users"],
                            w["seconds"],
                            w["achieved_rps"],
                            *w["overall"].values(),
                        ],
                    )
                )
                + " |"
            )
    if metrics:
        lines += [
            "",
            "## Pooled read latency" if complete else "## Read latency from passed stages only",
            "",
            "| Endpoint | N | p50 ms | p95 ms | p99 ms | Max ms |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for route, m in metrics.items():
            lines.append("| " + " | ".join(map(str, [route, *m.values()])) + " |")
    lines += [
        "",
        "Nearest-rank percentiles use individual workload requests only. Readers share two "
        "accounts. Browser measurements are desktop engines at two viewport sizes. Modeled "
        "costs exclude cancelled work and require invoice reconciliation.",
    ]
    if complete and metrics and {"soak", "reads"} <= set(plan):
        m = metrics["all"]
        peak = max(w["users"] for r in reports for w in r["windows"])
        lines += [
            "",
            "## Candidate résumé statement",
            "",
            f"Validated {m['count']:,} successful hosted API reads across a ramp to {peak} "
            f"simulated readers and a soak, with {m['p95_ms']:.2f} ms pooled p95 including "
            "health reads.",
        ]
        if "paired" in reports[-1]:
            p = reports[-1]["paired"]
            lines += [
                "",
                f"Compared ten paired tasks ({PAIRED_PROTOCOL}) and verified "
                f"{p['verified_on']}/10 with "
                f"correction and {p['verified_off']}/10 without ({p['delta_pp']:+d} points).",
            ]
    if not complete:
        lines += ["", "Partial execution. Do not quote it as a successful suite."]
    summary = "\n".join(lines) + "\n"
    (directory / "REPORT.md").write_text(summary, encoding="utf-8")
    with (directory / "requests.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        fields = ["window", "at_s", "route", "status", "size", "ms"]
        writer.writerow(["stage", *fields])
        for r in reports:
            for sample in r["samples"]:
                writer.writerow([r["stage"], *(sample.get(k, "") for k in fields)])
    with (directory / "journeys.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["stage", "engine", "viewport", "start_visible_ms", "journey_ms"])
        for r in reports:
            for row in r.get("journeys", []):
                writer.writerow([r["stage"], *row])
    (directory / "summary.json").write_text(
        json.dumps(
            {
                "passed": complete,
                "profile": profile,
                "run": first["run"],
                "revision": first["revision"],
                "read_metrics": metrics,
                "planned": plan,
                "completed": [r["stage"] for r in reports if r["passed"]],
            },
            indent=2,
        )
    )
    (directory / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n"
            for f in sorted(directory.iterdir())
            if f.is_file() and f.name != "SHA256SUMS"
        )
    )
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as step:
            step.write(summary)

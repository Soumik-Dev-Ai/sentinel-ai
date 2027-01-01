"""Validate the manual dispatch and GitHub's review of this exact workflow run."""

import json
import os
import re
import subprocess
from decimal import Decimal, InvalidOperation
from pathlib import Path

FREE_STEPS = ("preflight", "browser", "reference", "reads", "soak")
PAID_STEPS = ("live", "mixed", "eval-cancel", "baseline")
SUITES = {"full-free": FREE_STEPS, "full-rigorous": FREE_STEPS + PAID_STEPS}
READ_ONLY = {*FREE_STEPS, "full-free"}
PAID = {*PAID_STEPS, "full-rigorous"}


class GateError(Exception):
    """Only fixed, non-sensitive messages may be sent to workflow logs."""


def validate(env):
    if env.get("GITHUB_ACTIONS") != "true" or env.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
        raise GateError("manual-dispatch-required")
    stage = env.get("STAGE")
    if stage not in READ_ONLY | PAID:
        raise GateError("invalid-stage")
    if stage in SUITES and env.get("CONFIRM_WINDOW") != "true":
        raise GateError("confirm_window-required-for-full-suite")
    run = env.get("GITHUB_RUN_ID", "")
    sha = env.get("GITHUB_SHA", "")
    if not re.fullmatch("[0-9]+", run) or not re.fullmatch("[a-f0-9]{40}", sha):
        raise GateError("invalid-run-metadata")
    approved = env.get("APPROVED_SHA", "").strip()
    if not approved:
        raise GateError("missing-SENTINEL_APPROVED_SHA")
    if approved != sha:
        raise GateError("approved-sha-mismatch")
    if stage in PAID:
        if env.get("GITHUB_RUN_ATTEMPT") != "1":
            raise GateError("paid-retry-denied-use-new-dispatch")
        if env.get("CONFIRM_PAID") != "true":
            raise GateError("confirm_paid-required-after-budget-review")
        try:
            limit = Decimal(env.get("HARD_LIMIT_USD", "").strip())
        except InvalidOperation:
            raise GateError("missing-or-invalid-SENTINEL_HARD_LIMIT_USD") from None
        if not limit.is_finite() or limit <= 0:
            raise GateError("nonpositive-or-nonfinite-SENTINEL_HARD_LIMIT_USD")
    return f"{sha}/{stage}/{run}"


def check_review(reviews, owner):
    # A rejected, bypassed or ambiguous review must never authorize a paid stage.
    matches = [
        review
        for review in reviews
        if any(item.get("name") == "sentinel-hosted" for item in review.get("environments", []))
    ]
    if len(matches) != 1 or matches[0].get("state") != "approved":
        raise GateError("missing-or-ambiguous-sentinel-hosted-approval")
    if not owner or matches[0].get("user", {}).get("login", "").casefold() != owner.casefold():
        raise GateError("repository-owner-approval-required")


def authorize(env):
    binding = validate(env)
    if env["STAGE"] in PAID:
        endpoint = f"repos/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}/approvals"
        try:
            result = subprocess.run(
                ["gh", "api", endpoint], capture_output=True, check=True, timeout=20
            )
            reviews = json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise GateError("review-lookup-failed-check-actions-read-access") from None
        check_review(reviews, env["GITHUB_REPOSITORY_OWNER"])
    return binding


if __name__ == "__main__":
    try:
        reviewed = authorize(os.environ)
    except GateError as exc:
        Path("hosted-result.json").write_text(
            json.dumps(
                {
                    "passed": False,
                    "stage": os.environ.get("STAGE"),
                    "revision": os.environ.get("GITHUB_SHA"),
                    "run": os.environ.get("GITHUB_RUN_ID"),
                    "error": str(exc),
                    "checks": [],
                    "samples": [],
                    "windows": [],
                }
            ),
            encoding="utf-8",
        )
        print(f"::error::{exc}")
        raise SystemExit(1) from None
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"reviewed_run={reviewed}", file=output)

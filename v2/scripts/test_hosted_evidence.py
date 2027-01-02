"""Test report arithmetic and fail-closed evidence rules without starting the app."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from hosted_authorization import GateError
from hosted_evidence import (
    PAIRED_PROTOCOL,
    benchmark,
    benchmark_issues,
    measured,
    publish,
    stats,
    workload,
)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.usage = {
            "cost_verified": True,
            "has_unknown_usage": False,
            "has_unknown_cost": False,
            "estimated_tokens": 0,
            "pending_reserved_tokens": 0,
            "measured_tokens": 42,
            "total_tokens": 42,
            "total_cost_usd": 0.004,
        }
        self.arms = []
        for index in range(10):
            for enabled in (True, False):
                ok = index < (7 if enabled else 5)
                self.arms.append(
                    {
                        "pair_id": str(index),
                        "goal_id": str(index),
                        "fixture_digest": "a",
                        "protocol": PAIRED_PROTOCOL,
                        "config_digest": "config",
                        "reason": None if ok else "verification_failed:nonzero_exit",
                        "acceptance_digest": "b",
                        "model_ids": ["model"],
                        "self_correction_enabled": enabled,
                        "provenance": "live",
                        "elapsed_seconds": 3,
                        "success": ok,
                        "status": "succeeded" if ok else "failed",
                        "verification": "passed" if ok else "failed",
                        "usage": self.usage,
                    }
                )
        self.counts = {
            "both_verified": 5,
            "both_failed": 3,
            "rescued_on_vs_off": 2,
            "regressed_on_vs_off": 0,
        }

    def test_recomputed_delta(self):
        result = benchmark(self.arms, self.counts)
        self.assertEqual(
            (result["verified_on"], result["verified_off"], result["delta_pp"]), (7, 5, 20)
        )
        self.assertEqual(result["tokens"], 840)
        self.assertEqual(result["cost_usd"], 0.08)

    def test_incompatible_pairs(self):
        for key, value in (
            ("model_ids", ["other"]),
            ("config_digest", "different"),
            ("protocol", None),
            ("dispatch_blocked", True),
            ("status", "timed_out"),
            ("fixture_digest", "other"),
            ("self_correction_enabled", False),
            ("provenance", "simulated"),
        ):
            with self.subTest(key=key), self.assertRaises(GateError):
                benchmark([{**self.arms[0], key: value}, *self.arms[1:]], self.counts)
        with self.assertRaises(GateError):
            benchmark(self.arms, {**self.counts, "rescued_on_vs_off": 3})

    def test_diagnostics_exclude_raw_errors(self):
        row = {**self.arms[0], "provider_failures": ["rate_limit", "secret detail"],
               "dispatch_blocked": True, "model_ids": [], "goal_id": "private"}
        issue, = benchmark_issues([row])
        self.assertEqual(issue["codes"], ["rate_limit", "dispatch_blocked", "no_model"])
        self.assertEqual(issue["goal"], "unknown")

    def test_actual_incident_and_capacity_guard(self):
        row = {**self.arms[0], "model_ids": ["primary", "fallback"],
               "provider_failures": ["rate_limit"],
               "usage": {**self.usage, "has_unknown_usage": True}}
        self.assertEqual(
            benchmark_issues([row])[0]["codes"], ["rate_limit", "mixed_models", "incomplete_usage"]
        )
        with self.assertRaises(GateError):
            benchmark([row, *self.arms[1:]], self.counts)
        quota = {"stop": "groq_daily_request_shortfall", "required_requests": 39,
                 "remaining_requests": 10, "retry_after_s": "secret", "extra": "private"}
        issue = benchmark_issues([{**self.arms[0], "provider_quota": quota}])[0]
        self.assertEqual(issue["quota"], {"stop": "groq_daily_request_shortfall",
                                         "required_requests": 39, "remaining_requests": 10})
        with self.assertRaises(GateError):
            benchmark([{**r, "model_ids": ["second"]} for r in self.arms[:2]]
                      + self.arms[2:], self.counts)

    def test_incomplete_billing(self):
        for key, value in (
            ("estimated_tokens", 1),
            ("has_unknown_usage", True),
            ("total_cost_usd", float("nan")),
            ("pending_reserved_tokens", 1),
        ):
            with self.subTest(key=key), self.assertRaises(GateError):
                measured({**self.usage, key: value})

    def test_pooled_percentiles_and_exclusions(self):
        windows = [{"overall": stats([2] * 20)}, {"overall": stats([500])}]
        rows = [{"route": "read", "window": 1, "ms": 2, "status": 200} for _ in range(20)]
        rows.extend(
            [
                {"route": "read", "window": 2, "ms": 500, "status": 200},
                {"route": "auth", "ms": 800, "status": 401},
            ]
        )
        report = {"samples": rows, "windows": windows}
        values = workload([report])["all"]
        self.assertEqual((values["count"], values["p95_ms"], values["p99_ms"]), (21, 2, 500))
        rows[0]["status"] = 503
        with self.assertRaises(GateError):
            workload([report])

    @patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_STEP_SUMMARY": ""})
    def test_late_failure_preserves_validated_read_samples_only(self):
        r = {
            "stage": "reads", "run": "1", "revision": "sha", "started": "now",
            "passed": True, "elapsed_s": 3,
            "samples": [{"status": 200, "route": "read", "window": 1, "ms": 23}],
            "windows": [{"overall": stats([23]), "users": 1, "seconds": 1, "achieved_rps": 1}],
        }
        stopped = {
            **r, "stage": "live", "passed": False, "error": "incomplete-usage",
            "windows": [], "samples": [],
        }
        with TemporaryDirectory() as folder:
            path = Path(folder)
            publish([r, stopped], ("reads", "live"), "sample", path)
            summary = json.loads((path / "summary.json").read_text())
            self.assertFalse(summary["passed"])
            self.assertEqual(summary["read_metrics"]["all"]["count"], 1)
            self.assertNotIn("Candidate", (path / "REPORT.md").read_text(encoding="utf8"))

    @patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_STEP_SUMMARY": ""})
    def test_partial_report_has_no_claim(self):
        r = {
            "stage": "browser",
            "run": "1",
            "revision": "sha",
            "started": "now",
            "passed": False,
            "elapsed_s": 5,
            "samples": [],
            "windows": [],
        }
        with TemporaryDirectory() as folder:
            path = Path(folder)
            publish([r], ("browser", "reads"), "sample", path)
            self.assertFalse(json.loads((path / "summary.json").read_text())["passed"])
            report = (path / "REPORT.md").read_text(encoding="utf-8")
            self.assertIn("NOT RUN", report)
            self.assertNotIn("Candidate", report)

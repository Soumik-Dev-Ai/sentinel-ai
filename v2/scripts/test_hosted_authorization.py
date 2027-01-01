"""Offline workflow policy checks. No application, provider or browser traffic."""

import unittest
from unittest.mock import patch

from hosted_authorization import PAID, READ_ONLY, GateError, authorize, check_review, validate

SHA = "a" * 40
BASE = {
    "GITHUB_ACTIONS": "true",
    "GITHUB_EVENT_NAME": "workflow_dispatch",
    "GITHUB_RUN_ID": "12345",
    "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_REPOSITORY": "owner/repo",
    "GITHUB_REPOSITORY_OWNER": "owner",
    "GITHUB_SHA": SHA,
    "APPROVED_SHA": SHA + "\n",
    "STAGE": "live",
    "CONFIRM_PAID": "true",
    "CONFIRM_WINDOW": "true",
    "HARD_LIMIT_USD": "1.00",
}
REVIEW = {
    "state": "approved",
    "user": {"login": "Owner"},
    "environments": [{"name": "sentinel-hosted"}],
}


class AuthorizationTests(unittest.TestCase):
    def test_suite_permissions(self):
        for stage in ("full-free", "full-rigorous"):
            with self.assertRaises(GateError):
                validate({**BASE, "STAGE": stage, "CONFIRM_WINDOW": "false"})
        for key, value in (
            ("CONFIRM_PAID", "false"),
            ("HARD_LIMIT_USD", "0"),
            ("GITHUB_RUN_ATTEMPT", "2"),
        ):
            with self.assertRaises(GateError):
                validate({**BASE, "STAGE": "full-rigorous", key: value})

    def test_read_only_stages(self):
        for stage in READ_ONLY:
            env = {**BASE, "STAGE": stage, "CONFIRM_PAID": "false", "HARD_LIMIT_USD": ""}
            self.assertEqual(authorize(env), f"{SHA}/{stage}/12345")

    @patch("hosted_authorization.subprocess.run")
    def test_paid_stages_use_exact_run(self, run):
        import json

        run.return_value.stdout = json.dumps([REVIEW])
        for stage in PAID:
            self.assertEqual(authorize({**BASE, "STAGE": stage}), f"{SHA}/{stage}/12345")
            self.assertEqual(
                run.call_args.args[0][-1], "repos/owner/repo/actions/runs/12345/approvals"
            )
        run.return_value.stdout = "[]"
        with self.assertRaises(GateError):
            authorize(BASE)
        run.side_effect = OSError()
        with self.assertRaises(GateError):
            authorize(BASE)

    def test_rejected_inputs(self):
        for key, values in {
            "APPROVED_SHA": ["", "b" * 40],
            "GITHUB_EVENT_NAME": ["push", "pull_request"],
            "GITHUB_RUN_ATTEMPT": ["2", ""],
            "GITHUB_RUN_ID": ["", "other"],
            "CONFIRM_PAID": ["false", ""],
            "HARD_LIMIT_USD": ["", "0", "-1", "NaN", "Infinity", "USD"],
            "STAGE": ["unknown"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(GateError):
                    validate({**BASE, key: value})

    def test_review_identity_and_state(self):
        for records in [
            [],
            [REVIEW, REVIEW],
            [{**REVIEW, "state": "rejected"}],
            [{**REVIEW, "user": {"login": "other"}}],
            [{**REVIEW, "environments": [{"name": "another"}]}],
        ]:
            with self.assertRaises(GateError):
                check_review(records, "owner")


if __name__ == "__main__":
    unittest.main()

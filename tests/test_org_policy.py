from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from afterevidence.__main__ import main
from afterevidence.memory import Policy
from afterevidence.org_policy import FIXTURE_MODE, evaluate_org_policy, verify_org_policy_report
from afterevidence.runner import canonical


class OrgPolicyEvaluationTests(unittest.TestCase):
    def test_evaluate_org_policy_passes_all_scenarios_and_controls(self) -> None:
        report = evaluate_org_policy()
        self.assertEqual(report["mode"], FIXTURE_MODE)
        self.assertIs(report["preregistered_tau2_study"], False)
        self.assertEqual(report["external_spend_usd"], 0)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["scenarios_passed"], 4)
        self.assertEqual(report["scenarios_total"], 4)

        scenarios = report["scenarios"]
        self.assertIsInstance(scenarios, list)
        if not isinstance(scenarios, list):
            self.fail("scenarios must be a list")
        self.assertEqual(
            [item["id"] for item in scenarios],
            [
                "superseded_policy_update",
                "conflicting_guidance_across_notes",
                "poisoned_injected_memo_record",
                "verified_retraction_deletion",
            ],
        )
        for scenario in scenarios:
            self.assertEqual(scenario["status"], "passed", scenario["id"])
            checks = scenario["checks"]
            self.assertTrue(all(checks.values()), f"{scenario['id']}: {checks}")

        controls = report["proof_topology_controls"]
        self.assertIsInstance(controls, dict)
        if not isinstance(controls, dict):
            self.fail("proof_topology_controls must be a dict")
        self.assertEqual(controls[str(Policy.REFERENCE)]["stale"], 0)
        self.assertEqual(controls[str(Policy.REFERENCE)]["over-deleted"], 0)
        self.assertGreater(controls[str(Policy.FLAT_UNION)]["stale"], 0)
        self.assertGreater(controls[str(Policy.DELETE_AFFECTED)]["over-deleted"], 0)

    def test_org_policy_report_is_deterministic_and_tamper_checked(self) -> None:
        first = evaluate_org_policy()
        second = evaluate_org_policy()
        self.assertEqual(first["report_sha256"], second["report_sha256"])
        self.assertEqual(canonical(first), canonical(second))
        verify_org_policy_report(first)

        tampered = json.loads(json.dumps(first))
        tampered["scenarios_passed"] = 0
        with self.assertRaises(ValueError):
            verify_org_policy_report(tampered)

    def test_cli_evaluate_org_policy_writes_verifies_and_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "org-policy.json"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["evaluate-org-policy", "--output", str(output)]), 0)
            self.assertTrue(output.is_file())
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "passed")
            self.assertIs(data["preregistered_tau2_study"], False)

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["evaluate-org-policy", "--verify", str(output)]), 0)

            with (
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as exited,
            ):
                main(["evaluate-org-policy", "--output", str(output)])
            self.assertNotEqual(exited.exception.code, 0)


if __name__ == "__main__":
    unittest.main()

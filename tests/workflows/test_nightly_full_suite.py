"""The nightly full suite runs every declared repository's whole test phase.

Operator direction 2026-12-03 (docs/nightly-full-suite.md): pull requests run only what a
change needs; the whole suite and its coverage floor run nightly. These tests
pin the workflow's wiring and run its enforcement step against each status the
verification action can report.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "nightly-full-suite.yml"


def workflow() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def suite_step(name: str) -> dict[str, Any]:
    [found] = [s for s in workflow()["jobs"]["suite"]["steps"] if s.get("name") == name]
    return found


class WiringTests(unittest.TestCase):
    def test_it_runs_nightly_and_on_dispatch_only(self) -> None:
        # PyYAML parses the bare key `on` as True.
        triggers = workflow()[True]
        self.assertEqual({"schedule", "workflow_dispatch"}, set(triggers))
        self.assertEqual(1, len(triggers["schedule"]))

    def test_every_job_is_read_only(self) -> None:
        data = workflow()
        self.assertEqual({"contents": "read"}, data["permissions"])
        for name, job in data["jobs"].items():
            with self.subTest(job=name):
                self.assertEqual({"contents": "read"}, job["permissions"])

    def test_the_matrix_is_the_nightly_plan_of_declared_repositories(self) -> None:
        jobs = workflow()["jobs"]
        plan = jobs["plan"]
        self.assertEqual("github.repository == 'Quantum-L9/l9-ci-core'", plan["if"])
        [step] = [s for s in plan["steps"] if s.get("id") == "plan"]
        self.assertIn("tools/nightly_sink.py plan", step["run"])
        suite = jobs["suite"]
        self.assertEqual("plan", suite["needs"])
        self.assertIs(False, suite["strategy"]["fail-fast"])
        self.assertEqual(
            "${{ fromJSON(needs.plan.outputs.matrix) }}", suite["strategy"]["matrix"]
        )

    def test_the_whole_suite_runs_as_a_schedule_of_the_main_head(self) -> None:
        verify = suite_step("Run the whole suite (repository verification, schedule)")
        self.assertEqual(
            "./.github/actions/run-repository-verification", verify["uses"]
        )
        self.assertEqual("schedule", verify["with"]["event-name"])
        self.assertEqual("refs/heads/${{ matrix.branch }}", verify["with"]["event-ref"])
        self.assertEqual("consumer", verify["with"]["workspace"])
        checkout = suite_step("Check out the repository's main head")
        self.assertIn("${REVISION}", checkout["run"])
        self.assertIn("cd consumer", checkout["run"])
        # The token never stays in the consumer's remote.
        self.assertIn('git remote set-url origin "https://github.com/', checkout["run"])
        for step in workflow()["jobs"]["suite"]["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout"):
                self.assertIs(False, step["with"]["persist-credentials"])


class ScopeAndIdentityTests(unittest.TestCase):
    def scope(self, include: list[dict[str, str]]) -> str:
        [step] = [
            s for s in workflow()["jobs"]["plan"]["steps"] if s.get("id") == "scope"
        ]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp, "output")
            output.touch()
            completed = subprocess.run(
                ["bash", "-c", step["run"]],
                env={
                    "PATH": os.environ["PATH"],
                    "GITHUB_OUTPUT": str(output),
                    "MATRIX": json.dumps({"include": include}),
                },
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, completed.returncode, completed.stderr)
            [line] = output.read_text(encoding="utf-8").splitlines()
        self.assertTrue(line.startswith("matrix="))
        return line.removeprefix("matrix=")

    def test_core_is_left_to_nightly_deep(self) -> None:
        legs = [
            {"repository": "Quantum-L9/Cursor-Governance"},
            {"repository": "Quantum-L9/l9-ci-core"},
        ]
        self.assertEqual(
            {"include": [{"repository": "Quantum-L9/Cursor-Governance"}]},
            json.loads(self.scope(legs)),
        )

    def test_core_alone_plans_no_suite_job(self) -> None:
        self.assertEqual("", self.scope([{"repository": "Quantum-L9/l9-ci-core"}]))
        self.assertEqual(
            "needs.plan.outputs.matrix != ''", workflow()["jobs"]["suite"]["if"]
        )

    def test_each_leg_states_its_own_repository_without_selecting_enforcement(
        self,
    ) -> None:
        verify = suite_step("Run the whole suite (repository verification, schedule)")
        self.assertEqual("${{ matrix.repository }}", verify["with"]["event-repository"])
        self.assertNotIn("repository", verify["with"])
        action = yaml.safe_load(
            (
                ROOT
                / ".github"
                / "actions"
                / "run-repository-verification"
                / "action.yml"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual("", action["inputs"]["event-repository"]["default"])
        [step] = [s for s in action["runs"]["steps"] if s.get("id") == "verify"]
        # Enforcement stays the runner's repository: no input selects it.
        self.assertEqual(
            "${{ inputs.event-repository }}", step["env"]["L9_VERIFICATION_REPOSITORY"]
        )
        self.assertEqual(
            "${{ github.repository }}",
            step["env"]["L9_REPOSITORY_IDENTITY"],
        )


class EnforceTests(unittest.TestCase):
    def enforce(
        self, status: str, *, sidecar: dict[str, Any] | None = None, tail: str = ""
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        step = suite_step("Enforce the full suite")
        self.assertEqual("always()", step["if"])
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            summary = temp / "summary"
            summary.touch()
            if sidecar is not None:
                (temp / "l9-repository-verification-failure.json").write_text(
                    json.dumps(sidecar), encoding="utf-8"
                )
            if tail:
                (temp / "l9-repository-verification-tail.txt").write_text(
                    tail, encoding="utf-8"
                )
            completed = subprocess.run(
                ["bash", "-c", step["run"]],
                env={
                    "PATH": os.environ["PATH"],
                    "RUNNER_TEMP": str(temp),
                    "GITHUB_STEP_SUMMARY": str(summary),
                    "REPOSITORY": "Quantum-L9/Example",
                    "REVISION": "a" * 40,
                    "STATUS": status,
                    "MODE": "required",
                    "FAILURE": "command" if status == "fail" else "none",
                    "OUTCOME": "success",
                },
                capture_output=True,
                text=True,
                check=False,
            )
            return completed, summary.read_text(encoding="utf-8")

    def test_pass_passes(self) -> None:
        completed, summary = self.enforce("pass")
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertIn(
            "Full suite Quantum-L9/Example@aaaaaaaaaaaa: status pass", summary
        )

    def test_no_contract_is_a_warning_not_a_failure(self) -> None:
        completed, summary = self.enforce("not_applicable")
        self.assertEqual(0, completed.returncode)
        self.assertIn("::warning title=Nightly full suite::", completed.stdout)
        self.assertIn("not applicable", summary)

    def test_a_failed_suite_fails_naming_phase_command_and_tail(self) -> None:
        completed, summary = self.enforce(
            "fail",
            sidecar={"phase": "test", "command": "make test", "exit": 2},
            tail="FAILED tests/test_x.py::test_y - assert 1 == 2\n",
        )
        self.assertEqual(1, completed.returncode)
        self.assertIn(
            "::error title=Nightly full suite::phase test: 'make test' exited 2",
            completed.stdout,
        )
        self.assertIn("### Nightly full suite failed: Quantum-L9/Example", summary)
        self.assertIn("FAILED tests/test_x.py::test_y", summary)

    def test_a_missing_status_fails(self) -> None:
        completed, _ = self.enforce("")
        self.assertEqual(1, completed.returncode)
        self.assertIn("status unavailable", completed.stdout)


if __name__ == "__main__":
    unittest.main()

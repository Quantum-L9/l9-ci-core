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


ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
LOCK = ROOT / ".github" / "actions" / "install-consumer-ci" / "toolchain-lock.json"


def _suite_index(step_id: str) -> int:
    for index, step in enumerate(workflow()["jobs"]["suite"]["steps"]):
        if step.get("id") == step_id:
            return index
    raise AssertionError(f"nightly suite job has no step with id {step_id!r}")


class VerificationVenvTests(unittest.TestCase):
    """CIR-L8: each leg runs the consumer's phases on Core's locked Python in a venv.

    Night Two (run 48962413843): the l9-state leg ran ``make setup`` on the
    runner image's system python3 (pip's --user fallback) and ``make test``
    failed collecting four MongoDB test modules on the image's pyOpenSSL
    (``module 'lib' has no attribute 'GEN_EMAIL'``) -- the defect org-ci.yml's
    analyze job closed at PR time (CI3=A, tests/workflows/
    test_org_ci_verification_venv.py) and this leg never adopted.
    """

    def setUp(self) -> None:
        self.steps = workflow()["jobs"]["suite"]["steps"]
        self.python = _suite_index("verification_python")
        self.venv = _suite_index("verification_venv")
        self.verify = _suite_index("verify")

    def test_locked_python_then_venv_precede_verification(self) -> None:
        self.assertEqual(self.python + 1, self.venv)
        self.assertEqual(self.venv + 1, self.verify)

    def test_setup_python_is_sha_pinned_at_the_lock_version(self) -> None:
        step = self.steps[self.python]
        self.assertRegex(str(step["uses"]), r"^actions/setup-python@[0-9a-f]{40}$")
        lock = json.loads(LOCK.read_text(encoding="utf-8"))
        self.assertEqual(lock["python"], str(step["with"]["python-version"]))

    def test_the_venv_step_is_org_ci_s_step_without_its_lean_gate(self) -> None:
        org = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))["jobs"]["analyze"][
            "steps"
        ]
        [org_python] = [s for s in org if s.get("id") == "verification_python"]
        [org_venv] = [s for s in org if s.get("id") == "verification_venv"]
        python, venv = self.steps[self.python], self.steps[self.venv]
        # The same interpreter pin and the same script, byte for byte: the proof
        # org-ci's tests execute is the proof this leg runs.
        self.assertEqual(org_python["uses"], python["uses"])
        self.assertEqual(org_python["with"], python["with"])
        self.assertEqual(org_venv["run"], venv["run"])
        self.assertEqual(org_venv["env"], venv["env"])
        # No lean gate here: every leg runs its whole suite, so every leg is isolated.
        self.assertNotIn("if", python)
        self.assertNotIn("if", venv)
        self.assertNotRegex(str(venv["run"]), r"-m venv[^\n]*--system-site-packages")

    def test_the_venv_step_builds_an_isolated_venv_when_executed(self) -> None:
        import platform
        import shutil
        import sys

        scratch = Path(tempfile.mkdtemp(prefix="l9-nightly-venv-"))
        self.addCleanup(shutil.rmtree, scratch, True)
        github_path, github_env = scratch / "github_path", scratch / "github_env"
        github_path.write_text("", encoding="utf-8")
        github_env.write_text("", encoding="utf-8")
        completed = subprocess.run(
            ["bash", "-c", str(self.steps[self.venv]["run"])],
            env={
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": os.environ.get("HOME", str(scratch)),
                "RUNNER_TEMP": str(scratch),
                "GITHUB_PATH": str(github_path),
                "GITHUB_ENV": str(github_env),
                "LOCKED_PYTHON": sys.executable,
                "LOCKED_PYTHON_VERSION": platform.python_version(),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
        venv = scratch / "l9-verification-venv"
        self.assertEqual(f"{venv}/bin\n", github_path.read_text(encoding="utf-8"))
        config = (venv / "pyvenv.cfg").read_text(encoding="utf-8")
        self.assertRegex(config, r"(?m)^include-system-site-packages = false$")


if __name__ == "__main__":
    unittest.main()

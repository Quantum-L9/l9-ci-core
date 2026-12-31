"""The nightly full suite runs every declared repository's whole test phase.

Operator direction 2026-12-03 (docs/nightly-full-suite.md): pull requests run only what a
change needs; the whole suite and its coverage floor run nightly. These tests
pin the workflow's wiring and run its enforcement step against each status the
verification action can report.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

from tests.tools.test_analyze_receipt import TOOL, git, receipt_tool, session
from tests.tools.test_receipt_completeness import (
    CompletenessCase,
    commit,
    declare_roots,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import target_visibility  # noqa: E402

WORKFLOW = ROOT / ".github" / "workflows" / "nightly-full-suite.yml"


#: ``always()``, but never after a refused target (AGENTS.md §111).
ALWAYS = f"always() && {target_visibility.LEG_PASSED}"


def workflow() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


SDK_MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"


def suite_step(name: str) -> dict[str, Any]:
    [found] = [s for s in workflow()["jobs"]["suite"]["steps"] if s.get("name") == name]
    return found


class WiringTests(unittest.TestCase):
    def test_it_runs_nightly_on_dispatch_and_on_a_self_nights_call_only(self) -> None:
        # PyYAML parses the bare key `on` as True.
        triggers = workflow()[True]
        self.assertEqual(
            {"schedule", "workflow_dispatch", "workflow_call"}, set(triggers)
        )
        self.assertEqual(1, len(triggers["schedule"]))

    def test_every_job_is_read_only(self) -> None:
        data = workflow()
        self.assertEqual({"contents": "read"}, data["permissions"])
        for name, job in data["jobs"].items():
            with self.subTest(job=name):
                expected = {"contents": "read"}
                if name in ("suite", "shadow"):
                    # The shadow reads the night's findings evidence
                    # (docs/revision-decision.md).
                    # RECEIPT-REUSE nightly (AGENTS.md §80): earlier nightly
                    # runs and their leg receipts, read by the reuse step only.
                    expected["actions"] = "read"
                if name == "public_targets":
                    # Lists this run's own jobs and artifacts (AGENTS.md §111).
                    expected["actions"] = "read"
                self.assertEqual(expected, job["permissions"])

    def test_the_matrix_is_the_nightly_plan_of_declared_repositories(self) -> None:
        jobs = workflow()["jobs"]
        plan = jobs["plan"]
        self.assertEqual("github.repository_owner == 'Quantum-L9'", plan["if"])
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
        self,
        status: str,
        *,
        sidecar: dict[str, Any] | None = None,
        tail: str = "",
        withheld: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        step = suite_step("Enforce the full suite")
        self.assertEqual(ALWAYS, step["if"])
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            summary = temp / "summary"
            summary.touch()
            if withheld:
                report = temp / receipt_tool.REPORT_DIR
                report.mkdir()
                (report / receipt_tool.EXTERNAL_RECORD_FILE).write_text("{}")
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

    def test_a_proven_reuse_with_verification_skipped_passes(self) -> None:
        step = suite_step("Enforce the full suite")
        for reused, source, outcome, status, code in (
            ("true", "7", "skipped", "", 0),
            ("true", "", "skipped", "", 1),
            ("true", "7", "success", "fail", 1),
            ("false", "7", "skipped", "", 1),
        ):
            with (
                self.subTest(reused=reused, source=source, outcome=outcome),
                tempfile.TemporaryDirectory() as tmp,
            ):
                summary = Path(tmp) / "summary"
                summary.touch()
                completed = subprocess.run(
                    ["bash", "-c", step["run"]],
                    env={
                        "PATH": os.environ["PATH"],
                        "RUNNER_TEMP": tmp,
                        "GITHUB_STEP_SUMMARY": str(summary),
                        "REPOSITORY": "Quantum-L9/Example",
                        "REVISION": "a" * 40,
                        "STATUS": status,
                        "MODE": "",
                        "FAILURE": "",
                        "OUTCOME": outcome,
                        "REUSED": reused,
                        "REUSE_SOURCE": source,
                        "REUSE_DIGEST": "f" * 64,
                    },
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(code, completed.returncode, completed.stdout)
                if code == 0:
                    self.assertIn("reused from nightly run 7", summary.read_text())

    def test_pass_passes(self) -> None:
        completed, summary = self.enforce("pass")
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertIn(
            "Full suite Quantum-L9/Example@aaaaaaaaaaaa: status pass", summary
        )

    def test_a_withheld_external_checkout_is_not_a_full_pass(self) -> None:
        completed, summary = self.enforce("pass", withheld=True)
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertIn("not a full pass", completed.stdout)
        self.assertIn("Full suite incomplete: Quantum-L9/Example", summary)
        self.assertNotIn("- Full suite Quantum-L9/Example", summary)
        # A failure stays a failure.
        self.assertEqual(1, self.enforce("fail", withheld=True)[0].returncode)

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
        # No lean gate here: every leg that verifies runs its whole suite, so
        # every such leg is isolated. Only a proven nightly reuse (§80) skips.
        self.assertEqual("steps.receipt_reuse.outputs.reused != 'true'", python["if"])
        self.assertEqual("steps.receipt_reuse.outputs.reused != 'true'", venv["if"])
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


class ReceiptTests(unittest.TestCase):
    """CICV-A1: each leg publishes the CORE-RECEIPT Analyze receipt for the
    suite it ran, bound to the planned consumer revision, without running any
    test again (the NightlyLeg cases below cover the writer)."""

    RECEIPT_STEPS = ("receipt_id", "receipt", "receipt_upload")

    def setUp(self) -> None:
        self.steps = workflow()["jobs"]["suite"]["steps"]
        org = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))["jobs"]["analyze"]
        self.org = {s.get("id"): s for s in org["steps"] if s.get("id")}
        self.org_named = {s.get("name"): s for s in org["steps"]}

    def test_the_receipt_steps_follow_enforcement_and_always_run(self) -> None:
        enforce = next(
            i
            for i, s in enumerate(self.steps)
            if s.get("name") == "Enforce the full suite"
        )
        indices = [_suite_index(ident) for ident in self.RECEIPT_STEPS]
        # Between the write and the upload, one step copies the failed
        # command's name beside the receipt (nightly-remediation-items.yml).
        self.assertEqual([enforce + 1, enforce + 2, enforce + 4], indices)
        sidecar = self.steps[enforce + 3]
        self.assertEqual(
            "Keep the failed command's name with the receipt", sidecar["name"]
        )
        self.assertNotIn("tail", sidecar["run"], "the command's output is never copied")
        confirm = self.steps[enforce + 5]
        self.assertEqual("Confirm the Analyze receipt artifact", confirm["name"])
        # CI-RECEIPT-INTEGRITY: the receipt, once published, is the leg's verdict.
        self.assertEqual("Enforce the Analyze receipt", self.steps[enforce + 6]["name"])
        # docs/leg-evidence.md, docs/scope-shadow.md: only the evidence and the
        # scoped-test shadow follow the verdict.
        self.assertEqual(
            [
                "Record the leg's lint and Gate SDK evidence",
                "Upload the leg's evidence",
                "Record what scoped tests would have run",
                "Upload the scoped-test record",
            ],
            [s["name"] for s in self.steps[enforce + 7 :]],
        )
        for step in self.steps[enforce + 1 : enforce + 7]:
            with self.subTest(step=step.get("name")):
                self.assertEqual(ALWAYS, step["if"])

    def test_the_evidence_steps_never_run_a_test_or_reach_the_verdict(self) -> None:
        record, upload, shadow, shadow_upload = self.steps[-4:]
        for step in (record, upload, shadow, shadow_upload):
            self.assertIn("!cancelled()", step["if"])
            self.assertNotIn("::error", yaml.safe_dump(step))
        # A reused leg set nothing up; a repository without a contract has no `check`.
        for part in ("verify.outcome != 'skipped'", "status != 'not_applicable'"):
            self.assertIn(part, record["if"])
        # Core's tool at the workflow's revision, not the checkout tests ran beside.
        self.assertIn("/l9-ci-core-receipt/tools/leg_evidence.py", record["run"])
        self.assertTrue(upload["with"]["name"].startswith("l9-core-leg-evidence-"))
        self.assertEqual("ignore", upload["with"]["if-no-files-found"])

    def test_no_step_after_the_repositorys_own_code_holds_a_token(self) -> None:
        # Its phases can put a program of any name first on the PATH.
        verify = _suite_index("verify")
        for step in self.steps[verify + 1 :]:
            with self.subTest(step=step.get("name")):
                self.assertNotRegex(
                    yaml.safe_dump(step), r"secrets\.|github\.token|TOKEN"
                )
        release = _suite_index("gate_sdk_release")
        self.assertLess(_suite_index("receipt_reuse"), release)
        self.assertLess(release, verify)
        self.assertEqual("${{ github.token }}", self.steps[release]["env"]["GH_TOKEN"])

    def run_step(
        self, ident: str, programs: dict[str, str], **env: str
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        """One step's own script with stand-ins on the PATH, and its outputs."""
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, body in programs.items():
            (directory / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            (directory / name).chmod(0o755)
        output = directory / "output"
        output.touch()
        done = subprocess.run(
            ["bash", "-c", self.steps[_suite_index(ident)]["run"]],
            env={
                **os.environ, "PATH": f"{directory}:{os.environ['PATH']}",
                "GITHUB_OUTPUT": str(output), "RUNNER_TEMP": str(directory),
                "GITHUB_WORKSPACE": str(directory), "GITHUB_RUN_ID": "7",
                "GITHUB_RUN_ATTEMPT": "1", **env,
            },
            check=False, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        return done, output.read_text(encoding="utf-8")

    def test_the_release_is_passed_on_only_when_it_was_read(self) -> None:
        sha = "a" * 40
        answers = {
            f'case "$2" in */latest) echo v1.3.4;; *) echo {sha};; esac': (
                f"tag=v1.3.4\ncommit={sha}\n"
            ),
            "exit 1": "tag=\ncommit=\n",
            'echo \'{"message": "Not Found"}\'; exit 1': "tag=\ncommit=\n",
        }
        for body, expected in answers.items():
            with self.subTest(body):
                done, output = self.run_step("gate_sdk_release", {"gh": body})
                self.assertEqual((0, expected), (done.returncode, output))

    def test_a_tool_that_breaks_leaves_a_green_leg_green(self) -> None:
        env = dict.fromkeys(("REPOSITORY", "REVISION", "SDK_TAG", "SDK_COMMIT"), "x")
        done, _ = self.run_step("leg_evidence", {"python3": "exit 1"}, **env)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("nothing is recorded", done.stdout)
        script = self.steps[_suite_index("leg_evidence")]["run"]
        self.assertRegex(script, r"(?m)^timeout \d+ python3 ")

    def test_the_write_step_is_org_ci_s_script(self) -> None:
        mine = self.steps[_suite_index("receipt")]
        self.assertEqual(self.org["receipt"]["run"], mine["run"])
        self.assertEqual(self.org["receipt"]["name"], mine["name"])

    def test_the_subject_is_the_planned_consumer_revision(self) -> None:
        env = self.steps[_suite_index("receipt")]["env"]
        # The commit and ref of this workflow file, whichever repository runs it.
        self.assertEqual("${{ job.workflow_sha }}", env["CORE_SHA"])
        self.assertEqual("${{ job.workflow_ref }}", env["RECEIPT_WORKFLOW_REF"])
        self.assertEqual("${{ matrix.repository }}", env["RECEIPT_REPOSITORY"])
        self.assertEqual("${{ matrix.revision }}", env["RECEIPT_REVISION"])
        self.assertEqual("${{ github.workspace }}/consumer", env["RECEIPT_WORKSPACE"])
        self.assertEqual("${{ job.status }}", env["RECEIPT_JOB_STATUS"])
        self.assertEqual("${{ job.check_run_id }}", env["RECEIPT_CHECK_RUN_ID"])
        for key, output in (("RECEIPT_VERIFY_STATUS", "outputs.status"),
                            ("RECEIPT_VERIFY_OUTCOME", "outcome"),
                            ("RECEIPT_VERIFY_MODE", "outputs.contract-mode"),
                            ("RECEIPT_VERIFY_FAILURE", "outputs.failure-kind")):  # fmt: skip
            self.assertEqual("${{ steps.verify." + output + " }}", env[key])
        # The checkout step this binds to puts matrix.revision in ./consumer.
        checkout = suite_step("Check out the repository's main head")
        self.assertIn("mkdir consumer", checkout["run"])
        self.assertEqual("${{ matrix.revision }}", checkout["env"]["REVISION"])

    def test_the_upload_and_confirmation_are_org_ci_s(self) -> None:
        mine = self.steps[_suite_index("receipt_upload")]
        self.assertEqual(self.org["receipt_upload"]["uses"], mine["uses"])
        self.assertEqual(
            "l9-core-analyze-receipt-${{ github.run_id }}-${{ github.run_attempt }}-"
            "${{ steps.receipt_id.outputs.matrix-id }}",
            mine["with"]["name"],
        )
        for key in ("path", "if-no-files-found", "retention-days"):
            self.assertEqual(self.org["receipt_upload"]["with"][key], mine["with"][key])
        confirm = suite_step("Confirm the Analyze receipt artifact")
        org_confirm = self.org_named["Confirm the Analyze receipt artifact"]
        self.assertEqual(org_confirm["run"], confirm["run"])
        self.assertEqual(org_confirm["env"], confirm["env"])

    def test_no_receipt_step_runs_a_consumer_command_again(self) -> None:
        start = _suite_index("receipt_id")
        text = yaml.safe_dump(self.steps[start:])
        for command in ("make ", "pytest", "unittest", "run-repository-verification"):
            with self.subTest(command=command):
                self.assertNotIn(command, text)
        # The verify step still runs once, as before.
        uses = [s.get("uses") for s in self.steps]
        self.assertEqual(1, uses.count("./.github/actions/run-repository-verification"))

    def name_leg(self, repository: str) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            output.touch()
            completed = subprocess.run(
                ["bash", "-c", self.steps[_suite_index("receipt_id")]["run"]],
                env={"PATH": os.environ["PATH"], "REPOSITORY": repository,
                     "GITHUB_OUTPUT": str(output)},  # fmt: skip
                capture_output=True, text=True, check=False,
            )  # fmt: skip
            return completed, output.read_text(encoding="utf-8")

    def test_each_leg_gets_its_own_artifact_name(self) -> None:
        completed, output = self.name_leg("Quantum-L9/Website-Bot")
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertEqual(
            "matrix-id=nightly-full-suite-quantum-l9-website-bot\n", output
        )

    def test_a_repository_that_is_not_owner_name_fails(self) -> None:
        completed, output = self.name_leg("Quantum-L9/a/../b")
        self.assertEqual(1, completed.returncode)
        self.assertIn("::error title=Analyze receipt::", completed.stdout)
        self.assertEqual("", output)


# --- CICV-A1: the Analyze receipt a nightly leg writes -------------------------
# nightly-full-suite.yml runs Core's writer after each leg inside a Core
# `schedule` run: GITHUB_SHA is Core's revision, the subject is the planned
# consumer revision (RECEIPT_REVISION = matrix.revision). Every case but the
# first is a negative control that must stay visible and never read pass.


class ShadowJoinTests(unittest.TestCase):
    """CICV-A2 full-suite join: a same-run advisory job projects each leg's
    Analyze receipt into one `l9.tests` observation with the admitted SDK and
    compares Assurance's L9.CI.TESTS result with the receipt verdict. The legs
    are untouched, and nothing here reaches a leg's result or the run's."""

    def setUp(self) -> None:
        self.jobs = workflow()["jobs"]
        self.shadow = self.jobs["shadow"]
        self.steps = self.shadow["steps"]
        self.tmp = Path(tempfile.mkdtemp(prefix="l9-shadow-steps-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def step(self, needle: str) -> dict[str, Any]:
        [found] = [s for s in self.steps if needle in yaml.safe_dump(s)]
        return found

    #: The one-decision steps (docs/revision-decision.md) read the night's
    #: findings run; every other step reads this run only.
    DECISION = (
        "Find the night's findings run",
        "Download that run's observations",
        "Decide each revision once, over both evidence sets",
    )

    def own_steps(self) -> list[dict[str, Any]]:
        return [s for s in self.steps if s.get("name") not in self.DECISION]

    def test_each_revision_is_decided_once_after_the_join(self) -> None:
        names = [s.get("name") for s in self.steps]
        start = names.index(self.DECISION[0])
        self.assertEqual(
            [
                "Evaluate in shadow (never the suite verdict)",
                "Download this run's leg evidence",
                "Project the legs' lint and Gate SDK evidence",
            ],
            names[start - 3 : start],
        )
        project = self.steps[start - 1]
        self.assertIn("/l9-shadow/observations", project["run"])
        self.assertIn("steps.sdk.outcome == 'success'", project["if"])
        self.assertEqual(
            [*self.DECISION, "Upload the shadow evaluation"], names[start : start + 4]
        )
        find, download, decide = self.steps[start : start + 3]
        self.assertIn("nightly-sink.yml/runs?branch=main&event=schedule", find["run"])
        self.assertIn("|| echo '{}'", find["run"])
        for step in (download, decide):
            self.assertEqual(
                "${{ steps.findings.outputs.run-id }}", step["env"]["FINDINGS_RUN"]
            )
        self.assertEqual("${{ github.token }}", download["env"]["GH_TOKEN"])
        self.assertEqual(
            "${{ steps.findings.outputs.lookup }}", decide["env"]["FINDINGS_LOOKUP"]
        )
        # A night without findings is still decided: every subject not proven.
        self.assertNotIn("findings_evidence", decide["if"])
        for part in ("--findings ", "--tests ", "/l9-shadow/observations", "--plan "):
            self.assertIn(part, decide["run"])
        for step in (find, download, decide):
            self.assertIn("!cancelled()", step["if"])
            self.assertNotIn("secrets.", yaml.safe_dump(step))
            self.assertNotIn("::error", yaml.safe_dump(step))

    #: `gh` as the findings steps call it. FAIL names the command that fails.
    GH = """#!/bin/sh
echo "$*" >> "$LOG"
case "$FAIL" in "$1") echo "HTTP 403" >&2; exit 1;; esac
case "$1 $*" in
  *actions/workflows/*) cat "$SERVED/runs.json" ;;
  api\\ *--paginate\\ --slurp*) cat "$SERVED/pages.json" ;;
  api\\ *) echo "only the first page" >&2; exit 9 ;;
esac
"""

    def run_step(self, name: str, fail: str = "", **env: str) -> dict[str, str]:
        """Run one step's own script with ``GH`` as gh; its outputs and calls."""
        [step] = [s for s in self.steps if s.get("name") == name]
        gh, log, out = self.tmp / "gh", self.tmp / "log", self.tmp / "outputs"
        gh.write_text(self.GH, encoding="utf-8")
        gh.chmod(0o755)
        for path in (log, out):
            path.write_text("", encoding="utf-8")
        done = subprocess.run(
            ["bash", "-c", step["run"]],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            env={
                "PATH": f"{self.tmp}{os.pathsep}{os.environ['PATH']}",
                "RUNNER_TEMP": str(self.tmp),
                "GITHUB_OUTPUT": str(out),
                "GITHUB_REPOSITORY": "Quantum-L9/l9-ci-core",
                "PREFIX": step["env"].get("PREFIX", ""),
                "SERVED": str(self.tmp),
                "LOG": str(log),
                "FAIL": fail,
                **env,
            },
        )
        lines = [x.split("=", 1) for x in out.read_text("utf-8").splitlines()]
        return {
            **dict(lines),
            "exit": str(done.returncode),
            "calls": log.read_text("utf-8"),
        }

    def test_a_failed_findings_lookup_is_an_output_of_its_own(self) -> None:
        find = self.DECISION[0]
        (self.tmp / "runs.json").write_text('{"workflow_runs": []}', encoding="utf-8")
        for fail, lookup in (("", "none"), ("api", "failed")):
            with self.subTest(fail=fail):
                result = self.run_step(find, fail)
                self.assertEqual(
                    ("0", "", lookup),
                    (result["exit"], result["run-id"], result["lookup"]),
                )

    def test_every_page_of_the_findings_run_is_listed_and_downloaded(self) -> None:
        listing = self.tmp / "l9-findings-artifacts.json"
        name = "l9-assurance-observations-shadow-nightly-q-l9-1"
        pages = [
            {"total_count": 101, "artifacts": [{"name": "bandit"}] * 100},
            {"total_count": 101, "artifacts": [{"name": name}]},
        ]
        served = self.tmp / "pages.json"
        served.write_text(json.dumps(pages), encoding="utf-8")
        download = self.DECISION[1]
        result = self.run_step(download, FINDINGS_RUN="7")
        self.assertEqual("0", result["exit"])
        self.assertEqual(pages, json.loads(listing.read_text("utf-8")))
        self.assertIn(
            "run download 7 --repo Quantum-L9/l9-ci-core --pattern "
            "l9-assurance-observations-shadow-nightly-* --dir "
            f"{self.tmp}/l9-findings-observations",
            result["calls"],
        )
        # A listing that failed is no listing, and the download is still tried.
        result = self.run_step(download, "api", FINDINGS_RUN="7")
        self.assertEqual("0", result["exit"])
        self.assertEqual([], json.loads(listing.read_text("utf-8")))
        self.assertIn("run download", result["calls"])
        # A download that breaks fails its step.
        self.assertEqual("1", self.run_step(download, "run", FINDINGS_RUN="7")["exit"])
        # A run without observations is not an error.
        served.write_text(json.dumps(pages[:1]), encoding="utf-8")
        result = self.run_step(download, FINDINGS_RUN="7")
        self.assertEqual("0", result["exit"])
        self.assertNotIn("run download", result["calls"])

    def test_the_shadow_job_reads_this_run_only_and_is_advisory(self) -> None:
        self.assertEqual(["plan", "suite"], self.shadow["needs"])
        self.assertEqual(
            "always() && needs.plan.outputs.matrix != ''", self.shadow["if"]
        )
        self.assertEqual(
            {"contents": "read", "actions": "read"}, self.shadow["permissions"]
        )
        text = yaml.safe_dump({**self.shadow, "steps": self.own_steps()})
        for forbidden in ("github.token", "schedule", "pytest", "continue-on-error"):
            self.assertNotIn(forbidden, text)
        # The organization read token this workflow already holds reaches only
        # the private SDK checkout.
        self.assertEqual(1, text.count("secrets."))
        self.assertIn(
            "${{ secrets.L9_GITHUB_READ_TOKEN }}",
            self.step("provision-sdk")["with"]["github-read-token"],
        )
        for name, job in self.jobs.items():
            if name == "public_targets":
                # Waits for it to read its names back too, whatever it concluded.
                self.assertTrue(job["if"].startswith("always() && "))
                continue
            needs = job.get("needs") or []
            self.assertNotIn(
                "shadow", needs if isinstance(needs, list) else [needs], name
            )

    def test_the_legs_are_untouched(self) -> None:
        legs = yaml.safe_dump(self.jobs["suite"])
        for needle in ("project-tests", "provision-sdk", "l9-assurance-observations"):
            self.assertNotIn(needle, legs)

    def test_the_join_downloads_only_this_runs_receipts(self) -> None:
        downloads = [
            s for s in self.own_steps() if "download-artifact" in s.get("uses", "")
        ]
        run = "${{ github.run_id }}-${{ github.run_attempt }}-nightly-full-suite-*"
        self.assertEqual(
            [f"l9-core-analyze-receipt-{run}", f"l9-core-leg-evidence-{run}"],
            [d["with"]["pattern"] for d in downloads],
        )
        for download in downloads:
            self.assertNotIn("github-token", download["with"])
            self.assertNotIn("run-id", download["with"])

    def test_the_pinned_sdk_is_admitted_and_projects_tests(self) -> None:
        """The binding engine moves this pin (.l9/bindings.yaml `shadow-sdk`). A
        release Core has not admitted fails here, before a nightly finds out."""
        provision = self.step("provision-sdk")
        self.assertEqual("./.github/actions/provision-sdk", provision["uses"])
        self.assertEqual(
            "${{ env.L9_SHADOW_SDK_REVISION }}", provision["with"]["sdk-revision"]
        )
        pin = self.shadow["env"]["L9_SHADOW_SDK_REVISION"]
        manifest = yaml.safe_load(SDK_MANIFEST.read_text(encoding="utf-8"))
        [entry] = [e for e in manifest["supported"] if e["revision"] == pin]
        self.assertIn("observation project-tests", entry["required_cli_paths"])

    def test_the_tools_are_the_sinks_pins(self) -> None:
        sys.path.insert(0, str(ROOT / "tools"))
        import nightly_sink

        env = self.shadow["env"]
        pins = (env["L9_ASSURANCE_RELEASE"], env["L9_HARNESS_PIN"])
        # The sink renders its shadow job from these pins, and the committed
        # nightly-sink.yml must carry the same ones (the bindings move both).
        self.assertEqual(nightly_sink.read_shadow_pins(), pins)
        sink = yaml.safe_load(
            (WORKFLOW.parent / "nightly-sink.yml").read_text(encoding="utf-8")
        )["jobs"]["shadow"]["env"]
        self.assertEqual((sink["L9_ASSURANCE_RELEASE"], sink["L9_HARNESS_PIN"]), pins)
        for step in self.steps:
            uses = step.get("uses", "")
            if uses and not uses.startswith("./"):
                self.assertRegex(uses, r"@[0-9a-f]{40}$")

    def test_the_evaluation_projects_and_compares_this_runs_receipts(self) -> None:
        evaluate = self.step("nightly_shadow.py")
        self.assertEqual(
            "${{ steps.sdk.outputs.executable }}", evaluate["env"]["L9_CI"]
        )
        self.assertEqual(NIGHTLY_WORKFLOW, evaluate["env"]["CONFIGURATION"])
        script = evaluate["run"]
        for argument in (
            "--source full-suite",
            '--receipts "${RUNNER_TEMP}/l9-shadow-receipts"',
            '--project-with "${L9_CI}"',
            '--configuration-digest "${digest}"',
            '--run-id "${GITHUB_RUN_ID}"',
            '--attempt "${GITHUB_RUN_ATTEMPT}"',
        ):
            self.assertIn(argument, script)
        self.assertNotIn("--artifacts", script)
        self.assertIn('sha256sum -- "${CONFIGURATION}"', script)

    def test_the_evaluation_is_uploaded_whatever_happened(self) -> None:
        upload = self.steps[-1]
        self.assertEqual("always()", upload["if"])
        self.assertEqual(
            "l9-full-suite-shadow-${{ github.run_id }}-${{ github.run_attempt }}",
            upload["with"]["name"],
        )


NIGHTLY_WORKFLOW = ".github/workflows/nightly-full-suite.yml"
FILES = {
    "tests/test_a.py": "def test_one():\n    pass\n\n\ndef test_two():\n    pass\n",
}
ITEMS = ["tests/test_a.py::test_one", "tests/test_a.py::test_two"]


class NightlyLegCase(CompletenessCase):
    def setUp(self) -> None:
        super().setUp()
        commit(self.core, {NIGHTLY_WORKFLOW: "name: Nightly full suite (Core)\n"})
        self.core_sha = declare_roots(self.core, {"Quantum-L9/Consumer": ["tests/**"]})
        self.nightly_blob = git(
            self.core, "rev-parse", f"{self.core_sha}:{NIGHTLY_WORKFLOW}"
        )
        self.event.write_text(json.dumps({"schedule": "13 10 * * *"}), encoding="utf-8")

    def leg_env(self, **overrides: str) -> dict[str, str]:
        """What nightly-full-suite.yml's receipt step passes for one leg."""
        env = {
            "GITHUB_EVENT_NAME": "schedule",
            # The Core run's own revision: not the consumer's.
            "GITHUB_SHA": self.core_sha,
            "GITHUB_JOB": "suite",
            "GITHUB_WORKFLOW_REF": (
                f"Quantum-L9/l9-ci-core/{NIGHTLY_WORKFLOW}@refs/heads/main"
            ),
            "RECEIPT_MATRIX_ID": "nightly-full-suite-quantum-l9-consumer",
            "RECEIPT_CLASS": "",
            "RECEIPT_CLASS_MODE": "",
        }
        env.update(overrides)
        return env

    def leg(
        self,
        lines: list[dict[str, Any]] | None,
        *,
        items: list[str] | None = None,
        **overrides: str,
    ) -> dict[str, Any]:
        self.head = commit(self.workspace, FILES)
        if lines is not None:
            self.write_report(lines)
        env = self.leg_env(RECEIPT_REVISION=self.head, **overrides)
        return self.build(**env)

    def obligation(self, receipt: dict[str, Any], ident: str) -> str:
        [row] = [row for row in receipt["obligations"] if row["id"] == ident]
        return row["status"]


class NightlyLegReceiptTests(NightlyLegCase):
    def test_a_whole_passing_leg_is_bound_to_the_consumer_revision(self) -> None:
        receipt = self.leg(
            [session(selected=2, passed=2, items=ITEMS, rootdir=str(self.workspace))]
        )
        self.assertEqual("pass", receipt["verdict"]["result"], receipt["obligations"])
        self.assertEqual(self.head, receipt["tested_revision"])
        self.assertEqual(self.head, receipt["requested_revision"])
        self.assertNotEqual(self.core_sha, receipt["tested_revision"])
        self.assertEqual(self.core_sha, receipt["core_sha"])
        self.assertEqual("schedule", receipt["event"])
        self.assertEqual("Quantum-L9/Consumer", receipt["repository"])
        self.assertEqual(NIGHTLY_WORKFLOW, receipt["workflow_path"])
        self.assertEqual(self.nightly_blob, receipt["workflow_blob"])
        self.assertIsNone(receipt["base"]["sha"])
        self.assertIn("nightly leg", receipt["base"]["reason"])
        self.assertIsNone(receipt["class"])
        self.assertEqual(("unscoped", True), (receipt["completeness"]["status"],
                                              receipt["completeness"]["complete"]))  # fmt: skip

    def withhold(self) -> None:
        path = self.runner_temp / receipt_tool.REPORT_DIR
        path.mkdir(parents=True, exist_ok=True)
        (path / receipt_tool.EXTERNAL_RECORD_FILE).write_text(
            json.dumps({"state": "withheld"}), encoding="utf-8"
        )

    def test_a_withheld_checkout_keeps_a_passing_suite_from_pass(self) -> None:
        # AGENTS.md section 111: every test that ran passed, and that is not a pass.
        self.withhold()
        receipt = self.leg(
            [session(selected=2, passed=2, items=ITEMS, rootdir=str(self.workspace))]
        )
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual([], receipt_tool.validate(receipt))
        self.assertEqual("unknown", self.obligation(receipt, "tests_passed"))
        self.assertIs(True, receipt["completeness"]["complete"])
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, receipt_tool.RECEIPT_FILE).write_text(json.dumps(receipt))
            green, lines = receipt_tool.enforce(Path(tmp))
        self.assertFalse(green, "the leg must not stand green")
        self.assertIn("the declared external checkout was withheld", lines[0])

    def test_a_failed_test_is_still_a_failure_without_the_checkout(self) -> None:
        self.withhold()
        receipt = self.leg(
            [
                session(
                    selected=2,
                    passed=1,
                    failed=1,
                    exitstatus=1,
                    items=ITEMS,
                    rootdir=str(self.workspace),
                )
            ],
            RECEIPT_JOB_STATUS="failure",
            RECEIPT_VERIFY_STATUS="fail",
            RECEIPT_VERIFY_FAILURE="command",
        )
        self.assertEqual("fail", receipt["verdict"]["result"])
        self.assertEqual("unsatisfied", self.obligation(receipt, "tests_passed"))

    def whole(self, **fields: Any) -> dict[str, Any]:
        return session(selected=2, passed=2, items=ITEMS,
                       rootdir=str(self.workspace), **fields)  # fmt: skip

    def leave(self, state: str) -> None:
        report = receipt_tool.phase_report_file("test")
        (self.report / f"{report}.1.{state}").touch()

    def test_a_session_that_never_ended_keeps_the_receipt_from_pass(self) -> None:
        # Another session of the phase passed every expected test: the one that was
        # killed left only its open file, and make ignored how it ended.
        self.leave("open")
        receipt = self.leg([self.whole()])
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        counts = receipt["phases"][-1]["counts"]
        self.assertEqual("unknown", counts["status"])
        self.assertIn(
            "1 pytest session(s) started and never recorded", counts["reason"]
        )

    def test_a_process_that_died_after_its_last_test_is_not_complete(self) -> None:
        self.leave("ending")
        receipt = self.leg([self.whole()])
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertIs(False, receipt["completeness"]["complete"])
        self.assertIn("died after the last test", receipt["completeness"]["reason"])
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, receipt_tool.RECEIPT_FILE).write_text(json.dumps(receipt))
            green, lines = receipt_tool.enforce(Path(tmp))
        self.assertFalse(green)
        self.assertTrue(any("died after the last test" in line for line in lines))

    def test_a_stopped_run_is_called_stopped_not_failed_tests(self) -> None:
        def stopped(kind: str, passed: int, failed: int, never: list[str]) -> Any:
            return self.leg(
                [
                    session(
                        selected=2, passed=passed, failed=failed, items=ITEMS,
                        stopped=kind, exitstatus=2,
                        outcomes={"unreported": never}, rootdir=str(self.workspace),
                    )
                ],
                RECEIPT_JOB_STATUS="failure",
                RECEIPT_VERIFY_STATUS="fail",
                RECEIPT_VERIFY_FAILURE="command",
            )  # fmt: skip

        receipt = stopped("interrupt", 1, 0, ITEMS[1:])
        self.assertEqual("fail", receipt["verdict"]["result"])
        [detail] = [
            row["detail"]
            for row in receipt["obligations"]
            if row["id"] == "tests_passed"
        ]
        self.assertIn("stopped by an interrupt; 1 selected test(s) never ran", detail)
        self.assertIn("no test had failed", detail)
        self.assertNotIn("test phase failed", detail)

    def test_a_stop_condition_met_by_the_last_test_stopped_nothing(self) -> None:
        line = {**self.whole(), "stopped": "limit", "outcomes": {"unreported": []}}
        self.assertIsNone(receipt_tool.session_stop(line))
        self.assertIsNotNone(
            receipt_tool.session_stop({**line, "stopped": "interrupt"})
        )

    def test_a_failing_test_fails_the_receipt(self) -> None:
        receipt = self.leg(
            [
                session(
                    selected=2,
                    passed=1,
                    failed=1,
                    exitstatus=1,
                    items=ITEMS,
                    rootdir=str(self.workspace),
                )
            ],  # fmt: skip
            RECEIPT_JOB_STATUS="failure",
            RECEIPT_VERIFY_STATUS="fail",
            RECEIPT_VERIFY_FAILURE="command",
        )
        self.assertEqual("fail", receipt["verdict"]["result"])
        self.assertEqual("unsatisfied", self.obligation(receipt, "tests_passed"))
        self.assertEqual(1, receipt["phases"][-1]["counts"]["failed"])

    def test_an_incomplete_collection_is_never_pass(self) -> None:
        receipt = self.leg(
            [
                session(
                    selected=1, passed=1, items=ITEMS[:1], rootdir=str(self.workspace)
                )
            ]
        )
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual(
            (False, 1),
            (receipt["completeness"]["complete"], receipt["completeness"]["missing"]),
        )
        self.assertEqual(
            ["tests/test_a.py::test_two"], receipt["completeness"]["missing_sample"]
        )

    def test_a_phase_that_did_not_run_is_listed_not_run(self) -> None:
        self.head = commit(self.workspace, FILES)
        self.write_phases([
            {"phase": "setup", "phase_status": "fail", "report": "plugin"},
            {"phase": "validate", "phase_status": "not_run", "report": None},
            {"phase": "check", "phase_status": "not_run", "report": None},
            {"phase": "test", "phase_status": "not_run", "report": None},
        ])  # fmt: skip
        receipt = self.build(**self.leg_env(
            RECEIPT_REVISION=self.head, RECEIPT_JOB_STATUS="failure",
            RECEIPT_VERIFY_STATUS="fail", RECEIPT_VERIFY_FAILURE="command",
        ))  # fmt: skip
        self.assertEqual("fail", receipt["verdict"]["result"])
        self.assertEqual(
            ["fail", "not_run", "not_run", "not_run"],
            [phase["status"] for phase in receipt["phases"]],
        )
        self.assertEqual("unknown", receipt["phases"][-1]["counts"]["status"])

    def test_a_cancelled_or_timed_out_leg_reads_cancelled(self) -> None:
        receipt = self.leg(
            None, RECEIPT_JOB_STATUS="cancelled", RECEIPT_VERIFY_OUTCOME="cancelled",
            RECEIPT_VERIFY_STATUS="",
        )  # fmt: skip
        self.assertEqual("cancelled", receipt["verdict"]["result"])
        self.assertEqual([], receipt["phases"])
        self.assertEqual("repository verification cancelled", receipt["phases_reason"])

    def test_a_leg_that_tested_another_revision_is_not_bound(self) -> None:
        planned = "f" * 40
        receipt = self.leg(
            [session(selected=2, passed=2, items=ITEMS, rootdir=str(self.workspace))]
        )
        self.assertEqual("pass", receipt["verdict"]["result"])
        wrong = self.build(**self.leg_env(RECEIPT_REVISION=planned))
        self.assertEqual("unsatisfied", self.obligation(wrong, "revision_bound"))
        self.assertNotEqual("pass", wrong["verdict"]["result"])
        self.assertEqual((self.head, planned), (wrong["tested_revision"],
                                                wrong["requested_revision"]))  # fmt: skip

    def test_a_missing_report_is_never_pass(self) -> None:
        receipt = self.leg(None)
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual([], receipt["phases"])
        self.assertEqual("unknown", receipt["completeness"]["status"])
        self.assertIsNone(receipt["raw_report"]["phases"])

    def test_a_repository_without_a_contract_is_recorded_not_passed(self) -> None:
        # not_applicable: no repository contract, no suite; the leg stays green
        # (Enforce warns) and the receipt says so without reading pass.
        receipt = self.leg(
            None, RECEIPT_VERIFY_STATUS="not_applicable", RECEIPT_VERIFY_MODE="",
            RECEIPT_VERIFY_FAILURE="",
        )  # fmt: skip
        self.assertEqual(
            "not_applicable", receipt["verdict"]["repository_verification"]
        )
        self.assertNotEqual("pass", receipt["verdict"]["result"])


class NightlyLegWriteCommandTests(NightlyLegCase):
    """``write`` as the step runs it: it exits 0 for an incomplete or failed
    leg (the leg's own enforcement decides), and the receipt validates."""

    def write(
        self, **overrides: str
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        env = {**self.env(), **self.leg_env(RECEIPT_REVISION=self.head, **overrides)}
        env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
        env.pop("GITHUB_STEP_SUMMARY", None)
        completed = subprocess.run(
            [sys.executable, "-I", str(TOOL), "write", "--out", str(self.out),
             "--core", str(self.core)],
            env=env, capture_output=True, text=True, check=False, timeout=120,
        )  # fmt: skip
        receipt = json.loads(
            (self.out / receipt_tool.RECEIPT_FILE).read_text(encoding="utf-8")
        )
        self.assertEqual([], receipt_tool.validate(receipt))
        return completed, receipt

    def test_write_records_a_failed_leg_without_masking_it(self) -> None:
        self.head = commit(self.workspace, FILES)
        self.write_report([session(selected=2, passed=1, failed=1, exitstatus=1, items=ITEMS,
                                   rootdir=str(self.workspace))])  # fmt: skip
        completed, receipt = self.write(RECEIPT_JOB_STATUS="failure")
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("fail", receipt["verdict"]["result"])
        attached = sorted(path.name for path in Path(self.out).iterdir())
        self.assertIn(receipt_tool.RECEIPT_FILE, attached)
        self.assertIn(receipt_tool.PHASES_RECORD_FILE, attached)


if __name__ == "__main__":
    unittest.main()


class NightlyReuseStepTests(unittest.TestCase):
    """RECEIPT-REUSE nightly (AGENTS.md §80): the reuse step runs before any
    consumer code, and only a proven reuse skips verification."""

    def setUp(self) -> None:
        self.steps = workflow()["jobs"]["suite"]["steps"]

    def test_it_follows_the_checkout_and_precedes_the_toolchain(self) -> None:
        reuse_step = _suite_index("receipt_reuse")
        self.assertEqual(
            "Check out the repository's main head", self.steps[reuse_step - 1]["name"]
        )
        # docs/leg-evidence.md, docs/scope-shadow.md: what needs a token is read
        # before any consumer code.
        self.assertEqual(reuse_step + 1, _suite_index("gate_sdk_release"))
        self.assertEqual(reuse_step + 2, _suite_index("scope_history"))
        self.assertEqual(reuse_step + 3, _suite_index("verification_python"))

    def test_it_calls_cores_own_tool_with_the_leg(self) -> None:
        step = self.steps[_suite_index("receipt_reuse")]
        self.assertIn("python3 -I tools/receipt_reuse.py nightly", step["run"])
        self.assertEqual("${{ github.token }}", step["env"]["GH_TOKEN"])
        self.assertEqual("${{ matrix.revision }}", step["env"]["RECEIPT_REVISION"])
        self.assertNotIn("if", step)

    def test_its_matrix_id_is_the_receipts(self) -> None:
        step = self.steps[_suite_index("receipt_reuse")]
        line = next(
            line for line in step["run"].splitlines() if "REUSE_MATRIX_ID=" in line
        )
        completed = subprocess.run(
            ["bash", "-c", line + '; printf "%s" "$REUSE_MATRIX_ID"'],
            env={
                "PATH": os.environ["PATH"],
                "RECEIPT_REPOSITORY": "Quantum-L9/Cursor-Governance",
            },
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(
            "nightly-full-suite-quantum-l9-cursor-governance", completed.stdout
        )

    def test_only_a_proven_reuse_skips_verification(self) -> None:
        verify = self.steps[_suite_index("verify")]
        self.assertEqual("steps.receipt_reuse.outputs.reused != 'true'", verify["if"])


class NightlySkipSafeStepTests(unittest.TestCase):
    """NIGHTLY-SKIP-SAFE (AGENTS.md §81, docs/receipt-reuse.md §80): the
    dispatch input force_full reaches the reuse step, and the leg declares its
    class and drift so the tool can refuse a security or drifting leg."""

    def setUp(self) -> None:
        self.steps = workflow()["jobs"]["suite"]["steps"]
        self.env = self.steps[_suite_index("receipt_reuse")]["env"]

    def test_force_full_is_a_boolean_dispatch_input_defaulting_to_false(self) -> None:
        inputs = workflow()[True]["workflow_dispatch"]["inputs"]
        self.assertEqual("boolean", inputs["force_full"]["type"])
        self.assertIs(False, inputs["force_full"]["default"])
        self.assertIs(False, inputs["force_full"]["required"])

    def test_force_full_reaches_the_reuse_step(self) -> None:
        self.assertEqual(
            "${{ inputs.force_full && 'true' || 'false' }}",
            self.env["REUSE_FORCE_FULL"],
        )

    def test_the_leg_is_a_test_leg_declaring_its_drift(self) -> None:
        self.assertEqual("test", self.env["REUSE_LEG_CLASS"])
        self.assertEqual({}, json.loads(self.env["REUSE_DRIFT_INPUTS"]))

    def test_the_planned_matrix_ids_are_not_security_legs(self) -> None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        try:
            import receipt_reuse
        finally:
            sys.path.pop(0)
        for repository in ("Quantum-L9/Cursor-Governance", "Quantum-L9/l9-ci"):
            matrix_id = "nightly-full-suite-" + repository.replace("/", "-").lower()
            self.assertIsNone(
                receipt_reuse.leg_class_refusal(
                    {"REUSE_LEG_CLASS": "test", "REUSE_MATRIX_ID": matrix_id}
                ),
                matrix_id,
            )


class ReceiptEnforcementWiringTests(unittest.TestCase):
    """CI-RECEIPT-INTEGRITY: the leg's receipt is its verdict.

    After the receipt is written and uploaded, every leg runs
    ``analyze_receipt.py enforce`` from the Core checkout the writer used, on
    the directory it wrote, whatever happened before (``always()``). Its
    semantics are tests/tools/test_receipt_completeness.py
    DeclaredExclusionTests.
    """

    def test_the_receipt_is_enforced_after_its_upload_on_every_leg(self) -> None:
        steps = workflow()["jobs"]["suite"]["steps"]
        names = [step.get("name") for step in steps]
        enforce = names.index("Enforce the Analyze receipt")
        self.assertGreater(enforce, names.index("Confirm the Analyze receipt artifact"))
        self.assertGreater(enforce, _suite_index("receipt_upload"))
        step = steps[enforce]
        self.assertEqual(ALWAYS, step["if"])
        self.assertIn(
            'python3 -I "${RUNNER_TEMP}/l9-ci-core-receipt/tools/analyze_receipt.py"',
            step["run"],
        )
        self.assertIn('enforce "${RUNNER_TEMP}/l9-analyze-receipt"', step["run"])
        writer = suite_step("Write the Analyze receipt")["run"]
        self.assertIn('core="${RUNNER_TEMP}/l9-ci-core-receipt"', writer)
        self.assertIn('out="${RUNNER_TEMP}/l9-analyze-receipt"', writer)

    def test_no_contract_stays_a_declared_disposition(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            receipt = receipt_tool.fallback(
                {"RECEIPT_REPOSITORY": "Quantum-L9/Consumer", "RECEIPT_JOB_STATUS": "success",
                 "RECEIPT_VERIFY_STATUS": "not_applicable", "RECEIPT_VERIFY_OUTCOME": "success",
                 "GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1"},
                RuntimeError("no contract"),
            )  # fmt: skip
            (out / receipt_tool.RECEIPT_FILE).write_text(
                json.dumps(receipt), encoding="utf-8"
            )
            accepted, lines = receipt_tool.enforce(out)
        self.assertTrue(accepted, lines)
        self.assertIn("no repository verification contract", lines[0])

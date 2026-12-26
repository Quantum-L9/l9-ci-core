"""Core's own pull requests are gated by Core's own contract (AGENTS.md §29).

Three defects were found at ``9bd8863`` and each is locked here so it cannot
return silently:

A. ``self-ci.yml``'s ``Unit tests`` job ran the suite on the runner's system
   Python with nothing installed, so the cases that need PyYAML, jsonschema or
   the pinned ruff/mypy depended on the runner image, and the real-toolchain
   cases in ``tests/tools/test_check_toolchain_versions.py`` ran nowhere.
B. No self-CI job ran Core's make-v1 repository contract
   (``make setup -> validate -> check -> test``) at the pull request's revision.
C. The Core main-protection ruleset payload required the bare context
   ``validate``, which ``governance-ci.yml`` and ``release-validation.yml``
   both produce, and omitted the contract, analysis and security checks.

``Unit tests`` runs ``make test-unit``, the second lane of the generated manifest
tests/pr-modules.mk. It does not run ``unittest discover`` or ``make test``. A
missing listed file or a zero collection fails that job. ``Repository contract`` runs ``make test``; ruff,
mypy and ``make check`` run once, in the organization's check of Core (lane
P2-LA). ``make validate`` runs nightly.
Full discovery runs only from ``nightly-deep.yml`` via ``make test-deep``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from render_test_modules import REPO, UNIT, parse  # noqa: E402

MODULES_MK = ROOT / "tests" / "pr-modules.mk"
WORKFLOWS = ROOT / ".github" / "workflows"
SELF_CI = WORKFLOWS / "self-ci.yml"
GOVERNANCE_CI = WORKFLOWS / "governance-ci.yml"
RULESET = ROOT / "docs" / "release" / "rulesets" / "core-main-protection.json"
REPO_WORKFLOW = ROOT / ".l9" / "repo-workflow.json"

# What the self-CI jobs install: the hash-locked closure of requirements-ci.txt
# (SonarCloud githubactions:S8544; HashLockTests keeps it equal to its
# declaration) and requirements-repo-runtime.txt as declared. The runtime set
# is not hash-locked: its closure carries mypy and typing-extensions, whose
# Python-2.0.1 licence Core's dependency-review allow-list does not name, and
# that allow-list decision is parked with the operator (L30 lane spec).
REQUIREMENT_FILES = (
    "requirements-ci-locked.txt",
    "requirements-repo-runtime.txt",
)
LOCKED_FROM = {
    "requirements-ci-locked.txt": "requirements-ci.txt",
}
UNLOCKED_INSTALL = "-r requirements-repo-runtime.txt"
PIP_LOCK = "requirements-pip-locked.txt"
CONSUMER_PINS = (
    ROOT
    / ".github"
    / "actions"
    / "install-consumer-ci"
    / ("requirements-consumer-ci.txt")
)

NIGHTLY = WORKFLOWS / "nightly-deep.yml"
# Each lane's run, measured for Core's Sonar analysis (requirements-coverage.txt,
# .coveragerc). Coverage wraps the one run; it adds no second test run.
COVERED_RUNNER = "python -m coverage run --parallel-mode -m unittest"
SUITE = 'make test-unit UNIT_TEST_MODULES="${TEST_MODULES}"'
# CI-SELECTIVE-ACTIVATION-01: each lane runs the modules its selection step printed.
SELECTED = "${{ steps.scope.outputs.modules }}"

#: The exact check-run names the ruleset payload must require. Reusable-workflow
#: callers are named ``<caller job name> / <called job name>`` by GitHub.
EXPECTED_CONTEXTS = [
    "Unit tests",
    "Repository contract",
    "Governance validate",
    "sdk-contract",
    "Analyze (semgrep) / Analyze (semgrep -> SDK)",
]


def load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def job_named(workflow: dict[str, Any], name: str) -> dict[str, Any]:
    matches = [
        job
        for job_id, job in workflow["jobs"].items()
        if job.get("name", job_id) == name
    ]
    if len(matches) != 1:
        raise AssertionError(
            f"expected exactly one job named {name!r}, got {len(matches)}"
        )
    return matches[0]


def step_index(steps: list[dict[str, Any]], predicate: Any) -> int:
    for index, step in enumerate(steps):
        if predicate(step):
            return index
    raise AssertionError("no matching step")


def setup_python(steps: list[dict[str, Any]]) -> dict[str, Any]:
    return steps[
        step_index(
            steps, lambda s: str(s.get("uses", "")).startswith("actions/setup-python@")
        )
    ]


def triggers_of(workflow: dict[str, Any]) -> dict[str, Any]:
    triggers = workflow.get(True, workflow.get("on"))
    assert isinstance(triggers, dict)
    return triggers


def check_run_name(workflow: dict[str, Any], job_id: str) -> str:
    job = workflow["jobs"][job_id]
    return str(job.get("name", job_id))


class UnitTestsJobTests(unittest.TestCase):
    """Defect A: the suite runs on the pinned interpreter with its requirements."""

    def setUp(self) -> None:
        self.workflow = load(SELF_CI)
        self.contract = job_named(self.workflow, "Repository contract")
        self.unit = job_named(self.workflow, "Unit tests")

    def test_both_test_jobs_use_the_same_pinned_python(self) -> None:
        contract_python = setup_python(self.contract["steps"])
        unit_python = setup_python(self.unit["steps"])
        self.assertRegex(unit_python["uses"], r"^actions/setup-python@[0-9a-f]{40}$")
        self.assertEqual(contract_python["uses"], unit_python["uses"])
        self.assertEqual(contract_python["with"], unit_python["with"])
        self.assertEqual("3.12", unit_python["with"]["python-version"])

    def test_job_names_are_the_two_test_gates_and_the_sonar_caller(self) -> None:
        names = [
            job.get("name", job_id) for job_id, job in self.workflow["jobs"].items()
        ]
        self.assertEqual(
            [
                "Unit tests",
                "Repository contract",
                # CI-RECEIPT-INTEGRITY: the node:test reporter's own tests,
                # measured for Sonar (the Python reports cannot see Node code).
                "Node reporter tests",
                "SonarQube Cloud",
            ],
            names,
        )

    def test_the_node_reporter_job_runs_its_tests_measured_and_uploads_one_report(
        self,
    ) -> None:
        job = self.workflow["jobs"]["node-reporter"]
        runs = "\n".join(str(step.get("run", "")) for step in job["steps"])
        self.assertIn("--experimental-test-coverage", runs)
        self.assertIn("tests/actions/node/*.test.mjs", runs)
        self.assertIn(
            "--test-reporter-destination=coverage-reports/coverage-node.info", runs
        )
        # Node 24's default exclusion drops the reporter (named like a test):
        # the exclusion is explicit, and an empty report fails the job.
        self.assertIn("--test-coverage-exclude='tests/**'", runs)
        self.assertIn(
            "grep -qx 'SF:.github/actions/run-repository-verification/pytest_report/"
            "l9_analyze_node_test.mjs'",
            runs,
        )
        uploads = [
            s for s in job["steps"] if "upload-artifact" in str(s.get("uses", ""))
        ]
        self.assertEqual(1, len(uploads))
        self.assertEqual("coverage-node", uploads[0]["with"]["name"])
        self.assertEqual("error", uploads[0]["with"]["if-no-files-found"])
        self.assertNotIn("secrets.", yaml.safe_dump(job))

    def test_unit_tests_install_the_requirements_before_the_suite(self) -> None:
        steps = self.unit["steps"]
        setup = step_index(steps, lambda s: "setup-python" in str(s.get("uses", "")))
        suite = step_index(steps, lambda s: str(s.get("run", "")).strip() == SUITE)
        self.assertNotIn("unittest discover", str(steps[suite].get("run", "")))
        for requirement in REQUIREMENT_FILES:
            with self.subTest(requirement=requirement):
                install = step_index(
                    steps, lambda s, r=requirement: f"-r {r}" in str(s.get("run", ""))
                )
                self.assertLess(setup, install)
                self.assertLess(install, suite)

    def test_unit_tests_install_every_requirement_file(self) -> None:
        def installs(job: dict[str, Any]) -> set[str]:
            return {
                requirement
                for step in job["steps"]
                for requirement in REQUIREMENT_FILES
                if f"-r {requirement}" in str(step.get("run", ""))
            }

        self.assertEqual(set(REQUIREMENT_FILES), installs(self.unit))

    def test_suite_is_the_unit_lane_of_the_manifest(self) -> None:
        suites = [s for s in self.unit["steps"] if "make " in str(s.get("run", ""))]
        self.assertEqual([SUITE], [str(step["run"]).strip() for step in suites])
        self.assertEqual(
            {"REPO_TEST_RUNNER": COVERED_RUNNER, "TEST_MODULES": SELECTED},
            suites[0]["env"],
        )
        text = SELF_CI.read_text(encoding="utf-8")
        self.assertNotIn("unittest discover", text)
        self.assertNotIn("tests/", re.sub(r"(?m)^\s*#.*$", "", text.split("node-")[0]))
        self.assertNotIn("continue-on-error", self.unit)
        for step in self.unit["steps"]:
            self.assertNotIn("continue-on-error", step)

    def test_each_lane_selects_its_own_modules_from_the_merge_commit(self) -> None:
        contract = job_named(self.workflow, "Repository contract")
        for job, lane in ((contract, REPO), (self.unit, UNIT)):
            with self.subTest(lane=lane):
                steps = job["steps"]
                # The merge commit's first parent is the base the change is judged from.
                self.assertIn('fetch --depth=2 origin "${REVISION}"', steps[0]["run"])
                at = step_index(steps, lambda s: s.get("id") == "scope")
                self.assertEqual(
                    "set -euo pipefail\n"
                    f"python3 tools/render_test_modules.py --select {lane} "
                    '>> "${GITHUB_OUTPUT}"\n',
                    steps[at]["run"],
                )
                runs = step_index(
                    steps, lambda s: f'{lane}="${{TEST_MODULES}}"' in str(s.get("run"))
                )
                self.assertLess(at, runs)
                self.assertEqual(SELECTED, steps[runs]["env"]["TEST_MODULES"])

    @unittest.skipUnless(shutil.which("make"), "GNU make is not installed")
    def test_a_lanes_selection_never_reaches_a_make_its_tests_start(self) -> None:
        # Without MAKEOVERRIDES := in Repo.mk the selection travels in MAKEFLAGS.
        # The runner prints that one variable alone, in an environment of two:
        # a failure here must never print a runner's environment.
        run = subprocess.run(
            [
                "make",
                "--no-print-directory",
                "PYTHON=true",
                "test-unit",
                f"{UNIT}=tests/tools/test_render_test_modules.py",
            ],
            cwd=ROOT,
            env={
                "PATH": os.environ["PATH"],
                "REPO_TEST_RUNNER": 'echo "flags=[$$MAKEFLAGS]"; :',
            },
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("flags=[", run.stdout)
        self.assertNotIn(UNIT, run.stdout)

    @unittest.skipUnless(shutil.which("make"), "GNU make is not installed")
    def test_both_lanes_fail_closed_and_run_exactly_their_modules(self) -> None:
        lanes = parse(MODULES_MK.read_text(encoding="utf-8"))
        # The job that runs this test sets REPO_TEST_RUNNER: judge the default.
        outer = ("REPO_TEST_RUNNER", "MAKEFLAGS", "MAKELEVEL", "MFLAGS")
        env = {key: value for key, value in os.environ.items() if key not in outer}

        def make(*arguments: str) -> "subprocess.CompletedProcess[str]":
            command = ["make", "--no-print-directory", "PYTHON=python3", *arguments]
            return subprocess.run(
                command, cwd=ROOT, env=env, capture_output=True, text=True
            )

        for target, lane in (("test", REPO), ("test-unit", UNIT)):
            with self.subTest(target=target):
                planned = make("-n", target)
                self.assertEqual(0, planned.returncode, planned.stderr)
                self.assertEqual(
                    "python3 -m unittest --verbose " + " ".join(lanes[lane]),
                    planned.stdout.splitlines()[-1],
                )
                empty = make(target, f"{lane}=")
                self.assertNotEqual(0, empty.returncode)
                self.assertIn("collection is zero", empty.stderr)
                missing = make(target, f"{lane}=tests/none.py")
                self.assertNotEqual(0, missing.returncode)
                self.assertIn("missing tests/none.py", missing.stderr)


class RepositoryContractJobTests(unittest.TestCase):
    """Defect B: Core's make-v1 contract runs at the event revision.

    ``make check`` runs once, in the organization's check
    (org-ci.yml ``analyze``); the test phase runs here, because that check runs
    no test phase on a pull request.
    """

    def setUp(self) -> None:
        self.workflow = load(SELF_CI)
        self.job = job_named(self.workflow, "Repository contract")
        self.steps = self.job["steps"]

    def test_job_is_triggered_for_pull_requests(self) -> None:
        triggers = self.workflow.get(True, self.workflow.get("on"))
        self.assertIn("pull_request", triggers)

    def test_checks_out_the_immutable_event_revision(self) -> None:
        checkout = self.steps[0]
        self.assertEqual("Checkout immutable event revision", checkout["name"])
        self.assertEqual("${{ github.sha }}", checkout["env"]["REVISION"])
        self.assertIn('fetch --depth=2 origin "${REVISION}"', checkout["run"])

    def test_uses_the_same_pinned_python(self) -> None:
        unit = job_named(self.workflow, "Unit tests")
        self.assertEqual(
            setup_python(unit["steps"])["uses"], setup_python(self.steps)["uses"]
        )
        self.assertEqual("3.12", setup_python(self.steps)["with"]["python-version"])

    def test_runs_setup_and_test_and_leaves_the_rest_to_the_organization_check(
        self,
    ) -> None:
        phases = json.loads(REPO_WORKFLOW.read_text(encoding="utf-8"))[
            "required_phases"
        ]
        self.assertEqual(["setup", "validate", "check", "test"], phases)
        # The Core self-pin ancestry guard (AGENTS.md §34) runs before setup;
        # it is a gate on the workflows, not a repository phase.
        runs = [
            str(step["run"]).strip()
            for step in self.steps
            if "run" in step
            and step.get("name")
            not in (
                "Core self-pins are ancestors of main",
                "SDK revision mirrors render the manifest",
                # Judged by test_each_lane_selects_its_own_modules_from_the_merge_commit.
                "Select the tests the change can affect",
            )
        ][1:]
        makes = [run for run in runs if run.startswith("make ")]
        test = 'make test REPO_TEST_MODULES="${TEST_MODULES}"'
        self.assertEqual(["make setup", test], makes)
        # validate and check are not dropped: org-ci.yml runs the contract on
        # every Core pull request (its events are pinned below).
        org = load(WORKFLOWS / "org-ci.yml")
        self.assertIn("pull_request", triggers_of(org))
        self.assertIn("merge_group", triggers_of(org))
        self.assertIn(
            "Run repository verification contract",
            [step.get("name") for step in org["jobs"]["analyze"]["steps"]],
        )
        # The only other steps measure `make test` for Core's Sonar analysis:
        # install the hash-pinned coverage after setup, write the report after
        # the test phase. Neither replaces or repeats a phase.
        others = [run for run in runs if not run.startswith("make ")]
        self.assertEqual(2, len(others))
        self.assertLess(runs.index("make setup"), runs.index(others[0]))
        self.assertLess(runs.index(others[0]), runs.index(test))
        self.assertIn("--require-hashes", others[0])
        self.assertIn("-r requirements-coverage.txt", others[0])
        self.assertLess(runs.index(test), runs.index(others[1]))
        self.assertIn("python -m coverage combine", others[1])
        self.assertNotIn("unittest", others[0] + others[1])

    def test_no_step_tolerates_failure(self) -> None:
        for step in self.steps:
            with self.subTest(step=step.get("name")):
                self.assertNotIn("continue-on-error", step)
        self.assertNotIn("continue-on-error", self.job)


class RulesetContextTests(unittest.TestCase):
    """Defect C: every required context is exact, unique and produced."""

    def setUp(self) -> None:
        payload = json.loads(RULESET.read_text(encoding="utf-8"))
        rules = [r for r in payload["rules"] if r["type"] == "required_status_checks"]
        self.assertEqual(1, len(rules))
        self.checks = rules[0]["parameters"]["required_status_checks"]
        self.contexts = [check["context"] for check in self.checks]

    def test_required_contexts_are_exact(self) -> None:
        self.assertEqual(EXPECTED_CONTEXTS, self.contexts)

    def test_bare_validate_is_not_required(self) -> None:
        self.assertNotIn("validate", self.contexts)

    def test_every_context_is_github_actions(self) -> None:
        for check in self.checks:
            with self.subTest(context=check["context"]):
                self.assertEqual(15368, check["integration_id"])

    def test_governance_job_has_a_unique_check_run_name(self) -> None:
        self.assertEqual(
            "Governance validate", check_run_name(load(GOVERNANCE_CI), "validate")
        )

    def test_every_context_is_produced_by_exactly_one_job(self) -> None:
        produced: dict[str, int] = {}
        for path in sorted(WORKFLOWS.glob("*.y*ml")):
            workflow = load(path)
            for job_id, job in (workflow.get("jobs") or {}).items():
                caller = check_run_name(workflow, job_id)
                names = {caller}
                uses = str(job.get("uses", ""))
                if uses.startswith("./.github/workflows/"):
                    called = load(ROOT / uses[2:])
                    names = {
                        f"{caller} / {check_run_name(called, called_id)}"
                        for called_id in called["jobs"]
                    }
                for name in names:
                    produced[name] = produced.get(name, 0) + 1
        for context in self.contexts:
            with self.subTest(context=context):
                self.assertEqual(1, produced.get(context, 0), context)


class NightlyDeepWorkflowTests(unittest.TestCase):
    """Full discovery is the main-only nightly workflow, not a self-ci job."""

    def setUp(self) -> None:
        self.workflow = load(NIGHTLY)
        self.job = job_named(self.workflow, "Nightly deep tests")
        self.steps = self.job["steps"]

    def test_schedule_is_0717_utc_and_dispatch_is_allowed(self) -> None:
        triggers = triggers_of(self.workflow)
        self.assertEqual([{"cron": "17 7 * * *"}], triggers["schedule"])
        self.assertIn("workflow_dispatch", triggers)
        self.assertNotIn("pull_request", triggers)
        self.assertNotIn("push", triggers)
        text = NIGHTLY.read_text(encoding="utf-8")
        self.assertNotIn("pull_request:", text)
        self.assertEqual("nightly-deep.yml", NIGHTLY.name)

    def test_permissions_are_contents_read(self) -> None:
        self.assertEqual({"contents": "read"}, self.workflow["permissions"])

    def test_ref_guard_fails_closed_unless_default_branch_is_main(self) -> None:
        guard = self.steps[0]
        self.assertEqual("Require Core default branch main", guard["name"])
        self.assertEqual("${{ github.repository }}", guard["env"]["REPOSITORY"])
        self.assertEqual("${{ github.ref_name }}", guard["env"]["REF_NAME"])
        self.assertEqual(
            "${{ github.event.repository.default_branch }}",
            guard["env"]["DEFAULT_BRANCH"],
        )
        run = str(guard["run"])
        self.assertIn("Quantum-L9/l9-ci-core", run)
        self.assertIn('"${REF_NAME}" != "${DEFAULT_BRANCH}"', run)
        self.assertIn('"${DEFAULT_BRANCH}" != "main"', run)
        self.assertIn("exit 1", run)
        self.assertIn("set -euo pipefail", run)

    def test_checks_out_the_exact_run_commit(self) -> None:
        checkout_at = step_index(
            self.steps,
            lambda step: step.get("name") == "Checkout immutable event revision",
        )
        reject_at = step_index(
            self.steps,
            lambda step: step.get("name") == "Reject an unadmitted dispatch",
        )
        self.assertLess(reject_at, checkout_at)
        checkout = self.steps[checkout_at]
        self.assertEqual("Checkout immutable event revision", checkout["name"])
        self.assertEqual("${{ github.sha }}", checkout["env"]["REVISION"])
        self.assertIn('fetch --depth=1 origin "${REVISION}"', checkout["run"])
        self.assertIn('test "$(git rev-parse HEAD)" = "${REVISION}"', checkout["run"])

    def test_runs_make_test_deep_fail_closed_on_the_pinned_interpreter(self) -> None:
        unit = job_named(load(SELF_CI), "Unit tests")
        nightly_python = setup_python(self.steps)
        self.assertEqual(setup_python(unit["steps"])["uses"], nightly_python["uses"])
        self.assertEqual("3.12", nightly_python["with"]["python-version"])
        self.assertGreaterEqual(self.job["timeout-minutes"], 10)
        runs = [str(step.get("run", "")) for step in self.steps]
        self.assertIn("make setup", runs[-3])
        # No pull request runs it (docs/test-phase-nightly.md): Core's own is here.
        self.assertIn("make validate", runs[-2])
        self.assertIn("make test-deep", runs[-1])
        self.assertNotIn("unittest discover", runs[-1])
        self.assertNotIn("continue-on-error", self.job)
        for step in self.steps:
            self.assertNotIn("continue-on-error", step)
            if "run" in step:
                self.assertIn("set -euo pipefail", step["run"])
                self.assertNotIn("|| true", step["run"])
        self.assertNotIn("unittest discover", NIGHTLY.read_text(encoding="utf-8"))
        self_ci = SELF_CI.read_text(encoding="utf-8")
        self.assertNotIn("make test-deep", self_ci)
        self.assertNotIn("nightly-deep.yml", self_ci)
        self.assertNotIn("17 7 * * *", self_ci)


def _pins(text: str) -> dict[str, str]:
    """``name -> version`` of every ``name==version`` line (comments, hashes
    and continuation lines ignored); names normalised as pip does."""

    pins: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+?)(?:\s|\\|$)", line)
        if match:
            pins[re.sub(r"[-_.]+", "-", match.group(1)).lower()] = match.group(2)
    return pins


class HashLockTests(unittest.TestCase):
    """SonarCloud githubactions:S8544: Core's own workflow installs are
    hash-locked, and each lock is exactly its declaration's closure."""

    def _lock(self, name: str) -> str:
        return (ROOT / name).read_text(encoding="utf-8")

    def test_every_locked_requirement_carries_a_hash(self) -> None:
        for name in (*LOCKED_FROM, PIP_LOCK):
            with self.subTest(lock=name):
                text = self._lock(name)
                pins = _pins(text)
                self.assertTrue(pins)
                blocks = re.split(r"(?m)^(?=[A-Za-z0-9])", text)
                for block in blocks:
                    if re.match(r"^[A-Za-z0-9]", block):
                        self.assertRegex(block, r"--hash=sha256:[0-9a-f]{64}", block)

    def test_each_lock_pins_its_declaration_identically(self) -> None:
        for lock, declaration in LOCKED_FROM.items():
            with self.subTest(lock=lock):
                declared = _pins(self._lock(declaration))
                locked = _pins(self._lock(lock))
                self.assertTrue(declared)
                for name, version in declared.items():
                    self.assertEqual(version, locked.get(name), name)

    def test_pip_lock_is_cores_pip_pin(self) -> None:
        pip = _pins(CONSUMER_PINS.read_text(encoding="utf-8"))["pip"]
        self.assertEqual({"pip": pip}, _pins(self._lock(PIP_LOCK)))

    def test_every_self_ci_install_requires_hashes(self) -> None:
        workflow = yaml.safe_load(SELF_CI.read_text(encoding="utf-8"))
        installs = [
            line.strip()
            for job in workflow["jobs"].values()
            for step in job.get("steps", [])
            for line in str(step.get("run", "")).splitlines()
            if re.search(r"\bpip install\b", line)
        ]
        self.assertTrue(installs)
        # The one parked exception (see UNLOCKED_INSTALL): exactly the runtime
        # declaration, once per job that installs it, never anything else.
        unlocked = [line for line in installs if "--require-hashes" not in line]
        self.assertEqual(
            [f"pip install --only-binary :all: {UNLOCKED_INSTALL}"], unlocked
        )
        for line in installs:
            with self.subTest(line=line):
                self.assertNotIn("--upgrade", line)


if __name__ == "__main__":
    unittest.main()

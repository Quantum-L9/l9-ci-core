"""TEST-NIGHTLY: no test phase on a judged event, for every repository.

Founder decision 2026-12-21 (docs/test-phase-nightly.md): when Core's scope
policy ``.l9/pr-test-scope.json`` carries ``"test_phase": "nightly"``, the
required check's repository verification runs ``setup check`` alone
on ``pull_request``, ``pull_request_target``, ``merge_group`` and ``push``,
under make-v1 and make-v2 alike. The nightly full suite (a ``schedule`` event)
still runs the test phase. The expense judge stops judging a phase that does
not run only when both readings, its own policy and the pinned action's, say
so; the Analyze receipt records the deferral, never a missing scope.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"
POLICY = ROOT / ".l9" / "pr-test-scope.json"
SCHEMA = ROOT / ".l9" / "core-analyze-receipt.schema.json"
MAKE_V1 = ROOT / "tools" / "l9_repo" / "facades" / "make-v1.mk"
sys.path.insert(0, str(ROOT / "tools"))

import analyze_receipt as receipt  # noqa: E402
import pr_expense_guard as guard  # noqa: E402


def _load_runner():
    spec = importlib.util.spec_from_file_location("l9_verify_nightly", RUNNER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _load_runner()
JUDGED = ("pull_request", "pull_request_target", "merge_group", "push")


def _policy(directory: Path, **top: object) -> Path:
    document: dict[str, object] = {
        "schema": "l9.pr-test-scope/v1",
        "kill_switch": False,
        "default_mode": "on",
        "repositories": {},
    }
    document.update(top)
    path = directory / "policy.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


class ShippedPolicyTests(unittest.TestCase):
    def test_core_ships_the_rule_for_every_repository(self) -> None:
        data = json.loads(POLICY.read_text(encoding="utf-8"))
        self.assertEqual("nightly", data["test_phase"])
        self.assertTrue(runner.test_phase_nightly())
        self.assertTrue(guard.test_phase_nightly())

    def test_only_the_activated_repositories_test_on_their_pull_requests(self) -> None:
        # CI-SELECTIVE-ACTIVATION-01 (2026-12-24). Core's own lanes are scoped in
        # self-ci.yml: its suite is unittest, which this action cannot scope.
        activated = {
            "Quantum-L9/Cursor-Governance",
            "Quantum-L9/l9-ci-sdk",
            "Quantum-L9/l9-semantic-compiler-engine",
        }
        listed = json.loads(POLICY.read_text(encoding="utf-8"))["repositories"]
        for repository in {*listed, "Quantum-L9/unlisted"}:
            with self.subTest(repository=repository):
                self.assertEqual(
                    repository not in activated,
                    runner.defers_test_phase(repository, "pull_request"),
                )
                self.assertEqual(
                    repository in activated, guard.tests_on_pull_request(repository)
                )
                for event in ("push", "merge_group"):
                    self.assertTrue(runner.defers_test_phase(repository, event))
        for repository in activated:
            self.assertTrue(runner.test_scope_relaxed(repository))
            self.assertEqual(
                120, runner.pull_request_test_budget(repository, "pull_request")
            )


class PhaseSelectionTests(unittest.TestCase):
    def test_a_judged_event_runs_no_test_phase_under_either_facade(self) -> None:
        for facade in ("make-v1", "make-v2"):
            for event in JUDGED:
                with self.subTest(facade=facade, event=event):
                    self.assertEqual(
                        ("setup", "check"),
                        runner.v2_run_phases(facade, event, nightly=True),
                    )

    def test_validate_runs_on_no_judged_event_and_on_every_other(self) -> None:
        # Operator, 2026-12-26: never on a pull request, whatever the test rule says.
        for facade in ("make-v1", "make-v2"):
            for nightly in (True, False):
                for event in (*JUDGED, "schedule", "workflow_dispatch", ""):
                    with self.subTest(facade=facade, nightly=nightly, event=event):
                        phases = runner.v2_run_phases(facade, event, nightly=nightly)
                        self.assertEqual(event not in JUDGED, "validate" in phases)
                        self.assertEqual("setup", phases[0])
                        self.assertIn("check", phases)

    def test_the_nightly_and_every_other_event_keep_the_whole_test_phase(
        self,
    ) -> None:
        for event in ("schedule", "workflow_dispatch", ""):
            with self.subTest(event=event):
                self.assertEqual(
                    ("setup", "validate", "check", "test"),
                    runner.v2_run_phases("make-v2", event, nightly=True),
                )
                self.assertEqual(
                    runner.V2_REQUIRED_PHASES,
                    runner.v2_run_phases("make-v1", event, nightly=True),
                )

    def test_without_the_rule_the_phases_are_unchanged(self) -> None:
        self.assertEqual(
            ("setup", "check", "test-fast"),
            runner.v2_run_phases("make-v2", "pull_request"),
        )
        self.assertEqual(
            ("setup", "check", "test"), runner.v2_run_phases("make-v1", "push")
        )

    def test_no_budget_binds_a_phase_that_does_not_run(self) -> None:
        with unittest.mock.patch.object(
            runner, "test_phase_nightly", return_value=True
        ):
            self.assertIsNone(runner.budgeted_phase("make-v2", "pull_request"))
            self.assertIsNone(runner.budgeted_phase("make-v1", "merge_group"))

    def test_a_pull_request_budget_never_stops_the_nightly_suite(self) -> None:
        # Nightly full suite 52093515054: .github's suite was stopped at 37 s.
        for facade in ("make-v1", "make-v2"):
            for event in ("schedule", "workflow_dispatch", "workflow_run"):
                with self.subTest(facade=facade, event=event):
                    self.assertIsNone(runner.budgeted_phase(facade, event))
        with unittest.mock.patch.object(
            runner, "test_phase_nightly", return_value=False
        ):
            self.assertEqual("test", runner.budgeted_phase("make-v1", "pull_request"))


class PolicyReadingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_the_field_turns_the_rule_on(self) -> None:
        self.assertTrue(
            runner.test_phase_nightly(_policy(self.dir, test_phase="nightly"))
        )

    def test_absent_or_pull_request_keeps_the_test_phase(self) -> None:
        self.assertFalse(runner.test_phase_nightly(_policy(self.dir)))
        self.assertFalse(
            runner.test_phase_nightly(_policy(self.dir, test_phase="pull_request"))
        )

    def test_the_kill_switch_does_not_bring_the_test_phase_back(self) -> None:
        path = _policy(self.dir, test_phase="nightly", kill_switch=True)
        self.assertTrue(runner.test_phase_nightly(path))

    def test_an_unreadable_rule_never_removes_testing(self) -> None:
        for value in ("weekly", 1, None, ["nightly"]):
            with self.subTest(value=value):
                self.assertFalse(
                    runner.test_phase_nightly(_policy(self.dir, test_phase=value))
                )
        missing = self.dir / "absent.json"
        self.assertFalse(runner.test_phase_nightly(missing))

    def test_an_invalid_value_makes_the_scope_policy_unavailable(self) -> None:
        with self.assertRaises(runner.ScopeUnavailable):
            runner.test_scope_mode("Quantum-L9/X", _policy(self.dir, test_phase="x"))


class RunnerTests(unittest.TestCase):
    """``run_v2`` runs two phases and records where the test phase went."""

    def test_a_pull_request_runs_setup_and_check_and_records_nightly(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            calls: list[str] = []

            def fake_phase(phase, argv, workspace, budget=None):  # noqa: ANN001
                calls.append(" ".join(argv))

            env = {
                "GITHUB_EVENT_NAME": "pull_request",
                "RUNNER_TEMP": directory,
                "L9_REPOSITORY_IDENTITY": "Quantum-L9/Consumer",
            }
            with (
                unittest.mock.patch.dict(os.environ, env, clear=False),
                unittest.mock.patch.object(
                    runner, "test_phase_nightly", return_value=True
                ),
                unittest.mock.patch.object(
                    runner, "materialize_inherited", return_value=None
                ),
                unittest.mock.patch.object(runner, "run_phase", fake_phase),
                unittest.mock.patch.object(
                    runner, "run_reported_test_phase", side_effect=AssertionError
                ),
            ):
                runner.run_v2(temp, facade="make-v2")
            self.assertEqual(["make setup", "make check"], calls)
            report = temp / runner.ANALYZE_REPORT_DIR
            scope = json.loads((report / runner.SCOPE_RECORD_FILE).read_text("utf-8"))
            self.assertEqual("nightly", scope["action"])
            self.assertEqual("test-fast", scope["phase"])
            phases = json.loads((report / runner.PHASES_RECORD_FILE).read_text("utf-8"))
            self.assertEqual(["setup", "check"], [p["phase"] for p in phases])


class JudgeTests(unittest.TestCase):
    """The judge waives the make test phase only on both readings."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.root = self.dir / "consumer"
        self.root.mkdir()
        # A whole-tree pytest in make test: REPO_TEST_FULL wherever it runs.
        (self.root / "Makefile").write_bytes(MAKE_V1.read_bytes())
        (self.root / "Repo.mk").write_text(
            ".PHONY: repo-setup repo-validate repo-check repo-test\n\n"
            "repo-setup:\n\t@true\n\nrepo-validate:\n\t@true\n\n"
            "repo-check:\n\t@true\n\nrepo-test:\n\tpython -m pytest\n",
            encoding="utf-8",
        )
        tests = self.root / "tests" / "unit"
        tests.mkdir(parents=True)
        (tests / "test_a.py").write_text("def test_ok():\n    pass\n", "utf-8")
        self.nightly = _policy(self.dir, test_phase="nightly")

    def _judge(self, pinned: Path | None, event: str = "pull_request"):
        env = {"GITHUB_REPOSITORY": "Quantum-L9/Consumer"}
        with unittest.mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop(guard.PINNED_SCOPE_POLICY_ENV, None)
            if pinned is not None:
                os.environ[guard.PINNED_SCOPE_POLICY_ENV] = str(pinned)
            return guard.judge(
                self.root, event=event, scope_resolved=True, changed_files=("a.py",)
            )

    def test_both_readings_make_the_phase_not_applicable(self) -> None:
        for event in ("pull_request", "merge", "push"):
            with self.subTest(event=event):
                decision = self._judge(self.nightly, event)
                self.assertEqual("NOT_APPLICABLE", decision.status)
                self.assertEqual(0, decision.exit_code)
                self.assertTrue(
                    any(f.startswith("TEST_PHASE_NIGHTLY") for f in decision.findings)
                )

    def test_a_pinned_action_without_the_rule_is_judged_as_before(self) -> None:
        other = self.dir / "pinned"
        other.mkdir()
        for pinned in (None, _policy(other, test_phase="pull_request")):
            with self.subTest(pinned=pinned):
                decision = self._judge(pinned)
                self.assertEqual("REPO_TEST_FULL", decision.status)
                self.assertEqual(1, decision.exit_code)

    def test_a_consumer_workflow_is_still_judged(self) -> None:
        workflows = self.root / ".github" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "ci.yml").write_text(
            "name: CI\non:\n  pull_request:\njobs:\n  t:\n    runs-on: ubuntu-24.04\n"
            "    steps:\n      - run: python -m pytest\n",
            encoding="utf-8",
        )
        self.assertEqual("FULL_PYTEST", self._judge(self.nightly).status)


def revision(root: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


def commit(root: Path, files: dict[str, str]) -> Path:
    """A repository at ``root`` whose one commit holds ``files``."""

    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    for args in (("init", "-q", "-b", "main"), ("add", "--all"),
                 ("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                  "commit", "-q", "-m", "x")):  # fmt: skip
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    return root


class ReceiptTests(unittest.TestCase):
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))

    def test_the_receipt_records_the_deferral_as_a_scope(self) -> None:
        suite = receipt.selected_suite(
            {"action": "nightly", "phase": "test-fast", "reason": "TEST-NIGHTLY"},
            "success",
        )
        self.assertEqual("nightly", suite["action"])
        rows = receipt.obligations_for(
            "a" * 40,
            suite,
            {
                "status": "unknown",
                "complete": None,
                "reason": "the test scope is nightly",
            },
            "success",
            [{"phase": "check", "status": "pass", "counts": {}}],
        )
        status = {row["id"]: row["status"] for row in rows}
        self.assertEqual("satisfied", status["scope_recorded"])
        self.assertNotEqual("unsatisfied", status["tests_passed"])
        self.assertNotEqual("fail", receipt.final_result("success", rows))

    def built(
        self, action: str = "nightly", test_phase: str | None = None
    ) -> dict[str, Any]:
        """The receipt the writer builds for a judged event's records, as run
        51172998087 left them: no test phase, a ``nightly`` scope. Core's
        checkout declares the repository's test roots and, when given, its
        ``test_phase``; that phase, or else ``check``, ran every declared test."""

        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        test_file = "tests/test_a.py"
        root = commit(
            directory / "consumer", {test_file: "def test_a():\n    assert True\n"}
        )
        declared: dict[str, object] = {"test_roots": ["tests/**"]}
        if test_phase:
            declared["test_phase"] = test_phase
        classes = {"repositories": {"Quantum-L9/Consumer": declared}}
        core = commit(
            directory / "core", {receipt.PR_CLASSES_FILE: json.dumps(classes)}
        )
        report = directory / receipt.REPORT_DIR
        report.mkdir()
        scope = {
            "action": action,
            "phase": "test",
            "reason": "TEST-NIGHTLY",
            "report": "plugin",
        }
        (report / receipt.SCOPE_RECORD_FILE).write_text(json.dumps(scope), "utf-8")
        phases = [
            {"phase": phase, "phase_status": "pass", "report": "plugin"}
            for phase in ("setup", "validate", "check")
            # A judged event plans no `validate`; only the full run below has it.
            if action != "nightly" or phase != "validate"
        ]
        (report / receipt.PHASES_RECORD_FILE).write_text(json.dumps(phases), "utf-8")
        session = {
            "schema": receipt.SESSION_SCHEMAS[-1],
            "role": "session",
            "rootdir": str(root),
            "xdist": False,
            "items": [f"{test_file}::test_a"],
            "outcomes": {
                "failed": [],
                "errored": [],
                "skipped": [],
                "unreported": [],
            },
            **dict.fromkeys(
                ("deselected", "failed", "errored", "skipped", "collection_errors"), 0
            ),
            "selected": 1,
            "passed": 1,
            "exitstatus": 0,
        }
        measured = test_phase if test_phase and action != "nightly" else "check"
        ran = receipt.phase_report_file(measured)
        (report / ran).write_text(json.dumps(session) + "\n", "utf-8")
        env = {
            "RECEIPT_REPOSITORY": "Quantum-L9/Consumer",
            "RECEIPT_WORKSPACE": str(root),
            "RECEIPT_MATRIX_ID": "org-semgrep",
            "RECEIPT_JOB_STATUS": "success",
            "RECEIPT_VERIFY_STATUS": "pass",
            "RECEIPT_VERIFY_OUTCOME": "success",
            "RECEIPT_VERIFY_MODE": "required",
            "RECEIPT_VERIFY_FAILURE": "none",
            "CORE_SHA": revision(core),
            "GITHUB_RUN_ID": "1",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_JOB": "analyze",
            "RUNNER_TEMP": str(directory),
        }
        built: dict[str, Any] = receipt.build(env, directory / "out", core)
        return built

    def test_the_writers_nightly_receipt_is_valid(self) -> None:
        for test_phase in (None, "validate"):
            with self.subTest(test_phase=test_phase):
                built = self.built(test_phase=test_phase)
                self.assertEqual([], receipt.validate(built))
                jsonschema.validate(built, self.schema)
                self.assertEqual("nightly", built["selected_suite"]["action"])
                self.assertEqual(2, len(built["phases"]))

    def test_a_nightly_receipt_never_proves_the_tests(self) -> None:
        # Quantum-L9/.github declares `validate`, which this event does not run;
        # another repository's `check` may run a pytest session too. Neither is the
        # test phase this event left to the nightly.
        for test_phase in (None, "validate"):
            with self.subTest(test_phase=test_phase):
                built = self.built(test_phase=test_phase)
                self.assertEqual("incomplete", built["verdict"]["result"])
                rows = {row["id"]: row for row in built["obligations"]}
                self.assertEqual("satisfied", rows["scope_recorded"]["status"])
                self.assertEqual("unknown", rows["tests_passed"]["status"])
                self.assertIn("did not run", rows["tests_passed"]["detail"])

    def test_the_same_records_without_the_deferral_prove_them(self) -> None:
        # What makes the receipt above incomplete is the deferral, nothing else.
        for test_phase in (None, "validate"):
            with self.subTest(test_phase=test_phase):
                built = self.built("full", test_phase)
                rows = {row["id"]: row["status"] for row in built["obligations"]}
                self.assertEqual("satisfied", rows["tests_passed"])
                self.assertEqual("pass", built["verdict"]["result"])

    def test_a_deferred_receipt_that_reads_pass_is_refused(self) -> None:
        built = self.built("full", "validate")
        self.assertEqual([], receipt.validate(built))
        built["selected_suite"]["action"] = "nightly"
        self.assertTrue(receipt.validate(built))
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(built, self.schema)
        # Not by the verdict alone: the satisfied obligation is refused as well.
        built["verdict"]["result"] = "incomplete"
        self.assertTrue(receipt.validate(built))
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(built, self.schema)

    def test_a_deferral_never_hides_a_failure(self) -> None:
        passed = [{"phase": "validate", "status": "pass", "counts": {}}]
        failed = [{"phase": "validate", "status": "fail", "counts": {}}]
        for job, phases in (("failure", passed), ("success", failed)):
            with self.subTest(job=job):
                self.assertEqual(
                    "unsatisfied",
                    receipt._tests_passed(job, phases, "validate", deferred=True)[0],
                )

    def test_every_action_the_writer_records_is_one_the_validators_allow(self) -> None:
        suite = self.schema["properties"]["selected_suite"]["properties"]["action"][
            "enum"
        ]
        scope = self.schema["$defs"]["completeness"]["properties"]["scope"]["enum"]
        self.assertEqual(list(receipt.ACTIONS), suite)
        self.assertEqual([None, *receipt.ACTIONS], scope)
        for action in ("full", "scoped", "none", "nightly"):
            recorded = receipt.selected_suite({"action": action}, "success")["action"]
            self.assertEqual(action, recorded)
            self.assertIn(recorded, receipt.ACTIONS)


if __name__ == "__main__":
    unittest.main()

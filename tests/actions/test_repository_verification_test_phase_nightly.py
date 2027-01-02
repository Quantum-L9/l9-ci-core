"""TEST-NIGHTLY: no test phase on a judged event, for every repository.

Founder decision 2026-12-21 (docs/test-phase-nightly.md): when Core's scope
policy ``.l9/pr-test-scope.json`` carries ``"test_phase": "nightly"``, the
required check's repository verification runs no test phase
on ``pull_request``, ``pull_request_target``, ``merge_group`` and ``push``,
under make-v1 and make-v2 alike. It runs ``setup validate check``, with
``validate`` under a 120 s ceiling (owner decisions 2026-12-29, amending
the one of 2026-12-26): past it the phase is stopped and left to the nightly. The nightly full suite (a ``schedule`` event)
still runs the test phase. The expense judge stops judging a phase that does
not run only when both readings, its own policy and the pinned action's, say
so; the Analyze receipt records the deferral, never a missing scope.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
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
import receipt_reuse as reuse  # noqa: E402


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

    #: CI-SELECTIVE-ACTIVATION-01 (2026-12-24), on a replay of each one's failures.
    QUALIFIED = frozenset(
        {
            "Quantum-L9/Cursor-Governance",
            "Quantum-L9/l9-ci-sdk",
            "Quantum-L9/l9-semantic-compiler-engine",
        }
    )
    #: 2026-12-29 (AGENTS.md §104): Core's check became required on the first three,
    #: whose own workflows run no test on a pull request into ``main``. 2027-01-01: the
    #: same entry for l9-repo-template.
    WIDENED = frozenset(
        {
            "Quantum-L9/l9-ci-debt-intelligence",
            # 2027-01-01: the same entry for six public repositories.
            "Quantum-L9/l9-assurance",
            "Quantum-L9/l9-ci-debt-lsp",
            "Quantum-L9/l9-harness",
            "Quantum-L9/l9-node-template",
            "Quantum-L9/l9-observability-core",
            "Quantum-L9/l9-pr-repair",
            "Quantum-L9/l9-ci-debt-resolver",
            "Quantum-L9/l9-deploy",
            "Quantum-L9/l9-repo-template",
        }
    )

    #: 2027-01-01: no pytest file, so Core cannot select; a pull request runs the whole
    #: suite, and nothing stops it at a ceiling.
    WHOLE = frozenset({"Quantum-L9/SEO-Bot"})

    def test_a_repository_without_pytest_files_runs_its_whole_suite(self) -> None:
        listed = json.loads(POLICY.read_text(encoding="utf-8"))["repositories"]
        for name in sorted(self.WHOLE):
            environ = {
                "GITHUB_EVENT_NAME": "pull_request",
                "L9_REPOSITORY_IDENTITY": name,
            }
            with (
                self.subTest(repository=name),
                unittest.mock.patch.dict(os.environ, environ),
            ):
                # ``full_suite: nightly`` would run its ``test-fast`` alone, and a
                # broken test outside that list would stay green.
                self.assertEqual(
                    {"mode": "on", "test_phase": "pull_request"}, listed[name]
                )
                self.assertNotEqual("pytest", runner.declared_test_runner(name))
                record = {"scope_mode": "on"}
                self.assertEqual(
                    ["make", "test"],
                    runner.full_suite_argv("make-v2", "test-fast", record),
                )

    def test_only_the_activated_repositories_test_on_their_pull_requests(self) -> None:
        # Core's own lanes are scoped in self-ci.yml: its suite is unittest, which
        # this action cannot scope.
        activated = self.QUALIFIED | self.WIDENED | self.WHOLE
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
            self.assertEqual(
                repository in self.QUALIFIED, runner.test_scope_relaxed(repository)
            )
            self.assertEqual(
                None if repository in self.WHOLE else 120,
                runner.pull_request_test_budget(repository, "pull_request"),
            )

    def test_the_widened_repositories_declare_exactly_the_ceilinged_test_phase(
        self,
    ) -> None:
        # No ``relaxed``: that selection is activated per repository on recorded
        # shadow evidence (docs/pr-test-scope-docs-data.md), and these have none.
        # ``full_suite: nightly`` is what puts the 120 s ceiling and the 40-file
        # bound on their pull requests; without it an unclear change would run the
        # whole suite there.
        listed = json.loads(POLICY.read_text(encoding="utf-8"))["repositories"]
        for repository in sorted(self.WIDENED):
            with self.subTest(repository=repository):
                self.assertEqual(
                    {
                        "mode": "on",
                        "full_suite": "nightly",
                        "test_phase": "pull_request",
                    },
                    listed[repository],
                )
                self.assertTrue(runner.merge_group_scoped(repository))
                self.assertIsNone(
                    runner.pull_request_test_budget(repository, "merge_group")
                )

    def test_an_unlisted_repository_still_tests_nightly_only(self) -> None:
        listed = json.loads(POLICY.read_text(encoding="utf-8"))["repositories"]
        for repository in ("Quantum-L9/unlisted", "Quantum-L9/Gate_SDK"):
            with self.subTest(repository=repository):
                self.assertNotIn(repository, listed)
                for event in ("pull_request", "merge_group", "push"):
                    self.assertTrue(runner.defers_test_phase(repository, event))
                self.assertFalse(guard.tests_on_pull_request(repository))
                self.assertIsNone(
                    runner.pull_request_test_budget(repository, "pull_request")
                )


class PhaseSelectionTests(unittest.TestCase):
    def test_a_judged_event_runs_no_test_phase_under_either_facade(self) -> None:
        for facade in ("make-v1", "make-v2"):
            for event in JUDGED:
                with self.subTest(facade=facade, event=event):
                    self.assertEqual(
                        ("setup", "validate", "check"),
                        runner.v2_run_phases(facade, event, nightly=True),
                    )

    def test_validate_runs_on_every_event_in_its_contract_position(self) -> None:
        # Operator, 2026-12-29: back on a judged event, whatever the test rule says.
        for facade in ("make-v1", "make-v2"):
            for nightly in (True, False):
                for event in (*JUDGED, "schedule", "workflow_dispatch", ""):
                    with self.subTest(facade=facade, nightly=nightly, event=event):
                        phases = runner.v2_run_phases(facade, event, nightly=nightly)
                        self.assertEqual(("setup", "validate", "check"), phases[:3])

    def test_only_a_judged_event_has_the_validate_ceiling(self) -> None:
        self.assertEqual(120, runner.VALIDATE_CEILING_SECONDS)
        for event in JUDGED:
            self.assertEqual(120, runner.validate_ceiling(event), event)
        for event in ("schedule", "workflow_dispatch", "workflow_run", "release", ""):
            self.assertIsNone(runner.validate_ceiling(event), event)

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
            ("setup", "validate", "check", "test-fast"),
            runner.v2_run_phases("make-v2", "pull_request"),
        )
        self.assertEqual(
            ("setup", "validate", "check", "test"),
            runner.v2_run_phases("make-v1", "push"),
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
            self.assertEqual(["make setup", "make validate", "make check"], calls)
            report = temp / runner.ANALYZE_REPORT_DIR
            scope = json.loads((report / runner.SCOPE_RECORD_FILE).read_text("utf-8"))
            self.assertEqual("nightly", scope["action"])
            self.assertEqual("test-fast", scope["phase"])
            phases = json.loads((report / runner.PHASES_RECORD_FILE).read_text("utf-8"))
            self.assertEqual(
                [("setup", "pass"), ("validate", "pass"), ("check", "pass")],
                [(p["phase"], p["phase_status"]) for p in phases],
            )


CEILING = runner.VALIDATE_CEILING_SECONDS


class ValidateCeilingTests(unittest.TestCase):
    """``make validate`` on a judged event: 120 s, then the nightly's.

    Owner decisions 2026-12-29 (docs/test-phase-nightly.md): 60 s, raised to 120 s
    the same day. Every repository but ``.github`` finishes in under 15 s.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.temp = Path(self._tmp.name)
        self.summary = self.temp / "summary.md"
        self.summary.write_text("", encoding="utf-8")
        self.calls: list[tuple[str, int | None]] = []
        self.outcome: dict[str, object] = {}
        self.output = ""

    def fake_phase(self, phase, argv, workspace, budget=None, grace=0):  # noqa: ANN001
        self.calls.append((phase, budget))
        outcome = self.outcome.get(phase)
        if outcome == "stop" and budget is not None:
            raise runner.PhaseBudgetExceeded(phase, argv, budget, budget + 0.2, [])
        if isinstance(outcome, int):
            raise runner.PhaseError(phase, argv, outcome, ["boom\n"])

    def run_v2(self, event: str = "pull_request", facade: str = "make-v2") -> None:
        self.calls.clear()
        env = {
            "GITHUB_EVENT_NAME": event,
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "RUNNER_TEMP": str(self.temp),
            "L9_REPOSITORY_IDENTITY": "Quantum-L9/Consumer",
        }
        output = io.StringIO()
        try:
            with (
                unittest.mock.patch.dict(os.environ, env, clear=False),
                unittest.mock.patch.object(
                    runner, "materialize_inherited", return_value=None
                ),
                unittest.mock.patch.object(runner, "run_phase", self.fake_phase),
                contextlib.redirect_stdout(output),
            ):
                runner.run_v2(self.temp, facade=facade)
        finally:
            self.output = output.getvalue()

    def phases(self) -> dict[str, dict[str, Any]]:
        path = self.temp / runner.ANALYZE_REPORT_DIR / runner.PHASES_RECORD_FILE
        return {p["phase"]: p for p in json.loads(path.read_text("utf-8"))}

    def test_a_short_validate_passes_as_any_phase_under_either_facade(self) -> None:
        for facade in ("make-v1", "make-v2"):
            for event in JUDGED:
                with self.subTest(facade=facade, event=event):
                    self.run_v2(event, facade)
                    self.assertEqual(
                        [("setup", None), ("validate", CEILING), ("check", None)],
                        self.calls,
                    )
                    record = self.phases()["validate"]
                    self.assertEqual("pass", record["phase_status"])
                    self.assertNotIn("stopped", record)
                    self.assertNotIn("::notice", self.output)

    def test_a_validate_that_fails_inside_the_ceiling_fails_the_check(self) -> None:
        self.outcome = {"validate": 2}
        with self.assertRaises(runner.PhaseError) as raised:
            self.run_v2()
        self.assertNotIsInstance(raised.exception, runner.PhaseBudgetExceeded)
        self.assertEqual([("setup", None), ("validate", CEILING)], self.calls)
        phases = self.phases()
        self.assertEqual("fail", phases["validate"]["phase_status"])
        self.assertEqual("not_run", phases["check"]["phase_status"])
        self.assertNotIn("stopped", phases["check"])

    def test_at_the_ceiling_it_is_left_to_the_nightly_and_the_rest_runs(self) -> None:
        self.outcome = {"validate": "stop"}
        for facade in ("make-v1", "make-v2"):
            with self.subTest(facade=facade):
                self.run_v2(facade=facade)  # no failure
                self.assertEqual(
                    [("setup", None), ("validate", CEILING), ("check", None)],
                    self.calls,
                )
                phases = self.phases()
                # Never a pass, never a failure.
                self.assertEqual("not_run", phases["validate"]["phase_status"])
                self.assertEqual(
                    {
                        "ceiling_seconds": 120,
                        "elapsed_seconds": 120.2,
                        "deferred": "nightly",
                    },
                    phases["validate"]["stopped"],
                )
                self.assertEqual("pass", phases["check"]["phase_status"])
                sentence = (
                    "make validate stopped at its 120 s ceiling; the nightly full "
                    "suite runs it (not a failure, and not a pass)"
                )
                self.assertIn(
                    f"::notice title=Repository verification::{sentence}", self.output
                )
                self.assertIn(sentence, self.summary.read_text("utf-8"))
                with unittest.mock.patch.dict(
                    os.environ, {"RUNNER_TEMP": str(self.temp)}
                ):
                    self.assertEqual([sentence], runner.stopped_phases())

    def test_the_test_phase_still_runs_after_a_stopped_validate(self) -> None:
        self.outcome = {"validate": "stop"}
        with unittest.mock.patch.object(
            runner, "test_phase_nightly", return_value=False
        ):
            self.run_v2(facade="make-v2")
        self.assertEqual(
            ["setup", "validate", "check", "test-fast"], [c[0] for c in self.calls]
        )
        phases = self.phases()
        self.assertEqual("not_run", phases["validate"]["phase_status"])
        self.assertEqual("pass", phases["test-fast"]["phase_status"])

    def test_the_stop_names_its_own_limit_not_the_test_budget(self) -> None:
        error = runner.PhaseBudgetExceeded(
            "validate", ["make", "validate"], 120, 120.2, []
        )
        self.assertEqual(
            "phase validate exceeded validate_ceiling_seconds=120 (measured 120.2 s)",
            str(error),
        )
        test = runner.PhaseBudgetExceeded("test", ["make", "test"], 30, 31.0, [])
        self.assertIn("pr_test_budget_seconds=30", str(test))

    def run_for(self, seconds: float) -> tuple[dict[str, object], str]:
        """``validate`` under Core's own ceiling, as if it needed ``seconds``.

        The real mechanism (``run_phase``) on a simulated clock: only the process
        and the clock it is timed with are replaced.
        """

        now = [0.0]

        def wait(timeout: float | None = None) -> int:
            if timeout is not None and seconds > timeout:
                now[0] += timeout
                raise subprocess.TimeoutExpired(["make", "validate"], timeout)
            now[0] = max(now[0], min(seconds, runner.VALIDATE_CEILING_SECONDS))
            return 0

        process = unittest.mock.Mock(pid=0)
        process.wait.side_effect = wait
        record: dict[str, object] = {}
        ceiling = runner.validate_ceiling("pull_request")
        assert ceiling is not None
        output = io.StringIO()
        with (
            unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.temp)}),
            unittest.mock.patch.object(
                runner.subprocess, "Popen", return_value=process
            ),
            unittest.mock.patch.object(runner.os, "killpg") as killpg,
            unittest.mock.patch.object(runner.time, "monotonic", lambda: now[0]),
            contextlib.redirect_stdout(output),
        ):
            runner.run_ceilinged_phase(
                "validate", ["make", "validate"], self.temp, ceiling, record
            )
        self.assertEqual(seconds > ceiling, killpg.called)
        return record, output.getvalue()

    def test_a_validate_of_100_seconds_passes(self) -> None:
        # 60 s stopped it until 2026-12-29.
        record, output = self.run_for(100)
        self.assertEqual("pass", record["phase_status"])
        self.assertNotIn("stopped", record)
        self.assertIn("took 100.0 s of validate_ceiling_seconds=120\n", output)
        self.assertNotIn("::notice", output)

    def test_a_longer_validate_is_stopped_at_120_seconds(self) -> None:
        # Not a failure (nothing is raised) and not a pass.
        record, output = self.run_for(121)
        self.assertEqual("not_run", record["phase_status"])
        self.assertEqual(
            {"ceiling_seconds": 120, "elapsed_seconds": 120.0, "deferred": "nightly"},
            record["stopped"],
        )
        self.assertIn(
            "make validate stopped at its 120 s ceiling; the nightly full suite "
            "runs it (not a failure, and not a pass)",
            output,
        )

    def test_the_real_budget_mechanism_stops_the_phase(self) -> None:
        # One mechanism: run_phase's budget, which stops the process group.
        record: dict[str, object] = {}
        with (
            unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.temp)}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            runner.run_ceilinged_phase(
                "validate",
                [sys.executable, "-c", "import time; time.sleep(30)"],
                self.temp,
                1,
                record,
            )
        self.assertEqual("not_run", record["phase_status"])
        stopped = record["stopped"]
        assert isinstance(stopped, dict)
        self.assertEqual(1, stopped["ceiling_seconds"])
        self.assertLess(stopped["elapsed_seconds"], 10)

    def test_the_nightly_and_a_dispatch_run_validate_with_no_ceiling(self) -> None:
        self.outcome = {"validate": "stop"}  # only a budgeted run can be stopped
        for facade in ("make-v1", "make-v2"):
            for event in ("schedule", "workflow_dispatch"):
                with self.subTest(facade=facade, event=event):
                    self.run_v2(event, facade)
                    self.assertEqual(
                        [
                            ("setup", None),
                            ("validate", None),
                            ("check", None),
                            ("test", None),
                        ],
                        self.calls,
                    )
                    self.assertEqual("pass", self.phases()["validate"]["phase_status"])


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
        self,
        action: str = "nightly",
        test_phase: str | None = None,
        validate: dict[str, object] | None = None,
        tests: dict[str, object] | None = None,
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
        phases: list[dict[str, object]] = [
            {"phase": phase, "phase_status": "pass", "report": "plugin"}
            for phase in ("setup", "validate", "check")
        ]
        # ``validate``: what the runner recorded for a phase stopped at its ceiling.
        phases[1].update(validate or {})
        if tests is not None:
            # A test phase that began: the runner lists it, whatever became of it.
            phases.append({"phase": "test-fast", "report": "plugin", **tests})
            scope.update(phase="test-fast", **tests)
            (report / receipt.SCOPE_RECORD_FILE).write_text(json.dumps(scope), "utf-8")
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
                self.assertEqual(3, len(built["phases"]))

    STOPPED = {
        "phase_status": "not_run",
        "stopped": {
            "ceiling_seconds": 120,
            "elapsed_seconds": 120.2,
            "deferred": "nightly",
        },
    }

    def test_a_validate_stopped_at_its_ceiling_makes_the_receipt_incomplete(
        self,
    ) -> None:
        # With the tests run and passed, and with the tests left to the nightly.
        for action, test_phase in (
            ("full", None),
            ("nightly", None),
            ("nightly", "validate"),
        ):
            with self.subTest(action=action, test_phase=test_phase):
                built = self.built(action, test_phase, validate=self.STOPPED)
                self.assertEqual([], receipt.validate(built))
                jsonschema.validate(built, self.schema)
                entry = built["phases"][1]
                self.assertEqual(
                    ("validate", "not_run"), (entry["phase"], entry["status"])
                )
                self.assertEqual("unknown", entry["counts"]["status"])
                reason = entry["counts"]["reason"]
                self.assertTrue(reason.startswith(receipt.STOPPED_AT_CEILING), reason)
                self.assertIn("of 120 s", reason)
                self.assertNotIn("test(s)", reason)
                self.assertNotIn("did not run", reason)
                rows = {row["id"]: row for row in built["obligations"]}
                self.assertEqual("unknown", rows["tests_passed"]["status"])
                self.assertIn(
                    "phase validate was stopped at its ceiling",
                    rows["tests_passed"]["detail"],
                )
                self.assertEqual("incomplete", built["verdict"]["result"])

    def test_a_run_whose_validate_was_stopped_is_never_reused(self) -> None:
        # AGENTS.md §99 admits one gap, the test phase left to the nightly.
        # A `validate` that finished leaves that gap alone, also where the repository
        # declares `validate` as its test phase, as Quantum-L9/.github does.
        for test_phase in (None, "validate"):
            deferred = self.built("nightly", test_phase)
            self.assertTrue(reuse._only_tests_deferred(deferred), test_phase)
        for action in ("nightly", "full"):
            with self.subTest(action=action):
                built = self.built(action, validate=self.STOPPED)
                self.assertFalse(reuse._only_tests_deferred(built))
                with self.assertRaises(reuse.ReuseRefused):
                    reuse.check_pass(
                        built,
                        {},
                        None,
                        receipt.validate,
                        tests_deferred=True,  # type: ignore[arg-type]
                    )

    def test_a_run_whose_tests_were_stopped_is_never_reused(self) -> None:
        # Cursor-Governance#2553 reused run 53133886087, stopped with 69 selected tests
        # never run, as one that had passed. A stop rewrites the scope record to
        # `nightly`, as a phase left to the nightly by declaration has it.
        stopped = {
            "phase_status": "not_run",
            "stopped": {"ceiling_seconds": 120, "elapsed_seconds": 122.0,
                        "passed": 1029, "not_run": 69},
        }  # fmt: skip
        built = self.built("nightly", tests=stopped)
        self.assertEqual([], receipt.validate(built))
        self.assertEqual("nightly", built["selected_suite"]["action"])
        self.assertEqual("incomplete", built["verdict"]["result"])
        self.assertTrue(reuse._only_tests_deferred(self.built("nightly")))
        self.assertFalse(reuse._only_tests_deferred(built))
        with self.assertRaisesRegex(reuse.ReuseRefused, "verdict is not pass"):
            reuse.check_pass(
                built, {}, None, receipt.validate, tests_deferred=True  # type: ignore[arg-type]
            )  # fmt: skip

    def test_a_stopped_validate_never_hides_a_failure(self) -> None:
        built = self.built("full", validate=self.STOPPED)
        phases = built["phases"]
        self.assertEqual(
            "unsatisfied",
            receipt._tests_passed("failure", phases, stopped=["validate"])[0],
        )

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

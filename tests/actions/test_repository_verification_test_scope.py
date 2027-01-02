"""PR-TEST-SCOPE wiring in repository verification (``run.py``).

On a ``pull_request`` or ``merge_group`` (CI-LAT-2), for a repository Core's
``.l9/pr-test-scope.json`` has ``on``, the final test phase runs with
``PYTEST_ADDOPTS`` naming the scope tool's argsfile, or is skipped when no test
is affected. A merge group's base is ``merge_group.base_sha``. ``shadow``
reports and changes nothing; ``off``, an unlisted repository, every other event
and every error run the phase exactly as before.

A declared budget (CI-LAT-2, CTO answer A-CL-004): in a repository Core has
``on`` it bounds only a scoped run; ``off`` and ``shadow`` keep L1's meaning.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"
POLICY = ROOT / ".l9" / "pr-test-scope.json"
REPOSITORY = "Quantum-L9/Consumer"
BASE = "b" * 40
GROUP_BASE = "c" * 40


def _load_runner():
    spec = importlib.util.spec_from_file_location("l9_verify_test_scope", RUNNER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _load_runner()


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class ScopeWiringCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.directory.name)
        self.workspace = self.temp / "consumer"
        self.workspace.mkdir()
        self.summary = self.temp / "summary.md"
        self.summary.write_text("", encoding="utf-8")
        self.event = self.temp / "event.json"
        self.event.write_text(
            json.dumps({"pull_request": {"base": {"sha": BASE}}}), encoding="utf-8"
        )
        self.argsfile = self.temp / "scope.args"
        self.argsfile.write_text("--deselect=tests/test_x.py\n", encoding="utf-8")
        self.policy = self.temp / "pr-test-scope.json"
        self.set_policy("on")
        self.calls: list[tuple[str, str | None]] = []
        self.budgets: list[tuple[str, int | None]] = []
        self.tool_calls: list[list[str]] = []
        self.argvs: list[list[str]] = []
        self.signals: list[tuple[str, str | None]] = []
        self.decision: dict[str, object] = self.scoped()
        self.failures: list[Exception] = []
        environ = {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_EVENT_PATH": str(self.event),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "L9_REPOSITORY_IDENTITY": REPOSITORY,
            "RUNNER_TEMP": str(self.temp),
            "PYTEST_ADDOPTS": "-x",
        }
        for patcher in (
            unittest.mock.patch.dict(os.environ, environ),
            unittest.mock.patch.object(runner, "TEST_SCOPE_POLICY", self.policy),
            unittest.mock.patch.object(runner, "run_phase", self.fake_phase),
            unittest.mock.patch.object(runner, "_run_scope_tool", self.fake_tool),
            unittest.mock.patch.object(runner, "materialize_inherited", lambda _: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def set_policy(
        self, mode: str | None, *, kill: bool = False, name: str = REPOSITORY
    ) -> None:
        repositories = {} if mode is None else {name: {"mode": mode}}
        self.policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": kill,
                    "repositories": repositories,
                }
            ),
            encoding="utf-8",
        )

    def scoped(self) -> dict[str, object]:
        return {
            "mode": "scoped",
            "reason": "1 changed path(s) reach 1 test file(s)",
            "selected": ["tests/test_y.py"],
            "ignored": ["tests/test_x.py"],
            "total": 2,
            "changed": 1,
            "no_cov": True,
            "argsfile": str(self.argsfile),
        }

    def fake_phase(self, phase, argv, workspace, budget=None) -> None:
        self.signals.append(
            (" ".join(argv), os.environ.get(runner.CORE_TEST_SCOPE_ENV))
        )
        self.calls.append((phase, os.environ.get("PYTEST_ADDOPTS")))
        self.argvs.append(list(argv))
        self.budgets.append((phase, budget))
        if self.failures and phase == argv[-1] and phase.startswith("test"):
            raise self.failures.pop(0)

    def fake_tool(self, argv, **_kwargs):
        self.tool_calls.append(list(argv))
        if isinstance(self.decision, Exception):
            raise self.decision
        return subprocess.CompletedProcess(argv, 0, json.dumps(self.decision), "")

    def run_v2(self, facade: str = "make-v2", budget: int | None = None) -> None:
        runner.run_v2(self.workspace, facade, budget)

    def as_merge_group(self, base: object = GROUP_BASE) -> None:
        os.environ["GITHUB_EVENT_NAME"] = "merge_group"
        group = {} if base is None else {"base_sha": base, "head_sha": "d" * 40}
        self.event.write_text(json.dumps({"merge_group": group}), encoding="utf-8")

    def _final_budgets(self) -> list[int | None]:
        return [b for phase, b in self.budgets if phase.startswith("test")]

    def summary_text(self) -> str:
        return self.summary.read_text(encoding="utf-8")


class FullSuiteFailSafeTests(ScopeWiringCase):
    """CCVC L3: a scoped event the scope cannot resolve runs the whole suite
    (the facade's ``test``), never the consumer's bounded catalog; a resolved
    scope is the authoritative selection and its record says so."""

    def scope_record(self) -> dict[str, object]:
        path = self.temp / runner.ANALYZE_REPORT_DIR / runner.SCOPE_RECORD_FILE
        return json.loads(path.read_text(encoding="utf-8"))

    def test_a_scoped_run_is_the_catalog_target_and_authoritative(self) -> None:
        self.run_v2()
        self.assertEqual(["make", "test-fast"], self.argvs[-1])
        record = self.scope_record()
        self.assertEqual("authoritative", record["selection"])
        self.assertEqual("make test", record["full_suite"])

    def test_no_affected_test_is_an_authoritative_empty_selection(self) -> None:
        self.decision = dict(self.scoped(), mode="none", selected=[], argsfile="")
        self.run_v2()
        self.assertEqual("authoritative", self.scope_record()["selection"])

    def test_an_unresolvable_scope_runs_the_whole_suite(self) -> None:
        for decision in (
            {"mode": "full", "reason": "a change to uv.lock can change every test"},
            OSError("no python"),
        ):
            with self.subTest(decision=decision):
                self.argvs.clear()
                self.decision = decision  # type: ignore[assignment]
                self.run_v2()
                self.assertEqual(["make", "test"], self.argvs[-1])
                self.assertEqual("test-fast", self.calls[-1][0])
                record = self.scope_record()
                self.assertEqual("full", record["action"])
                self.assertNotIn("selection", record)

    def test_a_scope_misfire_reruns_the_whole_suite(self) -> None:
        self.failures = [
            runner.PhaseError(
                "test-fast", ["make", "test-fast"], 2, ["3 deselected in 0.10s\n"]
            )
        ]
        self.run_v2()
        self.assertEqual([["make", "test-fast"], ["make", "test"]], self.argvs[-2:])

    def test_shadow_off_and_unscoped_events_keep_the_phase(self) -> None:
        for mode in ("shadow", "off"):
            with self.subTest(mode=mode):
                self.set_policy(mode)
                self.decision = {"mode": "full", "reason": "doubt"}
                self.argvs.clear()
                self.run_v2()
                self.assertEqual(["make", "test-fast"], self.argvs[-1])
        self.set_policy("on")
        os.environ["GITHUB_EVENT_NAME"] = "push"
        self.argvs.clear()
        self.run_v2()
        self.assertEqual(["make", "test-fast"], self.argvs[-1])

    def test_make_v1_has_only_its_whole_suite(self) -> None:
        self.decision = {"mode": "full", "reason": "doubt"}
        self.run_v2("make-v1")
        self.assertEqual(["make", "test"], self.argvs[-1])


class CoreTestScopeSignalTests(ScopeWiringCase):
    """L9_CORE_TEST_SCOPE (docs/core-test-scope.md, MC-A487 item 6).

    Core sets ``full`` on exactly the run it makes the facade's whole suite by
    its own decision, so a consumer whose ``make test`` narrows itself on a
    pull request can honour it. Every other run carries no signal, so a
    consumer that ignores it is unchanged.
    """

    FULL = ("make test", runner.CORE_TEST_SCOPE_FULL)

    def unsignalled(self, entries: list[tuple[str, str | None]]) -> None:
        for argv, signal in entries:
            with self.subTest(argv=argv):
                self.assertIsNone(signal)

    def test_the_contract_is_one_name_and_one_value(self) -> None:
        self.assertEqual("L9_CORE_TEST_SCOPE", runner.CORE_TEST_SCOPE_ENV)
        self.assertEqual("full", runner.CORE_TEST_SCOPE_FULL)
        doc = (ROOT / "docs" / "core-test-scope.md").read_text(encoding="utf-8")
        self.assertIn("`L9_CORE_TEST_SCOPE=full`", doc)

    def test_an_unresolvable_scope_signals_its_whole_suite_run_only(self) -> None:
        self.decision = {"mode": "full", "reason": "a lock change"}
        self.run_v2()
        self.assertEqual(self.FULL, self.signals[-1])
        self.unsignalled(self.signals[:-1])
        self.assertNotIn(runner.CORE_TEST_SCOPE_ENV, os.environ)

    def test_a_misfire_signals_the_whole_suite_rerun_only(self) -> None:
        self.failures = [
            runner.PhaseError(
                "test-fast", ["make", "test-fast"], 2, ["3 deselected in 0.10s\n"]
            )
        ]
        self.run_v2()
        self.assertEqual(("make test-fast", None), self.signals[-2])
        self.assertEqual(self.FULL, self.signals[-1])

    def test_no_other_run_carries_the_signal(self) -> None:
        cases = {
            "scoped": lambda: None,
            "no affected test": lambda: setattr(
                self, "decision", dict(self.scoped(), mode="none", selected=[])
            ),
            "shadow": lambda: (
                self.set_policy("shadow"),
                setattr(self, "decision", {"mode": "full", "reason": "doubt"}),
            ),
            "push": lambda: os.environ.__setitem__("GITHUB_EVENT_NAME", "push"),
        }
        for name, arrange in cases.items():
            with self.subTest(name):
                self.signals.clear()
                arrange()
                self.run_v2()
                self.unsignalled(self.signals)
        self.signals.clear()
        self.decision = {"mode": "full", "reason": "doubt"}
        self.run_v2("make-v1")
        self.unsignalled(self.signals)

    def test_an_inherited_signal_never_reaches_a_phase(self) -> None:
        os.environ[runner.CORE_TEST_SCOPE_ENV] = runner.CORE_TEST_SCOPE_FULL
        self.run_v2()
        self.assertEqual(["make", "test-fast"], self.argvs[-1])
        self.unsignalled(self.signals)


class ScopeAppliedTests(ScopeWiringCase):
    def test_on_scopes_only_the_test_phase(self) -> None:
        self.run_v2()
        self.assertEqual(
            [
                ("setup", "-x"),
                ("validate", "-x"),
                ("check", "-x"),
                ("test-fast", f"-x @{self.argsfile}"),
            ],
            self.calls,
        )
        self.assertEqual("-x", os.environ["PYTEST_ADDOPTS"])
        self.assertIn("run 1 of 2 test file(s)", self.summary_text())
        self.assertIn("coverage off", self.summary_text())
        self.assertIn(BASE, self.tool_calls[0])
        self.assertEqual(
            "HEAD", self.tool_calls[0][self.tool_calls[0].index("--head") + 1]
        )

    def test_make_v1_scopes_its_test_phase(self) -> None:
        self.run_v2("make-v1")
        self.assertEqual(("test", f"-x @{self.argsfile}"), self.calls[-1])

    def test_unset_addopts_is_the_argsfile_alone_and_stays_unset(self) -> None:
        del os.environ["PYTEST_ADDOPTS"]
        self.run_v2()
        self.assertEqual(("test-fast", f"@{self.argsfile}"), self.calls[-1])
        self.assertNotIn("PYTEST_ADDOPTS", os.environ)

    def test_no_affected_test_skips_the_phase_and_says_so(self) -> None:
        self.decision = dict(self.scoped(), mode="none", selected=[], argsfile="")
        self.run_v2()
        self.assertEqual(["setup", "validate", "check"], [c[0] for c in self.calls])
        self.assertIn("scope: no affected tests", self.summary_text())

    def test_scope_misfire_reruns_the_phase_unscoped(self) -> None:
        self.failures = [
            runner.PhaseError(
                "test-fast", ["make", "test-fast"], 2, ["3 deselected in 0.10s\n"]
            )
        ]
        self.run_v2()
        self.assertEqual(
            [("test-fast", f"-x @{self.argsfile}"), ("test-fast", "-x")],
            self.calls[-2:],
        )
        self.assertIn("running the full test phase", self.summary_text())

    def test_a_real_failure_of_a_scoped_phase_is_the_phase_failure(self) -> None:
        self.failures = [
            runner.PhaseError(
                "test-fast", ["make", "test-fast"], 2, ["1 failed, 1 passed\n"]
            )
        ]
        with self.assertRaises(runner.PhaseError):
            self.run_v2()
        self.assertEqual(1, sum(1 for phase, _ in self.calls if phase == "test-fast"))
        self.assertEqual("-x", os.environ["PYTEST_ADDOPTS"])

    def test_a_budget_overrun_is_never_retried(self) -> None:
        error = runner.PhaseBudgetExceeded(
            "test-fast", ["make", "test-fast"], 10, 11.0, ["no tests ran\n"]
        )
        self.assertFalse(runner.scope_misfired(error))


class ScopeNotAppliedTests(ScopeWiringCase):
    def assert_unchanged(self) -> None:
        self.assertEqual(
            [
                ("setup", "-x"),
                ("validate", "-x"),
                ("check", "-x"),
                (self.calls[-1][0], "-x"),
            ],
            self.calls,
        )

    def test_shadow_reports_and_changes_nothing(self) -> None:
        self.set_policy("shadow")
        self.run_v2()
        self.assert_unchanged()
        self.assertIn(
            "(shadow, nothing changed): would run 1 of 2", self.summary_text()
        )

    def test_shadow_none_still_runs_the_phase(self) -> None:
        self.set_policy("shadow")
        self.decision = dict(self.scoped(), mode="none", argsfile="")
        self.run_v2()
        self.assert_unchanged()
        self.assertIn("would skip the test phase", self.summary_text())

    def test_a_shadow_record_is_reported_and_changes_nothing(self) -> None:
        # CI-SELECTIVE-REUSE L1: the tool's decision is still `full`.
        shadow = {
            "causes": ["make_paths", "unnamed_files"],
            "paths": ["docs/campaigns/brief/index.json"],
            "readers": {},
            "listed": 2,
            "would": "scoped",
            "would_select": 2,
        }
        self.decision = dict(
            self.scoped(),
            mode="full",
            argsfile="",
            reason="a change to Repo.mk can change every test",
            shadow=shadow,
        )
        self.run_v2()
        self.assert_unchanged()
        self.assertIn(
            "(shadow record, nothing changed): re-judged make_paths, unnamed_files; "
            "would be scoped",
            self.summary_text(),
        )

    def test_a_decision_without_a_shadow_record_reports_none(self) -> None:
        self.decision = dict(self.scoped(), shadow=None)
        self.run_v2()
        self.assertNotIn("shadow record", self.summary_text())

    def test_off_unlisted_and_kill_switch_never_run_the_tool(self) -> None:
        for kwargs in (
            {"mode": "off"},
            {"mode": None},
            {"mode": "on", "name": "Quantum-L9/Other"},
            {"mode": "on", "kill": True},
        ):
            with self.subTest(**kwargs):
                self.calls.clear()
                self.set_policy(**kwargs)
                self.run_v2()
                self.assert_unchanged()
                self.assertEqual([], self.tool_calls)
                self.assertEqual("", self.summary_text())

    def test_other_events_are_never_scoped(self) -> None:
        for event in ("push", "schedule", "workflow_dispatch"):
            with self.subTest(event=event):
                self.calls.clear()
                os.environ["GITHUB_EVENT_NAME"] = event
                self.run_v2()
                self.assert_unchanged()
                self.assertEqual([], self.tool_calls)

    def test_a_canary_push_context_is_never_scoped(self) -> None:
        git(self.workspace, "init", "-q", "-b", "main")
        git(self.workspace, "config", "user.email", "t@example.invalid")
        git(self.workspace, "config", "user.name", "t")
        git(self.workspace, "commit", "-q", "--allow-empty", "-m", "c")
        environ = dict(os.environ)
        environ["L9_VERIFICATION_EVENT"] = "push"
        environ["L9_VERIFICATION_REF"] = "refs/heads/main"
        runner.apply_event_context(self.workspace, REPOSITORY, environ)
        os.environ.update(environ)
        self.run_v2()
        self.assertEqual([], self.tool_calls)

    def test_every_tool_failure_is_the_full_phase(self) -> None:
        cases: list[object] = [
            OSError("no python"),
            subprocess.TimeoutExpired(["tool"], 180),
            {"mode": "sideways"},
            dict(self.scoped(), argsfile=str(self.temp / "missing.args")),
        ]
        for decision in cases:
            with self.subTest(decision=repr(decision)[:40]):
                self.calls.clear()
                self.decision = decision  # type: ignore[assignment]
                self.run_v2()
                self.assert_unchanged()
        self.assertIn("pr-test-scope: full test phase", self.summary_text())

    def test_a_non_zero_tool_exit_or_garbage_is_the_full_phase(self) -> None:
        for completed in (
            subprocess.CompletedProcess([], 1, "", "Traceback\nBoom\n"),
            subprocess.CompletedProcess([], 0, "not json", ""),
        ):
            with self.subTest(stdout=completed.stdout):
                self.calls.clear()
                with unittest.mock.patch.object(
                    runner, "_run_scope_tool", lambda *_a, c=completed, **_k: c
                ):
                    self.run_v2()
                self.assert_unchanged()

    def test_an_unreadable_payload_or_policy_is_the_full_phase(self) -> None:
        self.event.write_text("{}", encoding="utf-8")
        self.run_v2()
        self.assert_unchanged()
        self.assertIn("no pull request base", self.summary_text())
        self.calls.clear()
        self.policy.write_text("{", encoding="utf-8")
        self.run_v2()
        self.assert_unchanged()


class MergeGroupFullSuiteTests(ScopeWiringCase):
    """CI-TEST-SCOPE (2026-12-18, supersedes CI-LAT-2's scoped merge group).

    A merge group's scope decision is always ``full``, whatever the change and
    whatever the scope tool would say: the merge queue proves that every test
    runs. In a repository Core has ``on`` the phase is the facade's whole
    suite (``make test``); ``shadow``, ``off`` and the kill switch run the
    phase exactly as before. The scope tool never runs for a group.
    """

    def scope_record(self) -> dict[str, object]:
        path = self.temp / runner.ANALYZE_REPORT_DIR / runner.SCOPE_RECORD_FILE
        return json.loads(path.read_text(encoding="utf-8"))

    def test_on_a_group_runs_the_whole_suite_and_never_the_tool(self) -> None:
        for decision in (
            self.scoped(),
            dict(self.scoped(), mode="none", selected=[], argsfile=""),
        ):
            with self.subTest(mode=decision["mode"]):
                self.calls.clear()
                self.argvs.clear()
                self.tool_calls.clear()
                self.decision = decision
                self.as_merge_group()
                self.run_v2()
                self.assertEqual([], self.tool_calls)
                self.assertEqual(["make", "test"], self.argvs[-1])
                self.assertEqual(("test-fast", "-x"), self.calls[-1])
                record = self.scope_record()
                self.assertEqual("full", record["action"])
                self.assertEqual("on", record["scope_mode"])
                self.assertEqual("make test", record["full_suite"])
                self.assertNotIn("selection", record)
        self.assertIn("a merge_group always runs the whole suite", self.summary_text())

    def test_the_group_whole_suite_carries_the_core_signal(self) -> None:
        self.as_merge_group()
        self.run_v2()
        self.assertEqual(("make test", runner.CORE_TEST_SCOPE_FULL), self.signals[-1])

    def test_a_group_without_a_readable_base_is_still_the_whole_suite(self) -> None:
        for base in (None, "abc"):
            with self.subTest(base=base):
                self.argvs.clear()
                self.as_merge_group(base)
                self.run_v2()
                self.assertEqual(["make", "test"], self.argvs[-1])
                self.assertEqual([], self.tool_calls)

    def test_shadow_off_and_kill_switch_keep_the_group_phase(self) -> None:
        for kwargs in (
            {"mode": "shadow"},
            {"mode": "off"},
            {"mode": "on", "kill": True},
        ):
            with self.subTest(**kwargs):
                self.argvs.clear()
                self.set_policy(**kwargs)
                self.as_merge_group()
                self.run_v2()
                self.assertEqual(["make", "test-fast"], self.argvs[-1])
                self.assertEqual([], self.tool_calls)

    def test_make_v1_runs_its_whole_suite_unscoped(self) -> None:
        self.as_merge_group()
        self.run_v2("make-v1")
        self.assertEqual(("test", "-x"), self.calls[-1])
        self.assertEqual([], self.tool_calls)

    def test_pull_request_is_still_scoped_by_its_own_base(self) -> None:
        self.run_v2()
        argv = self.tool_calls[0]
        self.assertEqual(BASE, argv[argv.index("--base") + 1])
        self.assertEqual(("test-fast", f"-x @{self.argsfile}"), self.calls[-1])


class NightlyWholeSuiteTests(ScopeWiringCase):
    """Founder decision D6 (2026-12-20): `full_suite: nightly` scopes a merge
    group like a pull request; the nightly full suite runs every test."""

    def set_entry(self, entry: dict[str, object], *, kill: bool = False) -> None:
        self.policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": kill,
                    "repositories": {REPOSITORY: entry},
                }
            ),
            encoding="utf-8",
        )

    def scope_record(self) -> dict[str, object]:
        path = self.temp / runner.ANALYZE_REPORT_DIR / runner.SCOPE_RECORD_FILE
        return json.loads(path.read_text(encoding="utf-8"))

    def test_a_nightly_repository_s_group_runs_its_scoped_selection(self) -> None:
        self.set_entry({"mode": "on", "full_suite": "nightly"})
        self.as_merge_group()
        self.run_v2()
        self.assertEqual(1, len(self.tool_calls))
        self.assertIn(GROUP_BASE, self.tool_calls[0])
        self.assertEqual(["make", "test-fast"], self.argvs[-1])
        record = self.scope_record()
        self.assertEqual("scoped", record["action"])
        self.assertEqual("nightly", record["whole_suite"])

    def test_a_group_whose_scope_is_unresolved_still_runs_the_whole_suite(self) -> None:
        self.set_entry({"mode": "on", "full_suite": "nightly"})
        self.decision = dict(self.scoped(), mode="full", argsfile="", reason="lock")
        self.as_merge_group()
        self.run_v2()
        self.assertEqual(["make", "test"], self.argvs[-1])

    def test_without_the_setting_or_off_or_killed_the_group_stays_whole(self) -> None:
        for entry, kill in (
            ({"mode": "on"}, False),
            ({"mode": "on", "full_suite": "merge_group"}, False),
            ({"mode": "shadow", "full_suite": "nightly"}, False),
            ({"mode": "on", "full_suite": "nightly"}, True),
        ):
            with self.subTest(entry=entry, kill=kill):
                self.tool_calls.clear()
                self.set_entry(entry, kill=kill)
                self.as_merge_group()
                self.run_v2()
                self.assertEqual([], self.tool_calls)

    def test_a_malformed_setting_is_an_unavailable_scope(self) -> None:
        for value in ("weekly", ["nightly"], None):
            with self.subTest(value=value):
                self.set_entry({"mode": "on", "full_suite": value})
                with self.assertRaises(runner.ScopeUnavailable):
                    runner.merge_group_scoped(REPOSITORY)

    def test_a_pull_request_is_unchanged_by_the_setting(self) -> None:
        self.set_entry({"mode": "on", "full_suite": "nightly"})
        self.run_v2()
        self.assertEqual(1, len(self.tool_calls))
        self.assertNotIn("whole_suite", self.scope_record())


class PullRequestTestPhaseTests(ScopeWiringCase):
    """CI-SELECTIVE-ACTIVATION-01: under ``test_phase: nightly`` an entry with
    ``mode: on`` and ``test_phase: pull_request`` runs its scoped tests on its
    own pull requests, and nothing else about the nightly rule changes."""

    ON = {
        "mode": "on",
        "relaxed": "on",
        "full_suite": "nightly",
        "test_phase": "pull_request",
    }

    def set_entry(self, entry: object, *, kill: bool = False) -> None:
        self.policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": kill,
                    "default_mode": "on",
                    "test_phase": "nightly",
                    "repositories": {REPOSITORY: entry},
                }
            ),
            encoding="utf-8",
        )

    def setUp(self) -> None:
        self.graces: list[tuple[str, int]] = []
        super().setUp()
        self.set_entry(self.ON)

    def scope_record(self) -> dict[str, object]:
        path = self.temp / runner.ANALYZE_REPORT_DIR / runner.SCOPE_RECORD_FILE
        return json.loads(path.read_text(encoding="utf-8"))

    def final_run(self) -> list[str]:
        self.argvs.clear()
        self.run_v2()
        return self.argvs[-1]

    def test_a_pull_request_runs_its_scoped_selection(self) -> None:
        self.assertEqual(["make", "test-fast"], self.final_run())
        self.assertIn(f"@{self.argsfile}", str(self.calls[-1][1]))
        record = self.scope_record()
        self.assertEqual("scoped", record["action"])
        self.assertEqual("authoritative", record["selection"])

    def test_no_affected_test_runs_no_test_phase(self) -> None:
        self.decision = dict(self.scoped(), mode="none", selected=[], argsfile="")
        self.assertEqual(["make", "check"], self.final_run())
        self.assertEqual("none", self.scope_record()["action"])

    def test_a_failing_affected_test_fails_the_phase(self) -> None:
        self.failures = [
            runner.PhaseError("test-fast", ["make", "test-fast"], 2, ["1 failed\n"])
        ]
        with self.assertRaises(runner.PhaseError):
            self.run_v2()
        self.assertEqual(["make", "test-fast"], self.argvs[-1])

    def test_an_unclear_change_runs_the_bounded_catalog_unscoped(self) -> None:
        # Rule A: the whole suite is the nightly's; the record says so, and
        # claims no authoritative selection.
        for decision in (
            {"mode": "full", "reason": "a change to uv.lock can change every test"},
            OSError("no python"),
        ):
            with self.subTest(decision=decision):
                self.decision = decision  # type: ignore[assignment]
                self.assertEqual(["make", "test-fast"], self.final_run())
                self.assertEqual("-x", self.calls[-1][1])
                record = self.scope_record()
                self.assertEqual("full", record["action"])
                self.assertEqual("nightly", record["whole_suite"])
                self.assertNotIn("selection", record)
                self.assertNotIn("full_suite", record)

    def test_the_selection_is_bounded_before_pytest_starts(self) -> None:
        self.final_run()
        call = self.tool_calls[-1]
        self.assertEqual(
            str(runner.PR_TEST_FILE_LIMIT), call[call.index("--max-files") + 1]
        )

    def test_a_bounded_selection_says_what_it_left_to_the_nightly(self) -> None:
        bounded = {"limit": 40, "reached": 901, "deferred": 861}
        self.decision = dict(self.scoped(), bounded=bounded)
        self.assertEqual(["make", "test-fast"], self.final_run())
        self.assertIn(f"@{self.argsfile}", str(self.calls[-1][1]))
        record = self.scope_record()
        self.assertEqual("scoped", record["action"])
        self.assertEqual("nightly", record["whole_suite"])
        self.assertEqual(bounded, record["bounded"])

    def test_a_delta_does_not_hide_what_the_bound_left_out(self) -> None:
        self.decision = dict(
            self.scoped(), bounded={"limit": 40, "reached": 901, "deferred": 861}
        )
        with unittest.mock.patch.object(
            runner, "_apply_delta", return_value=self.scoped()
        ):
            self.final_run()
        record = self.scope_record()
        self.assertEqual("nightly", record["whole_suite"])
        self.assertEqual(861, record["bounded"]["deferred"])  # type: ignore[index]

    def test_only_a_repository_under_the_ceiling_is_bounded(self) -> None:
        self.set_policy("on")
        self.run_v2()
        self.assertNotIn("--max-files", self.tool_calls[-1])

    def test_the_bounded_catalog_runs_without_coverage(self) -> None:
        # A run stopped at the ceiling discards its coverage, and measuring
        # took most of the ceiling before the first test.
        self.decision = {"mode": "full", "reason": "a new test file", "no_cov": True}
        self.assertEqual(["make", "test-fast"], self.final_run())
        self.assertEqual("-x --no-cov", self.calls[-1][1])
        self.assertEqual([120], self._final_budgets())
        record = self.scope_record()
        self.assertEqual("full", record["action"])
        self.assertEqual("nightly", record["whole_suite"])
        self.assertNotIn("selection", record)
        self.assertEqual("-x", os.environ.get("PYTEST_ADDOPTS"))

    def test_a_catalog_that_refuses_no_cov_runs_again_with_it_on(self) -> None:
        self.decision = {"mode": "full", "reason": "a new test file", "no_cov": True}
        self.failures = [
            runner.PhaseError(
                "test-fast",
                ["make", "test-fast"],
                2,
                ["pytest: error: unrecognized arguments: --no-cov\n"],
            )
        ]
        self.assertEqual(["make", "test-fast"], self.final_run())
        self.assertEqual("-x", self.calls[-1][1])

    def test_a_failing_catalog_without_coverage_still_fails(self) -> None:
        self.decision = {"mode": "full", "reason": "a new test file", "no_cov": True}
        self.failures = [
            runner.PhaseError("test-fast", ["make", "test-fast"], 2, ["1 failed\n"])
        ]
        with self.assertRaises(runner.PhaseError):
            self.run_v2()
        self.assertEqual(["make", "test-fast"], self.argvs[-1])

    def test_a_shadow_repository_keeps_its_coverage(self) -> None:
        self.set_entry(dict(self.ON, mode="shadow"))
        self.decision = {"mode": "full", "reason": "a new test file", "no_cov": True}
        self.final_run()
        self.assertEqual("-x", self.calls[-1][1])

    def test_a_misfire_is_an_unclear_change_under_one_ceiling(self) -> None:
        self.failures = [
            runner.PhaseError(
                "test-fast", ["make", "test-fast"], 2, ["3 deselected in 0.10s\n"]
            )
        ]
        with unittest.mock.patch.object(
            runner.time, "monotonic", side_effect=itertools.count(0, 50)
        ):
            self.assertEqual(["make", "test-fast"], self.final_run())
        self.assertEqual("-x", self.calls[-1][1])
        first, second = self._final_budgets()
        self.assertEqual(120, first)
        self.assertLess(second or 0, 120)
        record = self.scope_record()
        self.assertEqual("full", record["action"])
        self.assertEqual("nightly", record["whole_suite"])
        self.assertNotIn("selection", record)

    def stopped(self, **counts: object) -> None:
        """The phase is stopped at its budget; its pytest wrote ``counts``."""

        line = {
            "role": "session",
            "exitstatus": 2,
            "failed": 0,
            "errored": 0,
            "collection_errors": 0,
        }
        self.failures = [
            runner.PhaseBudgetExceeded("test-fast", ["make", "test-fast"], 120, 121, [])
        ]
        self.report_line = json.dumps({**line, **counts}) + "\n" if counts else ""

    def fake_phase(self, phase, argv, workspace, budget=None, grace=0) -> None:
        self.graces.append((phase, grace))
        directory = runner.analyze_report_dir()
        if phase == "test-fast" and getattr(self, "report_line", ""):
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / runner.phase_report_file(phase)
            path.write_text(self.report_line, encoding="utf-8")
            if getattr(self, "still_open", False):
                path.with_name(f"{path.name}.7.open").write_text("", encoding="utf-8")
        super().fake_phase(phase, argv, workspace, budget)

    def test_the_tests_have_cores_ceiling_and_the_rest_is_nightly(self) -> None:
        self.stopped(failed=0)
        self.assertEqual(["make", "test-fast"], self.final_run())
        self.assertEqual([120], self._final_budgets())
        # Only this stop waits for the session report.
        self.assertEqual(
            {("test-fast", runner.BUDGET_STOP_GRACE_SECONDS)},
            {item for item in self.graces if item[1]},
        )
        record = self.scope_record()
        self.assertEqual("nightly", record["action"])
        self.assertEqual("nightly", record["whole_suite"])
        self.assertEqual("not_run", record["phase_status"])
        self.assertNotIn("selection", record)

    def test_a_stop_with_a_failure_or_no_evidence_fails(self) -> None:
        for counts in (
            {"failed": 1},
            {"errored": 1},
            {"collection_errors": 1},
            {"exitstatus": 3},  # pytest's own internal error, all counts zero
            {},
        ):
            with self.subTest(counts=counts):
                self.stopped(**counts)
                with self.assertRaises(runner.PhaseBudgetExceeded):
                    self.run_v2()
                self.assertEqual("fail", self.scope_record()["phase_status"])

    def test_a_session_killed_before_its_line_is_not_a_clean_stop(self) -> None:
        # An earlier session's clean line must not speak for it.
        self.stopped(failed=0)
        self.still_open = True
        with self.assertRaises(runner.PhaseBudgetExceeded):
            self.run_v2()

    def test_a_declared_budget_does_not_lift_the_ceiling(self) -> None:
        self.decision = {"mode": "full", "reason": "doubt"}
        self.run_v2(budget=30)
        self.assertEqual([120], self._final_budgets())

    def test_the_verdict_line_says_when_tests_were_left_to_the_nightly(self) -> None:
        self.assertFalse(runner.stopped_for_nightly())
        self.stopped(failed=0)
        self.run_v2()
        self.assertTrue(runner.stopped_for_nightly())
        self.failures = []
        self.run_v2()
        self.assertFalse(runner.stopped_for_nightly())

    def test_a_stop_says_the_ceiling_and_how_many_tests_had_passed(self) -> None:
        # l9-semantic-compiler-engine, 2026-12-25..29: nine runs stopped at 120 s
        # after 76 to 975 of about 7,300 tests and read as a plain pass.
        sentence = (
            "tests stopped at 120 s after 412 passed; 2 that pytest had selected did "
            "not run; the rest run in the nightly"
        )
        self.stopped(
            failed=0, passed=412, selected=3, items=list("abc"),
            outcomes={"unreported": ["b", "c"]},
        )  # fmt: skip
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.run_v2()
        record = self.scope_record()
        self.assertEqual(
            {
                "ceiling_seconds": 120,
                "elapsed_seconds": 121.0,
                "passed": 412,
                "not_run": 2,
            },
            record["stopped"],
        )
        self.assertIn(sentence, str(record["reason"]))
        self.assertEqual(sentence, runner.stopped_report())
        self.assertIn(sentence, self.summary_text())
        self.assertIn(
            f"::notice title=Repository verification::{sentence}", output.getvalue()
        )
        # The verdict is unchanged: deferred, never a pass.
        self.assertEqual("nightly", record["action"])
        self.assertEqual("not_run", record["phase_status"])

    def test_a_stop_says_when_nothing_or_an_unknown_number_was_left(self) -> None:
        for not_run, words in (
            (0, "no test pytest had selected was left; the nightly runs the full suite"),
            (None, "how many did not run is unknown; the rest run in the nightly"),
            (True, "how many did not run is unknown; the rest run in the nightly"),
        ):  # fmt: skip
            with self.subTest(not_run=not_run):
                self.assertEqual(
                    f"tests stopped at 120 s after 7 passed; {words}",
                    runner.stopped_sentence(120, 7, not_run),
                )

    def test_a_stop_with_no_readable_count_says_the_count_is_unknown(self) -> None:
        sentence = (
            "tests stopped at 120 s; how many had run is unknown; "
            "the rest run in the nightly"
        )
        for passed in (None, "many", -1, True):
            with self.subTest(passed=passed):
                self.stopped(failed=0)
                if passed is not None:
                    self.stopped(failed=0, passed=passed)  # type: ignore[arg-type]
                self.run_v2()
                record = self.scope_record()
                self.assertIsNone(record["stopped"]["passed"])  # type: ignore[index]
                self.assertEqual(sentence, runner.stopped_report())
                self.assertIn(sentence, str(record["reason"]))

    def test_several_sessions_add_up_and_one_without_a_count_is_unknown(self) -> None:
        line = {
            "role": "session",
            "exitstatus": 0,
            "failed": 0,
            "errored": 0,
            "collection_errors": 0,
        }
        self.stopped(failed=0)
        self.report_line = "".join(
            json.dumps({**line, "passed": count}) + "\n" for count in (5, 71)
        )
        self.run_v2()
        self.assertEqual(76, self.scope_record()["stopped"]["passed"])  # type: ignore[index]
        self.stopped(failed=0)
        self.report_line = json.dumps({**line, "passed": 5}) + "\n" + json.dumps(line)
        self.run_v2()
        self.assertIsNone(self.scope_record()["stopped"]["passed"])  # type: ignore[index]

    def test_a_record_from_before_the_count_still_reads_as_stopped(self) -> None:
        directory = runner.analyze_report_dir()
        assert directory is not None
        directory.mkdir(parents=True, exist_ok=True)
        (directory / runner.SCOPE_RECORD_FILE).write_text(
            json.dumps({"action": "nightly", "phase_status": "not_run"}),
            encoding="utf-8",
        )
        self.assertTrue(runner.stopped_for_nightly())
        self.assertEqual(
            "tests stopped at their ceiling; how many had run is unknown; "
            "the rest run in the nightly",
            runner.stopped_report(),
        )

    def test_a_phase_that_finished_carries_no_stop(self) -> None:
        self.run_v2()
        self.assertNotIn("stopped", self.scope_record())

    def test_only_a_nightly_whole_suite_has_the_ceiling(self) -> None:
        self.set_entry({"mode": "on", "test_phase": "pull_request"})
        self.assertEqual(["make", "test-fast"], self.final_run())
        self.assertEqual([None], self._final_budgets())

    def test_every_other_event_keeps_the_nightly_rule(self) -> None:
        for event in ("push", "merge_group", "pull_request_target"):
            with self.subTest(event=event):
                os.environ["GITHUB_EVENT_NAME"] = event
                self.assertEqual(["make", "check"], self.final_run())
                self.assertEqual("nightly", self.scope_record()["action"])

    def test_the_nightly_still_runs_the_whole_suite(self) -> None:
        os.environ["GITHUB_EVENT_NAME"] = "schedule"
        self.assertEqual(["make", "test"], self.final_run())

    def test_only_an_on_entry_with_the_field_is_excepted(self) -> None:
        for entry, kill in (
            ({"mode": "on", "full_suite": "nightly"}, False),
            ({"mode": "shadow", "test_phase": "pull_request"}, False),
            ({"mode": "off", "test_phase": "pull_request"}, False),
            (self.ON, True),
        ):
            with self.subTest(entry=entry, kill=kill):
                self.set_entry(entry, kill=kill)
                self.assertEqual(["make", "check"], self.final_run())
        self.set_entry(self.ON)
        self.assertTrue(runner.defers_test_phase("Quantum-L9/Other", "pull_request"))
        self.assertTrue(runner.defers_test_phase("", "pull_request"))

    def test_a_malformed_field_never_removes_testing(self) -> None:
        for value in ("nightly", "weekly", ["pull_request"], None):
            with self.subTest(value=value):
                self.set_entry({"mode": "on", "test_phase": value})
                self.assertFalse(runner.defers_test_phase(REPOSITORY, "pull_request"))
                self.assertIsNone(guard.scope_mode(REPOSITORY, self.policy))

    def test_the_judge_judges_the_phase_when_either_reading_runs_it(self) -> None:
        pinned = self.temp / "pinned.json"
        pinned.write_bytes(self.policy.read_bytes())
        nightly = json.loads(self.policy.read_text(encoding="utf-8"))
        nightly["repositories"] = {REPOSITORY: {"mode": "shadow"}}
        without = self.temp / "without.json"
        without.write_text(json.dumps(nightly), encoding="utf-8")
        for own, other, deferred in (
            (self.policy, pinned, False),
            (self.policy, without, False),
            (without, pinned, False),
            (without, without, True),
        ):
            with (
                self.subTest(own=own.name, pinned=other.name),
                unittest.mock.patch.object(guard, "SCOPE_POLICY", own),
                unittest.mock.patch.dict(
                    os.environ,
                    {
                        "GITHUB_REPOSITORY": REPOSITORY,
                        guard.PINNED_SCOPE_POLICY_ENV: str(other),
                    },
                ),
            ):
                self.assertEqual(deferred, guard.core_defers_test_phase("pull_request"))
                self.assertTrue(guard.core_defers_test_phase("merge"))
                self.assertTrue(guard.core_defers_test_phase("push"))


class DefaultModeTests(ScopeWiringCase):
    """CI-TEST-SCOPE: an unlisted repository takes the policy's default_mode.

    Absent, the default is ``off`` (the earlier meaning). A listed repository's
    own ``mode`` is the opt-out; the kill switch is ``off`` for everyone.
    """

    def write_policy(self, **fields: object) -> None:
        data: dict[str, object] = {
            "schema": "l9.pr-test-scope/v1",
            "kill_switch": False,
            "repositories": {},
        }
        data.update(fields)
        self.policy.write_text(json.dumps(data), encoding="utf-8")

    def test_a_default_on_repository_is_scoped_on_a_pull_request(self) -> None:
        self.write_policy(default_mode="on")
        self.run_v2()
        self.assertEqual(("test-fast", f"-x @{self.argsfile}"), self.calls[-1])
        self.assertEqual(1, len(self.tool_calls))

    def test_an_explicit_mode_opts_out_of_the_default(self) -> None:
        for mode in ("off", "shadow"):
            with self.subTest(mode=mode):
                self.calls.clear()
                self.write_policy(
                    default_mode="on", repositories={REPOSITORY: {"mode": mode}}
                )
                self.run_v2()
                self.assertEqual(("test-fast", "-x"), self.calls[-1])

    def test_the_kill_switch_overrides_the_default(self) -> None:
        self.write_policy(default_mode="on", kill_switch=True)
        self.run_v2()
        self.assertEqual(("test-fast", "-x"), self.calls[-1])
        self.assertEqual([], self.tool_calls)

    def test_an_absent_default_is_off_and_an_empty_identity_is_off(self) -> None:
        self.write_policy()
        self.assertEqual("off", runner.test_scope_mode(REPOSITORY, self.policy))
        self.write_policy(default_mode="on")
        self.assertEqual("on", runner.test_scope_mode(REPOSITORY, self.policy))
        self.assertEqual("off", runner.test_scope_mode("", self.policy))

    def test_an_unhashable_mode_is_scope_unavailable_not_a_type_error(self) -> None:
        # F-690-6: a list or an object where a mode string belongs.
        for bad in (["on"], {"on": True}, 1, None):
            with self.subTest(bad=bad):
                self.write_policy(default_mode=bad)
                with self.assertRaises(runner.ScopeUnavailable):
                    runner.test_scope_mode(REPOSITORY, self.policy)
                self.write_policy(repositories={REPOSITORY: {"mode": bad}})
                with self.assertRaises(runner.ScopeUnavailable):
                    runner.test_scope_mode(REPOSITORY, self.policy)
                self.calls.clear()
                self.run_v2()
                self.assertEqual(("test-fast", "-x"), self.calls[-1])

    def test_a_bad_default_or_unknown_field_is_the_full_phase(self) -> None:
        for fields in ({"default_mode": "maybe"}, {"default_mode": True}, {"x": 1}):
            with self.subTest(fields=fields):
                self.calls.clear()
                self.write_policy(**fields)
                with self.assertRaises(runner.ScopeUnavailable):
                    runner.test_scope_mode(REPOSITORY, self.policy)
                self.run_v2()
                self.assertEqual(("test-fast", "-x"), self.calls[-1])


class BytecodeEnvironmentTests(ScopeWiringCase):
    """CI-TEST-SCOPE: every consumer phase runs with PYTHONDONTWRITEBYTECODE=1."""

    def setUp(self) -> None:
        super().setUp()
        self.seen: list[tuple[str, str | None]] = []
        original = self.fake_phase

        def capture(phase, argv, workspace, budget=None) -> None:
            self.seen.append((phase, os.environ.get(runner.BYTECODE_ENV)))
            original(phase, argv, workspace, budget)

        patcher = unittest.mock.patch.object(runner, "run_phase", capture)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_every_v2_phase_has_the_cache_off_on_every_event(self) -> None:
        for event in ("pull_request", "merge_group", "push", "schedule"):
            with self.subTest(event=event):
                self.seen.clear()
                os.environ["GITHUB_EVENT_NAME"] = event
                if event == "merge_group":
                    self.as_merge_group()
                self.run_v2()
                self.assertEqual(4, len(self.seen))
                self.assertTrue(all(value == "1" for _, value in self.seen), self.seen)

    def test_core_replaces_a_callers_value(self) -> None:
        os.environ[runner.BYTECODE_ENV] = ""
        self.run_v2()
        self.assertTrue(all(value == "1" for _, value in self.seen), self.seen)

    def test_make_v1_contracts_get_it_too(self) -> None:
        environ: dict[str, str] = {runner.BYTECODE_ENV: "0"}
        runner.apply_consumer_environment(environ)
        self.assertEqual({runner.BYTECODE_ENV: "1"}, environ)
        source = RUNNER.read_text(encoding="utf-8")
        body = source.split("def run_v1(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("apply_consumer_environment(os.environ)", body)


class BytecodeReachesTheProcessTests(unittest.TestCase):
    """The variable reaches the consumer's own process, and Python honours it."""

    def test_a_real_phase_process_writes_no_bytecode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "mod.py").write_text("X = 1\n", encoding="utf-8")
            probe = (
                "import os, sys; sys.path.insert(0, os.getcwd()); import mod; "
                "sys.exit(0 if os.environ.get('PYTHONDONTWRITEBYTECODE') == '1' "
                "and sys.dont_write_bytecode else 3)"
            )
            with unittest.mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(runner.BYTECODE_ENV, None)
                runner.apply_consumer_environment(os.environ)
                runner.run_phase("test", [sys.executable, "-c", probe], workspace)
            self.assertFalse((workspace / "__pycache__").exists())


class ScopedBudgetTests(ScopeWiringCase):
    """CI-LAT-2 (A-CL-004): in an `on` repository the budget bounds only a scoped run.

    Only when the expense judge's own policy reading (its Core checkout at
    ``workflow_sha``, for ``GITHUB_REPOSITORY``) is also ``on`` (R-CL-007); the
    cases without that evidence are in :class:`JudgeEvidenceBudgetTests`.
    """

    def setUp(self) -> None:
        super().setUp()
        self.judge_policy = (
            self.temp / runner.JUDGE_CORE_DIRECTORY / ".l9" / "pr-test-scope.json"
        )
        self.judge_policy.parent.mkdir(parents=True)
        self.set_judge_policy("on")
        os.environ["GITHUB_REPOSITORY"] = REPOSITORY

    def set_judge_policy(self, mode: str | None, *, kill: bool = False) -> None:
        repositories = {} if mode is None else {REPOSITORY: {"mode": mode}}
        self.judge_policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": kill,
                    "repositories": repositories,
                }
            ),
            encoding="utf-8",
        )

    def test_on_a_scoped_pull_request_runs_under_the_budget(self) -> None:
        self.run_v2(budget=60)
        self.assertEqual([60], self._final_budgets())
        # The declared budget binds the tests alone; `validate` has Core's ceiling.
        self.assertEqual(
            [None, runner.VALIDATE_CEILING_SECONDS, None],
            [b for _, b in self.budgets[:-1]],
        )

    def test_on_a_merge_group_runs_its_whole_suite_without_the_budget(self) -> None:
        # CI-TEST-SCOPE: a group is never scoped, so the budget (which bounds
        # only a scoped run in an `on` repository) never applies to it.
        self.as_merge_group()
        self.run_v2(budget=60)
        self.assertEqual([None], self._final_budgets())
        self.assertEqual(["make", "test"], self.argvs[-1])

    def test_on_a_full_fallback_runs_without_the_budget(self) -> None:
        cases: list[object] = [
            dict(self.scoped(), mode="full", argsfile="", reason="Makefile changed"),
            OSError("no python"),
        ]
        for decision in cases:
            with self.subTest(decision=repr(decision)[:30]):
                self.budgets.clear()
                self.decision = decision  # type: ignore[assignment]
                self.run_v2(budget=60)
                self.assertEqual([None], self._final_budgets())

    def test_on_a_merge_group_without_a_base_runs_without_the_budget(self) -> None:
        self.as_merge_group(None)
        self.run_v2(budget=60)
        self.assertEqual([None], self._final_budgets())

    def test_on_the_rerun_after_a_misfire_runs_without_the_budget(self) -> None:
        self.failures = [
            runner.PhaseError(
                "test-fast", ["make", "test-fast"], 5, ["no tests ran in 0.01s\n"]
            )
        ]
        self.run_v2(budget=60)
        self.assertEqual([60, None], self._final_budgets())

    def test_on_a_scoped_overrun_fails_and_is_not_retried(self) -> None:
        self.failures = [
            runner.PhaseBudgetExceeded(
                "test-fast", ["make", "test-fast"], 60, 61.0, ["no tests ran\n"]
            )
        ]
        with self.assertRaises(runner.PhaseBudgetExceeded):
            self.run_v2(budget=60)
        self.assertEqual([60], self._final_budgets())

    def test_on_push_schedule_and_dispatch_never_get_the_budget(self) -> None:
        for event in ("push", "schedule", "workflow_dispatch"):
            for facade in ("make-v2", "make-v1"):
                with self.subTest(event=event, facade=facade):
                    self.budgets.clear()
                    os.environ["GITHUB_EVENT_NAME"] = event
                    self.run_v2(facade, budget=60)
                    self.assertEqual([None], self._final_budgets())
                    self.assertEqual([], self.tool_calls)

    def test_off_and_shadow_keep_l1_on_every_judged_event(self) -> None:
        for mode in ("off", "shadow", None):
            for event in ("pull_request", "merge_group", "push"):
                with self.subTest(mode=mode, event=event):
                    self.budgets.clear()
                    self.set_policy(mode)
                    os.environ["GITHUB_EVENT_NAME"] = event
                    if event == "merge_group":
                        self.as_merge_group()
                    self.run_v2(budget=60)
                    self.assertEqual([60], self._final_budgets())

    def test_off_and_shadow_keep_l1_off_the_judged_events(self) -> None:
        for mode in ("off", "shadow"):
            with self.subTest(mode=mode):
                self.budgets.clear()
                self.set_policy(mode)
                os.environ["GITHUB_EVENT_NAME"] = "schedule"
                self.run_v2(budget=60)
                self.assertEqual([None], self._final_budgets())  # make-v2 test
                self.budgets.clear()
                self.run_v2("make-v1", budget=60)
                # The nightly's whole suite (docs/test-phase-nightly.md, 2026-12-27).
                self.assertEqual([None], self._final_budgets())  # make-v1 test

    def test_a_kill_switch_or_unreadable_policy_keeps_the_budget_everywhere(
        self,
    ) -> None:
        self.set_policy("on", kill=True)
        self.run_v2(budget=60)
        self.assertEqual([60], self._final_budgets())
        self.budgets.clear()
        self.policy.write_text("{", encoding="utf-8")
        os.environ["GITHUB_EVENT_NAME"] = "push"
        self.run_v2(budget=60)
        self.assertEqual([60], self._final_budgets())

    def test_no_budget_is_never_invented(self) -> None:
        for event in ("pull_request", "merge_group", "push"):
            with self.subTest(event=event):
                self.budgets.clear()
                os.environ["GITHUB_EVENT_NAME"] = event
                if event == "merge_group":
                    self.as_merge_group()
                self.run_v2()
                # Only Core's own validate ceiling: no test budget is invented.
                self.assertEqual(
                    {("validate", runner.VALIDATE_CEILING_SECONDS)},
                    {item for item in self.budgets if item[1] is not None},
                )


class JudgeEvidenceBudgetTests(ScopedBudgetTests):
    """R-CL-007: a full run drops the budget only on positive evidence.

    Without the judge's own ``on`` reading, a full run in an ``on`` repository
    keeps the declared budget: a disagreement can time it out, never pass it
    unbounded.
    """

    def full_fallback_budgets(self) -> list[int | None]:
        self.budgets.clear()
        self.decision = dict(self.scoped(), mode="full", argsfile="", reason="x")
        self.run_v2(budget=60)
        return self._final_budgets()

    def test_the_evidenced_case_drops_the_budget_for_a_full_run(self) -> None:
        self.assertEqual([None], self.full_fallback_budgets())

    def test_no_judge_checkout_keeps_the_budget(self) -> None:
        self.judge_policy.unlink()
        self.assertEqual([60], self.full_fallback_budgets())

    def test_a_judge_reading_other_than_on_keeps_the_budget(self) -> None:
        for mode, kill in (
            ("off", False),
            ("shadow", False),
            (None, False),
            ("on", True),
        ):
            with self.subTest(mode=mode, kill=kill):
                self.set_judge_policy(mode, kill=kill)
                self.assertEqual([60], self.full_fallback_budgets())

    def test_an_unreadable_judge_policy_keeps_the_budget(self) -> None:
        for text in ("{", "[]", json.dumps({"schema": "x"})):
            with self.subTest(text=text):
                self.judge_policy.write_text(text, encoding="utf-8")
                self.assertEqual([60], self.full_fallback_budgets())

    def test_the_judges_identity_not_the_consumers_decides(self) -> None:
        # A canary leg: the judge judged Core itself while the action verifies
        # the consumer, so the consumer's `on` entry is not the judge's reading.
        for identity in ("Quantum-L9/l9-ci-core", ""):
            with self.subTest(identity=identity):
                os.environ["GITHUB_REPOSITORY"] = identity
                self.assertEqual([60], self.full_fallback_budgets())

    def test_no_runner_temp_keeps_the_budget(self) -> None:
        del os.environ["RUNNER_TEMP"]
        self.assertEqual([60], self.full_fallback_budgets())

    def test_a_push_keeps_the_budget_without_evidence_and_a_schedule_has_none(
        self,
    ) -> None:
        self.judge_policy.unlink()
        for event, facade, expected in (
            ("push", "make-v2", [60]),
            ("push", "make-v1", [60]),
            ("schedule", "make-v1", [None]),
            ("schedule", "make-v2", [None]),
        ):
            with self.subTest(event=event, facade=facade):
                self.budgets.clear()
                os.environ["GITHUB_EVENT_NAME"] = event
                self.run_v2(facade, budget=60)
                self.assertEqual(expected, self._final_budgets())

    def test_a_scoped_run_keeps_the_budget_either_way(self) -> None:
        for present in (True, False):
            with self.subTest(judge_checkout=present):
                if not present:
                    self.judge_policy.unlink()
                self.budgets.clear()
                self.run_v2(budget=60)
                self.assertEqual([60], self._final_budgets())


class RelaxedPolicyTests(ScopeWiringCase):
    """CI-SELECTIVE-REUSE L1: the optional `relaxed` setting of an entry."""

    def set_entry(self, entry: dict[str, object], *, kill: bool = False) -> None:
        self.policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": kill,
                    "default_mode": "on",
                    "repositories": {REPOSITORY: entry},
                }
            ),
            encoding="utf-8",
        )

    def test_only_an_on_repository_set_to_on_is_relaxed(self) -> None:
        cases = (
            ({"mode": "on", "relaxed": "on"}, False, True),
            ({"mode": "on", "relaxed": "shadow"}, False, False),
            ({"mode": "on"}, False, False),
            ({"mode": "shadow", "relaxed": "on"}, False, False),
            ({"mode": "off", "relaxed": "on"}, False, False),
            ({"mode": "on", "relaxed": "on"}, True, False),
        )
        for entry, kill, expected in cases:
            with self.subTest(entry=entry, kill=kill):
                self.set_entry(entry, kill=kill)
                self.assertIs(expected, runner.test_scope_relaxed(REPOSITORY))
        self.set_entry({"mode": "on", "relaxed": "on"})
        self.assertFalse(runner.test_scope_relaxed("Quantum-L9/unlisted"))
        self.assertFalse(runner.test_scope_relaxed(""))

    def test_the_mode_reads_the_same_with_the_setting_present(self) -> None:
        self.set_entry({"mode": "on", "relaxed": "on"})
        self.assertEqual("on", runner.test_scope_mode(REPOSITORY))

    def test_a_malformed_setting_is_an_unavailable_scope(self) -> None:
        for entry in (
            {"mode": "on", "relaxed": "yes"},
            {"mode": "on", "relaxed": ["on"]},
            {"mode": "on", "relaxed": "on", "extra": 1},
        ):
            with self.subTest(entry=entry):
                self.set_entry(entry)
                with self.assertRaises(runner.ScopeUnavailable):
                    runner.test_scope_relaxed(REPOSITORY)
                with self.assertRaises(runner.ScopeUnavailable):
                    runner.test_scope_mode(REPOSITORY)

    def test_the_tool_is_asked_for_the_relaxed_selection_only_when_on(self) -> None:
        for entry, expected in (
            ({"mode": "on", "relaxed": "on"}, True),
            ({"mode": "on"}, False),
            ({"mode": "shadow", "relaxed": "on"}, False),
        ):
            with self.subTest(entry=entry):
                self.set_entry(entry)
                self.tool_calls.clear()
                self.run_v2()
                self.assertEqual(expected, "--relaxed" in self.tool_calls[0])

    def test_an_applied_relaxed_selection_is_recorded_and_runs_scoped(self) -> None:
        self.set_entry({"mode": "on", "relaxed": "on"})
        self.decision = dict(
            self.scoped(),
            relaxed=["make_paths"],
            shadow={"causes": ["make_paths"], "would": "scoped", "would_select": 1},
        )
        self.run_v2()
        self.assertIn("re-judged make_paths; would be scoped", self.summary_text())
        self.assertIn("@", self.calls[-1][1] or "")


class ShippedPolicyTests(unittest.TestCase):
    def test_only_the_qualified_repositories_run_the_relaxed_selection(self) -> None:
        # Founder, 2026-12-20 (CI-SELECTIVE-REUSE-01): activated for
        # Cursor-Governance on the retro-qualification recorded in
        # docs/campaigns/ci-selective-reuse-01/lanes/L1-SELECTION.md, the
        # 48-hour window waived. Founder, 2026-12-24 (CI-SELECTIVE-ACTIVATION-01):
        # the SDK and the compiler, on the same kind of evidence
        # (docs/campaigns/ci-selective-activation-01/QUALIFICATION.md). Every other
        # repository is a separate change.
        qualified = {
            "Quantum-L9/Cursor-Governance",
            "Quantum-L9/l9-ci-sdk",
            "Quantum-L9/l9-semantic-compiler-engine",
        }
        data = json.loads(POLICY.read_text(encoding="utf-8"))
        relaxed = {
            name
            for name in data["repositories"]
            if runner.test_scope_relaxed(name, POLICY)
        }
        nightly = {
            name
            for name in data["repositories"]
            if runner.merge_group_scoped(name, POLICY)
        }
        # 2026-12-29 (AGENTS.md §104): three more repositories test on their pull
        # requests under the ceiling, with the relaxed selection still in shadow.
        ceilinged = {
            "Quantum-L9/l9-ci-debt-intelligence",
            # 2027-01-01: six public repositories, the same entry.
            "Quantum-L9/l9-assurance",
            "Quantum-L9/l9-ci-debt-lsp",
            "Quantum-L9/l9-harness",
            "Quantum-L9/l9-node-template",
            "Quantum-L9/l9-observability-core",
            "Quantum-L9/l9-pr-repair",
            "Quantum-L9/l9-ci-debt-resolver",
            # 2027-01-01: the same entry for l9-conformance.
            "Quantum-L9/l9-conformance",
            "Quantum-L9/l9-deploy",
        }
        self.assertEqual(qualified, relaxed)
        self.assertEqual(qualified | ceilinged, nightly)

    def test_shipped_policy_is_valid_and_defaults_on(self) -> None:
        # 2026-12-03, operator: shadow mode off, Cursor-Governance scoped (on).
        # 2026-12-12, P1-E (master M-ASN-CI-211): the semantic compiler engine
        # in shadow, advisory only; its test phase still runs whole.
        # 2026-12-15, P0 C.4 (CICV-M68): Core itself in shadow, advisory only;
        # `on` waits for the shadow-mismatch gate (>= 48 h and >= 10 runs).
        # 2026-12-18, CI-TEST-SCOPE (Founder): default `on`. The repositories
        # that declare pr_test_budget_seconds keep their earlier `off`
        # explicitly: in `on` their budget would stop waiving their phase.
        # 2026-12-18, CI-SDK-SCOPE: the SDK explicitly in shadow, advisory
        # only, not the `on` default. Core's scope replaces an SDK-local
        # selector; `on` waits for the shadow-mismatch gate like Core's own.
        # 2026-12-24, CI-SELECTIVE-ACTIVATION-01 (Founder): Core, the SDK and the
        # compiler on, and the three pytest repositories' tests back on their pull
        # requests.
        # 2026-12-29 (AGENTS.md §104): the Resolver, the Intelligence repository
        # and l9-deploy test on their pull requests too, without `relaxed`.
        scoped = {
            "mode": "on",
            "relaxed": "on",
            "full_suite": "nightly",
            "test_phase": "pull_request",
        }
        ceilinged = {
            "mode": "on",
            "full_suite": "nightly",
            "test_phase": "pull_request",
        }
        # 2027-01-01 (docs/pr-test-scope.md): three repositories prepared, each off.
        prepared = {**ceilinged, "mode": "off", "test_ceiling_seconds": 60}
        data = json.loads(POLICY.read_text(encoding="utf-8"))
        self.assertFalse(data["kill_switch"])
        self.assertEqual("on", data["default_mode"])
        self.assertEqual(
            {
                "Quantum-L9/.github": {"mode": "off"},
                "Quantum-L9/Cognitive.Engine.Graphs": {
                    **prepared,
                    "test_file_limit": 20,
                },
                "Quantum-L9/Cursor-Governance": scoped,
                # No pytest file, so no ``full_suite``: a pull request runs it whole.
                "Quantum-L9/SEO-Bot": {"mode": "on", "test_phase": "pull_request"},
                "Quantum-L9/SplitWisely.ai": {"mode": "off"},
                "Quantum-L9/l9-assurance": ceilinged,
                "Quantum-L9/l9-ci-core": {"mode": "on"},
                "Quantum-L9/l9-ci-debt-intelligence": ceilinged,
                "Quantum-L9/l9-ci-debt-lsp": ceilinged,
                "Quantum-L9/l9-ci-debt-resolver": ceilinged,
                "Quantum-L9/l9-ci-sdk": scoped,
                "Quantum-L9/l9-command-center": prepared,
                "Quantum-L9/l9-conformance": ceilinged,
                "Quantum-L9/l9-constellation-ingest": {"mode": "off"},
                "Quantum-L9/l9-constellation-topology": {"mode": "off"},
                "Quantum-L9/l9-deploy": ceilinged,
                "Quantum-L9/l9-harness": ceilinged,
                "Quantum-L9/l9-node-template": ceilinged,
                "Quantum-L9/l9-observability-core": ceilinged,
                "Quantum-L9/l9-pr-repair": ceilinged,
                "Quantum-L9/l9-semantic-compiler-engine": scoped,
                "Quantum-L9/l9-state": prepared,
            },
            data["repositories"],
        )
        self.assertEqual("on", runner.test_scope_mode("Quantum-L9/Other", POLICY))
        self.assertEqual("on", runner.test_scope_mode("quantum-l9/l9-ci-sdk", POLICY))
        self.assertEqual("off", runner.test_scope_mode("Quantum-L9/.github", POLICY))


class RealToolTests(unittest.TestCase):
    """The shipped tool, through ``compute_test_scope``, on a real repository."""

    def test_compute_runs_the_tool_against_the_workspace_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "consumer"
            (root / "tests").mkdir(parents=True)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.email", "t@example.invalid")
            git(root, "config", "user.name", "t")
            (root / "mod.py").write_text("X = 1\n", encoding="utf-8")
            (root / "tests" / "test_mod.py").write_text(
                "import mod\n\ndef test_x():\n    assert mod.X\n", encoding="utf-8"
            )
            (root / "tests" / "test_free.py").write_text(
                "def test_y():\n    assert True\n", encoding="utf-8"
            )
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", "base")
            base = git(root, "rev-parse", "HEAD")
            (root / "mod.py").write_text("X = 2\n", encoding="utf-8")
            git(root, "commit", "-q", "-am", "change")
            with unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
                decision = runner.compute_test_scope(root, base)
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_mod.py"], decision["selected"])
        self.assertTrue(str(decision["argsfile"]).startswith(tmp))


class RealMergeGroupTests(unittest.TestCase):
    """A shallow merge-group clone, as org-ci's Analyze checkout leaves it."""

    def test_the_group_range_is_the_union_of_its_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            origin = Path(tmp) / "origin"
            (origin / "tests").mkdir(parents=True)
            git(origin, "init", "-q", "-b", "main")
            git(origin, "config", "user.email", "t@example.invalid")
            git(origin, "config", "user.name", "t")
            git(origin, "config", "uploadpack.allowReachableSHA1InWant", "true")
            for name in ("a", "b", "c"):
                (origin / f"{name}.py").write_text("X = 1\n", encoding="utf-8")
                (origin / "tests" / f"test_{name}.py").write_text(
                    f"import {name}\n\ndef test_x():\n    assert {name}.X\n",
                    encoding="utf-8",
                )
            git(origin, "add", "-A")
            git(origin, "commit", "-q", "-m", "base")
            base = git(origin, "rev-parse", "HEAD")
            # Two queued pull requests, then the group commit on top.
            (origin / "a.py").write_text("X = 2\n", encoding="utf-8")
            git(origin, "commit", "-q", "-am", "first entry")
            (origin / "b.py").write_text("X = 3\n", encoding="utf-8")
            git(origin, "commit", "-q", "-am", "second entry")
            (origin / "docs").mkdir()
            (origin / "docs" / "notes.md").write_text("group\n", encoding="utf-8")
            git(origin, "add", "docs/notes.md")
            git(origin, "commit", "-q", "-m", "group")
            head = git(origin, "rev-parse", "HEAD")
            clone = Path(tmp) / "consumer"
            clone.mkdir()
            git(clone, "init", "-q")
            git(clone, "remote", "add", "origin", origin.as_uri())
            git(clone, "fetch", "-q", "--depth=2", "origin", head)
            git(clone, "checkout", "-q", "--detach", "FETCH_HEAD")
            missing = subprocess.run(
                ["git", "-C", str(clone), "cat-file", "-e", f"{base}^{{commit}}"],
                check=False,
            )
            self.assertNotEqual(0, missing.returncode, "base is beyond depth 2")
            with unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
                unfetched = runner.compute_test_scope(clone, base)
                git(clone, "fetch", "-q", "--depth=1", "origin", base)
                decision = runner.compute_test_scope(clone, base)
        # Without org-ci's base fetch the base is not local: the whole phase.
        self.assertEqual("full", unfetched["mode"], unfetched["reason"])
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_a.py", "tests/test_b.py"], decision["selected"])


if __name__ == "__main__":
    unittest.main()


# --- AUDITOR SECTION (lane CI-LAT-2; by the campaign auditor) -----------------
# Builders never edit, move or delete anything from this marker to the end of
# the file.
#
# Finding F1 (audited head 5d2b79d32e87b176688fe8466407052d29d756d8): the judge
# reads Core's scope policy at ``workflow_sha`` and run.py reads it at the
# pinned action, and the lane spec (CI-LAT-2 §3) claims that when the two
# disagree "the result stays strict on both sides: no combination lets an
# unbudgeted full run pass on a waiver". It does not hold. When the judge's
# policy says ``off``, ``shadow``, unlisted or kill switch (for instance an
# emergency rollback on Core main) while the pinned policy still says ``on``,
# the judge waives the phase as BUDGETED_FULL and run.py runs the full
# fallback with no budget: an unbounded, unjudged full selection passes.


def _audit_load_guard():
    import sys

    spec = importlib.util.spec_from_file_location(
        "l9_audit_pr_expense_guard", ROOT / "tools" / "pr_expense_guard.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_audit_guard = _audit_load_guard()


def _audit_policy(path: Path, mode: str | None, *, kill: bool = False) -> None:
    if mode == "unreadable":
        path.write_text("{not json", encoding="utf-8")
        return
    repositories = {} if mode is None else {REPOSITORY: {"mode": mode}}
    path.write_text(
        json.dumps(
            {
                "schema": "l9.pr-test-scope/v1",
                "kill_switch": kill,
                "repositories": repositories,
            }
        ),
        encoding="utf-8",
    )


class AuditPolicyDisagreementTests(ScopeWiringCase):
    """F1: a waiver in the judge implies a budgeted full run in run.py."""

    SIDES = (
        ("off", False),
        ("shadow", False),
        (None, False),
        ("on", True),
        ("unreadable", False),
        ("on", False),
    )

    def test_audit_f1_no_policy_pair_waives_an_unbudgeted_full_fallback(self) -> None:
        judge_policy = self.temp / "judge-pr-test-scope.json"
        for judge_mode, judge_kill in self.SIDES:
            _audit_policy(judge_policy, judge_mode, kill=judge_kill)
            with (
                unittest.mock.patch.object(_audit_guard, "SCOPE_POLICY", judge_policy),
                unittest.mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": REPOSITORY}),
            ):
                waives = _audit_guard.budget_waives(REPOSITORY)
            if not waives:
                continue
            for action_mode, action_kill in self.SIDES:
                with self.subTest(
                    judge=(judge_mode, judge_kill), action=(action_mode, action_kill)
                ):
                    _audit_policy(self.policy, action_mode, kill=action_kill)
                    self.budgets.clear()
                    self.decision = dict(
                        self.scoped(),
                        mode="full",
                        argsfile="",
                        reason="Makefile changed",
                    )
                    self.run_v2(budget=60)
                    self.assertNotIn(
                        None,
                        self._final_budgets(),
                        "the judge waived the phase as BUDGETED_FULL while run.py "
                        "ran the full selection without the budget",
                    )


class FullShaTests(unittest.TestCase):
    """D-f DF-2 (CICV-M41): a revision is exactly 40 lowercase hex digits.
    A `^...$` pattern with `re.match` also accepted a trailing newline, so a
    base or head SHA followed by `\\n` reached `git diff` as the range."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.event = Path(directory.name) / "event.json"
        self.environ = {"GITHUB_EVENT_PATH": str(self.event)}

    def payload(self, value: object) -> None:
        self.event.write_text(
            json.dumps({
                "pull_request": {"base": {"sha": value}, "head": {"sha": value}},
                "merge_group": {"base_sha": value},
            }),
            encoding="utf-8",
        )  # fmt: skip

    def test_a_full_sha_is_read(self) -> None:
        self.payload(BASE)
        self.assertEqual(BASE, runner.pull_request_base(self.environ))
        self.assertEqual(BASE, runner.merge_group_base(self.environ))
        self.assertEqual(BASE, runner.pull_request_head(self.environ))

    def test_a_sha_with_a_trailing_newline_is_refused(self) -> None:
        for value in (BASE + "\n", BASE + "\r\n", "\n" + BASE, BASE + " "):
            with self.subTest(value=value):
                self.payload(value)
                with self.assertRaises(runner.ScopeUnavailable):
                    runner.pull_request_base(self.environ)
                with self.assertRaises(runner.ScopeUnavailable):
                    runner.merge_group_base(self.environ)
                self.assertEqual("", runner.pull_request_head(self.environ))

    def test_the_merge_commit_check_refuses_a_head_with_a_newline(self) -> None:
        # Refused before any git call: no workspace is needed.
        self.assertEqual(
            "", runner.merge_commit_base(Path(self.event.parent), BASE + "\n")
        )


# --- CI-TEST-SCOPE: the expense judge accepts a phase Core scopes ------------
#
# Kept here, not in tests/workflows/test_pr_expense_guard.py, whose
# auditor-contributed classes are not edited; its fixtures are reused by import.

from tests.workflows.test_pr_expense_guard import (  # noqa: E402
    _consumer,
    _github_shape,
    _repo_mk,
    _whole_pytest,
    bounded_test,
    guard,
    judge,
    workflow,
    write,
)


class CoreScopedPhaseTests(unittest.TestCase):
    """On a ``pull_request`` of a repository Core's policy has ``on`` (an
    ``l9.repo-execution/v2`` contract), ``run-repository-verification`` runs the
    required phase's pytest on the affected test files only, so a whole-tree
    pytest selection there is Core's candidate set: ``BOUNDED_FAST``. The same
    selection anywhere Core does not scope it (``shadow``, ``off``, a merge
    group, a push, a consumer's own workflow) is still refused.
    """

    REPOSITORY = "Quantum-L9/Consumer"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.policy = self.temp / "pr-test-scope.json"
        patcher = unittest.mock.patch.object(guard, "SCOPE_POLICY", self.policy)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The pinned action's own copy of the policy (F-690-3). By default it
        # agrees with the judge's: set_policy writes both.
        self.pinned = self.temp / "pinned-pr-test-scope.json"
        env = unittest.mock.patch.dict(
            os.environ,
            {
                "GITHUB_REPOSITORY": self.REPOSITORY,
                guard.PINNED_SCOPE_POLICY_ENV: str(self.pinned),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.count = 0

    def _document(self, **fields: object) -> str:
        data: dict[str, object] = {
            "schema": "l9.pr-test-scope/v1",
            "kill_switch": False,
            "repositories": {self.REPOSITORY: {"mode": "on"}},
        }
        data.update(fields)
        return json.dumps(data)

    def set_policy(self, **fields: object) -> None:
        self.policy.write_text(self._document(**fields), encoding="utf-8")
        self.pinned.write_text(self._document(**fields), encoding="utf-8")

    def set_pinned(self, **fields: object) -> None:
        self.pinned.write_text(self._document(**fields), encoding="utf-8")

    def repo(
        self, fast: str = "python -m pytest tests", facade: str = "make-v2"
    ) -> Path:
        self.count += 1
        root = self.temp / f"repo-{self.count}"
        root.mkdir()
        _consumer(root, _repo_mk("python -m pytest", fast=fast), facade=facade)
        bounded_test(root)
        return root

    def test_a_scoped_whole_tree_phase_is_bounded_on_a_pull_request(self) -> None:
        self.set_policy()
        for fast in ("python -m pytest tests", "python -m pytest", "pytest -n auto ."):
            with self.subTest(fast=fast):
                decision = judge(self.repo(fast))
                self.assertEqual("BOUNDED_FAST", decision.status, decision)
                self.assertEqual(0, decision.exit_code)
                self.assertTrue(
                    any(guard._CORE_SCOPED in line for line in decision.findings),
                    decision.findings,
                )

    def test_make_v1_on_a_v2_contract_is_scoped_too(self) -> None:
        self.set_policy()
        root = self.temp / "v1"
        root.mkdir()
        _whole_pytest(root)
        self.assertEqual("BOUNDED_FAST", judge(root).status)

    def test_a_default_on_repository_is_scoped(self) -> None:
        self.set_policy(default_mode="on", repositories={})
        self.assertEqual("BOUNDED_FAST", judge(self.repo()).status)

    def test_the_same_phase_unscoped_is_still_refused(self) -> None:
        for fields in (
            {"repositories": {self.REPOSITORY: {"mode": "shadow"}}},
            {"repositories": {self.REPOSITORY: {"mode": "off"}}},
            {"repositories": {}},
            {"kill_switch": True},
            {"default_mode": "on", "repositories": {self.REPOSITORY: {"mode": "off"}}},
        ):
            with self.subTest(fields=fields):
                self.set_policy(**fields)
                decision = judge(self.repo())
                self.assertEqual("REPO_TEST_FULL", decision.status, decision)
                self.assertEqual(1, decision.exit_code)

    def test_a_push_is_not_scoped(self) -> None:
        self.set_policy()
        self.assertEqual("REPO_TEST_FULL", judge(self.repo(), event="push").status)

    def test_a_merge_group_runs_the_whole_suite_and_is_not_ejected(self) -> None:
        # F-690-4: Core runs the facade's whole suite in the queue on purpose,
        # so the tree the judge passed on its pull request passes there too.
        self.set_policy()
        for event in ("merge_group", "merge"):
            with self.subTest(event=event):
                root = self.repo()
                self.assertEqual("BOUNDED_FAST", judge(root).status)
                decision = judge(root, event=event)
                self.assertEqual("BOUNDED_FAST", decision.status, decision)
                self.assertEqual(0, decision.exit_code)
                self.assertTrue(
                    any(guard._CORE_FULL_SUITE in line for line in decision.findings),
                    decision.findings,
                )
                self.assertFalse(
                    any(guard._CORE_SCOPED in line for line in decision.findings)
                )

    def test_a_merge_group_core_does_not_own_is_still_refused(self) -> None:
        for fields in (
            {"repositories": {self.REPOSITORY: {"mode": "shadow"}}},
            {"repositories": {self.REPOSITORY: {"mode": "off"}}},
            {"kill_switch": True},
        ):
            with self.subTest(fields=fields):
                self.set_policy(**fields)
                decision = judge(self.repo(), event="merge_group")
                self.assertEqual("REPO_TEST_FULL", decision.status, decision)

    def test_the_pinned_action_must_scope_too(self) -> None:
        # F-690-3: the judge is read at workflow_sha, the phase is run by the
        # action org-ci.yml pins. A judge that says `on` while the pinned
        # action's own policy does not must refuse, on both events.
        self.set_policy(default_mode="on", repositories={})
        for pinned in (
            {"repositories": {}},  # a pin that predates default_mode
            {"repositories": {self.REPOSITORY: {"mode": "off"}}},
            {"repositories": {self.REPOSITORY: {"mode": "shadow"}}},
            {"kill_switch": True},
        ):
            with self.subTest(pinned=pinned):
                self.set_pinned(**pinned)
                for event in ("pull_request", "merge_group"):
                    decision = judge(self.repo(), event=event)
                    self.assertEqual("REPO_TEST_FULL", decision.status, decision)
                    self.assertEqual(1, decision.exit_code)

    def test_no_pinned_evidence_is_not_scoped(self) -> None:
        self.set_policy()
        root = self.repo()
        self.pinned.write_text("{", encoding="utf-8")
        self.assertFalse(guard.core_scopes_phase(root, "pull_request"))
        self.pinned.unlink()
        self.assertFalse(guard.core_scopes_phase(root, "pull_request"))
        self.assertFalse(guard.core_runs_full_suite(root, "merge_group"))
        with unittest.mock.patch.dict(os.environ):
            del os.environ[guard.PINNED_SCOPE_POLICY_ENV]
            self.assertIsNone(guard.pinned_scope_mode(self.REPOSITORY))
            self.assertEqual("REPO_TEST_FULL", judge(root).status)

    def test_a_pinned_on_with_a_judge_off_is_not_scoped(self) -> None:
        self.set_policy(repositories={self.REPOSITORY: {"mode": "off"}})
        self.set_pinned()
        self.assertEqual("REPO_TEST_FULL", judge(self.repo()).status)

    def test_an_unhashable_mode_is_refused_not_raised(self) -> None:
        # F-690-6: a list or an object where a mode string belongs.
        for bad in (["on"], {"on": True}, 1, None):
            with self.subTest(bad=bad):
                self.set_policy(default_mode=bad)
                self.assertIsNone(guard.scope_mode(self.REPOSITORY))
                self.set_policy(repositories={self.REPOSITORY: {"mode": bad}})
                self.assertIsNone(guard.scope_mode(self.REPOSITORY))
                self.assertEqual("REPO_TEST_FULL", judge(self.repo()).status)

    def test_an_unreadable_policy_or_a_v1_contract_is_not_scoped(self) -> None:
        self.policy.write_text("{", encoding="utf-8")
        self.assertEqual("REPO_TEST_FULL", judge(self.repo()).status)
        self.set_policy()
        root = self.repo()
        write(root, ".l9/repo-workflow.json", json.dumps({"schema": "x/v1"}))
        self.assertFalse(guard.core_scopes_phase(root, "pull_request"))

    def test_a_consumer_workflow_running_the_whole_suite_is_still_refused(
        self,
    ) -> None:
        self.set_policy()
        root = self.repo()
        write(
            root,
            ".github/workflows/ci.yml",
            workflow(
                "  test:\n    runs-on: ubuntu-latest\n    steps:\n"
                "      - run: python -m pytest tests\n"
            ),
        )
        decision = judge(root)
        self.assertEqual("FULL_PYTEST", decision.status, decision)
        self.assertEqual(1, decision.exit_code)

    def test_non_pytest_whole_suites_keep_their_verdict(self) -> None:
        self.set_policy()
        for fast in ("python -m unittest discover tests", "python -m unittest"):
            with self.subTest(fast=fast):
                decision = judge(self.repo(fast))
                self.assertEqual(1, decision.exit_code, decision)
                self.assertFalse(
                    any(guard._CORE_SCOPED in line for line in decision.findings)
                )
        node_root = self.temp / "node"
        node_root.mkdir()
        _github_shape(node_root)
        self.assertNotIn(judge(node_root).status, {"BOUNDED_FAST", "BUDGETED_FULL"})

    def test_a_literal_bounded_phase_stays_bounded(self) -> None:
        self.set_policy()
        decision = judge(self.repo("python -m pytest tests/unit"))
        self.assertEqual("BOUNDED_FAST", decision.status)

    def test_scope_mode_reads_default_mode_like_the_runner(self) -> None:
        self.set_policy(default_mode="on", repositories={})
        self.assertEqual("on", guard.scope_mode("Quantum-L9/Other"))
        self.assertEqual("off", guard.scope_mode(""))
        for bad in ("maybe", True):
            self.set_policy(default_mode=bad)
            self.assertIsNone(guard.scope_mode(self.REPOSITORY))
        self.set_policy(extra=1)
        self.assertIsNone(guard.scope_mode(self.REPOSITORY))

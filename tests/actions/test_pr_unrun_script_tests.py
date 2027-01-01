"""A changed vitest or node:test file that a pull request did not run is named, and red
where the repository's entry says so (docs/pr-test-scope.md, 2027-01-01).

The consumer runs the real ``node --test`` through its ``make test-fast``, which names one
of its two test files, so what ran is what Core's own reporter wrote.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
import unittest.mock
from typing import Any

from tests.actions import test_pr_always_run as quick

runner, guard = quick.runner, quick.guard
LISTED, OTHER = "tests/unit/listed.test.mjs", "tests/unit/other.test.mjs"
LIVE = "tests/live/live.test.mjs"
PASSES = 'import test from "node:test";\ntest("one", () => {});\n'
MORE = PASSES + 'test("two", () => {});\n'
MAKEFILE = (
    "setup validate check:\n\t@true\n"
    f"test-fast:\n\tnode --test {LISTED}\n"
    "test:\n\tnode --test tests/unit/*.test.mjs\n"
)
KEY = runner.UNRUN_TESTS_KEY
RED = {**quick.ON, KEY: "red"}
DID_NOT_RUN = "changed test file(s) that did not run here: "
NOT_PASSED = "changed test file(s) did not run here, so they are not passed: "


@unittest.skipUnless(shutil.which("node"), "needs node, as the consumer does")
class UnrunScriptTests(quick.PullRequestCase):
    def setUp(self) -> None:
        super().setUp()
        self.declare("node-test")
        for patcher in (
            unittest.mock.patch.object(
                runner.declared_test_runner, "__defaults__", (self.classes,)
            ),
            # The reporter is attached for the repository GitHub names: in Core's own
            # CI that is Core, unless the test says which one it stands for.
            unittest.mock.patch.dict(
                os.environ, {"GITHUB_REPOSITORY": quick.REPOSITORY}
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.base = self.commit(
            {
                quick.LIST: None,
                "Makefile": MAKEFILE,
                LISTED: PASSES,
                OTHER: PASSES,
                LIVE: PASSES,
            }
        )

    def declare(self, test_runner: str) -> None:
        entry = {
            "test_runner": test_runner,
            "test_roots": ["tests/**"],
            "test_exclusions": [{"paths": ["tests/live/**"], "why": "live services"}],
        }
        self.classes.write_text(
            json.dumps({"repositories": {quick.REPOSITORY: entry}}), encoding="utf-8"
        )

    def refused(self, files: dict[str, str | None]) -> str:
        with self.assertRaises(runner.PhaseError) as caught:
            self.check(files)
        self.assertEqual("fail", self.record()["phase_status"])
        return "".join(caught.exception.tail)

    def test_one_that_did_not_run_is_named_and_the_check_stays_green(self) -> None:
        self.check({OTHER: MORE})
        self.assertIn(
            f"::notice title=Repository verification::{DID_NOT_RUN}{OTHER}\n",
            self.printed,
        )
        self.assertIn(f"{DID_NOT_RUN}{OTHER}", self.summary.read_text())
        record = self.record()
        self.assertEqual("pass", record["phase_status"])
        self.assertEqual([OTHER], record["changed_script_tests_unrun"])

    def test_with_the_switch_it_is_red(self) -> None:
        self.set_entry(RED)
        self.assertIn(f"{NOT_PASSED}{OTHER}", self.refused({OTHER: MORE}))
        self.assertIn(
            f"::error title=Repository verification::{NOT_PASSED}{OTHER}\n",
            self.printed,
        )

    def test_one_that_ran_is_neither(self) -> None:
        self.set_entry(RED)
        self.check({LISTED: MORE, "pkg/core.py": "def value():\n    return 2\n"})
        record = self.record()
        self.assertEqual([LISTED], record["changed_script_tests"])
        self.assertEqual([], record["changed_script_tests_unrun"])
        self.assertNotIn("changed test file(s)", self.printed)

    def test_a_new_one_and_a_renamed_one_count_and_a_deleted_one_does_not(self) -> None:
        self.set_entry(RED)
        new = "packages/x/new.spec.ts"
        said = self.refused({new: PASSES, OTHER: None, "tests/unit/b.test.mjs": PASSES})
        self.assertIn(f"{NOT_PASSED}{new}, tests/unit/b.test.mjs", said)
        self.assertNotIn(OTHER, said)

    def test_a_declared_exclusion_is_named_and_never_red(self) -> None:
        self.set_entry(RED)
        self.check({LIVE: MORE})
        self.assertIn(
            f"that the suite leaves out, as declared, here: {LIVE}", self.printed
        )
        self.assertEqual("pass", self.record()["phase_status"])

    def test_without_a_report_nothing_is_proven(self) -> None:
        # vitest writes one only where the repository's own config names the reporter.
        self.declare("vitest")
        self.check({LISTED: MORE})
        self.assertIn(f"{DID_NOT_RUN}{LISTED}", self.printed)
        self.base = self.git("rev-parse", "HEAD")
        self.set_entry(RED)
        self.assertIn(f"{NOT_PASSED}{LISTED}", self.refused({LISTED: PASSES}))

    def test_a_stop_at_the_limit_does_not_hide_it(self) -> None:
        def stopped(phase: str, *_args: Any, **_kwargs: Any) -> None:
            if phase == "test-fast":
                raise runner.PhaseBudgetExceeded(phase, ["make", phase], 60, 60.0, [])

        with (
            unittest.mock.patch.object(runner, "run_phase", stopped),
            unittest.mock.patch.object(
                runner, "stopped_without_failure", return_value=True
            ),
        ):
            self.check({LISTED: MORE})
            self.assertIn(f"{DID_NOT_RUN}{LISTED}", self.printed)
            self.assertEqual("not_run", self.record()["phase_status"])
            self.base = self.git("rev-parse", "HEAD")
            self.set_entry(RED)
            self.assertIn(NOT_PASSED, self.refused({LISTED: PASSES}))

    def test_an_unreadable_change_is_said_and_red_with_the_switch(self) -> None:
        for entry in (quick.ON, RED):
            record: dict[str, Any] = {}
            self.set_entry(entry)
            runner._plan_script_tests(self.root, quick.REPOSITORY, "", record)
            said = runner._unrun_script_tests(record, "test-fast", self.root)
            self.assertEqual(entry is RED, "could not read which test files" in said)
            self.assertIn("could not read", self.summary.read_text())

    def test_a_name_that_is_not_utf_8_makes_the_change_unreadable(self) -> None:
        # Any changed file will do; it need not be a test (audit UNRUN-TESTS-F1).
        os.close(os.open(os.fsencode(self.root) + b"/caf\xe9.txt", os.O_CREAT, 0o600))
        self.check({LISTED: MORE})
        self.assertIn(
            "::notice title=Repository verification::Core could", self.printed
        )
        record = self.record()
        self.assertEqual("pass", record["phase_status"])
        self.assertIsNone(record["changed_script_tests"])
        self.set_entry(RED)
        self.assertIn("could not read which test files", self.refused({LISTED: PASSES}))

    def test_a_git_that_does_not_run_makes_it_unreadable_too(self) -> None:
        for error in (OSError("no git"), subprocess.TimeoutExpired(["git"], 1)):
            record: dict[str, Any] = {}
            with unittest.mock.patch.object(
                runner, "_run_contract_probe", side_effect=error
            ):
                runner._plan_script_tests(
                    self.root, quick.REPOSITORY, self.base, record
                )
            self.assertIsNone(record["changed_script_tests"])
            self.assertEqual("named", record[KEY])

    def test_a_pytest_repository_keeps_its_own_rule(self) -> None:
        record: dict[str, Any] = {}
        self.declare("pytest")
        runner._plan_script_tests(self.root, quick.REPOSITORY, self.base, record)
        self.assertEqual({}, record)
        self.assertEqual("", runner._unrun_script_tests(record, "test-fast", self.root))


class SwitchTests(quick.PullRequestCase):
    def test_runner_and_judge_read_the_same_values(self) -> None:
        for value, usable in (("named", True), ("red", True), ("RED", False), (1, False), ([], False)):  # fmt: skip
            with self.subTest(value=value):
                self.set_entry({**quick.ON, KEY: value})
                mode = guard.scope_mode(quick.REPOSITORY, self.policy)
                self.assertEqual("on" if usable else None, mode)
                if usable:
                    self.assertEqual("on", runner.test_scope_mode(quick.REPOSITORY))
                else:
                    with self.assertRaises(runner.ScopeUnavailable):
                        runner.test_scope_mode(quick.REPOSITORY)

    def test_no_shipped_entry_is_red(self) -> None:
        policy = json.loads(quick.POLICY.read_text(encoding="utf-8"))
        for name, entry in policy["repositories"].items():
            self.assertNotIn(KEY, entry, name)


if __name__ == "__main__":
    unittest.main()

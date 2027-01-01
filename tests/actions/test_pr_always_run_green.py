"""A phase that ends green still has to prove every always-run file (F-866-1).

``tests/actions/test_pr_always_run.py`` holds the list itself and a stopped phase. Here the
phase passes, and the question is whether each listed file ran a test in it
(docs/pr-test-scope.md, 2027-01-01).
"""

from __future__ import annotations

import unittest
import unittest.mock
from typing import Any

from tests.actions.test_pr_always_run import (
    GUARD,
    LIST,
    REPOSITORY,
    PullRequestCase,
    listed,
    runner,
)

SECOND = "tests/other/test_later.py"
CLEAR = {"docs/guide.md": "x\n"}
SAID = "always-run test(s) did not run although the test phase passed: "


class GreenPhaseTests(PullRequestCase):
    def ends_green(self, sessions: object, *paths: str) -> str | None:
        """What the check says after a green phase left ``sessions``; ``None`` if green."""

        self.base = self.commit(
            {LIST: listed(*(paths or (GUARD,))), SECOND: "def test_it():\n    pass\n"}
        )
        with (
            unittest.mock.patch.object(runner, "run_phase", lambda *_a, **_k: None),
            unittest.mock.patch.object(
                runner, "_stopped_sessions", return_value=sessions
            ),
        ):
            try:
                self.check(CLEAR)
            except runner.PhaseError as error:
                return "".join(error.tail)
        return None

    def session(self, *items: str, **more: Any) -> dict[str, object]:
        return {"items": list(items), "outcomes": {"unreported": []}, **more}

    def test_each_listed_file_needs_a_test_that_ran(self) -> None:
        both = self.session(f"{GUARD}::test_it", f"{SECOND}::test_it")
        self.assertIsNone(self.ends_green([both], GUARD, SECOND))
        self.assertEqual([], self.record()["always_run_unfinished"])
        self.assertEqual("pass", self.record()["phase_status"])

        one = self.session(f"{GUARD}::test_it")
        self.assertEqual(f"{SAID}{SECOND}\n", self.ends_green([one], GUARD, SECOND))
        self.assertEqual("fail", self.record()["phase_status"])
        self.assertEqual([SECOND], self.record()["always_run_unfinished"])
        self.assertIn(f"::error title=Repository verification::{SAID}", self.printed)

    def test_two_sessions_may_prove_one_file_each(self) -> None:
        sessions = [self.session(f"{p}::test_it") for p in (GUARD, SECOND)]
        self.assertIsNone(self.ends_green(sessions, GUARD, SECOND))

    def test_without_a_report_nothing_is_proven(self) -> None:
        for sessions in (None, [], [{"items": None}]):
            with self.subTest(sessions=sessions):
                self.assertEqual(f"{SAID}{GUARD}\n", self.ends_green(sessions))

    def test_a_selected_test_no_report_names_is_not_proven(self) -> None:
        ident = f"{GUARD}::test_it"
        cut = {"items": [ident], "outcomes": {"unreported": [ident]}}
        self.assertEqual(f"{SAID}{ident}\n", self.ends_green([cut]))

    def test_a_session_counts_from_its_own_rootdir(self) -> None:
        inner = self.session(
            "test_guard.py::test_it", rootdir=str(self.root / "tests/other")
        )
        self.assertIsNone(self.ends_green([inner]))
        # What did not run is named by its path in the repository.
        inner["outcomes"] = {"unreported": ["test_guard.py::test_it"]}
        self.assertEqual(f"{SAID}{GUARD}::test_it\n", self.ends_green([inner]))
        # A pytest that a test started elsewhere, on a file of the same name.
        elsewhere = self.session(f"{GUARD}::test_it", rootdir=str(self.temp / "nested"))
        self.assertEqual(f"{SAID}{GUARD}\n", self.ends_green([elsewhere]))

    def test_the_real_run_notices_an_emptied_file(self) -> None:
        # A clear change, then one that runs the catalog after the listed files.
        self.base = self.commit(
            {LIST: listed(GUARD, SECOND), SECOND: "def test_it():\n    assert False\n"}
        )
        for more in ({}, {"Makefile": (self.root / "Makefile").read_text() + "# x\n"}):
            with (
                self.subTest(more=sorted(more)),
                self.assertRaises(runner.PhaseError),
            ):
                self.check({SECOND: "\n", **more})
            self.assertEqual([SECOND], self.record()["always_run_unfinished"])

    def test_a_repository_without_a_list_is_never_asked(self) -> None:
        self.base = self.commit({LIST: None})
        with unittest.mock.patch.object(
            runner, "always_run_unfinished", side_effect=AssertionError
        ):
            self.check({"pkg/core.py": "def value():\n    return 2\n"})
        self.assertNotIn("always_run_unfinished", self.record())
        self.assertEqual(REPOSITORY, "Quantum-L9/Quick-Consumer")


if __name__ == "__main__":
    unittest.main()

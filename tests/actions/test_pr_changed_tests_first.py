"""A pull request's own tests run first, and one that was cut is red and named
(docs/pr-test-scope.md, 2027-01-01, "The changed test files first").

The consumer, its ``make`` and the stand-in for pytest are those of ``test_pr_always_run``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

from tests.actions import test_pr_always_run as quick

runner, scope = quick.runner, quick.scope
GUARD = quick.GUARD
CORE, FREE = "tests/fast/test_core.py", "tests/fast/test_free.py"
LIVE = "tests/live/test_live.py"
CHANGED_CORE = {"pkg/core.py": "def value():\n    return 2\n"}
CHANGED_FREE = {FREE: quick.PASSES + "\n\ndef test_two():\n    assert True\n"}
BOTH: dict[str, str | None] = {**CHANGED_CORE, **CHANGED_FREE}


class OrderTests(quick.ConsumerCase):
    def decide(self, files: dict[str, str | None], **options: Any) -> dict[str, Any]:
        head = self.commit(files)
        return scope.run(self.root, self.base, head, self.temp / "out", **options)

    def positional(self, decision: dict[str, Any]) -> list[str]:
        lines = Path(decision["argsfile"]).read_text(encoding="utf-8").splitlines()
        prefix = f"{self.root.resolve().as_posix()}/"
        return [line.removeprefix(prefix) for line in lines if line[:1] != "-"]

    def test_the_changed_tests_come_before_the_ones_the_change_reaches(self) -> None:
        before = self.decide(BOTH)
        self.assertEqual([CORE, FREE, LIVE], before["selected"])
        self.assertNotIn("changed_tests", before)
        after = self.decide({}, changed_first=True)
        self.assertEqual([FREE, CORE, LIVE], after["selected"])
        self.assertEqual(after["selected"], self.positional(after))
        self.assertEqual([FREE], after["changed_tests"])
        self.assertEqual([], after["changed_tests_left"])

    def test_the_always_run_ones_stay_in_front(self) -> None:
        decision = self.decide(BOTH, changed_first=True, always_run=[GUARD])
        self.assertEqual([GUARD, FREE, CORE, LIVE], self.positional(decision))
        # One that is both is the always-run list's own.
        both = self.decide({}, changed_first=True, always_run=[FREE])
        self.assertEqual([FREE, CORE, LIVE], both["selected"])
        self.assertEqual([], both["changed_tests"])

    def test_the_ones_left_out_are_named(self) -> None:
        more = {f"tests/fast/test_more_{n}.py": quick.PASSES for n in range(3)}
        decision = self.decide({**more}, changed_first=True, max_files=2)
        self.assertEqual(2, len(decision["changed_tests"]))
        self.assertEqual(
            sorted(more),
            sorted(decision["changed_tests"] + decision["changed_tests_left"]),
        )
        self.base = self.git("rev-parse", "HEAD")
        alone = self.decide(
            {**CHANGED_FREE}, changed_first=True, folders=["tests/fast/**"]
        )
        self.assertEqual(("none", ""), (alone["mode"], alone["argsfile"]))
        self.assertEqual([FREE], alone["changed_tests_left"])

    def test_a_deleted_test_is_no_changed_test(self) -> None:
        decision = self.decide({**CHANGED_CORE, FREE: None}, changed_first=True)
        self.assertEqual([], decision["changed_tests"])
        self.assertEqual([], decision["changed_tests_left"])

    def test_a_decision_that_names_no_file_is_unchanged(self) -> None:
        full = self.decide({"Makefile": "x:\n"})
        self.assertEqual("full", full["mode"])
        self.assertEqual(full, self.decide({}, changed_first=True))


class ChangedTestsTests(quick.PullRequestCase):
    def setUp(self) -> None:
        super().setUp()
        self.base = self.commit({quick.LIST: None})

    def stop_with(
        self,
        sessions: object,
        files: dict[str, str | None] | None = None,
        seconds: dict[str, float] | None = None,
        always_run: list[str] | None = None,
        running: dict[str, list[float]] | None = None,
    ) -> str | None:
        """The pull request is stopped at 60 s after 60 s; the failure's words, or
        ``None`` when the rest is left to the nightly."""

        if always_run:
            self.base = self.commit({quick.LIST: quick.listed(*always_run)})

        def stopped(phase: str, *_args: Any, **_kwargs: Any) -> None:
            if phase == "test-fast":
                if seconds is not None:
                    Path(os.environ[runner.FILE_SECONDS_ENV]).write_text(
                        json.dumps({"files": seconds, "running": running or {}}) + "\n",
                        encoding="utf-8",
                    )
                raise runner.PhaseBudgetExceeded(phase, ["make", phase], 60, 60.0, [])

        with (
            unittest.mock.patch.object(runner, "run_phase", stopped),
            unittest.mock.patch.object(
                runner, "stopped_without_failure", return_value=True
            ),
            unittest.mock.patch.object(
                runner, "_stopped_sessions", return_value=sessions
            ),
        ):
            try:
                self.check(BOTH if files is None else files)
            except runner.PhaseBudgetExceeded as error:
                return "".join(error.tail)
        return None

    def session(self, *unreported: str) -> dict[str, object]:
        items = [f"{FREE}::test_{n}" for n in range(4)] + [f"{CORE}::test_it"]
        return {"items": items, "outcomes": {"unreported": list(unreported)}}

    def test_they_run_first(self) -> None:
        [collected] = self.check(BOTH)
        self.assertEqual(FREE, collected[0])
        record = self.record()
        self.assertEqual([FREE], record["changed_tests"])
        self.assertEqual([], record["changed_tests_unfinished"])
        self.assertEqual("pass", record["phase_status"])

    def test_a_cut_one_is_red_and_named(self) -> None:
        left = f"{FREE}::test_3"
        said = self.stop_with([self.session(left, f"{CORE}::test_it")])
        sentence = (
            "changed test file(s) did not finish before the 60 s limit, so they are "
            f"not passed: {FREE} (1 of its tests did not finish; "
        )
        self.assertIn(sentence, str(said))
        self.assertIn(
            f"::error title=Repository verification::{sentence}", self.printed
        )
        self.assertIn(sentence, self.summary.read_text(encoding="utf-8"))
        record = self.record()
        self.assertEqual("fail", record["phase_status"])
        self.assertEqual([left], record["changed_tests_unfinished"])
        self.assertNotIn("stopped", record)

    def test_one_that_no_session_names_is_not_passed_either(self) -> None:
        other = {"items": [f"{CORE}::test_it"], "outcomes": {"unreported": []}}
        for sessions in ([], [{"items": None}], [other]):
            with self.subTest(sessions=sessions):
                said = str(self.stop_with(sessions))
                self.assertIn(f"{FREE} (how long it needs is unknown)", said)
                self.assertEqual("fail", self.record()["phase_status"])

    def test_a_stop_that_cut_only_other_tests_is_the_nightly_s(self) -> None:
        self.assertIsNone(self.stop_with([self.session(f"{CORE}::test_it")]))
        record = self.record()
        self.assertEqual("not_run", record["phase_status"])
        self.assertEqual("nightly", record["action"])
        self.assertEqual([], record["changed_tests_unfinished"])

    def test_a_change_to_no_test_is_judged_as_before(self) -> None:
        self.assertIsNone(
            self.stop_with([self.session(f"{CORE}::test_it")], {**CHANGED_CORE})
        )
        self.assertNotIn("changed_tests", self.record())
        self.assertNotIn("changed_tests_unfinished", self.record())

    def test_a_file_that_needs_longer_than_the_limit_says_so_and_who_splits_it(
        self,
    ) -> None:
        left = (f"{FREE}::test_2", f"{FREE}::test_3")
        for seconds, words in (
            # 2 of 4 tests in 58 s: twice that, and nothing ran beside them.
            ({FREE: 58.0}, "this file alone needs about 116 s; its owner splits it"),
            # Four workers: 240 test seconds in 60 s, so 232 s take 58 s.
            ({FREE: 116.0, CORE: 124.0}, "it needs about 58 s and did not get them"),
            ({FREE: 5.0, CORE: 55.0}, "it needs about 10 s and did not get them"),
            ({CORE: 55.0}, "how long it needs is unknown"),
            (None, "how long it needs is unknown"),
        ):
            with self.subTest(seconds=seconds):
                said = str(self.stop_with([self.session(*left)], seconds=seconds))
                self.assertIn(f"(2 of its tests did not finish; {words}", said)
        none = [f"{FREE}::test_{n}" for n in range(4)]
        said = str(self.stop_with([self.session(*none)], seconds={CORE: 60.0}))
        self.assertIn("4 of its tests did not finish; none of its tests finished", said)

    def test_no_number_is_below_what_an_unfinished_test_had_already_run(self) -> None:
        left = (f"{FREE}::test_2", f"{FREE}::test_3")
        for seconds, running, words in (
            # One long test on four busy workers: never divided by the workers.
            (
                {FREE: 0.1, CORE: 180.0},
                [50.0],
                "one test alone had run 50 s, so it needs",
            ),
            # Two at once, ten seconds each, next to others.
            ({FREE: 0.1, CORE: 180.0}, [10.0, 10.0], "it needs at least 10 s and did"),
            # Nothing finished, and still a lower bound is known.
            ({CORE: 10.0}, [20.0], "it needs at least 20 s and did"),
            # More than the limit in test seconds, one after the other.
            (
                {FREE: 58.0},
                [2.0],
                "this file alone needs about 116 s; its owner splits",
            ),
            (
                {FREE: 40.0},
                [25.0],
                "this file alone needs about 74 s; its owner splits",
            ),
            # Hardly measured: no number at all.
            ({FREE: 0.1, CORE: 55.0}, [], "how long it needs is unknown"),
        ):
            with self.subTest(seconds=seconds, running=running):
                said = str(
                    self.stop_with(
                        [self.session(*left)],
                        seconds=seconds,
                        running={FREE: running} if running else None,
                    )
                )
                self.assertIn(f"(2 of its tests did not finish; {words}", said)

    def test_a_file_without_a_runnable_test_is_named_and_fails_nothing(self) -> None:
        empty = "tests/fast/test_shared.py"
        files: dict[str, str | None] = {**BOTH, empty: "VALUE = 1\n"}
        said = f"changed test file(s) that ran no test here: {empty}"
        self.assertIsNone(self.stop_with([self.session(f"{CORE}::test_it")], files))
        self.assertIn(said, self.summary.read_text(encoding="utf-8"))
        self.assertEqual("not_run", self.record()["phase_status"])
        # In a phase that ended green, also one whose tests the repository's own options
        # leave out.
        self.check({empty: "def later_test():\n    assert False\n"})
        self.assertIn(f"::notice title=Repository verification::{said}", self.printed)
        self.assertEqual("pass", self.record()["phase_status"])

    def test_a_green_phase_that_left_one_unreported_is_red(self) -> None:
        sessions = [self.session(f"{FREE}::test_3")]
        with (
            unittest.mock.patch.object(
                runner, "_stopped_sessions", return_value=sessions
            ),
            self.assertRaises(runner.PhaseError) as failed,
        ):
            self.check(BOTH)
        self.assertIn(
            f"changed test file(s) did not finish, so they are not passed: {FREE} "
            "(1 of its tests did not finish)",
            "".join(failed.exception.tail),
        )
        self.assertEqual("fail", self.record()["phase_status"])

    def test_both_rules_name_their_own_tests_in_one_failure(self) -> None:
        said = str(
            self.stop_with([self.session(f"{FREE}::test_3")], always_run=[GUARD])
        )
        self.assertIn(f"always-run test(s) did not finish before the 60 s limit: {GUARD}", said)  # fmt: skip
        self.assertIn(f"not passed: {FREE} (1 of its tests did not finish", said)

    def test_the_ones_over_the_file_limit_are_named(self) -> None:
        self.set_entry({**quick.ON, "test_file_limit": 2})
        more: dict[str, str | None] = {
            f"tests/fast/test_more_{n}.py": quick.PASSES for n in range(3)
        }
        [collected] = self.check(more)
        [left] = self.record()["changed_tests_left"]
        self.assertEqual({*more} - {left}, set(collected))
        self.assertIn(
            "changed test file(s) that the selection left to the nightly here: " + left,
            self.printed,
        )

    def test_the_seconds_are_asked_for_only_where_they_are_read(self) -> None:
        seen: list[str | None] = []
        real = runner.run_phase

        def run(phase: str, *args: Any, **kwargs: Any) -> None:
            if phase == "test-fast":
                seen.append(os.environ.get(runner.FILE_SECONDS_ENV))
            real(phase, *args, **kwargs)

        with unittest.mock.patch.object(runner, "run_phase", run):
            self.check({**CHANGED_CORE})
            self.check({**CHANGED_FREE})
        self.assertIsNone(seen[0])
        self.assertTrue(str(seen[1]).endswith(runner.file_seconds_file("test-fast")))
        self.assertNotIn(runner.FILE_SECONDS_ENV, os.environ)

    def test_the_plugin_is_told_the_files_in_order(self) -> None:
        self.base = self.commit({quick.LIST: quick.listed(GUARD)})
        seen: list[str | None] = []
        real = runner.run_phase

        def run(phase: str, *args: Any, **kwargs: Any) -> None:
            seen.append(os.environ.get(runner.TESTS_FIRST_ENV))
            real(phase, *args, **kwargs)

        with unittest.mock.patch.object(runner, "run_phase", run):
            self.check(BOTH)
        named = [str(self.root.resolve() / path) for path in (GUARD, FREE)]
        self.assertEqual([None, None, None, json.dumps(named)], seen)
        self.assertNotIn(runner.TESTS_FIRST_ENV, os.environ)

    def test_a_selection_that_changes_no_test_is_ordered_too(self) -> None:
        seen: list[str | None] = []
        real = runner.run_phase

        def run(phase: str, *args: Any, **kwargs: Any) -> None:
            if phase == "test-fast":
                seen.append(os.environ.get(runner.TESTS_FIRST_ENV))
            real(phase, *args, **kwargs)

        with unittest.mock.patch.object(runner, "run_phase", run):
            self.check({**CHANGED_CORE})
            self.base = self.git("rev-parse", "HEAD")
            # Not a selection: the repository's own test-fast, in its own order.
            self.check({"Makefile": quick.FILES["Makefile"] + "# x\n"})
        self.assertEqual(["[]", None], seen)

    def test_no_report_of_an_earlier_run_is_read(self) -> None:
        directory = self.temp / runner.ANALYZE_REPORT_DIR
        directory.mkdir()
        stale = directory / runner.file_seconds_file("test-fast")
        stale.write_text("{}\n", encoding="utf-8")
        runner.reset_analyze_report()
        self.assertFalse(stale.exists())


def _load_plugin() -> Any:
    path = runner.REPORT_PLUGIN_DIR / f"{runner.REPORT_PLUGIN}.py"
    spec = importlib.util.spec_from_file_location("l9_report_first", path)
    assert spec is not None and spec.loader is not None
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    return plugin


class RealStopTests(quick.PullRequestCase):
    """The auditor's cases of #878: real make, real pytest, a real stop."""

    def setUp(self) -> None:
        super().setUp()
        self.base = self.commit({quick.LIST: None})
        self.set_entry({**quick.ON, "test_ceiling_seconds": 5})
        self.use("$(PY) -m pytest -q -p no:cacheprovider tests/fast")
        # A plugin of another test run in this process is not the consumer's.
        for name in (
            "PYTEST_PLUGINS",
            "L9_ANALYZE_REPORT_OWNER",
            "PYTEST_XDIST_WORKER",
        ):
            os.environ.pop(name, None)

    def use(self, *commands: str) -> None:
        recipe = "".join(f"\t{command}\n" for command in commands)
        self.base = self.commit(
            {
                "Makefile": f"setup validate check:\n\t@true\ntest-fast:\n{recipe}",
                "pytest.ini": "[pytest]\n",
                "conftest.py": "",
            }
        )

    def judge(self, text: str) -> str | None:
        """The failure's words for a pull request that writes ``text`` to one test."""

        with unittest.mock.patch.object(runner, "BUDGET_STOP_GRACE_SECONDS", 5):
            try:
                self.check({FREE: text})
            except runner.PhaseError as error:
                return "".join(error.tail)
        return None

    def test_a_later_session_that_was_cut_is_not_proven_by_an_earlier_one(self) -> None:
        pytest = "$(PY) -m pytest -q -p no:cacheprovider tests/fast"
        self.use(f"{pytest} -k first", pytest)
        said = str(
            self.judge(
                "import time\n\n\ndef test_first():\n    pass\n\n\n"
                "def test_slow():\n    time.sleep(30)\n\n\ndef test_z():\n    pass\n"
            )
        )
        self.assertIn(f"not passed: {FREE} (2 of its tests did not finish", said)

    def test_a_test_that_ends_the_process_is_red(self) -> None:
        said = str(
            self.judge(
                "import os\n\n\ndef test_a():\n    os._exit(0)\n\n\n"
                "def test_b():\n    assert False\n"
            )
        )
        self.assertIn(
            f"not passed: {FREE} (a pytest ended without saying what it ran)", said
        )
        self.assertNotIn("ran no test", self.printed)
        self.assertEqual("fail", self.record()["phase_status"])

    def test_a_stop_in_the_module_s_teardown_is_red(self) -> None:
        said = str(
            self.judge(
                "import time\n\n\ndef teardown_module():\n    time.sleep(30)\n"
                "    assert False\n\n\ndef test_a():\n    pass\n"
            )
        )
        self.assertIn(f"not passed: {FREE} (1 of its tests did not finish", said)

    def test_a_long_test_s_own_time_counts(self) -> None:
        said = str(
            self.judge(
                "import time\n\n\ndef test_quick():\n    pass\n\n\n"
                "def test_slow():\n    time.sleep(30)\n"
            )
        )
        self.assertRegex(
            said,
            r"1 of its tests did not finish; one test alone had run [3-9] s, so it needs at "
            r"least that; its owner makes that test faster, a split does not help",
        )


class PluginTests(unittest.TestCase):
    def test_xdist_s_own_reordering_is_off_only_for_such_a_run(self) -> None:
        plugin = _load_plugin()
        for value, files, reorder in (
            (json.dumps([f"/x/{FREE}"]), [f"/x/{FREE}"], False),
            ("[]", [], True),
            ("", [], True),
            ("{", [], True),
            ('"x"', [], True),
        ):
            option = types.SimpleNamespace(loadscopereorder=True)
            with (
                self.subTest(value=value),
                unittest.mock.patch.dict(os.environ, {runner.TESTS_FIRST_ENV: value}),
            ):
                config = types.SimpleNamespace(option=option)
                self.assertEqual(files, plugin._tests_first(config))
                self.assertEqual(reorder, option.loadscopereorder)
                # A pytest-xdist before 3.8, or none, has no such option.
                bare = types.SimpleNamespace(option=types.SimpleNamespace())
                self.assertEqual(files, plugin._tests_first(bare))
                self.assertFalse(hasattr(bare.option, "loadscopereorder"))

    def test_the_command_s_own_arguments_are_what_pytest_took_as_tests(self) -> None:
        plugin = _load_plugin()
        config = types.SimpleNamespace(
            args=["tests/a.py::test_x[1]", "tests/fast", "/x/added.py"],
            invocation_params=types.SimpleNamespace(
                dir="/x",
                args=("-c", "tests", "tests/a.py::test_x[1]", "tests/fast", "-q"),
            ),
        )
        # Not ``tests``, an option's value, and not the file only the scope added.
        self.assertEqual(
            ["/x/tests/a.py", "/x/tests/fast"], plugin._own_arguments(config)
        )
        self.assertEqual([], plugin._own_arguments(types.SimpleNamespace()))

    def test_the_order_is_changed_then_own_then_the_rest(self) -> None:
        plugin = _load_plugin()
        names = ("/x/fastest/c.py", "/x/fast/b.py", "/x/z.py", "/x/fast/a.py")

        def ordered(first: list[str], own: list[str]) -> list[str]:
            items = [types.SimpleNamespace(path=name) for name in names]
            recorder = types.SimpleNamespace(first=first, own=own)
            with unittest.mock.patch.object(plugin, "_RECORDER", recorder):
                plugin.pytest_collection_modifyitems(items)
            return [item.path for item in items]

        self.assertEqual(list(names), ordered([], []))
        self.assertEqual(
            ["/x/fast/b.py", "/x/fast/a.py", "/x/fastest/c.py", "/x/z.py"],
            ordered([], ["/x/fast"]),
        )
        self.assertEqual(
            ["/x/z.py", "/x/fast/b.py", "/x/fast/a.py", "/x/fastest/c.py"],
            ordered(["/x/z.py"], ["/x/fast"]),
        )

    def test_a_stopped_xdist_session_has_written_them_before_its_workers_end(
        self,
    ) -> None:
        plugin = _load_plugin()
        with tempfile.TemporaryDirectory() as directory:
            seconds = Path(directory, "seconds.jsonl")
            named = {runner.FILE_SECONDS_ENV: str(seconds)}
            with unittest.mock.patch.dict(os.environ, named):
                recorder = plugin._Recorder(f"{directory}/report", "session", None)
            recorder.seconds = {FREE: 1.5}
            with unittest.mock.patch.object(plugin, "_RECORDER", recorder):
                plugin._XdistHooks().pytest_sessionfinish(2)
                [line] = seconds.read_text(encoding="utf-8").splitlines()
                self.assertEqual({FREE: 1.5}, json.loads(line)["files"])
                plugin.pytest_sessionfinish(2)
            self.assertEqual(1, len(seconds.read_text(encoding="utf-8").splitlines()))


class RealPytestTests(unittest.TestCase):
    """The order on real pytest, whose own command names the folders after the files."""

    HAS_XDIST = importlib.util.find_spec("xdist") is not None
    PLAIN = "def test_a():\n    pass\n\n\ndef test_b():\n    pass\n"
    GROUP = (
        "import pytest\n\npytestmark = pytest.mark.xdist_group('g')\n\n\n"
        "@pytest.mark.parametrize('n', range(5))\ndef test_g(n):\n    pass\n"
    )

    def order(
        self,
        first: list[str],
        *args: str,
        own: list[str] | None = None,
        added: list[str] | None = None,
        told: bool = True,
    ) -> list[str]:
        """The test files in the order their first test ran, one worker at most.

        ``own`` is what the command names, ``added`` what the scope's argsfile does."""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            files = {"a/test_1.py": self.GROUP, "a/test_2.py": self.PLAIN}
            files |= {"z/test_3.py": self.PLAIN, "z/test_4.py": self.PLAIN}
            for name, text in files.items():
                (root / name).parent.mkdir(exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
            env = {**os.environ, "PYTHONPATH": str(runner.REPORT_PLUGIN_DIR)}
            for name in ("PYTEST_XDIST_WORKER", "L9_ANALYZE_REPORT_OWNER"):
                env.pop(name, None)
            env["PYTEST_PLUGINS"] = runner.REPORT_PLUGIN
            env[runner.REPORT_ENV] = str(root / "report.jsonl")
            env["PYTEST_ADDOPTS"] = " ".join(
                first if added is None else [str(root / path) for path in added]
            )
            named = [str(root / path) for path in first]
            env.pop(runner.TESTS_FIRST_ENV, None)
            if told:
                env[runner.TESTS_FIRST_ENV] = json.dumps(named)
            command = [sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider"]
            done = subprocess.run(
                [*command, *args, *(["a", "z"] if own is None else own)],
                cwd=root, env=env, capture_output=True, text=True, check=False,
            )  # fmt: skip
            self.assertEqual(0, done.returncode, done.stdout + done.stderr)
            ran = [
                word.split("::")[0]
                for line in done.stdout.splitlines()
                if "PASSED" in line
                for word in line.split()
                if "::" in word
            ]
            self.assertEqual(11, len(ran), done.stdout)
            return list(dict.fromkeys(ran))

    def test_they_run_first_although_the_folders_cover_them(self) -> None:
        plain = ["a/test_1.py", "a/test_2.py", "z/test_3.py", "z/test_4.py"]
        self.assertEqual(plain, self.order([]))
        self.assertEqual(
            ["z/test_4.py", "a/test_2.py", "a/test_1.py", "z/test_3.py"],
            self.order(["z/test_4.py", "a/test_2.py"]),
        )

    def test_the_command_s_own_files_come_before_the_ones_only_the_scope_adds(
        self,
    ) -> None:
        reached = ["a/test_1.py", "a/test_2.py", "z/test_3.py", "z/test_4.py"]
        for own, expected in (
            (["z/test_3.py"], ["z/test_3.py", "a/test_1.py", "a/test_2.py", "z/test_4.py"]),
            (["z"], ["z/test_3.py", "z/test_4.py", "a/test_1.py", "a/test_2.py"]),
            (["a", "z"], reached),
            (["-p", "no:doctest"], reached),
        ):  # fmt: skip
            with self.subTest(own=own):
                self.assertEqual(expected, self.order([], own=own, added=reached))
        # A changed file still goes before them.
        self.assertEqual(
            ["a/test_2.py", "z/test_3.py", "a/test_1.py", "z/test_4.py"],
            self.order(["a/test_2.py"], own=["z/test_3.py"], added=reached),
        )

    def test_without_the_variable_nothing_is_ordered(self) -> None:
        reached = ["a/test_1.py", "a/test_2.py", "z/test_3.py", "z/test_4.py"]
        plain = self.order([], own=["z/test_3.py"], added=reached, told=False)
        again = self.order([], own=["z/test_3.py"], added=reached)
        self.assertEqual(reached, plain)
        self.assertNotEqual(plain, again)

    @unittest.skipUnless(HAS_XDIST, "pytest-xdist is not installed")
    def test_a_larger_group_of_another_file_does_not_start_before_them(self) -> None:
        self.assertEqual(
            ["z/test_4.py", "a/test_1.py", "a/test_2.py", "z/test_3.py"],
            self.order(["z/test_4.py"], "-n1", "--dist=loadgroup"),
        )


if __name__ == "__main__":
    unittest.main()

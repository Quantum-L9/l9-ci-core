"""Quick tests on three repositories' pull requests (docs/pr-test-scope.md, 2027-01-01).

* a repository's own, lower limit (``test_ceiling_seconds``);
* the tests it always runs (``.l9/pr-always-run.json``), read from the base commit;
* folders Core declares as excluded from a suite, which a selection leaves out;
* the three entries, all switched off, and no change for any other repository.

The consumer is a real git repository and a real ``make``. Core's own interpreter has no
pytest, so its recipes run the stand-in of ``test_f001_selection_catalog_omission``, with
``PYTEST_ADDOPTS`` read before the command line, as pytest reads it, and with the session
report the runner's own plugin writes.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import pr_always_run  # noqa: E402
import pr_expense_guard as guard  # noqa: E402
import pr_test_scope as scope  # noqa: E402

from tests.actions.test_f001_selection_catalog_omission import STAND_IN  # noqa: E402

RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"
POLICY = ROOT / ".l9" / "pr-test-scope.json"
CLASSES = ROOT / ".l9" / "pr-classes.json"
REPOSITORY = "Quantum-L9/Quick-Consumer"
LIST = pr_always_run.LIST_FILE
GUARD = "tests/other/test_guard.py"
THREE = (
    "Quantum-L9/Cognitive.Engine.Graphs",
    "Quantum-L9/l9-command-center",
    "Quantum-L9/l9-state",
)
ON = {
    "mode": "on",
    "full_suite": "nightly",
    "test_phase": "pull_request",
    "test_ceiling_seconds": 60,
}


def _load_runner() -> Any:
    spec = importlib.util.spec_from_file_location("l9_verify_always_run", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _load_runner()

ARGUMENTS = 'args = sys.argv[1:] + expand(shlex.split(os.environ.get("PYTEST_ADDOPTS", "")))'  # fmt: skip
assert ARGUMENTS in STAND_IN
STAND_IN_PYTEST = STAND_IN.replace(
    ARGUMENTS,
    'args = expand(shlex.split(os.environ.get("PYTEST_ADDOPTS", ""))) + sys.argv[1:]',
)
COUNTED = '        if name.startswith("test_") and callable(function):\n'
ENDING = "sys.exit(1 if failed else 0)"
assert COUNTED in STAND_IN and ENDING in STAND_IN
STAND_IN_PYTEST = STAND_IN_PYTEST.replace(
    COUNTED,
    COUNTED + '            ran.append(f"{file.relative_to(root).as_posix()}::{name}")\n',
).replace(
    "failed = 0\n", "failed, ran = 0, []\n"
).replace(
    ENDING,
    """line = {"role": "session", "items": ran, "rootdir": str(root),
        "outcomes": {"unreported": []}}
if os.environ.get("L9_ANALYZE_REPORT"):
    with open(os.environ["L9_ANALYZE_REPORT"], "a", encoding="utf-8") as report:
        report.write(json.dumps(line) + "\\n")
""" + ENDING,
)  # fmt: skip
PASSES = "def test_it():\n    assert True\n"
FAILS = "def test_it():\n    assert False\n"
FILES = {
    "stand_in.py": STAND_IN_PYTEST,
    "Makefile": "setup validate check:\n\t@true\n"
    "test-fast:\n\t$(PY) stand_in.py tests/fast\n"
    "test:\n\t$(PY) stand_in.py tests\n",
    "pkg/__init__.py": "",
    "pkg/core.py": "def value():\n    return 1\n",
    "tests/fast/test_core.py": "from pkg import core\n\n\ndef test_it():\n"
    "    assert core.value()\n",
    "tests/fast/test_free.py": PASSES,
    "tests/live/test_live.py": "from pkg import core\n\n\ndef test_it():\n"
    "    assert core.value()\n",
    GUARD: PASSES,
    "docs/guide.md": "# Guide\n",
}


def listed(*paths: str) -> str:
    return json.dumps({"schema": pr_always_run.LIST_SCHEMA, "tests": list(paths)})


class ConsumerCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name)
        self.root = self.temp / "consumer"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write(FILES)
        self.base = self.commit({LIST: listed(GUARD)})

    def git(self, *args: str) -> str:
        settings = ("-c", "commit.gpgsign=false", "-c", "user.name=t")
        settings += ("-c", "user.email=t@example.invalid", "-c", "maintenance.auto=false")  # fmt: skip
        return subprocess.run(
            ["git", *settings, "-C", str(self.root), *args],
            check=True, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip

    def write(self, files: dict[str, str | None]) -> None:
        for name, text in files.items():
            path = self.root / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def commit(self, files: dict[str, str | None]) -> str:
        self.write(files)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.git("rev-parse", "HEAD")


class ListTests(ConsumerCase):
    def load(self, files: dict[str, str | None], *folders: str) -> list[str]:
        self.commit(files)
        return pr_always_run.load(self.root, self.base, folders)

    def refused(self, files: dict[str, str | None], why: str, *folders: str) -> None:
        with self.assertRaisesRegex(pr_always_run.AlwaysRunError, why):
            self.load(files, *folders)

    def test_a_pull_request_cannot_drop_its_own_guard(self) -> None:
        other = "tests/fast/test_free.py"
        for name, files in {
            "unchanged": {"docs/guide.md": "x\n"},
            "off the list": {LIST: listed(other)},
            "no list": {LIST: None},
        }.items():
            with self.subTest(name):
                self.assertEqual([GUARD], self.load(files))  # type: ignore[arg-type]

    def test_a_named_file_that_is_gone_fails_and_says_how_to_remove_it(self) -> None:
        self.refused({GUARD: None}, "test_guard.py, which this pull request does not")
        # Dropping it from the list in the same pull request does not help.
        self.refused({LIST: listed("tests/fast/test_free.py")}, "take it off .* in one")

    def test_removing_a_guard_takes_two_pull_requests(self) -> None:
        other = "tests/fast/test_free.py"
        self.base = self.commit({LIST: listed(other)})
        self.assertEqual([other], self.load({GUARD: None}))

    def test_a_new_list_starts_after_its_merge_but_must_be_valid(self) -> None:
        self.base = self.commit({LIST: None})
        self.assertEqual([], self.load({LIST: listed(GUARD)}))
        self.refused({LIST: listed("tests/test_absent.py")}, "does not have")

    def test_a_list_broken_at_the_base_is_repaired_by_a_valid_one_only(self) -> None:
        for broken in ("{", listed("tests/test_absent.py")):
            with self.subTest(broken=broken):
                self.base = self.commit({LIST: broken})
                self.refused({"docs/guide.md": broken}, LIST)
                self.assertEqual([GUARD], self.load({LIST: listed(GUARD)}))

    def test_a_malformed_list_is_refused(self) -> None:
        many = [f"tests/test_{number}.py" for number in range(16)]
        for text, why in (
            ("[]", "exactly the keys"),
            (json.dumps({"schema": "x", "tests": [GUARD]}), "schema must be"),
            (json.dumps({**json.loads(listed(GUARD)), "why": "x"}), "exactly the keys"),
            (listed(), "must name 1 to 15 files, not 0"),
            (listed(*many), "must name 1 to 15 files, not 16"),
            (listed(GUARD, GUARD), "twice"),
            *(
                (listed(path), "not the repository path of one test file")
                for path in ("tests/other", "/tests/a.py", "../a.py", "tests/*.py",
                             "./tests/a.py", f"{GUARD}::test_it", "a\n.py")
            ),
            (json.dumps({"schema": pr_always_run.LIST_SCHEMA, "tests": [1]}), "one test"),
        ):  # fmt: skip
            with self.subTest(text=text):
                self.refused({LIST: text}, why)

    def test_fifteen_files_are_accepted_and_run_in_the_list_s_order(self) -> None:
        most = [f"tests/fast/test_guard_{number}.py" for number in range(15)]
        self.assertEqual(15, pr_always_run.MAX_TESTS)
        self.base = self.commit({LIST: listed(*most), **dict.fromkeys(most, PASSES)})
        self.assertEqual(most, self.load({"docs/guide.md": "x\n"}))
        # Reading the base's list, not the pull request's shorter one.
        self.assertEqual(most, self.load({LIST: listed(GUARD)}))

    def test_only_a_file_pytest_collects_outside_an_excluded_folder(self) -> None:
        self.refused({LIST: listed("pkg/core.py")}, "does not collect")
        self.refused({LIST: listed(GUARD)}, "excluded from the suite", "tests/other/**")
        (self.root / LIST).unlink()
        (self.root / LIST).symlink_to("../docs/guide.md")
        self.refused({}, "not a regular file")

    def test_an_unknown_base_reads_the_checkout_s_own_list(self) -> None:
        for base in ("", "f" * 40):
            self.base = base
            self.assertEqual([GUARD], self.load({}))

    def test_no_list_is_no_list(self) -> None:
        self.base = self.commit({LIST: None})
        self.assertEqual([], self.load({"docs/guide.md": "x\n"}))
        with tempfile.TemporaryDirectory() as plain:
            self.assertEqual([], pr_always_run.load(Path(plain), ""))


class SelectionTests(ConsumerCase):
    def decide(self, files: dict[str, str | None], **options: Any) -> dict[str, Any]:
        head = self.commit(files)
        return scope.run(self.root, self.base, head, self.temp / "out", **options)

    def positional(self, decision: dict[str, Any]) -> list[str]:
        lines = Path(decision["argsfile"]).read_text(encoding="utf-8").splitlines()
        prefix = f"{self.root.resolve().as_posix()}/"
        return [line.removeprefix(prefix) for line in lines if line[:1] != "-"]

    CORE = {"pkg/core.py": "def value():\n    return 2\n"}

    def test_they_come_first_and_beside_the_limit(self) -> None:
        decision = self.decide(self.CORE, max_files=1, always_run=[GUARD])
        files = self.positional(decision)
        self.assertEqual(GUARD, files[0])
        self.assertEqual(2, len(files))
        self.assertEqual(files, decision["selected"])
        self.assertNotIn(GUARD, decision["ignored"])
        self.assertEqual(1, decision["bounded"]["limit"])

    def test_one_the_change_reaches_takes_no_selected_file_s_place(self) -> None:
        reached = "tests/fast/test_core.py"
        for files in (self.CORE, {**self.CORE, "Makefile": "x:\n"}):
            with self.subTest(files=sorted(files)):
                decision = self.decide(files, max_files=1, always_run=[reached])
                self.assertEqual(
                    [reached, "tests/live/test_live.py"], decision["selected"]
                )
        decision = self.decide({"Makefile": FILES["Makefile"]}, max_files=1,
                               always_run=[reached, "tests/live/test_live.py"])  # fmt: skip
        self.assertEqual(2, len(decision["selected"]))

    def test_a_selection_that_fits_beside_them_is_not_cut(self) -> None:
        self.base = self.commit(
            {
                "pkg/far.py": "from pkg import core\n",
                "tests/fast/test_far.py": "from pkg import far\n\n\ndef test_it():\n"
                "    assert far\n",
            }
        )
        reached = "tests/fast/test_core.py"
        decision = self.decide(self.CORE, max_files=2, always_run=[reached])
        self.assertEqual(
            [reached, "tests/fast/test_far.py", "tests/live/test_live.py"],
            decision["selected"],
        )
        self.assertNotIn("bounded", decision)

    def test_the_record_says_how_many_were_left_to_the_nightly(self) -> None:
        more = {f"tests/fast/test_more_{n}.py": FILES["tests/fast/test_core.py"]
                for n in range(4)}  # fmt: skip
        self.base = self.commit(more)  # type: ignore[arg-type]
        decision = self.decide(self.CORE, max_files=2, always_run=[GUARD])
        self.assertEqual(3, len(decision["selected"]))
        self.assertEqual({"limit": 2, "reached": 6, "deferred": 4}, decision["bounded"])

    def test_they_run_when_nothing_else_does(self) -> None:
        for files in ({"docs/guide.md": "x\n"}, {}):
            with self.subTest(files=files):
                plain = self.decide(files)  # type: ignore[arg-type]
                self.assertEqual("none", plain["mode"])
                decision = self.decide({}, always_run=[GUARD])
                self.assertEqual("scoped", decision["mode"])
                self.assertEqual([GUARD], self.positional(decision))

    def test_an_excluded_folder_is_never_selected(self) -> None:
        live = "tests/live/test_live.py"
        plain = self.decide(self.CORE)
        self.assertIn(live, plain["selected"])
        decision = self.decide({}, folders=["tests/live/**"])
        self.assertEqual(["tests/fast/test_core.py"], decision["selected"])
        self.assertIn(live, decision["ignored"])
        self.assertIn("1 in folders Core declares as excluded", decision["reason"])
        # It takes no place under the limit either, and a change to it alone runs nothing.
        for _ in range(2):
            bounded = self.decide({}, folders=["tests/live/**"], max_files=1)
            self.assertEqual(["tests/fast/test_core.py"], bounded["selected"])
        self.base = self.git("rev-parse", "HEAD")
        alone = self.decide({live: PASSES}, folders=["tests/live/**"], max_files=1)
        self.assertEqual(("none", ""), (alone["mode"], alone["argsfile"]))

    def test_an_unclear_change_gives_an_excluded_test_no_place(self) -> None:
        change = {"Makefile": FILES["Makefile"] + "# x\n", **self.CORE}
        decision = self.decide(change, folders=["tests/live/**"], max_files=8)
        self.assertEqual(["tests/fast/test_core.py"], decision["selected"])

    def test_without_either_the_decision_and_the_argsfile_are_the_same(self) -> None:
        for files in (self.CORE, {"docs/guide.md": "x\n"}, {"Makefile": "x:\n"}):
            plain = self.decide(files)  # type: ignore[arg-type]
            before = plain["argsfile"] and Path(plain["argsfile"]).read_bytes()
            other = self.decide({}, folders=["absent/**"], always_run=[])
            self.assertEqual(plain, other)
            self.assertEqual(
                before, other["argsfile"] and Path(other["argsfile"]).read_bytes()
            )


class PullRequestCase(ConsumerCase):
    """The whole runner over a real ``make`` on a pull request."""

    def setUp(self) -> None:
        super().setUp()
        self.policy = self.temp / "pr-test-scope.json"
        self.set_entry(ON)
        self.classes = self.temp / "pr-classes.json"
        self.classes.write_text("{}", encoding="utf-8")
        self.event = self.temp / "event.json"
        self.summary = self.temp / "summary.md"
        self.collected = self.temp / "collected.jsonl"
        self.budgets: list[int | None] = []
        environ = {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_EVENT_PATH": str(self.event),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "L9_REPOSITORY_IDENTITY": REPOSITORY,
            "RUNNER_TEMP": str(self.temp),
            "PYTEST_ADDOPTS": "",
            "PY": sys.executable,
            "F001_COLLECTED": str(self.collected),
        }
        run_phase = runner.run_phase

        def observed(phase: str, *args: Any, **kwargs: Any) -> None:
            if phase == "test-fast":
                self.budgets.append(kwargs.get("budget"))
            run_phase(phase, *args, **kwargs)

        for patcher in (
            unittest.mock.patch.dict(os.environ, environ),
            unittest.mock.patch.object(runner, "TEST_SCOPE_POLICY", self.policy),
            unittest.mock.patch.object(runner, "CORE_PR_CLASSES", self.classes),
            unittest.mock.patch.object(runner, "run_phase", observed),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def set_entry(self, entry: object) -> None:
        self.policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": False,
                    "default_mode": "on",
                    "test_phase": "nightly",
                    "repositories": {REPOSITORY: entry},
                }
            ),
            encoding="utf-8",
        )

    def check(self, files: dict[str, str | None]) -> list[list[str]]:
        """What each pytest call of the pull request with ``files`` collected."""

        self.commit(files)
        for path in (self.summary, self.collected):
            path.write_text("", encoding="utf-8")
        self.budgets.clear()
        self.event.write_text(
            json.dumps({"pull_request": {"base": {"sha": self.base}}}), encoding="utf-8"
        )
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            try:
                runner.run_v2(self.root, "make-v2", None)
            finally:
                self.printed = printed.getvalue()
        text = self.collected.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def record(self) -> dict[str, Any]:
        path = self.temp / runner.ANALYZE_REPORT_DIR / runner.SCOPE_RECORD_FILE
        return json.loads(path.read_text(encoding="utf-8"))


class AlwaysRunTests(PullRequestCase):
    CORE = {"pkg/core.py": "def value():\n    return 2\n"}

    def test_it_runs_before_the_selected_tests(self) -> None:
        [collected] = self.check(self.CORE)
        self.assertEqual(GUARD, collected[0])
        self.assertIn("tests/fast/test_core.py", collected)
        self.assertNotIn("tests/fast/test_free.py", collected)
        record = self.record()
        self.assertEqual([GUARD], record["always_run"])
        self.assertIn(GUARD, record["selected_paths"])
        self.assertEqual("authoritative", record["selection"])

    def test_it_runs_when_only_a_data_file_changes(self) -> None:
        self.assertEqual([[GUARD]], self.check({"docs/guide.md": "x\n"}))

    def test_a_break_it_sees_fails_the_check(self) -> None:
        # The break is on the base: nothing in this pull request reaches the guard.
        self.base = self.commit({GUARD: FAILS})
        with self.assertRaises(runner.PhaseError):
            self.check({"docs/guide.md": "x\n"})
        self.assertEqual("fail", self.record()["phase_status"])

    def test_an_unclear_change_runs_it_first_and_then_the_whole_catalog(self) -> None:
        # No test is near this change, so the repository's own test-fast runs.
        runs = self.check({"Makefile": FILES["Makefile"] + "# x\n"})
        catalog = ["tests/fast/test_core.py", "tests/fast/test_free.py"]
        self.assertEqual([[GUARD], catalog], runs)
        self.assertEqual("full", self.record()["action"])
        self.assertEqual([GUARD], self.record()["always_run"])
        first, second = self.budgets
        self.assertEqual(60, first)
        self.assertLessEqual(second or 61, 60)

    def test_an_unclear_change_does_not_hide_its_failure(self) -> None:
        self.base = self.commit({GUARD: FAILS})
        with self.assertRaises(runner.PhaseError):
            self.check({"Makefile": FILES["Makefile"] + "# x\n"})

    def test_an_unscoped_run_never_replaces_a_failing_one_that_holds_it(self) -> None:
        # pytest ends a failing run with "1 failed, 2 deselected in 0.1s", which also reads
        # as a scope that misfired. The unscoped rerun does not hold this file.
        said = 'print(f"{failed} failed, 2 deselected in 0.10s")\n'
        ending = "sys.exit(1 if failed else 0)"
        self.base = self.commit(
            {"stand_in.py": STAND_IN_PYTEST.replace(ending, said + ending), GUARD: FAILS}
        )  # fmt: skip
        with self.assertRaises(runner.PhaseError):
            self.check({"docs/guide.md": "x\n"})
        self.assertEqual(1, len(self.budgets))
        self.assertIn("no unscoped run replaces it", self.summary.read_text())

    def test_a_list_that_cannot_be_used_fails_before_any_phase(self) -> None:
        with self.assertRaisesRegex(runner.ContractError, "does not have"):
            self.check({GUARD: None})
        self.assertNotIn("make setup", self.printed)

    def test_an_excluded_folder_comes_from_core_s_declaration(self) -> None:
        exclusion = {"paths": ["tests/live/**", "tests/fast/test_core.py"], "why": "w"}
        self.classes.write_text(
            json.dumps({"repositories": {REPOSITORY: {"test_exclusions": [exclusion]}}}),
            encoding="utf-8",
        )  # fmt: skip
        self.assertEqual(
            ["tests/live/**"], runner.excluded_folders(REPOSITORY, "pull_request")
        )
        # A path that names one file leaves the file selectable.
        self.assertEqual([[GUARD, "tests/fast/test_core.py"]], self.check(self.CORE))
        self.assertEqual([], runner.excluded_folders(REPOSITORY, "push"))

    def test_off_the_list_is_not_read_and_nothing_runs(self) -> None:
        self.set_entry({**ON, "mode": "off"})
        self.assertEqual([], self.check({GUARD: None}))

    SELECTED = "tests/fast/test_core.py::test_it"

    def stop_with(self, sessions: object, always_run: str = GUARD) -> str | None:
        """The pull request is stopped at 60 s and pytest left ``sessions``; the words of
        its failure, or ``None`` when the rest is left to the nightly."""

        self.base = self.commit({LIST: listed(always_run)})

        def stopped(phase: str, *_args: Any, **_kwargs: Any) -> None:
            if phase == "test-fast":
                argv = ["make", "test-fast"]
                raise runner.PhaseBudgetExceeded(phase, argv, 60, 61, [])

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
                self.check({"docs/guide.md": "x\n"})
            except runner.PhaseBudgetExceeded as error:
                return "".join(error.tail)
        return None

    def session(self, *unreported: str) -> dict[str, object]:
        items = [f"{GUARD}::test_it", f"{GUARD}::test_two", self.SELECTED]
        return {"items": items, "outcomes": {"unreported": list(unreported)}}

    def test_a_stop_that_cut_an_always_run_test_is_red_and_names_it(self) -> None:
        cut = f"{GUARD}::test_two"
        for sessions, named in (
            ([self.session(cut, self.SELECTED)], cut),
            ([self.session(f"{GUARD}::test_it", cut)], f"{GUARD}::test_it, {cut}"),
            # Nothing says which tests the file holds: the file itself is named.
            ([], GUARD),
            (None, GUARD),
            ([{"items": None}], GUARD),
            ([{"items": [self.SELECTED], "outcomes": {"unreported": []}}], GUARD),
        ):
            with self.subTest(sessions=sessions):
                said = self.stop_with(sessions)
                sentence = (
                    f"always-run test(s) did not finish before the 60 s limit: {named}"
                )
                self.assertIn(f"{sentence}\n", str(said))
                self.assertIn(f"::error title=Repository verification::{sentence}",
                              self.printed)  # fmt: skip
                self.assertEqual("fail", self.record()["phase_status"])
                self.assertEqual(
                    named.split(", "), self.record()["always_run_unfinished"]
                )
                self.assertNotIn("stopped", self.record())

    def test_a_stop_that_cut_only_selected_tests_is_the_nightly_s(self) -> None:
        for sessions in (
            [self.session(self.SELECTED)],
            # Proven in a run of their own before the catalog, then cut again in it.
            [self.session(), self.session(f"{GUARD}::test_it")],
            [self.session(f"{GUARD}::test_it"), self.session()],
        ):
            with self.subTest(sessions=sessions):
                self.assertIsNone(self.stop_with(sessions))
                record = self.record()
                self.assertEqual("not_run", record["phase_status"])
                self.assertEqual(60, record["stopped"]["ceiling_seconds"])
                self.assertEqual([], record["always_run_unfinished"])

    def test_a_long_list_of_unfinished_tests_is_counted(self) -> None:
        ids = [f"{GUARD}::test_{number}" for number in range(12)]
        session = {"items": ids, "outcomes": {"unreported": ids}}
        self.assertIn(f"{ids[9]} and 2 more", str(self.stop_with([session])))
        self.assertEqual(ids, self.record()["always_run_unfinished"])


class CeilingTests(PullRequestCase):
    def budget(self, event: str = "pull_request") -> int | None:
        return runner.pull_request_test_budget(REPOSITORY, event)

    def test_the_repository_s_own_limit_is_what_stops_its_tests(self) -> None:
        slow = "import time\n\n\ndef test_it():\n    time.sleep(30)\n"
        self.set_entry({**ON, "test_ceiling_seconds": 1})
        self.base = self.commit({GUARD: slow})
        with (
            unittest.mock.patch.object(runner, "BUDGET_STOP_GRACE_SECONDS", 1),
            self.assertRaises(runner.PhaseBudgetExceeded) as stopped,
        ):
            self.check({"docs/guide.md": "x\n"})
        self.assertEqual(1, stopped.exception.budget)
        self.assertIn("=1 ", str(stopped.exception))

    def test_it_is_60_for_this_repository_and_120_without(self) -> None:
        self.assertEqual(60, self.budget())
        self.assertIsNone(self.budget("merge_group"))
        without = {k: v for k, v in ON.items() if k != "test_ceiling_seconds"}
        self.set_entry(without)
        self.assertEqual(120, self.budget())
        self.set_entry({**ON, "mode": "off"})
        self.assertIsNone(self.budget())

    def test_an_invalid_limit_is_refused_and_removes_or_lengthens_nothing(self) -> None:
        for value in (0, 121, -1, 60.0, True, "60", None, [60]):
            with self.subTest(value=value):
                self.set_entry({**ON, "test_ceiling_seconds": value})
                self.assertIsNone(guard.scope_mode(REPOSITORY, self.policy))
                self.assertEqual(120, self.budget())
                self.assertFalse(runner.defers_test_phase(REPOSITORY, "pull_request"))
        self.check({"docs/guide.md": "x\n"})
        self.assertEqual([120], self.budgets)
        self.assertIn("must be a whole number from 1 to 120", self.summary.read_text())

    def test_the_judge_accepts_the_valid_ones(self) -> None:
        self.assertEqual(runner.TEST_LIMITS, guard._TEST_LIMITS)
        for key, most in runner.TEST_LIMITS.items():
            for value in (1, most // 2, most):
                with self.subTest(key=key, value=value):
                    self.set_entry({**ON, key: value})
                    self.assertEqual("on", guard.scope_mode(REPOSITORY, self.policy))

    def test_the_repository_s_own_file_limit_reaches_the_selection(self) -> None:
        with unittest.mock.patch.object(
            runner, "compute_test_scope", side_effect=runner.compute_test_scope
        ) as tool:
            for value, expected in (
                (None, 40),
                (20, 20),
                (0, 40),
                (41, 40),
                ("20", 40),
            ):
                with self.subTest(value=value):
                    self.set_entry(
                        {**ON, **({} if value is None else {"test_file_limit": value})}
                    )
                    self.check({"docs/guide.md": "x\n"})
                    self.assertEqual(expected, tool.call_args.kwargs["max_files"])
                    invalid = value not in (None, 20)
                    said = "test_file_limit must be a whole number from 1 to 40"
                    self.assertEqual(invalid, said in self.summary.read_text())
                    judged = guard.scope_mode(REPOSITORY, self.policy)
                    self.assertEqual(None if invalid else "on", judged)


class ShippedEntriesTests(unittest.TestCase):
    """The three entries are prepared and off; every other repository is untouched."""

    EVENTS = ("pull_request", "merge_group", "push", "schedule", "workflow_dispatch")

    def setUp(self) -> None:
        self.data = json.loads(POLICY.read_text(encoding="utf-8"))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.other = Path(directory.name) / "policy.json"

    def policy(self, repositories: dict[str, object]) -> Path:
        self.other.write_text(
            json.dumps({**self.data, "repositories": repositories}), encoding="utf-8"
        )
        return self.other

    def reads(self, repository: str, path: Path) -> list[object]:
        """Everything a run of ``repository`` reads from the policy, phase by phase."""

        pinned = {guard.PINNED_SCOPE_POLICY_ENV: str(path)}
        pinned["GITHUB_REPOSITORY"] = repository
        with (
            unittest.mock.patch.object(runner, "TEST_SCOPE_POLICY", path),
            unittest.mock.patch.object(guard, "SCOPE_POLICY", path),
            unittest.mock.patch.dict(os.environ, pinned),
        ):
            return [
                (
                    event,
                    runner.v2_run_phases(
                        facade,
                        event,
                        nightly=runner.defers_test_phase(repository, event),
                    ),
                    runner.pull_request_test_budget(repository, event),
                    runner.excluded_folders(repository, event),
                    guard.core_defers_test_phase(event),
                )
                for facade in ("make-v1", "make-v2")
                for event in self.EVENTS
            ]

    def test_exactly_the_three_carry_the_limit_and_all_are_off(self) -> None:
        entries = self.data["repositories"]
        limited = {n for n, e in entries.items() if "test_ceiling_seconds" in e}
        self.assertEqual(set(THREE), limited)
        files = {n: e["test_file_limit"] for n, e in entries.items() if "test_file_limit" in e}  # fmt: skip
        self.assertEqual({THREE[0]: 20}, files)
        for name in THREE:
            own = {"test_file_limit": 20} if name in files else {}
            self.assertEqual({**ON, **own, "mode": "off"}, entries[name])

    def test_no_repository_reads_anything_new_from_the_policy(self) -> None:
        entries = dict(self.data["repositories"])
        # As it was: two unlisted, which take the default, and l9-state ``off``.
        for name in THREE:
            del entries[name]
        before = self.policy({**entries, "Quantum-L9/l9-state": {"mode": "off"}})
        for name in (*self.data["repositories"], "Quantum-L9/unlisted"):
            with self.subTest(repository=name):
                self.assertEqual(self.reads(name, before), self.reads(name, POLICY))

    def test_one_line_switches_one_of_them_on_and_no_other(self) -> None:
        for name in THREE:
            with self.subTest(repository=name):
                text = POLICY.read_text(encoding="utf-8")
                head, tail = text.split(f'"{name}": {{', 1)
                changed = tail.replace('"mode": "off"', '"mode": "on"', 1)
                self.other.write_text(f'{head}"{name}": {{{changed}', encoding="utf-8")
                lines = zip(text.splitlines(), self.other.read_text().splitlines())
                self.assertEqual(1, sum(a != b for a, b in lines))
                with unittest.mock.patch.object(
                    runner, "TEST_SCOPE_POLICY", self.other
                ):
                    self.assertEqual(
                        {other: 60 if other == name else None for other in THREE},
                        {
                            other: runner.pull_request_test_budget(
                                other, "pull_request"
                            )
                            for other in THREE
                        },
                    )
                self.assertTrue(guard.tests_on_pull_request(name, self.other))

    def test_core_s_declared_folders_are_the_ones_left_out(self) -> None:
        name = THREE[0]
        entries = dict(self.data["repositories"])
        policy = self.policy({**entries, name: ON})
        with unittest.mock.patch.object(runner, "TEST_SCOPE_POLICY", policy):
            folders = runner.excluded_folders(name, "pull_request")
        self.assertEqual(["tests/integration/**", "tests/performance/**"], folders)
        mixed = "tests/unit/test_l9_org_pack_audit.py"
        self.assertIn(mixed, CLASSES.read_text(encoding="utf-8"))
        self.assertFalse(scope.in_folders(mixed, folders))


if __name__ == "__main__":
    unittest.main()

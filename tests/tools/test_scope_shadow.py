"""The scoped-test shadow: real git histories, Core's real selector, no network."""

from __future__ import annotations

import argparse
import contextlib
import io
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import scope_shadow as shadow  # noqa: E402

WORKFLOW = ROOT / ".github" / "workflows" / "nightly-full-suite.yml"
HAS_PYTEST = importlib.util.find_spec("pytest") is not None
PLUGIN = ROOT / ".github/actions/run-repository-verification/pytest_report"
FILES = {
    "pkg/__init__.py": "",
    "pkg/a.py": "A = 1\n",
    "pkg/b.py": "B = 1\n",
    "tests/test_a.py": "from pkg.a import A\n\n\ndef test_a():\n    assert A\n",
    "tests/test_b.py": "from pkg.b import B\n\n\ndef test_b():\n    assert B\n",
    "docs/guide.md": "# Guide\n",
    ".github/workflows/ci.yml": "on: push\n",
    "uv.lock": "version = 1\n",
}


def git(root: Path, *args: str) -> str:
    settings = ("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                "-c", "commit.gpgsign=false", "-c", "maintenance.auto=false")  # fmt: skip
    return subprocess.run(
        ["git", "-C", str(root), *settings, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class RecordTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.consumer = self.dir / "consumer"
        self.consumer.mkdir()
        git(self.consumer, "init", "-q", "-b", "main")
        self.commit(FILES)

    def commit(self, files: dict[str, str]) -> str:
        for path, text in files.items():
            target = self.consumer / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        git(self.consumer, "add", "--", *files)
        git(self.consumer, "commit", "-q", "-m", "change")
        return git(self.consumer, "rev-parse", "HEAD")

    def record(
        self,
        *,
        history: Path | None = None,
        since: int = 0,
        seconds: float | None = 100.0,
    ) -> dict[str, Any]:
        durations = self.dir / "durations.json"
        phases = [{"phase": "validate", "seconds": 9.0}]
        if seconds is not None:
            phases.append({"phase": "test", "seconds": seconds})
        durations.write_text(json.dumps({"phases": phases}), encoding="utf-8")
        receipt = self.dir / "receipt"
        receipt.mkdir(exist_ok=True)
        session = {
            "role": "session",
            "rootdir": str(self.consumer),
            "items": ["tests/test_a.py::test_a", "tests/test_b.py::test_b"],
            "collection_errors": 0,
            "exitstatus": 1,
            "outcomes": {
                "failed": ["tests/test_b.py::test_b"],
                "errored": [],
                "skipped": [],
                "unreported": [],
            },
        }
        (receipt / "pytest-sessions-test.jsonl").write_text(
            json.dumps(session) + "\n", encoding="utf-8"
        )
        output = self.dir / "out" / shadow.RECORD_FILE
        arguments = [
            "record", "--history", str(history or self.consumer),
            "--workspace", str(self.consumer), "--since", str(since),
            "--receipt", str(receipt), "--durations", str(durations),
            "--repository", "Quantum-L9/x",
            "--revision", git(self.consumer, "rev-parse", "HEAD"),
            "--run-id", "7", "--attempt", "1", "--core-revision", "c" * 40,
            "--output", str(output),
        ]  # fmt: skip
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, shadow.main(arguments))
        document: dict[str, Any] = json.loads(output.read_text(encoding="utf-8"))
        return document

    def test_each_merge_is_replayed_as_a_pull_request_would_have_used_it(self) -> None:
        one = self.commit({"pkg/a.py": "A = 2\n"})
        docs = self.commit({"docs/guide.md": "# New\n"})
        lock = self.commit({"uv.lock": "version = 2\n"})
        workflow = self.commit({".github/workflows/ci.yml": "on: pull_request\n"})
        head = git(self.consumer, "rev-parse", "HEAD")
        document = self.record()
        self.assertEqual("known", document["status"])
        self.assertEqual(["tests/test_b.py"], document["failing_files"])
        rows = {row["revision"]: row["rules"] for row in document["merges"]}
        # The first commit has no parent, so nothing says what it changed.
        self.assertEqual([workflow, lock, docs, one], list(rows))
        relaxed = {sha: rules["relaxed"] for sha, rules in rows.items()}
        self.assertEqual("run", relaxed[one]["decision"])
        self.assertEqual(["tests/test_a.py"], relaxed[one]["selected"])
        self.assertEqual(50.0, relaxed[one]["predicted_seconds"])
        self.assertEqual("none", relaxed[docs]["decision"])
        for sha in (lock, workflow):
            self.assertEqual("nightly", relaxed[sha]["decision"])
            self.assertEqual("unclear", relaxed[sha]["cause"])
        # The replay works in trees of its own.
        self.assertEqual(head, git(self.consumer, "rev-parse", "HEAD"))
        self.assertEqual("", git(self.consumer, "status", "--porcelain"))

    def test_named_tests_past_the_budget_are_left_to_the_nightly(self) -> None:
        self.commit({"pkg/a.py": "A = 2\n"})
        (row,) = self.record(seconds=400.0)["merges"]
        decision = row["rules"]["relaxed"]
        self.assertEqual("nightly", decision["decision"])
        self.assertEqual("over_budget", decision["cause"])
        self.assertEqual(200.0, decision["predicted_seconds"])

    def test_named_tests_without_a_timed_suite_are_not_counted_as_run(self) -> None:
        # Setup, validate or check failed that night, so nothing was timed.
        merge, docs = (
            self.commit({"pkg/a.py": "A = 2\n"}),
            self.commit({"docs/x.md": ""}),
        )
        rows = {
            row["revision"]: row["rules"] for row in self.record(seconds=None)["merges"]
        }
        self.assertEqual("untimed", rows[merge]["relaxed"]["decision"])
        self.assertEqual(["tests/test_a.py"], rows[merge]["relaxed"]["selected"])
        # A change that reaches no test fits any budget.
        self.assertEqual("none", rows[docs]["relaxed"]["decision"])

    def test_the_record_names_the_selector_that_made_it(self) -> None:
        document = self.record()
        self.assertEqual("c" * 40, document["core_revision"])
        self.assertRegex(document["selector_sha256"], "^[0-9a-f]{64}$")

    def test_the_selector_is_named_with_everything_it_loads(self) -> None:
        loads = {
            name
            for path in (shadow.SELECTOR, *map(shadow.SELECTOR.with_name, shadow.SELECTOR_LOADS))
            for name in re.findall(r'with_name\("([\w.]+\.py)"\)', path.read_text("utf-8"))
        }  # fmt: skip
        self.assertEqual(set(shadow.SELECTOR_LOADS), loads)

    def test_a_quiet_window_is_not_a_failed_fetch(self) -> None:
        empty = self.dir / "history"
        empty.mkdir()
        git(empty, "init", "-q")
        quiet = self.record(history=empty, since=2**33)
        self.assertEqual(("known", []), (quiet["status"], quiet["merges"]))
        failed = self.record(history=empty, since=0)
        self.assertEqual(("unknown", []), (failed["status"], failed["merges"]))

    def test_a_selection_that_cannot_be_read_is_an_error_not_a_pass(self) -> None:
        self.commit({"pkg/a.py": "A = 2\n"})
        with unittest.mock.patch.object(shadow, "SELECTOR", self.dir / "absent.py"):
            (row,) = self.record()["merges"]
        self.assertEqual({"error"}, {r["decision"] for r in row["rules"].values()})

    def test_merges_past_the_time_limit_are_counted(self) -> None:
        self.commit({"pkg/a.py": "A = 2\n"})
        head = git(self.consumer, "rev-parse", "HEAD")
        found = shadow.replay(self.consumer, head, None, limit=-1)
        self.assertEqual(([], 1), (found["merges"], found["not_replayed"]))

    def test_every_merge_of_a_busy_night_is_counted(self) -> None:
        for number in range(shadow.MAX_MERGES + 5):
            git(self.consumer, "commit", "-q", "--allow-empty", "-m", str(number))
        head = git(self.consumer, "rev-parse", "HEAD")
        found = shadow.replay(self.consumer, head, None, limit=-1)
        self.assertEqual(shadow.MAX_MERGES + 5, found["not_replayed"])

    def test_no_recorded_outcome_is_unknown_not_a_green_night(self) -> None:
        self.assertIsNone(shadow.failing_files(self.dir / "absent", self.consumer))

    def failing(
        self, *sessions: dict[str, Any], phase: str = "test"
    ) -> list[str] | None:
        receipt = self.dir / f"receipt-{len(list(self.dir.iterdir()))}"
        receipt.mkdir()
        whole = {
            "role": "session", "rootdir": str(self.consumer), "collection_errors": 0,
            "exitstatus": 0, "items": ["tests/test_a.py::a", "tests/test_b.py::b"],
        }  # fmt: skip
        ended = {"failed": [], "errored": [], "skipped": [], "unreported": []}
        lines = [
            {**whole, **line, "outcomes": {**ended, **line.get("outcomes", {})}}
            for line in sessions
        ]
        (receipt / f"pytest-sessions-{phase}.jsonl").write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
        )
        return shadow.failing_files(receipt, self.consumer)

    def test_a_night_that_did_not_judge_every_test_is_unknown(self) -> None:
        failed = {"outcomes": {"failed": ["tests/test_a.py::a"]}, "exitstatus": 1}
        self.assertEqual([], self.failing({}))
        self.assertEqual(["tests/test_a.py"], self.failing(failed))
        unread = {"outcomes": {"unreported": ["tests/test_b.py::b"]}}
        for name, line in {
            "a file that could not be imported": {"collection_errors": 1},
            "a stop at the first failure": {**failed, "outcomes": {
                "failed": ["tests/test_a.py::a"], "unreported": ["tests/test_b.py::b"]}},
            "a run that only collected": unread,
            "an interrupted run": {"exitstatus": 2},
        }.items():  # fmt: skip
            with self.subTest(name):
                self.assertIsNone(self.failing(line))
        # A session that only collected, beside the one that ran the tests.
        self.assertEqual([], self.failing(unread, {}))

    def test_another_phase_never_stands_in_for_the_test_phase(self) -> None:
        self.assertIsNone(self.failing({}, phase="validate"))
        self.assertEqual([], self.failing({}, phase="test-fast"))


@unittest.skipUnless(HAS_PYTEST, "pytest is not installed in this interpreter")
class RealPytestTests(unittest.TestCase):
    """What pytest and Core's own report plugin write when a file cannot be imported."""

    def test_a_file_that_cannot_be_imported_is_not_a_clean_night(self) -> None:
        for text, expected in (("import absent\n", None), ("", [])):
            with self.subTest(text), tempfile.TemporaryDirectory() as name:
                root = Path(name).resolve()
                (root / "tests").mkdir()
                (root / "tests/test_a.py").write_text("def test_a():\n    pass\n")
                (root / "tests/test_b.py").write_text(text)
                report = root / "receipt" / "pytest-sessions-test.jsonl"
                report.parent.mkdir()
                subprocess.run(
                    [sys.executable, "-m", "pytest", "-q", "-p", "l9_analyze_report",
                     "-p", "no:cacheprovider", "tests"],
                    cwd=root, check=False, capture_output=True,
                    env={**os.environ, "PYTHONPATH": str(PLUGIN),
                         "L9_ANALYZE_REPORT": str(report)},
                )  # fmt: skip
                self.assertTrue(report.is_file())
                self.assertEqual(expected, shadow.failing_files(report.parent, root))


class HistoryTests(unittest.TestCase):
    """The workflow step's own script, against a real origin on this disk."""

    HOUR = 3600

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.origin = self.dir / "Quantum-L9" / "x.git"
        self.origin.mkdir(parents=True)
        git(self.origin, "init", "-q", "-b", "main")
        self.now = int(time.time())

    def commit(self, hours: float, *args: str) -> None:
        when = f"{int(self.now - hours * self.HOUR)} +0000"
        dates = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        with unittest.mock.patch.dict(os.environ, dates):
            git(self.origin, *(args or ("commit", "-q", "--allow-empty", "-m", "x")))

    def fetched(self) -> tuple[Path, str, int]:
        head = git(self.origin, "rev-parse", "HEAD")
        git(self.dir, "clone", "-q", "--depth=2", self.origin.as_uri(), "consumer")
        steps = suite_steps()
        (step,) = (s for s in steps if s.get("id") == "scope_history")
        output = self.dir / "output"
        output.touch()
        done = subprocess.run(
            ["bash", "-c", step["run"]],
            cwd=self.dir, check=False, capture_output=True, text=True, timeout=60,
            env={
                **os.environ, "RUNNER_TEMP": str(self.dir), "TOKEN": "t",
                "REPOSITORY": "Quantum-L9/x", "REVISION": head,
                "GITHUB_OUTPUT": str(output), "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": f"url.{self.dir.as_uri()}/.insteadOf",
                "GIT_CONFIG_VALUE_0": "https://x-access-token:t@github.com/",
                # As in git(): it would still write while the folder is removed.
                "GIT_CONFIG_KEY_1": "maintenance.auto", "GIT_CONFIG_VALUE_1": "false",
            },
        )  # fmt: skip
        self.assertEqual(0, done.returncode, done.stderr)
        since = int(output.read_text().removeprefix("since="))
        return self.dir / "l9-scope-history", head, since

    def test_a_merge_of_an_old_branch_hides_no_merge_before_it(self) -> None:
        self.commit(70)
        git(self.origin, "checkout", "-q", "-b", "old")
        self.commit(60)
        git(self.origin, "checkout", "-q", "main")
        for hours in (50, 7, 6, 5):
            self.commit(hours)
        self.commit(4, "merge", "-q", "--no-ff", "-m", "merge", "old")
        for hours in (3, 2, 1, 0.5):
            self.commit(hours)
        history, head, since = self.fetched()
        self.assertEqual(8, len(shadow.merges(history, head, since)))
        found = shadow.replay(history, head, None, limit=-1, since=since)
        self.assertEqual(("known", 8), (found["status"], found["not_replayed"]))

    def test_the_fetch_grows_until_it_reaches_the_window(self) -> None:
        self.commit(50)
        for number in range(130):
            self.commit(30 - number / 10)
        history, head, since = self.fetched()
        self.assertEqual(130, len(shadow.merges(history, head, since)))

    def test_a_history_that_ends_inside_the_window_says_so(self) -> None:
        for hours in (50, 4, 3, 2, 1):
            self.commit(hours)
        short = self.dir / "short"
        git(self.dir, "clone", "-q", "--depth=3", self.origin.as_uri(), str(short))
        head = git(self.origin, "rev-parse", "HEAD")
        found = shadow.replay(short, head, None, limit=-1)
        self.assertEqual(("partial", 3), (found["status"], found["not_replayed"]))

    def test_a_quiet_window_fetches_nothing(self) -> None:
        self.commit(50)
        history, head, since = self.fetched()
        self.assertFalse(shadow._holds(history, head))
        found = shadow.night(history, self.dir / "consumer", head, since, None)
        self.assertEqual(("known", []), (found["status"], found["merges"]))


def suite_steps() -> list[dict[str, Any]]:
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    (steps,) = (
        job["steps"]
        for job in document["jobs"].values()
        if any(step.get("id") == "scope_shadow" for step in job["steps"])
    )
    return list(steps)


def merge(
    name: str, decision: str, *selected: str, seconds: float = 6.0
) -> dict[str, Any]:
    rule = {"decision": decision, "selected": list(selected), "cause": "unclear",
            "predicted_seconds": seconds}  # fmt: skip
    return {"revision": name, "rules": dict.fromkeys(shadow.RULES, rule)}


def night(
    run: int, failing: list[str] | None, *merges: dict[str, Any]
) -> dict[str, Any]:
    return {"schema": shadow.SCHEMA, "repository": "Quantum-L9/x", "run_id": str(run),
            "run_attempt": "1", "status": "known", "not_replayed": 0,
            "failing_files": failing, "merges": list(merges)}  # fmt: skip


class ReportTests(unittest.TestCase):
    def test_a_new_failure_is_judged_against_the_merges_in_between(self) -> None:
        cases = {
            "run": [merge("m", "run", "t.py"), merge("n", "nightly")],
            "nightly": [merge("m", "nightly"), merge("n", "untimed", "t.py")],
            "missed": [merge("m", "run", "other.py"), merge("n", "none")],
            "no_merge": [],
        }
        for expected, merges in cases.items():
            with self.subTest(expected):
                nights = [night(1, ["old.py"]), night(2, ["old.py", "t.py"], *merges)]
                found = shadow.summarize(nights, "relaxed")["new_failures"]
                self.assertEqual({expected: ["t.py"]}, found)

    def test_a_possible_miss_is_not_hidden_by_another_merge(self) -> None:
        scoped = merge("m", "run", "other.py")
        for name, merges in {
            "beside an unclear merge": [scoped, merge("n", "nightly")],
            "beside an unreadable one": [scoped, merge("n", "error")],
            "nothing was timed": [merge("m", "untimed", "other.py")],
        }.items():
            with self.subTest(name):
                nights = [night(1, []), night(2, ["t.py"], *merges)]
                found = shadow.summarize(nights, "relaxed")["new_failures"]
                self.assertEqual({"possible": ["t.py"]}, found)

    def test_merges_nobody_read_are_not_no_merge(self) -> None:
        for name, unread, merges, expected in (
            ("no history", {"status": "unknown"}, [], "unread"),
            ("past the time limit", {"not_replayed": 3}, [], "unread"),
            ("some past it", {"not_replayed": 3}, [merge("m", "none")], "possible"),
            ("part of it", {"status": "partial", "not_replayed": 1},
             [merge("m", "run", "t.py")], "run"),
        ):  # fmt: skip
            with self.subTest(name):
                nights = [night(1, []), {**night(2, ["t.py"], *merges), **unread}]
                found = shadow.summarize(nights, "relaxed")["new_failures"]
                self.assertEqual({expected: ["t.py"]}, found)

    def test_the_report_names_the_selectors_it_adds_together(self) -> None:
        nights = [
            {**night(n, []), "selector_sha256": s * 64} for n, s in ((1, "a"), (2, "b"))
        ]
        for records, said in ((nights[:1], False), (nights, True)):
            row = shadow.summarize(records, "relaxed")
            text = shadow.markdown({"relaxed": {"Quantum-L9/x": row}})
            self.assertEqual(said, "1 night(s) by bbbbbbbbbbbb" in text)

    def test_the_rule_no_consumer_may_use_is_marked(self) -> None:
        text = shadow.markdown({rule: {} for rule in shadow.RULES})
        self.assertIn("## Rule `relaxed`\n", text)
        self.assertRegex(
            text, "## Rule `relaxed_workflows` .*not allowed for a consumer"
        )

    def test_an_unreadable_selection_never_hides_a_miss_as_run(self) -> None:
        nights = [night(1, []), night(2, ["t.py"], merge("m", "error"))]
        found = shadow.summarize(nights, "relaxed")["new_failures"]
        self.assertEqual({"nightly": ["t.py"]}, found)

    def test_a_night_without_outcomes_keeps_its_merges_for_the_next(self) -> None:
        nights = [
            night(1, []),
            night(2, None, merge("m", "run", "t.py")),
            night(3, ["t.py"]),
        ]
        summary = shadow.summarize(nights, "relaxed")
        self.assertEqual({"run": ["t.py"]}, summary["new_failures"])
        self.assertEqual(1, summary["nights_without_outcomes"])

    def test_overlapping_nights_count_a_merge_once(self) -> None:
        shared = merge("m", "run", "t.py")
        nights = [night(1, [], shared), night(2, [], shared, merge("n", "none"))]
        summary = shadow.summarize(nights, "relaxed")
        self.assertEqual({"run": 1, "none": 1}, summary["decisions"])
        self.assertEqual(0.1, summary["total_minutes"])

    def test_the_report_reads_a_directory_and_keeps_the_last_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            for folder, document in {
                "a": night(1, [], merge("m", "error")),
                "b": {**night(1, [], merge("m", "none")), "run_attempt": "2"},
            }.items():
                path = Path(name, folder, shadow.RECORD_FILE)
                path.parent.mkdir()
                path.write_text(json.dumps(document), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, shadow.main(["report", name]))
            self.assertIn("| Quantum-L9/x | 1 | 0 | 1 | 0 | 0 | 0 |", out.getvalue())
            self.assertIn("- nothing", out.getvalue())
        with (
            tempfile.TemporaryDirectory() as name,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(1, shadow.report(argparse.Namespace(directory=name)))


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.steps = suite_steps()
        self.index = {
            step["id"]: number for number, step in enumerate(self.steps) if "id" in step
        }

    def test_the_token_is_gone_before_any_consumer_code_runs(self) -> None:
        self.assertLess(self.index["receipt_reuse"], self.index["scope_history"])
        self.assertLess(self.index["scope_history"], self.index["verify"])
        for step in self.steps[self.index["scope_shadow"] :]:
            self.assertIsNone(re.search(r"secrets\.|TOKEN", yaml.safe_dump(step)))

    def test_it_follows_the_verdict_and_cannot_change_it(self) -> None:
        names = [step.get("name") for step in self.steps]
        self.assertLess(
            names.index("Enforce the Analyze receipt"), self.index["scope_shadow"]
        )
        self.assertIn("|| echo", self.steps[self.index["scope_shadow"]]["run"])
        # The fetch comes before the suite, so it may neither fail nor hang the leg.
        self.assertRegex(
            self.steps[self.index["scope_history"]]["run"],
            "timeout [0-9]+ git .* fetch",
        )

    def test_the_step_passes_every_argument_the_tool_requires(self) -> None:
        script = self.steps[self.index["scope_shadow"]]["run"]
        passed = re.findall(r"--([a-z-]+) ", script)
        arguments = [part for name in passed for part in (f"--{name}", "1")]
        with unittest.mock.patch.object(shadow, "record", return_value=0) as called:
            self.assertEqual(0, shadow.main(["record", *arguments]))
        called.assert_called_once()


if __name__ == "__main__":
    unittest.main()

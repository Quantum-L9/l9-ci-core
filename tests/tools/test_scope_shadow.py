"""The scoped-test shadow: real git histories, Core's real selector, no network."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import scope_shadow as shadow  # noqa: E402

WORKFLOW = ROOT / ".github" / "workflows" / "nightly-full-suite.yml"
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
        self, *, history: Path | None = None, since: int = 0, seconds: float = 100.0
    ) -> dict[str, Any]:
        durations = self.dir / "durations.json"
        phases = [
            {"phase": "validate", "seconds": 9},
            {"phase": "test", "seconds": seconds},
        ]
        durations.write_text(json.dumps({"phases": phases}), encoding="utf-8")
        receipt = self.dir / "receipt"
        receipt.mkdir(exist_ok=True)
        session = {
            "role": "session",
            "rootdir": str(self.consumer),
            "outcomes": {"failed": ["tests/test_b.py::test_b"], "errored": []},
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
            "--run-id", "7", "--attempt", "1", "--output", str(output),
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

    def test_no_recorded_outcome_is_unknown_not_a_green_night(self) -> None:
        self.assertIsNone(shadow.failing_files(self.dir / "absent", self.consumer))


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
            "nightly": [merge("m", "run", "other.py"), merge("n", "nightly")],
            "missed": [merge("m", "run", "other.py"), merge("n", "none")],
            "no_merge": [],
        }
        for expected, merges in cases.items():
            with self.subTest(expected):
                nights = [night(1, ["old.py"]), night(2, ["old.py", "t.py"], *merges)]
                found = shadow.summarize(nights, "relaxed")["new_failures"]
                self.assertEqual({expected: ["t.py"]}, found)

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
            self.assertIn("| Quantum-L9/x | 1 | 0 | 1 | 0 | 0 |", out.getvalue())
            self.assertIn("- nothing", out.getvalue())
        with (
            tempfile.TemporaryDirectory() as name,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(1, shadow.report(argparse.Namespace(directory=name)))


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        jobs = [
            job["steps"]
            for job in document["jobs"].values()
            if any(step.get("id") == "scope_shadow" for step in job["steps"])
        ]
        (self.steps,) = jobs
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
        self.assertIn("|| echo", self.steps[self.index["scope_history"]]["run"])

    def test_the_step_passes_every_argument_the_tool_requires(self) -> None:
        script = self.steps[self.index["scope_shadow"]]["run"]
        passed = re.findall(r"--([a-z-]+) ", script)
        arguments = [part for name in passed for part in (f"--{name}", "1")]
        with unittest.mock.patch.object(shadow, "record", return_value=0) as called:
            self.assertEqual(0, shadow.main(["record", *arguments]))
        called.assert_called_once()


if __name__ == "__main__":
    unittest.main()

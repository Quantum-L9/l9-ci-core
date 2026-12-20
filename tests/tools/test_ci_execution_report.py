"""CI-SELECTIVE-REUSE L0: the CI execution baseline report."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "ci_execution_report.py"


def _load_tool() -> Any:
    spec = importlib.util.spec_from_file_location("l9_ci_execution_report", TOOL)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


report = _load_tool()

REPOSITORY = "Quantum-L9/example"


def stamp(minute: int) -> str:
    return f"2026-12-20T10:{minute:02d}:00Z"


def step(name: str, start: int, end: int, conclusion: str = "success") -> dict:
    return {
        "name": name,
        "conclusion": conclusion,
        "started_at": stamp(start),
        "completed_at": stamp(end),
    }


def job(name: str, start: int, end: int, steps: list, conclusion: str = "success"):
    return {
        "name": name,
        "conclusion": conclusion,
        "started_at": stamp(start),
        "completed_at": stamp(end),
        "steps": steps,
    }


def run(
    run_id: int,
    name: str,
    head: str,
    *,
    event: str = "pull_request",
    conclusion: str = "success",
    attempt: int = 1,
    pull: int | None = 7,
    end: int = 30,
) -> dict:
    return {
        "id": run_id,
        "name": name,
        "event": event,
        "conclusion": conclusion,
        "run_attempt": attempt,
        "head_sha": head,
        "run_started_at": stamp(0),
        "updated_at": stamp(end),
        "pull_requests": [] if pull is None else [{"number": pull}],
    }


CORE = "Organization CI (Core)"
LOCAL = "L9 Lint and Test"
VERIFY = "Run repository verification contract"
# A fixture job name. The required check's own name is written once, in
# .l9/org-runtime-contract.yaml (tests/workflows/test_required_check_name.py).
ANALYZE = "Central analysis"


class SummarizeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runs = [
            run(1, CORE, "aaa"),
            run(2, LOCAL, "aaa", end=22),
            run(3, CORE, "bbb", conclusion="failure"),
            run(4, CORE, "ccc", attempt=2, pull=8),
            run(5, CORE, "ddd", event="merge_group", pull=None),
        ]
        self.jobs = {
            (1, 1): [job(ANALYZE, 0, 26, [step(VERIFY, 1, 25)])],
            (2, 1): [
                job("Lint and Type Check", 0, 1, [step("ruff check", 0, 1)]),
                job("Test Suite", 0, 22, [step("make test-fast", 2, 21)]),
            ],
            (3, 1): [
                job("Scanners (central Core)", 0, 2, [step("gitleaks", 0, 1)]),
                job(
                    ANALYZE,
                    0,
                    20,
                    [step(VERIFY, 1, 19, "failure")],
                    "failure",
                ),
            ],
            (4, 2): [job(ANALYZE, 0, 5, [step(VERIFY, 1, 4)])],
            (5, 1): [job(ANALYZE, 0, 30, [step(VERIFY, 1, 29)])],
        }
        self.result = report.summarize(REPOSITORY, self.runs, self.jobs)

    def test_totals(self) -> None:
        self.assertEqual(5, self.result["runs"])
        self.assertEqual(26 + 1 + 22 + 2 + 20 + 5 + 30, self.result["job_minutes"])

    def test_workflows_are_grouped_by_event_and_sorted_by_cost(self) -> None:
        first = self.result["workflows"][0]
        self.assertEqual((CORE, "pull_request"), (first["workflow"], first["event"]))
        self.assertEqual(3, first["runs"])
        self.assertEqual({"failure": 1, "success": 2}, first["conclusions"])
        self.assertEqual(30, first["median_wall_minutes"])
        events = {(row["workflow"], row["event"]) for row in self.result["workflows"]}
        self.assertIn((CORE, "merge_group"), events)

    def test_a_failed_run_is_charged_to_its_first_failing_job_and_step(self) -> None:
        failed = self.result["failed"]
        self.assertEqual(1, failed["runs"])
        self.assertEqual(22, failed["job_minutes"])
        self.assertEqual(
            [
                {
                    "workflow": CORE,
                    "job": ANALYZE,
                    "step": VERIFY,
                    "runs": 1,
                    "job_minutes": 22,
                }
            ],
            failed["by_first_failure"],
        )

    def test_a_second_attempt_is_a_reattempt(self) -> None:
        self.assertEqual(1, self.result["reattempts"])

    def test_revisions_count_distinct_heads_per_pull_request(self) -> None:
        self.assertEqual(
            {"pull_requests": 2, "heads": 3, "median_heads": 1.5, "max_heads": 2},
            self.result["revisions"],
        )

    def test_tests_run_twice_on_one_head_are_repeated(self) -> None:
        repeated = self.result["repeated_tests"]
        self.assertEqual(3, repeated["pull_request_heads"])
        self.assertEqual(1, repeated["heads_with_repeats"])
        # Core's step took 24 minutes, the local one 19: the shorter repeats.
        self.assertEqual(19, repeated["repeated_step_minutes"])
        self.assertEqual(1, repeated["combinations"][0]["heads"])
        self.assertIn("make test-fast", repeated["combinations"][0]["steps"])
        self.assertIn(VERIFY, repeated["combinations"][0]["steps"])

    def test_a_skipped_test_step_is_not_an_execution(self) -> None:
        jobs = dict(self.jobs)
        jobs[(2, 1)] = [
            job("Test Suite", 0, 1, [step("make test-fast", 0, 0, "skipped")])
        ]
        result = report.summarize(REPOSITORY, self.runs, jobs)
        self.assertEqual(0, result["repeated_tests"]["heads_with_repeats"])

    def test_a_merge_group_is_not_a_pull_request_head(self) -> None:
        self.assertNotIn("ddd", str(self.result["repeated_tests"]))


SINCE = datetime(2026, 12, 6, tzinfo=UTC)
UNTIL = datetime(2026, 12, 20, tzinfo=UTC)


class CollectTests(unittest.TestCase):
    def test_runs_are_paged_and_jobs_read_per_attempt(self) -> None:
        calls: list[str] = []
        first = [run(index, CORE, f"h{index}") for index in range(report.PER_PAGE)]

        def transport(path: str) -> Any:
            calls.append(path)
            if "/attempts/" in path:
                return {"jobs": [job("Analyze", 0, 1, [])]}
            batch = first if "&page=1" in path else [run(999, CORE, "last")]
            return {"workflow_runs": batch, "total_count": report.PER_PAGE + 1}

        result = report.collect(transport, REPOSITORY, SINCE, UNTIL)
        self.assertEqual(report.PER_PAGE + 1, result["runs"])
        self.assertEqual(0, result["runs_with_unread_jobs"])
        self.assertIn("created=2026-12-06T00:00:00Z..2026-12-20T00:00:00Z", calls[0])
        self.assertTrue(any("/runs/0/attempts/1/jobs" in path for path in calls))

    def test_a_range_over_the_listing_limit_is_halved_not_cut_short(self) -> None:
        spans: list[str] = []

        def transport(path: str) -> Any:
            span = path.split("created=")[1].split("&")[0]
            if span not in spans:
                spans.append(span)
            whole = span == "2026-12-06T00:00:00Z..2026-12-20T00:00:00Z"
            if whole:
                return {"workflow_runs": [], "total_count": report.LISTING_LIMIT + 1}
            early = span.startswith("2026-12-06")
            return {
                "workflow_runs": [run(1 if early else 2, CORE, "aaa")],
                "total_count": 1,
            }

        runs = report.window_runs(transport, REPOSITORY, SINCE, UNTIL)
        self.assertEqual([1, 2], sorted(item["id"] for item in runs))
        self.assertEqual(
            [
                "2026-12-06T00:00:00Z..2026-12-20T00:00:00Z",
                "2026-12-06T00:00:00Z..2026-12-13T00:00:00Z",
                "2026-12-13T00:00:01Z..2026-12-20T00:00:00Z",
            ],
            spans,
        )

    def test_unreadable_jobs_are_counted_not_guessed(self) -> None:
        def transport(path: str) -> Any:
            if "/attempts/" in path:
                raise report.ReportError("boom")
            return {"workflow_runs": [run(1, CORE, "aaa")], "total_count": 1}

        result = report.collect(transport, REPOSITORY, SINCE, UNTIL)
        self.assertEqual(1, result["runs_with_unread_jobs"])
        self.assertEqual(0, result["job_minutes"])

    def test_a_listing_without_runs_is_an_error(self) -> None:
        with self.assertRaises(report.ReportError):
            report.window_runs(lambda _: {}, REPOSITORY, SINCE, UNTIL)

    def test_a_run_without_a_pull_request_is_keyed_by_its_branch(self) -> None:
        runs = [
            dict(run(1, CORE, "aaa", pull=None), head_branch="feature"),
            dict(run(2, CORE, "bbb", pull=None), head_branch="feature"),
        ]
        result = report.summarize(REPOSITORY, runs, {})
        self.assertEqual(1, result["revisions"]["pull_requests"])
        self.assertEqual(2, result["revisions"]["max_heads"])


class TestStepTests(unittest.TestCase):
    def test_test_steps_are_recognized(self) -> None:
        for name in (VERIFY, "make test-fast", "Run pytest", "Vitest", "Unit tests"):
            with self.subTest(name=name):
                self.assertIsNotNone(report.TEST_STEP.search(name))

    def test_other_steps_are_not(self) -> None:
        for name in ("ruff check", "Checkout", "Install uv", "gitleaks"):
            with self.subTest(name=name):
                self.assertIsNone(report.TEST_STEP.search(name))


if __name__ == "__main__":
    unittest.main()

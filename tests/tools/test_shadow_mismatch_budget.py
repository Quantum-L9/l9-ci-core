"""The shadow mismatch counter's scan budget and evidence-first checkpoints.

PR #466 lane findings (CI queue convergence audit):

* F-466-2: ``run`` posted a count-only checkpoint (which folds runs out of the
  per-run list) before the full report, and ``main`` wrote the job-summary run
  table only after both posts. A failed full-report post therefore left the
  folded runs' url and reasons in neither the issue nor the job summary, and
  the next scan never re-read them.
* F-466-3: one scan had no bound. The first scan after a v1 snapshot re-reads
  every org-ci run since ``BACK_READ_SINCE`` before its first checkpoint, more
  than the job's 30-minute timeout allows, so every scan was cancelled.

Helpers (recorded runs, jobs, logs, the fake GitHub) come from
``tests/tools/test_shadow_mismatch.py``.
"""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from tests.tools import test_shadow_mismatch as base

counter = base.counter
REPO = base.REPO
OTHER = "Quantum-L9/l9-ci-debt-lsp"
SINCE = "2026-08-01T00:00:00Z"
MISMATCH = {
    "verification": "2026-12-05T06:00:00Z repository verification: "
    "FAIL (command; required; v2)"
}
MISMATCH_REASON = "mismatch: repository verification FAIL (lean skips it)"


class DatedGitHub(base.FakeGitHub):
    """The fake GitHub, but the run listing honours ``created>=`` and the
    runs are per repository, as the real API does."""

    def __init__(
        self, runs: dict[str, list[dict[str, Any]]], jobs: list[dict[str, Any]]
    ) -> None:
        super().__init__([], jobs)
        self.by_repository = runs
        self.read_runs: list[int] = []

    def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        if method == "GET" and "/actions/runs?" in path:
            self.calls.append((method, path))
            repository = path.split("/actions/")[0].removeprefix("/repos/")
            query = urllib.parse.parse_qs(path.split("?", 1)[1])
            since = query["created"][0].removeprefix(">=")
            page = int(query.get("page", ["1"])[0])
            per_page = int(query.get("per_page", ["100"])[0])
            batch = [
                r
                for r in self.by_repository.get(repository, [])
                if r["event"] == query["event"][0] and r["created_at"] >= since
            ]
            start = (page - 1) * per_page
            return 200, {"workflow_runs": batch[start : start + per_page]}
        if method == "GET" and path.endswith("/jobs?per_page=100"):
            self.read_runs.append(int(path.split("/runs/")[1].split("/")[0]))
        return super().__call__(method, path, body)


def backlog(repository: str, count: int, first: int) -> list[dict[str, Any]]:
    """``count`` runs spread from 2026-12-02 to 2026-12-08, ids in time order."""
    start = datetime(2026, 12, 2, 1, 0, tzinfo=timezone.utc)
    step = timedelta(days=6) / count
    runs = []
    for n in range(count):
        run = base.listed_run(
            base.recorded_run(),
            first + n,
            (start + step * n).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        run["html_url"] = f"https://github.com/{repository}/actions/runs/{first + n}"
        runs.append(run)
    return runs


def scan_time(n: int) -> str:
    """The n-th scheduled scan after the backlog, six hours apart."""
    start = datetime(2026, 12, 9, 0, 41, tzinfo=timezone.utc)
    return (start + timedelta(hours=6 * n)).strftime("%Y-%m-%dT%H:%M:%SZ")


class ScanBudgetTests(unittest.TestCase):
    """F-466-3: a backlog completes in bounded slices, nothing dropped or re-read."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.logs = base.shadow_logs(**MISMATCH)

    def scan(
        self, github: DatedGitHub, n: int, repositories: list[str], **budget: Any
    ) -> dict[str, Any]:
        return counter.run(
            counter.read_only(github),
            lambda repository, job: self.logs[job],
            repositories,
            SINCE,
            "bot",
            scan_time(n),
            "U",
            write=github,
            **budget,
        )

    def test_the_budget_is_well_inside_the_job_timeout(self) -> None:
        self.assertLessEqual(counter.SCAN_SECONDS_BUDGET, 15 * 60)
        self.assertGreater(counter.SCAN_RUN_BUDGET, 0)
        self.assertLess(counter.CHECKPOINT_EVERY, counter.SCAN_RUN_BUDGET)

    def test_a_backlog_is_read_in_bounded_slices_once_each(self) -> None:
        runs = {
            REPO: backlog(REPO, 25, 46_000_000_000),
            OTHER: backlog(OTHER, 7, 47_000_000_000),
        }
        github = DatedGitHub(runs, base.recorded_jobs())
        results = []
        for n in range(10):
            result = self.scan(
                github, n, [REPO, OTHER], run_budget=10, checkpoint_every=4
            )
            results.append(result)
            self.assertLessEqual(
                result["read"], 10, "one scan reads at most the budget"
            )
            if result["complete"]:
                break
        self.assertTrue(results[-1]["complete"], "the backlog finishes")
        self.assertEqual(4, len(results), "32 runs in slices of 10")
        self.assertFalse(results[0]["complete"])
        every = sorted(r["id"] for repo in runs.values() for r in repo)
        self.assertEqual(every, sorted(github.read_runs), "each run read exactly once")
        self.assertEqual(32, results[-1]["runs"])
        counts = results[-1]["counts"]
        self.assertEqual(25, counts[REPO]["mismatch"])
        self.assertEqual(7, counts[OTHER]["mismatch"])
        # A replay of the same state reads nothing and counts nothing twice.
        github.read_runs.clear()
        again = self.scan(github, 11, [REPO, OTHER], run_budget=10)
        self.assertEqual([], github.read_runs)
        self.assertEqual(counts, again["counts"])
        self.assertTrue(again["complete"])

    def test_a_partial_scan_point_relists_every_unread_run(self) -> None:
        runs = {REPO: backlog(REPO, 12, 46_000_000_000)}
        github = DatedGitHub(runs, base.recorded_jobs())
        result = self.scan(github, 0, [REPO], run_budget=5)
        self.assertFalse(result["complete"])
        snapshot = counter.snapshot_of(github.issues[0]["body"])
        self.assertEqual(result["scan_point"], snapshot["scanned"])
        floor = (counter._utc(snapshot["scanned"]) - counter.OVERLAP).strftime(
            counter.UTC_FORMAT
        )
        unread = [r for r in runs[REPO] if r["id"] not in github.read_runs]
        self.assertEqual(7, len(unread))
        for run in unread:
            self.assertGreaterEqual(run["created_at"], floor, run["id"])
        body = github.issues[0]["body"]
        self.assertIn("Partial scan", body, "the body says the scan is partial")

    def test_the_scan_point_advances_while_a_first_repository_is_backlogged(
        self,
    ) -> None:
        # Issue #421 (2026-12-11): the scan spent its whole budget on the first
        # repository's backlog, never listed the second, and so posted its
        # starting scan point again on every partial scan; the snapshot could
        # never become fresh (pr_class_promotion ``evidence_fresh``).
        runs = {
            REPO: backlog(REPO, 30, 46_000_000_000),
            OTHER: backlog(OTHER, 10, 47_000_000_000),
        }
        github = DatedGitHub(runs, base.recorded_jobs())
        points = []
        for n in range(3):
            result = self.scan(github, n, [REPO, OTHER], run_budget=10)
            self.assertFalse(result["complete"])
            snapshot = counter.snapshot_of(github.issues[0]["body"])
            self.assertEqual(result["scan_point"], snapshot["scanned"])
            points.append(result["scan_point"])
            header = [
                line
                for line in github.issues[0]["body"].splitlines()
                if line.startswith("- Scanned: ")
            ]
            self.assertEqual(1, len(header))
            self.assertTrue(
                header[0].startswith(f"- Scanned: {result['scan_point']} "),
                f"the header claims a scan point the scan did not reach: {header}",
            )
        self.assertEqual(sorted(set(points)), points, "the scan point advances")
        self.assertEqual(30, len(github.read_runs), "each run read once")
        self.assertEqual(len(set(github.read_runs)), len(github.read_runs))
        other = {r["id"] for r in runs[OTHER]}
        self.assertTrue(
            other & set(github.read_runs),
            "the second repository is read while the first is backlogged",
        )
        # Nothing is dropped: the backlog still finishes, every run counted.
        for n in range(3, 10):
            result = self.scan(github, n, [REPO, OTHER], run_budget=10)
            if result["complete"]:
                break
        self.assertTrue(result["complete"])
        self.assertEqual(40, len(set(github.read_runs)))
        self.assertEqual(40, len(github.read_runs))
        self.assertEqual(30, result["counts"][REPO]["mismatch"])
        self.assertEqual(10, result["counts"][OTHER]["mismatch"])

    def test_the_time_budget_stops_reading(self) -> None:
        runs = {REPO: backlog(REPO, 20, 46_000_000_000)}
        github = DatedGitHub(runs, base.recorded_jobs())
        ticks = iter(range(10_000))
        result = self.scan(
            github,
            0,
            [REPO],
            clock=lambda: float(next(ticks)),
            seconds_budget=6,
        )
        self.assertFalse(result["complete"])
        self.assertLess(result["read"], 20)
        self.assertGreater(result["read"], 0)

    def test_a_cancelled_scan_keeps_what_it_checkpointed(self) -> None:
        runs = {REPO: backlog(REPO, 12, 46_000_000_000)}
        github = DatedGitHub(runs, base.recorded_jobs())
        summary: list[str] = []
        logs = self.logs
        jobs_per_run = len(base.recorded_jobs())
        reads = {"n": 0}

        class Cancelled(Exception):
            pass

        def read_log(repository: str, job: int) -> str | None:
            reads["n"] += 1
            if reads["n"] > 7 * jobs_per_run:
                raise Cancelled  # the job is cancelled while reading run 8
            return logs[job]

        with self.assertRaises(Cancelled):
            counter.run(
                counter.read_only(github),
                read_log,
                [REPO],
                SINCE,
                "bot",
                scan_time(0),
                "U",
                write=github,
                evidence=summary.append,
                checkpoint_every=3,
            )
        snapshot = counter.snapshot_of(github.issues[0]["body"])
        recorded = [r["run"] for r in snapshot["runs"]] + [
            pair[0] for a in snapshot["folded"].values() for pair in a["recent"]
        ]
        through = max([a["through"] for a in snapshot["folded"].values()] or [0])
        checkpointed = [r["id"] for r in runs[REPO][:6]]
        for run_id in checkpointed:
            self.assertTrue(run_id in recorded or run_id <= through, run_id)
            self.assertIn(f"/runs/{run_id})", "\n".join(summary), "evidence first")
        github.read_runs.clear()
        result = self.scan(github, 1, [REPO])
        self.assertTrue(result["complete"])
        self.assertEqual(
            [r["id"] for r in runs[REPO][6:]],
            sorted(github.read_runs),
            "only the runs after the last checkpoint are read again",
        )
        self.assertEqual(12, result["counts"][REPO]["mismatch"])


class EvidenceFirstTests(unittest.TestCase):
    """F-466-2: the run table is durable before the issue folds any run."""

    NOW = "2026-12-09T12:00:00Z"

    def window(self) -> list[dict[str, Any]]:
        """More than 400 runs: an old one that folds at once, then a day of
        every verdict that overflows one issue body."""
        old = base.retained_record(46_100_000_001, "2026-12-05T06:00:00Z", "mismatch")
        old["reasons"] = ["mismatch: F-466-2 folded run"]
        count = 3 * (
            counter.ISSUE_BODY_LIMIT // base.current_per_run_encoding_size() + 1
        )
        end = datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)
        verdicts = ("clean", "unknown", "not_docs", "mismatch", "clean", "fallback")
        day = [
            base.retained_record(
                46_200_000_000 + n,
                (end - timedelta(seconds=(86400 // count) * (count - n))).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                verdicts[n % len(verdicts)],
                pr=[n // 3],
            )
            for n in range(count)
        ]
        return [old, *day]

    def issue(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        return base.snapshot_issue(
            {
                "schema": counter.SNAPSHOT_SCHEMA,
                "scanned": "2026-12-08T12:00:00Z",
                "runs": records,
                "folded": {},
            }
        )

    def test_a_failed_full_report_post_keeps_every_run_in_the_job_summary(
        self,
    ) -> None:
        records = self.window()
        self.assertGreater(len(records), 400)
        write = base.FullReportFailWrite(self.issue(records))
        reader = base.FakeGitHub([], [])

        def transport(token: str, prefix: str) -> Any:
            return write if "issues" in prefix else reader

        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp, "summary.md")
            with (
                mock.patch.dict(
                    "os.environ",
                    {
                        "L9_SHADOW_READ_TOKEN": "r",
                        "L9_SHADOW_WRITE_TOKEN": "w",
                        "GITHUB_STEP_SUMMARY": str(summary),
                    },
                    clear=True,
                ),
                mock.patch.object(
                    counter.nightly_apply, "http_transport", side_effect=transport
                ),
                mock.patch.object(counter, "shadow_repositories", return_value=[REPO]),
                mock.patch.object(counter, "datetime", wraps=counter.datetime) as clock,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                clock.now.return_value = datetime(
                    2026, 12, 9, 12, 0, tzinfo=timezone.utc
                )
                self.assertEqual(1, counter.main(["run", "--creator", "bot"]))
            written = summary.read_text(encoding="utf-8") if summary.exists() else ""
        body = write.issues[0]["body"]
        self.assertNotIn("- Scanned: ", body, "the full-report post failed")
        self.assertIn("job summary", body, "the checkpoint names the durable place")
        snapshot = counter.snapshot_of(body)
        self.assertNotIn(46_100_000_001, [r["run"] for r in snapshot["runs"]])
        for record in records:
            self.assertIn(record["url"], written, record["run"])
            for reason in record["reasons"]:
                self.assertIn(reason, written, record["run"])

    def test_no_snapshot_is_posted_when_the_evidence_cannot_be_written(self) -> None:
        records = self.window()
        github = base.FakeGitHub([], [])
        github.issues = [self.issue(records)]
        before = github.issues[0]["body"]

        def refuse(text: str) -> None:
            raise counter.CounterError("summary unwritable")

        with self.assertRaises(counter.CounterError):
            counter.run(
                counter.read_only(github),
                lambda repository, job: None,
                [REPO],
                SINCE,
                "bot",
                self.NOW,
                "U",
                write=github,
                evidence=refuse,
            )
        self.assertEqual(before, github.issues[0]["body"])
        self.assertNotIn("PATCH", [method for method, _path in github.calls])

    def test_the_evidence_is_written_before_the_first_post(self) -> None:
        github = base.FakeGitHub([], [])
        github.issues = [self.issue(self.window())]
        order: list[str] = []
        real = github.__call__

        def write(method: str, path: str, body: Any) -> tuple[int, Any]:
            if method != "GET":
                order.append(method)
            return real(method, path, body)

        counter.run(
            counter.read_only(github),
            lambda repository, job: None,
            [REPO],
            SINCE,
            "bot",
            self.NOW,
            "U",
            write=write,
            evidence=lambda text: order.append("evidence"),
        )
        self.assertEqual(["evidence", "PATCH", "PATCH"], order)


if __name__ == "__main__":
    unittest.main()

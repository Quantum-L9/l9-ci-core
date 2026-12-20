#!/usr/bin/env python3
"""What CI executed, what it cost and what it repeated (CI-SELECTIVE-REUSE L0).

A read-only baseline. For each repository and a window of days it reads the
completed GitHub Actions runs and their jobs, and reports:

``workflows``
    Per workflow and event: runs, conclusions, median wall-clock minutes,
    total job minutes.
``failed``
    Job minutes spent in runs that ended in failure, by the first failing job
    and step. This is the work a whole-run verdict discards.
``reattempts``
    Runs with ``run_attempt`` above 1: a re-run of the same commit.
``revisions``
    Pull requests by number of distinct head commits. A later head re-executes
    whatever no evidence carries over.
``repeated_tests``
    Pull-request heads on which more than one step ran the repository's tests
    (:data:`TEST_STEP`), with the minutes of every such step beyond the
    longest. Central and repository-local workflows that both run the suite on
    one head show up here.

It measures executions, not their cause: it does not say which repeated run was
avoidable. Nothing is written to GitHub.

    L9_REPORT_READ_TOKEN=<actions: read> \\
        python3 tools/ci_execution_report.py --repository Quantum-L9/Cursor-Governance \\
            [--days 14] > report.json

``--gh`` reads through the ``gh api`` command instead of a token.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

SCHEMA = "l9.core-ci-execution-report/v1"
API = "https://api.github.com"
PER_PAGE = 100
#: A run's jobs are read at most this many pages deep.
MAX_PAGES = 100
#: A step that runs a repository's tests. Core's verification contract runs the
#: consumer's make phases; a repository-local workflow names its own step.
TEST_STEP = re.compile(
    r"repository verification contract|\bmake test\b|test-fast|\bpytest\b|"
    r"\bunit ?tests?\b|\bvitest\b|\btest suite\b|\brun tests\b",
    re.IGNORECASE,
)

Transport = Callable[[str], Any]


class ReportError(Exception):
    """The report cannot be produced from what GitHub returned."""


def _stamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _minutes(start: object, end: object) -> float | None:
    """Minutes from ``start`` to ``end``; ``None`` when either is unreadable."""

    first, last = _stamp(start), _stamp(end)
    if first is None or last is None or last < first:
        return None
    return (last - first).total_seconds() / 60


def token_transport(token: str) -> Transport:
    def get(path: str) -> Any:
        request = urllib.request.Request(  # noqa: S310 - fixed https origin
            API + path,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as error:
            raise ReportError(f"GET {path}: {error}") from error

    return get


def gh_transport() -> Transport:
    def get(path: str) -> Any:
        try:
            completed = subprocess.run(
                ["gh", "api", "--method", "GET", path],
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ReportError(f"gh api {path}: {error}") from error
        if completed.returncode != 0:
            detail = (completed.stderr.strip().splitlines() or ["no output"])[-1]
            raise ReportError(f"gh api {path}: {detail}")
        try:
            return json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise ReportError(f"gh api {path}: {error}") from error

    return get


#: GitHub lists at most this many runs for one query, whatever the paging.
LISTING_LIMIT = 1000
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _listing_page(
    transport: Transport, repository: str, span: str, page: int
) -> tuple[list[Any], int]:
    """One page of a range's completed runs, and the range's total."""

    document = transport(
        f"/repos/{repository}/actions/runs?status=completed"
        f"&created={span}&per_page={PER_PAGE}&page={page}"
    )
    batch = document.get("workflow_runs") if isinstance(document, dict) else None
    total = document.get("total_count") if isinstance(document, dict) else None
    if not isinstance(batch, list) or not isinstance(total, int):
        raise ReportError(f"{repository}: the runs listing is unreadable")
    return batch, total


def _halved_runs(
    transport: Transport, repository: str, since: datetime, until: datetime
) -> list[dict[str, Any]]:
    if until - since <= timedelta(seconds=1):
        raise ReportError(f"{repository}: more than {LISTING_LIMIT} runs in one second")
    middle = (since + (until - since) / 2).replace(microsecond=0)
    return _range_runs(transport, repository, since, middle) + _range_runs(
        transport, repository, middle + timedelta(seconds=1), until
    )


def _range_runs(
    transport: Transport, repository: str, since: datetime, until: datetime
) -> list[dict[str, Any]]:
    """Every completed run created in ``[since, until]``.

    A range holding more runs than GitHub lists is halved until each half
    fits, so a busy window is read whole and never silently cut short.
    """

    span = f"{since.strftime(_STAMP)}..{until.strftime(_STAMP)}"
    runs: list[dict[str, Any]] = []
    for page in range(1, LISTING_LIMIT // PER_PAGE + 1):
        batch, total = _listing_page(transport, repository, span, page)
        if total > LISTING_LIMIT:
            return _halved_runs(transport, repository, since, until)
        runs.extend(run for run in batch if isinstance(run, dict))
        if len(runs) >= total or len(batch) < PER_PAGE:
            break
    return runs


def window_runs(
    transport: Transport,
    repository: str,
    since: datetime,
    until: datetime | None = None,
) -> list[dict[str, Any]]:
    """Every completed run created from ``since`` on, each exactly once."""

    end = until or datetime.now(UTC)
    seen: dict[int, dict[str, Any]] = {}
    for run in _range_runs(
        transport, repository, since.replace(microsecond=0), end.replace(microsecond=0)
    ):
        run_id = run.get("id")
        if isinstance(run_id, int):
            seen.setdefault(run_id, run)
    return list(seen.values())


def run_jobs(
    transport: Transport, repository: str, run_id: int, attempt: int
) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        document = transport(
            f"/repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs"
            f"?per_page={PER_PAGE}&page={page}"
        )
        batch = document.get("jobs") if isinstance(document, dict) else None
        if not isinstance(batch, list):
            raise ReportError(
                f"{repository} run {run_id}: the jobs listing has no jobs"
            )
        jobs.extend(job for job in batch if isinstance(job, dict))
        if len(batch) < PER_PAGE:
            break
    return jobs


def _steps(job: Mapping[str, Any]) -> list[Any]:
    steps = job.get("steps")
    return steps if isinstance(steps, list) else []


def _job_minutes(job: Mapping[str, Any]) -> float:
    return _minutes(job.get("started_at"), job.get("completed_at")) or 0.0


def _first_failure(jobs: Iterable[Mapping[str, Any]]) -> tuple[str, str]:
    """``(job, step)`` of the first failed job, by start time."""

    failed = sorted(
        (job for job in jobs if job.get("conclusion") == "failure"),
        key=lambda job: str(job.get("started_at") or ""),
    )
    if not failed:
        return ("(no failed job)", "")
    job = failed[0]
    steps = _steps(job)
    step = next(
        (
            str(item.get("name"))
            for item in steps
            if isinstance(item, dict) and item.get("conclusion") == "failure"
        ),
        "",
    )
    return (str(job.get("name")), step)


def _test_steps(jobs: Iterable[Mapping[str, Any]]) -> list[tuple[str, float]]:
    """``(job / step, minutes)`` of every executed step that runs tests."""

    found: list[tuple[str, float]] = []
    for job in jobs:
        steps = _steps(job)
        for step in steps:
            if not isinstance(step, dict) or step.get("conclusion") == "skipped":
                continue
            name = str(step.get("name") or "")
            minutes = _minutes(step.get("started_at"), step.get("completed_at"))
            if minutes is not None and TEST_STEP.search(name):
                found.append((f"{job.get('name')} / {name}", minutes))
    return found


def _pull_key(run: Mapping[str, Any]) -> str | None:
    """What identifies the run's pull request: its number, else its branch.

    GitHub leaves ``pull_requests`` empty for many pull-request runs (a fork, a
    closed pull request), and the head branch then stands for it.
    """

    pulls = run.get("pull_requests")
    if isinstance(pulls, list) and pulls and isinstance(pulls[0], dict):
        number = pulls[0].get("number")
        if isinstance(number, int):
            return f"#{number}"
    branch = run.get("head_branch")
    return f"branch:{branch}" if isinstance(branch, str) and branch else None


class _Tally:
    """What the runs of one repository add up to."""

    def __init__(self) -> None:
        self.workflows: dict[tuple[str, str], dict[str, Any]] = {}
        self.failed: Counter[tuple[str, str, str]] = Counter()
        self.failed_minutes: defaultdict[tuple[str, str, str], float] = defaultdict(
            float
        )
        self.heads: defaultdict[str, set[str]] = defaultdict(set)
        self.tests_on_head: defaultdict[str, list[tuple[str, float]]] = defaultdict(
            list
        )
        self.reattempts = 0
        self.total_minutes = 0.0

    def add(
        self, run: Mapping[str, Any], attempt: int, jobs: Sequence[Mapping[str, Any]]
    ) -> None:
        minutes = sum(_job_minutes(job) for job in jobs)
        self.total_minutes += minutes
        name, event = str(run.get("name")), str(run.get("event"))
        entry = self.workflows.setdefault(
            (name, event),
            {"runs": 0, "conclusions": Counter(), "wall": [], "job_minutes": 0.0},
        )
        entry["runs"] += 1
        entry["conclusions"][str(run.get("conclusion"))] += 1
        entry["job_minutes"] += minutes
        wall = _minutes(run.get("run_started_at"), run.get("updated_at"))
        if wall is not None:
            entry["wall"].append(wall)
        if attempt > 1:
            self.reattempts += 1
        if run.get("conclusion") == "failure":
            key = (name, *_first_failure(jobs))
            self.failed[key] += 1
            self.failed_minutes[key] += minutes
        if event == "pull_request":
            self._add_head(run, name, jobs)

    def _add_head(
        self, run: Mapping[str, Any], name: str, jobs: Sequence[Mapping[str, Any]]
    ) -> None:
        head = run.get("head_sha")
        if not isinstance(head, str):
            return
        pull = _pull_key(run)
        if pull is not None:
            self.heads[pull].add(head)
        self.tests_on_head[head].extend(
            (f"{name} / {label}", spent) for label, spent in _test_steps(jobs)
        )


def summarize(
    repository: str,
    runs: Sequence[Mapping[str, Any]],
    jobs_of: Mapping[tuple[int, int], Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """The report of one repository from its runs and their jobs."""

    tally = _Tally()
    for run in runs:
        run_id, attempt = run.get("id"), run.get("run_attempt") or 1
        if isinstance(run_id, int) and isinstance(attempt, int):
            tally.add(run, attempt, jobs_of.get((run_id, attempt), ()))
    workflows, failed, failed_minutes = (
        tally.workflows,
        tally.failed,
        tally.failed_minutes,
    )
    heads, tests_on_head = tally.heads, tally.tests_on_head
    reattempts, total_minutes = tally.reattempts, tally.total_minutes

    repeated = {head: steps for head, steps in tests_on_head.items() if len(steps) > 1}
    repeated_minutes = sum(
        sum(spent for _, spent in steps) - max(spent for _, spent in steps)
        for steps in repeated.values()
    )
    pairs: Counter[str] = Counter()
    for steps in repeated.values():
        pairs[" + ".join(sorted({label for label, _ in steps}))] += 1
    revision_counts = sorted(len(shas) for shas in heads.values())
    return {
        "repository": repository,
        "runs": len(runs),
        "job_minutes": round(total_minutes, 1),
        "workflows": [
            {
                "workflow": name,
                "event": event,
                "runs": entry["runs"],
                "conclusions": dict(sorted(entry["conclusions"].items())),
                "median_wall_minutes": (
                    round(statistics.median(entry["wall"]), 2)
                    if entry["wall"]
                    else None
                ),
                "job_minutes": round(entry["job_minutes"], 1),
            }
            for (name, event), entry in sorted(
                workflows.items(), key=lambda item: -item[1]["job_minutes"]
            )
        ],
        "failed": {
            "runs": sum(failed.values()),
            "job_minutes": round(sum(failed_minutes.values()), 1),
            "by_first_failure": [
                {
                    "workflow": workflow,
                    "job": job,
                    "step": step,
                    "runs": count,
                    "job_minutes": round(failed_minutes[(workflow, job, step)], 1),
                }
                for (workflow, job, step), count in failed.most_common(20)
            ],
        },
        "reattempts": reattempts,
        "revisions": {
            "pull_requests": len(revision_counts),
            "heads": sum(revision_counts),
            "median_heads": (
                statistics.median(revision_counts) if revision_counts else None
            ),
            "max_heads": revision_counts[-1] if revision_counts else None,
        },
        "repeated_tests": {
            "pull_request_heads": len(tests_on_head),
            "heads_with_repeats": len(repeated),
            "repeated_step_minutes": round(repeated_minutes, 1),
            "combinations": [
                {"steps": steps, "heads": count}
                for steps, count in pairs.most_common(10)
            ],
        },
    }


def collect(
    transport: Transport,
    repository: str,
    since: datetime,
    until: datetime | None = None,
) -> dict[str, Any]:
    runs = window_runs(transport, repository, since, until)
    jobs_of: dict[tuple[int, int], list[dict[str, Any]]] = {}
    unread: list[int] = []
    for run in runs:
        run_id, attempt = run.get("id"), run.get("run_attempt") or 1
        if not isinstance(run_id, int) or not isinstance(attempt, int):
            continue
        try:
            jobs_of[(run_id, attempt)] = run_jobs(
                transport, repository, run_id, attempt
            )
        except ReportError:
            # Counted, never guessed: its minutes are missing from every total.
            unread.append(run_id)
    report = summarize(repository, runs, jobs_of)
    report["runs_with_unread_jobs"] = len(unread)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repository", action="append", required=True)
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--gh", action="store_true", help="read through `gh api`")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be at least 1")
    if args.gh:
        transport = gh_transport()
    else:
        token = os.environ.get("L9_REPORT_READ_TOKEN", "").strip()
        if not token:
            print("L9_REPORT_READ_TOKEN is not set (or pass --gh)", file=sys.stderr)
            return 2
        transport = token_transport(token)
    now = datetime.now(UTC)
    since = now - timedelta(days=args.days)
    try:
        repositories = [
            collect(transport, name, since, now) for name in args.repository
        ]
    except ReportError as error:
        print(f"ci-execution-report: {error}", file=sys.stderr)
        return 1
    document = {
        "schema": SCHEMA,
        "generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_days": args.days,
        "repositories": repositories,
    }
    # Standard output only: the caller decides where the report is kept, so no
    # argument ever names a file this tool writes.
    sys.stdout.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Count CI-CLASS shadow mismatches (SHADOW-MISMATCH-COUNTER).

CI-CLASS spec section 8.2: a repository leaves ``shadow`` only after at least
48 hours and at least 10 docs-classed pull-request runs with zero
lean-versus-full mismatches. In shadow every org-ci job runs its full body
and its class step logs what ``on`` would have done. This tool reads those
runs back from GitHub and counts them.

For every completed org-ci run (``pull_request`` or ``merge_group``) of each
repository Core has in ``shadow`` (``.l9/pr-classes.json``), it reads the jobs
and their logs, and records one verdict:

* ``mismatch``: a docs-classed shadow run whose full run failed (any job), or
  whose full run produced a finding the lean run would not have produced:
  repository verification not ``PASS`` (the step lean skips in ``analyze``),
  or any new CodeQL result (the analysis the short step skips in ``codeql``).
* ``unknown``: a docs-classed (or unclassifiable) shadow run whose evidence is
  missing or unreadable: a job log, a class line, the verification line or the
  CodeQL verdict line. Never folded into ``clean``.
* ``clean``: a docs-classed shadow run with none of the above.
* ``not_docs``: a shadow run of another class; listed, not counted.
* ``superseded``: a cancelled run (a newer event replaced it, CI-CONCURRENCY);
  listed, not counted.
* ``fallback``: a shadow run where some job's class step fell back to ``code``
  for an environment reason (the base or head commit unavailable, the base
  fetch failed), not because of its diff; listed and tallied by reason
  (``fallback_by_reason``), never counted as a mismatch, an unknown or clean.
* ``not_shadow``: a run whose class lines say ``off`` or ``on``; not listed.
* ``baseline``: a run whose every job log is readable and none logs a CI-CLASS
  line: a run from before the repository's CI-CLASS opt-in. It is no shadow
  observation, so it is listed and counted apart (pre-shadow baseline), never
  as clean, a mismatch or an unknown. A run with an unreadable log is unknown.

Records are kept in the rolling issue's snapshot, keyed by run id, so a run
once read is never re-read and survives log retention. Records older than
``RETAIN_DAYS`` are folded into a per-repository aggregate (snapshot v3) that
keeps everything ``tally`` needs, so the snapshot stays inside one issue body
and no count is lost. The tool changes no class and no mode: it only reads and
reports.

    L9_SHADOW_READ_TOKEN=<actions: read, shadow repositories> \\
    L9_SHADOW_WRITE_TOKEN=<issues: write, l9-ci-core only> \\
        python3 tools/shadow_mismatch.py run --creator <app-slug>[bot] --run-url <url>

Two tokens, each used only where it is needed: the read token only for runs,
jobs and logs (GET, ``/actions/`` paths), the write token only for the count
issue (``/repos/Quantum-L9/l9-ci-core/issues``).
"""

from __future__ import annotations

import argparse
import heapq
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import nightly_apply  # noqa: E402

Transport = Callable[[str, str, Any], tuple[int, Any]]
ReadLog = Callable[[str, int], str | None]

ROOT = TOOLS.parent
CONFIG = ROOT / ".l9" / "pr-classes.json"
#: actions: read, minted for the shadow repositories only; runs, jobs, logs.
READ_TOKEN_ENV = "L9_SHADOW_READ_TOKEN"
#: issues: write, minted for l9-ci-core only; the count issue.
WRITE_TOKEN_ENV = "L9_SHADOW_WRITE_TOKEN"
CORE = "Quantum-L9/l9-ci-core"
READ_PREFIX = "/repos/Quantum-L9/"
#: A GET answered with one of these is retried: 502/503/504 are GitHub's
#: transient gateway errors, and 0 is nightly_apply's status for a connection
#: that failed (reset, refused, timed out) or a body that was not JSON.
#: 4xx is never retried: 401/403/404/422 do not change on a second ask.
RETRY_STATUSES = frozenset({0, 502, 503, 504})
#: Seconds slept between attempts: 3 attempts in all, waits of 2 s and 4 s.
RETRY_BACKOFF = (2, 4)
RETRY_ATTEMPTS = len(RETRY_BACKOFF) + 1
Sleep = Callable[[float], None]
ISSUES_PREFIX = f"/repos/{CORE}/issues"
WORKFLOW_PATH = ".github/workflows/org-ci.yml"
EVENTS = ("pull_request", "merge_group")
ISSUE_TITLE = "CI-CLASS shadow mismatch count"
ISSUE_MARKER = "<!-- l9-shadow-mismatch -->"
SNAPSHOT = re.compile(r"<!-- l9-shadow-snapshot (\{[^\n]*?\}) -->")
SNAPSHOT_SCHEMA = "l9.shadow-mismatch-snapshot/v4"
#: Superseded snapshots: their runs are read again from their logs.
#: v1 predates class reasons and the ``fallback`` verdict (CI-CLASS-BASE-FETCH),
#: so a run a base fallback polluted is told apart from a true mismatch.
#: v2 and v3 predate reading the CodeQL verdict line #422 introduced (#507,
#: VELOCITY-SHADOW): they recorded ``unknown`` where the logs say clean, and a
#: v3 aggregate keeps no reasons to repair, so every run is judged again.
OLD_SNAPSHOT_SCHEMAS = frozenset(
    {
        "l9.shadow-mismatch-snapshot/v1",
        "l9.shadow-mismatch-snapshot/v2",
        "l9.shadow-mismatch-snapshot/v3",
    }
)
ISSUE_BODY_LIMIT = 65_536
#: Runs still in progress at a scan, or created just before it, are read again.
OVERLAP = timedelta(days=1)
#: Per-run records are kept for runs created within this many days of the scan;
#: older ones are folded into the snapshot's aggregate (``fold``). It bounds the
#: snapshot, not the evidence: the exit criterion's window (``EXIT_HOURS``) is
#: read from the aggregate's first/last, never cut to this. It must exceed
#: ``OVERLAP`` plus the schedule's 6 h interval, so a run the next scan lists
#: again is still in the window, never already folded. When the window alone
#: outgrows one issue body (the live rate is ~143 runs a day), ``bounded`` folds
#: the oldest runs of the window too, down to runs created within ``OVERLAP`` of
#: the scan. A folded run created before ``scanned - OVERLAP`` advances the
#: run-id watermark (``through``); one created within ``OVERLAP`` is recorded by
#: exact id in the aggregate's ``recent`` instead (``_fold``), because the next
#: scan lists it again and the watermark alone could hide a lower-id run that
#: scan has still to read. ``_graduate`` moves a ``recent`` id into ``through``
#: once the listing floor has passed it.
RETAIN_DAYS = 3
#: One scan reads at most ``SCAN_RUN_BUDGET`` runs and stops reading new runs
#: once ``SCAN_SECONDS_BUDGET`` has passed, well inside the job's 30-minute
#: timeout, so a backlog (a first scan from an old snapshot re-reads every run
#: since ``BACK_READ_SINCE``) completes in bounded slices instead of being
#: cancelled. A scan that stops early records a scan point that makes the next
#: scan list every run it did not read; nothing it read is read again.
SCAN_RUN_BUDGET = 600
SCAN_SECONDS_BUDGET = 15 * 60
#: While collecting, ``run`` checkpoints the snapshot after this many runs read,
#: so a scan stopped from outside (a cancelled job) loses at most this many
#: runs' reads; their evidence reaches the job summary first.
CHECKPOINT_EVERY = 100
#: The UTC timestamp form GitHub returns and this tool writes.
UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _utc(stamp: str) -> datetime:
    """A ``...Z`` timestamp as an aware datetime."""
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


#: The compact run encoding: one run record in the snapshot's ``runs`` list is
#: the same fields under single-letter keys, so more runs fit one issue body.
#: ``snapshot_of`` decodes both forms, so a snapshot written before this
#: compaction still loads. The compact record keeps every field the tally and
#: the re-read skip need, and every field the evidence needs: the run's url and
#: its reasons (the only record of why a run is a mismatch, unknown or
#: fallback) stay in the snapshot, under ``u`` and ``s``.
_COMPACT_KEYS = {
    "run": "r",
    "url": "u",
    "event": "e",
    "head": "h",
    "pr": "p",
    "created": "c",
    "class": "k",
    "mode": "m",
    "verdict": "v",
    "reasons": "s",
    "repository": "o",
    "fallback": "f",
    "rules": "g",
}
_COMPACT_BY_KEY = {short: long for long, short in _COMPACT_KEYS.items()}


def _encode_run(record: Mapping[str, Any]) -> dict[str, Any]:
    """One run record in the compact snapshot encoding."""
    return {_COMPACT_KEYS.get(key, key): value for key, value in record.items()}


def _decode_run(record: Mapping[str, Any]) -> dict[str, Any]:
    """A compact (or already full) run record back to its full fields."""
    if "r" not in record and "run" not in record:
        raise CounterError("a snapshot run has neither a run id nor a compact id")
    if "run" in record:
        return dict(record)
    return {_COMPACT_BY_KEY.get(key, key): value for key, value in record.items()}


COUNTED = ("clean", "mismatch", "unknown")
#: How many clean documentation-only pull requests, over how many hours, a repository
#: needs to leave ``shadow``. The founder lifted both: the hours on 2026-12-20, the pull
#: requests on 2026-12-25 (Core had one in 166 merges). They were 48 and 10. A recorded
#: mismatch or unknown still holds a repository, whatever these are.
EXIT_DOCS = 0
#: The back-read start: before Shadow opt-in 1 (#412), so every shadow run is
#: read from its log, including those that ran before this counter existed.
BACK_READ_SINCE = "2026-12-02T00:00:00Z"
EXIT_HOURS = 0

# The class step's log lines (tools/pr_class.py main): the outputs line, and in
# shadow the would-be line. A reason holds spaces, so the fields are anchored
# on the keys that follow it.
CLASS_LINE = re.compile(
    r"CI-CLASS (?P<job>[A-Za-z0-9_-]+): class=(?P<cls>[a-z]+) reason=(?P<reason>.*?) "
    r"mode=(?P<mode>off|shadow|on) lean=(?P<lean>true|false) "
    r"codeql=(?P<codeql>full|short)(?: |$)"
)
NO_FETCH_LINE = re.compile(
    r"CI-CLASS (?P<job>[A-Za-z0-9_-]+): class=(?P<cls>[a-z]+) \(.*\); no fetch"
)
WOULD_LINE = re.compile(
    r"CI-CLASS (?P<job>[A-Za-z0-9_-]+): shadow: would be "
    r"lean=(?P<lean>true|false) codeql=(?P<codeql>full|short); ran full"
)
#: Class-step reasons that are an environment fallback, not the diff's class:
#: tools/pr_class.py's ClassError texts for an unavailable commit.
FALLBACK_REASONS = (
    ("base-unavailable", re.compile(r"^base [0-9a-f]{40} is not in this clone$")),
    ("base-fetch-failed", re.compile(r"^base fetch failed: ")),
    ("head-unavailable", re.compile(r"^head [0-9a-f]{40} is not in this clone$")),
)
VERIFICATION_LINE = re.compile(r"repository verification: (?P<result>[A-Z_]+)")
#: The rules digest the class step logs at the end of its outputs line
#: (tools/pr_class.py ``rules_digest``); absent before DOC-CLASS.
RULES_TOKEN = re.compile(r" rules=(?P<rules>[0-9a-f]{64})(?: |$)")
#: org-ci "Enforce repository verification" under RECEIPT-REUSE (AGENTS.md
#: §76): printed only when the reuse step proved a source run on this exact tree and
#: verification was therefore skipped, never when it ran. The words are
#: tools/receipt_reuse.py ``reuse_statement``.
REUSED_LINE = re.compile(
    r"Repository verification: reused \(run (?P<source>\d+) (?:passed|verified) "
    r"this exact tree(?: without its tests, which the nightly runs)?; "
    r"receipt sha256:[0-9a-f]{64}\)"
)
#: The CodeQL job's verdict line (org-ci "Judge CodeQL results"), in each shape
#: it has printed: "N new result(s)" before #422; "N result(s) on the changed
#: lines" and "N result(s) at error / high" since; and the two that analysed
#: nothing new: no base, and (since #422) no analysed-language file touched.
CODEQL_LINE = re.compile(
    r"- CodeQL \([^)]*\): (?:"
    r"(?P<pass>pass): (?P<new>\d+) (?:new result|result\(s\) on the changed lines)|"
    r"(?P<findings>findings): (?P<failing>\d+) (?:new result|result\(s\) at error)|"
    r"no base|pass: the change touches no file of an analysed language)"
)
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T[0-9:.]+Z ")


class CounterError(Exception):
    """A step that cannot conclude: the run fails rather than report a guess."""


class SnapshotOverflow(CounterError):
    """The report does not fit one issue body; ``run`` folds more before failing."""


def _actions_path(path: str) -> bool:
    """``/repos/<owner>/<repo>/actions/...``, judged by path segment, not substring."""
    segments = path.split("?", 1)[0].split("/")
    return (
        len(segments) >= 6
        and segments[:2] == ["", "repos"]
        and all(segments[2:4])
        and segments[4] == "actions"
        and not any(s in (".", "..") for s in segments)
    )


def read_only(transport: Transport) -> Transport:
    """The read path: GET on run, job and log paths only, nothing else."""

    def call(method: str, path: str, body: Any) -> tuple[int, Any]:
        if method != "GET" or not _actions_path(path):
            raise CounterError(
                f"the read token is for GET /repos/<owner>/<repo>/actions/ only: "
                f"{method} {path}"
            )
        return transport(method, path, body)

    return call


def _sleep(sleep: Sleep | None, seconds: float) -> None:
    """``time.sleep`` looked up at call time, so a test can stand it in."""
    (sleep or time.sleep)(seconds)


def retrying(transport: Transport, sleep: Sleep | None = None) -> Transport:
    """Retry a GET on a transient failure (RETRY_STATUSES), RETRY_ATTEMPTS in all.

    The last answer is returned as it came, so the caller still fails red and
    names the run and the status: a run is never skipped or counted as zero.
    Writes are never retried.
    """

    def call(method: str, path: str, body: Any) -> tuple[int, Any]:
        status, response = transport(method, path, body)
        attempt = 1
        while method == "GET" and status in RETRY_STATUSES and attempt < RETRY_ATTEMPTS:
            _sleep(sleep, RETRY_BACKOFF[attempt - 1])
            attempt += 1
            status, response = transport(method, path, body)
        return status, response

    return call


# --- configuration -------------------------------------------------------------


def shadow_repositories(path: Path = CONFIG) -> list[str]:
    """The repositories Core has in ``shadow``: the one declared source."""

    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CounterError(f"cannot read {path}: {error}") from None
    repositories = config.get("repositories") if isinstance(config, dict) else None
    if not isinstance(repositories, dict):
        raise CounterError(f"{path} has no repositories object")
    if config.get("kill_switch") is True:
        return []
    return sorted(
        name
        for name, entry in repositories.items()
        if isinstance(entry, dict) and entry.get("mode") == "shadow"
    )


# --- reading a run -------------------------------------------------------------


def _clean(log: str) -> list[str]:
    return [TIMESTAMP.sub("", line.rstrip("\r")) for line in log.splitlines()]


def class_record(log: str) -> dict[str, str] | None:
    """The class step's verdict for one job's log, or None when absent."""

    record: dict[str, str] | None = None
    for line in _clean(log):
        if "[36;1m" in line:  # the step's echoed script, not its output
            continue
        found = CLASS_LINE.search(line)
        if found:
            record = {
                "job": found["job"],
                "class": found["cls"],
                "reason": found["reason"],
                "mode": found["mode"],
                "lean": found["lean"],
                "codeql": found["codeql"],
            }
            rules = RULES_TOKEN.search(line)
            if rules:
                record["rules"] = rules["rules"]
            continue
        found = NO_FETCH_LINE.search(line)
        if found and record is None:
            record = {
                "job": found["job"],
                "class": found["cls"],
                "mode": "off",
                "lean": "false",
                "codeql": "full",
            }
            continue
        found = WOULD_LINE.search(line)
        if found and record is not None:
            record["would_lean"] = found["lean"]
            record["would_codeql"] = found["codeql"]
    return record


def fallback_reason(reason: str) -> str | None:
    """The fallback category of a class reason, or None for a diff-derived class."""
    for category, pattern in FALLBACK_REASONS:
        if pattern.search(reason):
            return category
    return None


def verification_result(log: str) -> str | None:
    found = None
    for line in _clean(log):
        if "[36;1m" in line:
            continue
        match = VERIFICATION_LINE.search(line)
        if match:
            found = match["result"]
    return found


def verification_reused(log: str) -> str | None:
    """The source run whose receipt ``analyze`` reused (§76), or None."""
    for line in _clean(log):
        if "[36;1m" in line:
            continue
        match = REUSED_LINE.search(line)
        if match:
            return match["source"]
    return None


def codeql_new_results(log: str) -> int | None:
    """New CodeQL results the full run reported, or None when unreported."""

    for line in _clean(log):
        if "[36;1m" in line:
            continue
        match = CODEQL_LINE.search(line)
        if not match:
            continue
        if match["pass"]:
            return int(match["new"])
        if match["findings"]:
            return max(1, int(match["failing"]))
        return 0  # no base: nothing is new
    return None


#: Job conclusions of a run that completed its full body.
COMPLETE = frozenset({"success", "skipped"})


def _verification_findings(would: str | None, log: str) -> list[str]:
    """Findings from analyze's repository verification, the step lean skips."""

    result = verification_result(log)
    if would is None:
        return ["unknown: analyze logs no would-be lean verdict"]
    if result is None and verification_reused(log) is not None:
        # RECEIPT-REUSE (§76): verification did not run because a run on this
        # exact tree passed it. A valid non-run: no finding, no gap.
        return []
    if result is None:
        return ["unknown: analyze reports no repository verification result"]
    if result != "PASS" and would == "true":
        return [f"mismatch: repository verification {result} (lean skips it)"]
    return []


def _skipped_step_findings(
    by_step: Mapping[str, Mapping[str, Any]],
    classes: Mapping[str, Mapping[str, str]],
    logs: Mapping[int, str | None],
) -> list[str]:
    """Findings from the steps `on` would have skipped, per the would-be verdict.

    A finding is a mismatch only where the would-be verdict says the step
    would not have run: repository verification when analyze would be lean,
    CodeQL's analysis when codeql would be short. Where the would-be verdict is
    missing, the run is unknown; where it says the step would have run anyway,
    the finding is no mismatch.
    """

    reasons = []
    by_job = {record.get("job"): record for record in classes.values()}
    analyze, codeql = by_step.get("analyze"), by_step.get("codeql")
    if analyze is None:
        reasons.append("unknown: no readable analyze job")
    else:
        reasons += _verification_findings(
            by_job["analyze"].get("would_lean"), str(logs[int(analyze["id"])])
        )
    if codeql is None:
        reasons.append("unknown: no readable CodeQL job")
    else:
        would = by_job["codeql"].get("would_codeql")
        new = codeql_new_results(str(logs[int(codeql["id"])]))
        if would is None:
            reasons.append("unknown: CodeQL logs no would-be verdict")
        elif new is None:
            reasons.append("unknown: CodeQL reports no verdict line")
        elif new > 0 and would == "short":
            reasons.append(
                f"mismatch: CodeQL found {new} new result(s) (short skips it)"
            )
    return reasons


def judge_run(
    run: Mapping[str, Any],
    jobs: Sequence[Mapping[str, Any]],
    logs: Mapping[int, str | None],
) -> dict[str, Any]:
    """One record for one org-ci run."""

    record: dict[str, Any] = {
        "run": int(run["id"]),
        "url": str(run.get("html_url") or ""),
        "event": str(run.get("event") or ""),
        "head": str(run.get("head_sha") or ""),
        "pr": [
            int(p["number"]) for p in run.get("pull_requests") or [] if "number" in p
        ],
        "created": str(run.get("created_at") or ""),
        "class": "",
        "mode": "",
        "verdict": "",
        "reasons": [],
    }
    reasons: list[str] = record["reasons"]
    if run.get("conclusion") == "cancelled":
        record["verdict"] = "superseded"
        reasons.append("cancelled: a newer event on the pull request replaced it")
        return record
    classes: dict[str, dict[str, str]] = {}
    #: Each job by its class step's own job id (``analyze``, ``codeql``, ...),
    #: which its log names, never by its display name.
    by_step: dict[str, Mapping[str, Any]] = {}
    unreadable: list[str] = []
    for job in jobs:
        name = str(job.get("name") or job.get("id"))
        log = logs.get(int(job["id"]))
        if log is None:
            unreadable.append(name)
            continue
        found = class_record(log)
        if found is None:
            unreadable.append(f"{name} (no class line)")
            continue
        classes[name] = found
        by_step[found["job"]] = job
    if (
        jobs
        and not classes
        and all(logs.get(int(job["id"])) is not None for job in jobs)
    ):
        # Every log was read and none carries a class line: the run predates
        # CI-CLASS here, so it holds no shadow observation (VELOCITY-SHADOW).
        record["verdict"] = "baseline"
        reasons.append("baseline: no job logs a CI-CLASS line (before CI-CLASS opt-in)")
        return record
    modes = {c["mode"] for c in classes.values()}
    # The rules every job was classed under; "" when a job logs none (before
    # DOC-CLASS) or the jobs disagree, which ``retire`` treats as other rules.
    digests = {c.get("rules", "") for c in classes.values()}
    record["rules"] = digests.pop() if len(digests) == 1 else ""
    if modes and modes <= {"off", "on"} and not unreadable:
        record["verdict"] = "not_shadow"
        record["mode"] = "/".join(sorted(modes))
        return record
    record["mode"] = (
        "shadow" if "shadow" in modes else "/".join(sorted(modes)) or "unknown"
    )
    fallbacks = sorted(
        (category, name, str(c.get("reason", "")))
        for name, c in classes.items()
        if (category := fallback_reason(str(c.get("reason", "")))) is not None
    )
    if fallbacks:
        record["verdict"] = "fallback"
        record["fallback"] = sorted({category for category, _, _ in fallbacks})
        record["class"] = "code"
        reasons.extend(
            f"fallback: {category} ({name}: {reason})"
            for category, name, reason in fallbacks
        )
        return record
    kinds = {c["class"] for c in classes.values()}
    if len(kinds) > 1:
        reasons.append(f"jobs disagree on the class: {sorted(kinds)}")
    record["class"] = kinds.pop() if len(kinds) == 1 else "unknown"
    if record["class"] not in ("docs", "unknown"):
        if unreadable:
            reasons.append("unreadable: " + ", ".join(sorted(unreadable)))
        record["verdict"] = "not_docs"
        return record
    if unreadable:
        reasons.append("unreadable: " + ", ".join(sorted(unreadable)))
    if not jobs:
        reasons.append("the run lists no jobs")
    if record["class"] == "unknown" and not reasons:
        reasons.append("no job carries a class")
    for job in jobs:
        conclusion = job.get("conclusion")
        if conclusion == "failure":
            reasons.append(f"mismatch: job {job.get('name')} failed in the full run")
        elif conclusion not in COMPLETE:
            # timed_out, startup_failure, cancelled, action_required, ...: the
            # full run did not finish, so it is no evidence of a clean one.
            reasons.append(
                f"unknown: job {job.get('name')} concluded {conclusion!r}, not a full run"
            )
    reasons += _skipped_step_findings(by_step, classes, logs)
    if any(r.startswith("mismatch") for r in reasons):
        record["verdict"] = "mismatch"
    elif reasons:
        record["verdict"] = "unknown"
    else:
        record["verdict"] = "clean"
    return record


# --- GitHub ----------------------------------------------------------------------


#: GitHub answers a runs listing with at most this many results, whatever its
#: total_count says (10 pages of 100); a later page is empty. The listing holds
#: every workflow's runs, so a back-read reaches it (Cursor-Governance: 2500
#: pull_request runs from 2026-12-02 to 2026-12-09).
LISTING_CAP = 1000


def _listed(
    transport: Transport, repository: str, event: str, created: str
) -> tuple[list[dict[str, Any]], bool]:
    """(runs of every workflow, whether GitHub's cap may have cut the listing)."""

    batch_all: list[dict[str, Any]] = []
    page = 1
    while True:
        # A range is "A..B"; its dots are percent-encoded because the read
        # transport refuses any path holding ".." (nightly_apply.http_transport).
        query = urllib.parse.urlencode(
            {
                "event": event,
                "status": "completed",
                "created": created,
                "per_page": 100,
                "page": page,
            }
        ).replace("..", "%2E%2E")
        status, response = transport(
            "GET", f"/repos/{repository}/actions/runs?{query}", None
        )
        if status != 200 or not isinstance(response, dict):
            raise CounterError(f"cannot list {repository} runs (HTTP {status})")
        batch = response.get("workflow_runs") or []
        batch_all += batch
        if len(batch) < 100:
            return batch_all, len(batch_all) >= LISTING_CAP
        page += 1


def _halves(
    repository: str, event: str, low: datetime, high: datetime
) -> list[tuple[str, str]]:
    """A capped creation window in two halves; too short to split fails closed."""
    if high - low < timedelta(minutes=2):
        raise CounterError(
            f"cannot list {repository} {event} runs created from "
            f"{low.strftime(UTC_FORMAT)} to {high.strftime(UTC_FORMAT)}: "
            f"GitHub returns at most {LISTING_CAP}"
        )
    middle = low + (high - low) / 2
    return [
        (low.strftime(UTC_FORMAT), middle.strftime(UTC_FORMAT)),
        (middle.strftime(UTC_FORMAT), high.strftime(UTC_FORMAT)),
    ]


def _event_runs(
    transport: Transport, repository: str, event: str, since: str, until: str
) -> list[dict[str, Any]]:
    """Every run of one event created from ``since``, past GitHub's cap."""
    runs: list[dict[str, Any]] = []
    batch, capped = _listed(transport, repository, event, f">={since}")
    windows = _halves(repository, event, _utc(since), _utc(until)) if capped else []
    if not capped:
        runs += batch
    while windows:
        low, high = windows.pop()
        batch, capped = _listed(transport, repository, event, f"{low}..{high}")
        if capped:
            windows += _halves(repository, event, _utc(low), _utc(high))
        else:
            runs += batch
    return runs


def org_ci_runs(
    transport: Transport, repository: str, since: str, until: str | None = None
) -> list[dict[str, Any]]:
    """Completed Core org-ci runs of the repository created at or after ``since``.

    A listing GitHub's cap may have cut is listed again in two halves of its
    creation window, down to two minutes; a window that still reaches the cap
    fails the scan rather than drop runs (L9-UNKNOWN-001). ``until`` bounds the
    window when it must be split (default: now).
    """

    end = until or datetime.now(timezone.utc).strftime(UTC_FORMAT)
    found = {
        int(run["id"]): run
        for event in EVENTS
        for run in _event_runs(transport, repository, event, since, end)
        if run.get("path") == WORKFLOW_PATH
    }
    return sorted(found.values(), key=lambda r: int(r["id"]))


def run_jobs(transport: Transport, repository: str, run: int) -> list[dict[str, Any]]:
    status, response = transport(
        "GET", f"/repos/{repository}/actions/runs/{run}/jobs?per_page=100", None
    )
    if status != 200 or not isinstance(response, dict):
        raise CounterError(
            f"cannot list the jobs of {repository} run {run} (HTTP {status})"
        )
    return list(response.get("jobs") or [])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _read_api_log(
    token: str, repository: str, job: int
) -> tuple[str | None, str | None, bool]:
    """GET the job-log endpoint: (text, redirect location, transient failure)."""
    request = urllib.request.Request(
        f"{nightly_apply.API}/repos/{repository}/actions/jobs/{int(job)}/logs",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "l9-ci-core-shadow-mismatch",
        },
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=30) as response:
            return response.read(20_000_000).decode("utf-8", "replace"), None, False
    except urllib.error.HTTPError as error:
        if error.code in RETRY_STATUSES:
            return None, None, True
        if error.code in (301, 302, 307):
            return None, error.headers.get("Location"), False
        return None, None, False
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, None, True


def _read_storage_log(location: str) -> tuple[str | None, bool]:
    """GET the signed storage URL, without the token: (text, transient failure)."""
    try:
        with urllib.request.urlopen(location, timeout=60) as response:  # noqa: S310
            return response.read(20_000_000).decode("utf-8", "replace"), False
    except urllib.error.HTTPError as error:
        return None, error.code in RETRY_STATUSES
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, True


def _read_log_once(token: str, repository: str, job: int) -> tuple[str | None, bool]:
    """One read of a job log: (text or None, whether the failure was transient)."""
    text, location, transient = _read_api_log(token, repository, job)
    if text is not None or transient:
        return text, transient
    if not location or urllib.parse.urlparse(location).scheme != "https":
        return None, False
    return _read_storage_log(location)


def http_log_reader(token: str, sleep: Sleep | None = None) -> ReadLog:
    """Read a job log: GitHub answers with a redirect to signed storage.

    The redirect is followed once, to an https URL, without the token, so the
    credential never leaves api.github.com. A transient failure (502/503/504
    or a connection error) is retried as ``retrying`` does. Any failure left is
    None (unreadable), which makes the run unknown, never clean.
    """

    def read(repository: str, job: int) -> str | None:
        text, transient = _read_log_once(token, repository, job)
        for wait in RETRY_BACKOFF:
            if not transient:
                break
            _sleep(sleep, wait)
            text, transient = _read_log_once(token, repository, job)
        return text

    return read


def unread_runs(
    transport: Transport,
    repository: str,
    since: str,
    known: Iterable[int] = (),
    folded_through: int = 0,
    recent: Iterable[Sequence[Any]] = (),
) -> list[dict[str, Any]]:
    """The listed runs not already recorded, in run-id order.

    ``folded_through`` is the repository aggregate's watermark: the largest
    folded run id. A run id at or below it (any attempt of it) was recorded and
    folded, or was never a shadow run, so it is not read again. ``recent`` names
    the folded run ids still inside the next scan's listing window, which the
    watermark does not cover.
    """

    seen = set(known)
    recent_ids = {int(pair[0]) for pair in recent}
    return [
        run
        for run in org_ci_runs(transport, repository, since)
        if not (
            int(run["id"]) in seen
            or int(run["id"]) <= folded_through
            or int(run["id"]) in recent_ids
        )
    ]


def read_run(
    transport: Transport, read_log: ReadLog, repository: str, run: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The record of one listed run, or None when it is not a shadow run."""
    jobs = run_jobs(transport, repository, int(run["id"]))
    logs = {int(job["id"]): read_log(repository, int(job["id"])) for job in jobs}
    record = judge_run(run, jobs, logs)
    record["repository"] = repository
    return None if record["verdict"] == "not_shadow" else record


def collect(
    transport: Transport,
    read_log: ReadLog,
    repository: str,
    since: str,
    known: Iterable[int] = (),
    folded_through: int = 0,
    recent: Iterable[Sequence[Any]] = (),
) -> list[dict[str, Any]]:
    """A record for every run not already recorded (``unread_runs``)."""

    records = []
    for run in unread_runs(transport, repository, since, known, folded_through, recent):
        record = read_run(transport, read_log, repository, run)
        if record is not None:
            records.append(record)
    return records


# --- the report --------------------------------------------------------------------


def snapshot_of(body: str) -> dict[str, Any] | None:
    match = SNAPSHOT.search(body or "")
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
    except ValueError:
        raise CounterError("the issue's snapshot is not valid JSON") from None
    if isinstance(data, dict) and data.get("schema") in OLD_SNAPSHOT_SCHEMAS:
        return None  # read every run again, from its log
    if not isinstance(data, dict) or data.get("schema") != SNAPSHOT_SCHEMA:
        raise CounterError("the issue's snapshot has an unknown schema")
    if not isinstance(data.get("runs"), list):
        raise CounterError("the issue's snapshot has no runs list")
    folded = data.get("folded")
    if not isinstance(folded, dict) or not all(
        _valid_aggregate(a) for a in folded.values()
    ):
        raise CounterError("the issue's snapshot has a malformed aggregate")
    data["runs"] = [_decode_run(record) for record in data["runs"]]
    return data


#: Every verdict a record can carry: each has a count in the tally.
VERDICTS = (
    *COUNTED,
    "not_docs",
    "superseded",
    "fallback",
    "baseline",
    "prior_rules",
)


def _valid_aggregate(aggregate: object) -> bool:
    if not isinstance(aggregate, dict):
        return False
    counts = aggregate.get("counts")
    by_reason = aggregate.get("fallback_by_reason")
    recent = aggregate.get("recent")
    return (
        isinstance(counts, dict)
        and all(isinstance(v, int) and v >= 0 for v in counts.values())
        and isinstance(by_reason, dict)
        and all(isinstance(v, int) and v >= 0 for v in by_reason.values())
        and isinstance(aggregate.get("first"), str)
        and isinstance(aggregate.get("last"), str)
        and isinstance(aggregate.get("prs"), list)
        and all(isinstance(k, list) for k in aggregate["prs"])
        and isinstance(aggregate.get("through"), int)
        and isinstance(aggregate.get("rules", ""), str)
        and (
            recent is None
            or (
                isinstance(recent, list)
                and all(
                    isinstance(pair, list)
                    and len(pair) == 2
                    and isinstance(pair[0], int)
                    and isinstance(pair[1], str)
                    for pair in recent
                )
            )
        )
    )


def _entry() -> dict[str, Any]:
    """An empty tally entry for one repository."""
    return dict.fromkeys(VERDICTS, 0) | {
        "first": "",
        "last": "",
        "fallback_by_reason": {},
        "prs": set(),
        "rules": "",
    }


def _add(entry: dict[str, Any], record: Mapping[str, Any]) -> None:
    """Count one record into a repository's tally entry."""
    entry[record["verdict"]] = entry.get(record["verdict"], 0) + 1
    if record["verdict"] == "fallback":
        by_reason = entry["fallback_by_reason"]
        for category in record.get("fallback") or ["unclassified"]:
            by_reason[category] = by_reason.get(category, 0) + 1
    if record["verdict"] == "clean" and record.get("event") == "pull_request":
        # The exit criterion counts pull requests, not runs: a PR's re-runs
        # and its merge-group run count once. A merge-group mismatch or
        # unknown still counts against the criterion.
        entry["prs"].add(
            tuple(record.get("pr") or []) or ("head", str(record.get("head")))
        )
    if record["verdict"] in COUNTED:
        created = str(record["created"])
        entry["first"] = min(filter(None, (entry["first"], created)), default=created)
        entry["last"] = max(entry["last"], created)


def _thaw(aggregate: Mapping[str, Any]) -> dict[str, Any]:
    """A snapshot aggregate as a tally entry (``through`` stays outside)."""
    entry = _entry()
    for verdict, count in aggregate["counts"].items():
        entry[verdict] = count
    entry["fallback_by_reason"] = dict(aggregate["fallback_by_reason"])
    entry["first"] = aggregate["first"]
    entry["last"] = aggregate["last"]
    entry["prs"] = {tuple(key) for key in aggregate["prs"]}
    entry["rules"] = str(aggregate.get("rules", ""))
    return entry


def _freeze(
    entry: Mapping[str, Any],
    through: int,
    recent: Sequence[Sequence[Any]] = (),
) -> dict[str, Any]:
    """A tally entry as a snapshot aggregate: JSON, sorted, deterministic."""
    counts = {
        verdict: count
        for verdict, count in entry.items()
        if verdict not in ("first", "last", "fallback_by_reason", "prs", "rules")
    }
    recent_pairs = sorted(
        {tuple(pair) for pair in recent}, key=lambda pair: (pair[0], pair[1])
    )
    aggregate = {
        "counts": dict(sorted(counts.items())),
        "fallback_by_reason": dict(sorted(entry["fallback_by_reason"].items())),
        "first": entry["first"],
        "last": entry["last"],
        "prs": sorted((list(key) for key in entry["prs"]), key=json.dumps),
        "through": through,
        "recent": [list(pair) for pair in recent_pairs],
    }
    if entry.get("rules"):
        aggregate["rules"] = entry["rules"]
    return aggregate


def fold(
    folded: Mapping[str, Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    now: str,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """(aggregate, window): records created before ``now - RETAIN_DAYS`` folded.

    The aggregate keeps per-verdict counts, fallback reasons, the counted
    first/last timestamps, every clean pull request's key and the largest folded
    run id (``through``), so ``tally(window, aggregate)`` equals ``tally`` over
    the full history and a folded run, or a re-run attempt of it, is never
    counted again. A run folded while still within ``OVERLAP`` of the scan is
    recorded by exact id in ``recent`` instead of the ``through`` watermark, so
    the watermark can never hide a run the next scan still has to read.
    """

    cutoff = (_utc(now) - timedelta(days=RETAIN_DAYS)).strftime(UTC_FORMAT)
    floor = (_utc(now) - OVERLAP).strftime(UTC_FORMAT)
    return _fold(folded, records, lambda record: str(record["created"]) < cutoff, floor)


def _fold(
    folded: Mapping[str, Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    older: Callable[[Mapping[str, Any]], bool],
    floor: str,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """(aggregate, window): every record ``older`` selects folded, the rest kept.

    A folded run created before ``floor`` advances the repository's ``through``
    watermark (every run id at or below it is accounted for). A folded run
    created at or after ``floor`` is still inside the next scan's listing
    window, so it is recorded by exact id in ``recent``: the watermark alone
    could otherwise skip a not-yet-recorded run with a lower id.
    """

    entries = {repo: _thaw(a) for repo, a in folded.items()}
    through = {repo: int(a["through"]) for repo, a in folded.items()}
    recent = {
        repo: [list(pair) for pair in a.get("recent", [])] for repo, a in folded.items()
    }
    window: list[dict[str, Any]] = []
    for record in records:
        if not older(record):
            window.append(dict(record))
            continue
        repository = str(record["repository"])
        entry = entries.setdefault(repository, _entry())
        _add(entry, record)
        if record.get("verdict") in COUNTED and record.get("rules"):
            # ``retire`` ran first, so a counted record is under the rules now
            # measured: the aggregate it joins is measured under them too.
            entry["rules"] = str(record["rules"])
        run_id = int(record["run"])
        if str(record["created"]) < floor:
            through[repository] = max(through.get(repository, 0), run_id)
        else:
            recent.setdefault(repository, []).append([run_id, str(record["created"])])
    aggregate = {
        repo: _freeze(entries[repo], through.get(repo, 0), recent.get(repo, []))
        for repo in sorted(entries)
    }
    return aggregate, window


def current_rules(repositories: Iterable[str], path: Path = CONFIG) -> dict[str, str]:
    """Per repository: ``pr_class.rules_digest`` of the rules now in force."""

    import pr_class  # noqa: PLC0415 - the classifier sits beside this tool

    config = pr_class.load_config(path)
    return {
        repository: pr_class.rules_digest(
            pr_class.resolve_policy(config, repository)[0]
        )
        for repository in repositories
    }


def retire(
    records: Sequence[Mapping[str, Any]],
    folded: Mapping[str, Mapping[str, Any]],
    rules: Mapping[str, str],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """(records, folded) with evidence from other rules set apart (DOC-CLASS).

    The exit clock restarts at the rules being measured (spec section 8): a
    clean, mismatch or unknown run classed under other rules, or under none
    recorded, says nothing about these rules. Such a record becomes
    ``prior_rules``, and its reasons say which rules classed it. A folded
    aggregate built under other rules has its counted verdicts moved to
    ``prior_rules`` too, and its clean pull requests and window cleared.
    Nothing is deleted: every prior count stays visible in its own column.
    A repository ``rules`` does not name is left as it was.
    """

    kept: list[dict[str, Any]] = []
    for record in records:
        record = dict(record)
        want = rules.get(str(record.get("repository")))
        have = str(record.get("rules") or "")
        if want and record.get("verdict") in COUNTED and have != want:
            record["reasons"] = [
                *record.get("reasons", []),
                f"prior_rules: {record['verdict']} under rules "
                f"{have[:12] or 'unrecorded'}, not the {want[:12]} now measured",
            ]
            record["verdict"] = "prior_rules"
        kept.append(record)
    aggregates: dict[str, dict[str, Any]] = {}
    for repository, aggregate in folded.items():
        aggregate = json.loads(json.dumps(aggregate))
        want = rules.get(repository)
        if want and aggregate.get("rules", "") != want:
            counts = aggregate["counts"]
            moved = sum(counts.pop(verdict, 0) for verdict in COUNTED)
            counts["prior_rules"] = counts.get("prior_rules", 0) + moved
            for verdict in COUNTED:
                counts[verdict] = 0
            aggregate["counts"] = dict(sorted(counts.items()))
            aggregate["prs"] = []
            aggregate["first"] = ""
            aggregate["last"] = ""
            aggregate["rules"] = want
        aggregates[repository] = aggregate
    return kept, aggregates


def tally(
    records: Sequence[Mapping[str, Any]],
    folded: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per repository: counts per verdict and the docs window.

    ``folded`` is the snapshot's aggregate of older runs (``fold``); the tally
    over it and ``records`` equals the tally over every run either holds.
    """

    out: dict[str, dict[str, Any]] = {
        repository: _thaw(aggregate) for repository, aggregate in (folded or {}).items()
    }
    for record in records:
        _add(out.setdefault(str(record["repository"]), _entry()), record)
    for entry in out.values():
        entry.pop("rules", None)
        entry["docs"] = sum(entry[v] for v in COUNTED)
        entry["docs_prs"] = len(entry.pop("prs"))
        entry["hours"] = _hours(entry["first"], entry["last"])
        # At least one clean docs-classed pull request is evidence; the
        # lifted thresholds (EXIT_DOCS/EXIT_HOURS == 0) lower the bar, they
        # do not satisfy it with no evidence (R-16, backlog B-3).
        entry["exit_met"] = (
            entry["docs_prs"] >= max(EXIT_DOCS, 1)
            and entry["hours"] >= EXIT_HOURS
            and entry["mismatch"] == 0
            and entry["unknown"] == 0
        )
    return out


def _hours(first: str, last: str) -> float:
    if not first or not last:
        return 0.0
    start = _utc(first)
    end = _utc(last)
    return round((end - start).total_seconds() / 3600, 1)


def _by_reason(by_reason: Mapping[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(by_reason.items())) or "0"


#: The tally row of a repository with no recorded run.
EMPTY_COUNTS: Mapping[str, Any] = {
    "docs": 0,
    "docs_prs": 0,
    "clean": 0,
    "mismatch": 0,
    "unknown": 0,
    "hours": 0.0,
    "not_docs": 0,
    "superseded": 0,
    "fallback": 0,
    "baseline": 0,
    "prior_rules": 0,
    "fallback_by_reason": {},
    "exit_met": False,
    "first": "",
    "last": "",
}


def _repository_row(repository: str, counts: Mapping[str, Any] | None) -> str:
    """One repository's row of the summary table."""
    c = counts or EMPTY_COUNTS
    window = f"{c['hours']} ({c['first'] or '-'} → {c['last'] or '-'})"
    return (
        f"| `{repository}` | {c['docs']} | {c['clean']} | {c['docs_prs']} | "
        f"**{c['mismatch']}** | "
        f"**{c['unknown']}** | {window} | {c['not_docs']} | {c['superseded']} | "
        f"{c.get('baseline', 0)} | {c.get('prior_rules', 0)} | "
        f"{_by_reason(c['fallback_by_reason'])} | "
        f"{'met' if c['exit_met'] else 'not met'} |"
    )


def _run_table(records: Sequence[Mapping[str, Any]]) -> list[str]:
    """The markdown run list: every run's url and reasons, the durable detail."""
    lines = [
        "",
        "### Runs",
        "",
        "| Run | Repository | PR | Head | Class | Verdict | Reasons |",
        "|---|---|---|---|---|---|---|",
    ]
    for record in sorted(
        records, key=lambda r: (str(r["created"]), int(r["run"])), reverse=True
    ):
        pr = ", ".join(f"#{n}" for n in record["pr"]) or "-"
        reasons = "; ".join(record["reasons"]) or "-"
        lines.append(
            f"| [{record['run']}]({record['url']}) | `{record['repository']}` | {pr} | "
            f"`{str(record['head'])[:12]}` | {record['class'] or '-'} | "
            f"**{record['verdict']}** | {reasons} |"
        )
    return lines


def snapshot_document(
    scanned: str,
    records: Sequence[Mapping[str, Any]],
    folded: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """The snapshot the issue body carries: the durable scan point."""
    return {
        "schema": SNAPSHOT_SCHEMA,
        "scanned": scanned,
        "runs": [
            _encode_run(dict(r)) for r in sorted(records, key=lambda r: int(r["run"]))
        ],
        "folded": folded,
    }


def snapshot_checkpoint(
    scanned: str,
    records: Sequence[Mapping[str, Any]],
    folded: Mapping[str, Mapping[str, Any]],
    run_url: str = "",
) -> str:
    """The scan point alone: the marker, where the evidence is, the snapshot.

    ``run`` posts this before the full report (and while it collects), only
    after it has written every run it holds a record for to the job summary.
    A failed full-report post therefore leaves the scan point on the issue, so
    the next run does not re-read the job logs of the runs this scan read, and
    every such run's url and reasons stay in the job summary this body names.
    """
    tail = (
        "<!-- l9-shadow-snapshot "
        f"{json.dumps(snapshot_document(scanned, records, folded), sort_keys=True)} "
        "-->"
    )
    note = (
        f"_Checkpoint at scan point {scanned} (run {run_url or 'n/a'}); the full "
        "report follows. Every run this scan read is listed with its url and "
        "reasons in that run's job summary._"
    )
    return ISSUE_MARKER + "\n" + note + "\n\n" + tail + "\n"


def render(
    records: Sequence[Mapping[str, Any]],
    scanned: str,
    run_url: str,
    repositories: Sequence[str],
    folded: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    summary: bool = False,
    scan_point: str | None = None,
) -> str:
    """The issue body. ``scan_point`` (default ``scanned``) is the snapshot's
    scan point: earlier than ``scanned`` when the scan stopped at its budget."""
    folded = dict(folded or {})
    point = scan_point or scanned
    counts = tally(records, folded)
    folded_runs = sum(sum(a["counts"].values()) for a in folded.values())
    lines = [
        ISSUE_MARKER,
        "CI-CLASS shadow evidence (spec section 8.2), read back from Core's org-ci "
        "run logs. This counter changes no class and no mode: moving a repository "
        "to `on` is the master's ruling on this evidence.",
        "",
        # The header names the snapshot's scan point (what ``evidence_fresh``
        # judges), never the later time a partial scan ran at.
        (
            f"- Scanned: {scanned}, run {run_url or 'n/a'}"
            if point == scanned
            else f"- Scanned: {point} (scan point; this partial scan ran at "
            f"{scanned}), run {run_url or 'n/a'}"
        ),
        "- Exit criterion: "
        + (
            f"at least {EXIT_HOURS} h and at least {EXIT_DOCS} clean docs-classed "
            "pull requests (distinct; re-runs and merge-group runs count once), with "
            if EXIT_DOCS or EXIT_HOURS
            else ""
        )
        + "zero mismatches and zero unknowns, counted "
        "only under the classifier rules now in force: a change to "
        "`tools/pr_class.py` or a repository's class policy restarts it, and "
        "earlier runs are listed under Prior rules.",
    ]
    if point != scanned:
        lines.append(
            f"- Partial scan: this scan reached its read budget, so its scan "
            f"point is {point}; the next scan reads every unrecorded run created "
            f"from {(_utc(point) - OVERLAP).strftime(UTC_FORMAT)} on."
        )
    if not repositories:
        lines.append(
            "- Shadow scope: none. No repository is in `shadow` "
            "(`.l9/pr-classes.json`), so this scan read nothing and the rows "
            "below are historical evidence carried in the snapshot, not a "
            "live pass. Under `on` there is no full run to compare, so no "
            "post-activation shadow evidence exists to count (R-16)."
        )
    lines += [
        "",
        "| Repository | Docs-classed runs | Clean | Clean docs PRs | Mismatches "
        "| Unknown | Window (h) | Not docs | Superseded | Pre-shadow baseline "
        "| Prior rules | Fallbacks by reason | Exit criterion |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    lines += [
        _repository_row(repository, counts.get(repository))
        for repository in sorted(set(repositories) | set(counts))
    ]
    if folded_runs:
        folded_note = (
            f"_{folded_runs} run(s) are folded into the snapshot's "
            "per-repository aggregate: counted above, not listed below."
        )
        if summary:
            # ``bounded`` builds the job-summary detail from every run this
            # scan read, folded or not, so this claim holds (AC-TASK-001-AUDIT).
            folded_note += (
                " Every run this scan read, folded or not, is listed with its "
                "url and reasons in this scan's job summary."
            )
        lines += ["", folded_note + "_"]
    run_lines = _run_table(records)
    tail = (
        "<!-- l9-shadow-snapshot "
        f"{json.dumps(snapshot_document(point, records, folded), sort_keys=True)} "
        "-->"
    )
    body = "\n".join([*lines, *run_lines, "", tail]) + "\n"
    if len(body) <= ISSUE_BODY_LIMIT:
        return body
    note = (
        "Run list truncated to GitHub's issue-body limit; the job summary lists "
        "every run this scan read with its url and reasons, and the snapshot "
        "keeps every count."
        if summary
        else "Run list truncated to GitHub's issue-body limit; every run is in "
        "the snapshot."
    )
    body = "\n".join([*lines, f"_{note}_", "", tail]) + "\n"
    if len(body) > ISSUE_BODY_LIMIT:
        raise SnapshotOverflow(
            "the snapshot no longer fits an issue body; nothing posted"
        )
    return body


def bounded(
    folded: Mapping[str, Mapping[str, Any]],
    window: Sequence[Mapping[str, Any]],
    now: str,
    run_url: str,
    repositories: Sequence[str],
    *,
    read: Sequence[Mapping[str, Any]] | None = None,
    scan_point: str | None = None,
) -> tuple[str, str, dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """(body, detail, aggregate, window): the report, folding runs until it fits.

    Each step folds the older half of the window (oldest first). Folding is
    exact, so the tally never changes, and no run's evidence is dropped: the
    returned ``detail`` is the full run table (every run's url and reasons) for
    the caller to write to the job summary, the durable named place the body
    names. When no run is left and the body still does not fit, the counter
    fails rather than drop a run.

    ``read`` is every run this scan held a per-run record for, before ``fold``
    moved the ones older than ``RETAIN_DAYS`` into the aggregate. A run first
    read on a recovery scan can be folded at once, so ``detail`` lists ``read``
    and the window together: a run read this scan is never missing from it.
    ``scan_point`` is passed to ``render``.
    """

    floor = (_utc(now) - OVERLAP).strftime(UTC_FORMAT)
    listed: dict[tuple[str, int], Mapping[str, Any]] = {}
    for record in [*(read or ()), *window]:
        listed[(str(record["repository"]), int(record["run"]))] = record
    detail = "\n".join(_run_table(list(listed.values())))
    aggregate: dict[str, dict[str, Any]] = {r: dict(a) for r, a in folded.items()}
    kept: list[dict[str, Any]] = [dict(r) for r in window]
    while True:
        try:
            body = render(
                kept,
                now,
                run_url,
                repositories,
                aggregate,
                summary=True,
                scan_point=scan_point,
            )
        except SnapshotOverflow:
            older = sorted(kept, key=lambda r: (str(r["created"]), int(r["run"])))
            if not older:
                raise SnapshotOverflow(
                    "the snapshot no longer fits an issue body even with every "
                    "run folded; nothing posted"
                ) from None
            batch = {id(r) for r in older[: max(1, len(older) // 2)]}
            aggregate, kept = _fold(aggregate, kept, lambda r: id(r) in batch, floor)
            continue
        return body, detail, aggregate, kept


def find_issue(transport: Transport, creator: str) -> dict[str, Any] | None:
    page = 1
    found: dict[str, Any] | None = None
    while True:
        status, response = transport(
            "GET",
            f"/repos/{CORE}/issues?state=all&creator={urllib.parse.quote(creator)}"
            f"&per_page=100&page={page}",
            None,
        )
        if status != 200 or not isinstance(response, list):
            raise CounterError(f"cannot list issues (HTTP {status})")
        for issue in response:
            if "pull_request" not in issue and ISSUE_MARKER in str(
                issue.get("body") or ""
            ):
                if found is None or int(issue["number"]) > int(found["number"]):
                    found = issue
        if len(response) < 100:
            return found
        page += 1


def publish(transport: Transport, issue: Mapping[str, Any] | None, body: str) -> int:
    if issue is None:
        status, response = transport(
            "POST", f"/repos/{CORE}/issues", {"title": ISSUE_TITLE, "body": body}
        )
        if status != 201 or not isinstance(response, dict):
            raise CounterError(f"cannot open the count issue (HTTP {status})")
        return int(response["number"])
    number = int(issue["number"])
    status, _ = transport("PATCH", f"/repos/{CORE}/issues/{number}", {"body": body})
    if status != 200:
        raise CounterError(f"cannot update issue #{number} (HTTP {status})")
    return number


def _graduate(
    folded: Mapping[str, Mapping[str, Any]], start: str
) -> dict[str, dict[str, Any]]:
    """Fold ``recent`` ids older than the listing floor into ``through``.

    A recent id was folded while still inside a previous scan's OVERLAP window,
    so it had to be named exactly. Once the listing floor moves past the run's
    creation time the run is never listed again, so its id can collapse into
    the repository's ``through`` watermark and ``recent`` stays bounded.
    """

    out: dict[str, dict[str, Any]] = {}
    for repository, aggregate in folded.items():
        aggregate = dict(aggregate)
        keep: list[list[Any]] = []
        through = int(aggregate.get("through", 0))
        for pair in aggregate.get("recent", []):
            if str(pair[1]) < start:
                through = max(through, int(pair[0]))
            else:
                keep.append(list(pair))
        aggregate["through"] = through
        aggregate["recent"] = keep
        out[repository] = aggregate
    return out


Evidence = Callable[[str], None]


def _scan_point(
    now: str, start: str, unread: Sequence[Mapping[str, Any]], unlisted: bool
) -> str:
    """The snapshot's scan point when runs are left unread.

    The next scan lists runs created from ``scan point - OVERLAP`` on, so the
    point is set to make that the earliest creation time of a run this scan did
    not read: ``start`` itself when a repository was not listed at all. With
    nothing left unread it is ``now``.
    """
    created = [str(run["created_at"]) for run in unread]
    if unlisted:
        created.append(start)
    if not created:
        return now
    point = (_utc(min(created)) + OVERLAP).strftime(UTC_FORMAT)
    return min(now, point)


def _oldest_first(
    listings: Sequence[tuple[str, Sequence[Mapping[str, Any]]]],
) -> list[tuple[str, Mapping[str, Any]]]:
    """Every listed run, oldest first across repositories: (repository, run).

    Each repository's runs keep their run-id order (a repository's runs are
    read as a prefix of its listing, which the folded ``through`` watermark
    relies on); between repositories, the run created earliest is read first,
    ties going to the repository listed first.
    """

    return [
        (repository, run)
        for _, _, repository, run in heapq.merge(
            *(
                [(str(run["created_at"]), index, repository, run) for run in listing]
                for index, (repository, listing) in enumerate(listings)
            ),
            key=lambda item: (item[0], item[1]),
        )
    ]


def run(
    read: Transport,
    read_log: ReadLog,
    repositories: Sequence[str] | Mapping[str, str],
    since: str,
    creator: str,
    now: str,
    run_url: str,
    *,
    write: Transport,
    evidence: Evidence | None = None,
    clock: Callable[[], float] = time.monotonic,
    run_budget: int = SCAN_RUN_BUDGET,
    seconds_budget: float = SCAN_SECONDS_BUDGET,
    checkpoint_every: int = CHECKPOINT_EVERY,
) -> dict[str, Any]:
    """Read runs with ``read`` and ``read_log``; find and publish the issue with ``write``.

    ``repositories`` may map each repository to the rules digest now in force
    (``current_rules``, as ``main`` passes it): evidence classed under other
    rules is then ``retire``d before every fold, so the exit criterion
    measures only those rules. A plain sequence retires nothing.

    ``evidence`` receives the run table (every run's url and reasons) of each
    run this scan holds a record for, before the snapshot that may fold that
    run is posted: the issue never advances past evidence that is not already
    durable. A scan reads at most ``run_budget`` runs and stops reading after
    ``seconds_budget`` (by ``clock``); it checkpoints every ``checkpoint_every``
    runs read, and a scan that stops early posts a scan point from which the
    next scan reads every run it left.
    """
    started = clock()
    rules = dict(repositories) if isinstance(repositories, Mapping) else {}
    repositories = list(repositories)
    issue = find_issue(write, creator)
    previous = snapshot_of(str(issue.get("body") or "")) if issue else None
    kept = [dict(r) for r in (previous or {}).get("runs", [])]
    folded = dict((previous or {}).get("folded") or {})
    start = since
    if previous and previous.get("scanned"):
        rescan = _utc(str(previous["scanned"]))
        start = max(since, (rescan - OVERLAP).strftime(UTC_FORMAT))
        folded = _graduate(folded, start)
    known = {int(r["run"]) for r in kept}
    # Every run this scan holds a record for, before RETAIN_DAYS folds any: a
    # run first read on a recovery scan may fold at once, and its url and
    # reasons must still reach the job summary (AC-TASK-001-AUDIT).
    held = [dict(r) for r in kept]
    written: set[tuple[str, int]] = set()
    target: Mapping[str, Any] | None = issue

    def checkpoint(point: str) -> tuple[int, str, str]:
        """Write the evidence, then post the scan point: (issue, body, detail)."""
        nonlocal folded, kept, target
        if rules:
            kept, folded = retire(kept, folded, rules)
        aggregate, window = fold(folded, kept, now)
        body, detail, aggregate, window = bounded(
            aggregate, window, now, run_url, repositories, read=held, scan_point=point
        )
        listed: dict[tuple[str, int], Mapping[str, Any]] = {}
        for record in [*held, *window]:
            listed[(str(record["repository"]), int(record["run"]))] = record
        unwritten = [r for key, r in listed.items() if key not in written]
        if evidence is not None and unwritten:
            evidence("\n".join(_run_table(unwritten)))
        written.update(listed)
        number = publish(
            write, target, snapshot_checkpoint(point, window, aggregate, run_url)
        )
        target = {"number": number}
        folded, kept = aggregate, window
        return number, body, detail

    reads = 0
    pending = 0
    unread: list[Mapping[str, Any]] = []
    # Every repository is listed before any run is read, and the runs are read
    # oldest first across repositories (``_oldest_first``). The scan point is
    # global, so a budget spent on one repository's backlog while a later one
    # was never listed pinned it at ``start`` scan after scan: it never
    # advanced, and the snapshot never became fresh. Read oldest first, the
    # earliest unread run moves forward with every run read.
    listings = []
    for repository in repositories:
        aggregate = folded.get(repository) or {}
        through = int(aggregate.get("through", 0))
        recent = aggregate.get("recent", [])
        listings.append(
            (repository, unread_runs(read, repository, start, known, through, recent))
        )
    order = _oldest_first(listings)
    for position, (repository, listed_run) in enumerate(order):
        if reads >= run_budget or clock() - started >= seconds_budget:
            unread = [run for _, run in order[position:]]
            break
        record = read_run(read, read_log, repository, listed_run)
        reads += 1
        pending += 1
        if record is not None:
            kept.append(record)
            held.append(dict(record))
        if pending >= checkpoint_every:
            left = [run for _, run in order[position + 1 :]]
            checkpoint(_scan_point(now, start, left, False))
            pending = 0
    point = _scan_point(now, start, unread, False)
    number, body, detail = checkpoint(point)
    publish(write, {"number": number}, body)
    folded_runs = sum(sum(a["counts"].values()) for a in folded.values())
    return {
        "issue": number,
        "shadow_scope_empty": not repositories,
        "counts": tally(kept, folded),
        "runs": len(kept) + folded_runs,
        "detail": detail,
        "complete": not unread,
        "scan_point": point,
        "read": reads,
    }


def summary(result: Mapping[str, Any]) -> list[str]:
    lines = [
        f"CI-CLASS shadow mismatch count: issue #{result['issue']}, {result['runs']} run(s) recorded"
    ]
    for repository, c in sorted(result["counts"].items()):
        lines.append(
            f"- {repository}: {c['docs']} docs-classed run(s), {c['clean']} clean, "
            f"{c['docs_prs']} clean docs PR(s), "
            f"{c['mismatch']} mismatch(es), {c['unknown']} unknown, "
            f"{c['fallback']} fallback(s) ({_by_reason(c['fallback_by_reason'])}), "
            f"window {c['hours']} h; "
            f"exit criterion {'met' if c['exit_met'] else 'not met'}"
            + (
                " (historical: no repository is in shadow)"
                if c["docs_prs"] == 0 and result.get("shadow_scope_empty")
                else ""
            )
        )
    return lines


def job_summary_evidence(target: str | None) -> Evidence:
    """Append run tables to the job summary (the job log when there is none).

    A failed write raises ``CounterError``: ``run`` calls this before it posts
    the snapshot that may fold those runs, so the scan stops there and the
    issue does not advance past evidence that was not written.
    """

    def write(text: str) -> None:
        if not target:
            print(text)
            return
        try:
            with open(target, "a", encoding="utf-8") as handle:
                handle.write(text + "\n")
        except OSError as error:
            raise CounterError(
                f"cannot write the run table to the job summary ({error}); "
                "the snapshot is not advanced"
            ) from None

    return write


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="shadow_mismatch")
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("run")
    command.add_argument("--since", default=BACK_READ_SINCE)
    command.add_argument("--creator", required=True)
    command.add_argument("--run-url", default="")
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", args.since):
            raise CounterError(f"--since {args.since!r} is not an ISO UTC time")
        write_token = os.environ.get(WRITE_TOKEN_ENV, "")
        if not write_token:
            raise CounterError(f"{WRITE_TOKEN_ENV} is not set")
        repositories = shadow_repositories()
        read_token = os.environ.get(READ_TOKEN_ENV, "")
        # No shadow repository: nothing to read, and no read token is minted
        # (an empty repository list would mint one for the whole installation).
        if repositories and not read_token:
            raise CounterError(f"{READ_TOKEN_ENV} is not set")
        read = read_only(
            retrying(nightly_apply.http_transport(read_token, READ_PREFIX))
        )
        write = retrying(nightly_apply.http_transport(write_token, ISSUES_PREFIX))
        now = datetime.now(timezone.utc).strftime(UTC_FORMAT)
        result = run(
            read,
            http_log_reader(read_token),
            current_rules(repositories),
            args.since,
            args.creator,
            now,
            args.run_url,
            write=write,
            evidence=job_summary_evidence(os.environ.get("GITHUB_STEP_SUMMARY")),
        )
    except CounterError as error:
        print(f"::error title=shadow mismatch counter::{error}")
        return 1
    lines = summary(result)
    if not result.get("complete", True):
        lines.append(
            f"Partial scan: read budget reached; scan point {result['scan_point']}, "
            "the next scan reads the rest."
        )
    for line in lines:
        print(line)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

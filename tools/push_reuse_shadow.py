#!/usr/bin/env python3
"""What Core's push to main would save by reusing its merged pull request's runs.

A shadow (docs/receipt-reuse.md § Push reuse shadow, 2026-12-29): it records, it
skips nothing, and no check, ruleset, merge gate or other tool reads its record.
``.github/workflows/push-reuse-shadow.yml`` runs it after a push run of
``self-ci.yml`` or ``self-analysis.yml`` on the default branch has completed.

For the pushed revision it reads, with a read-only token:

* the one merged pull request GitHub names for it (``commits/{sha}/pulls``, the
  rule ``receipt_reuse.bind_push`` holds), from a head in this repository;
* the pushed revision's tree and the pull request head's tree, from GitHub's git
  database;
* the newest ``pull_request`` run of each of the two workflows on that head.

``would_reuse`` is true only when the trees are equal and both runs completed
with ``success`` no more than seven days ago. Anything missing, unreadable or
unexpected is ``would_reuse: false`` with the reason; nothing is ever assumed.
``actual`` is what the push's own runs of the two workflows concluded, so a week
of records can be compared: ``agrees`` is false when a push that would have been
reused did not pass.

The command always exits 0: a record is all it makes.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import receipt_reuse  # noqa: E402
from receipt_reuse import ReuseRefused  # noqa: E402

SCHEMA = "l9.push-reuse-shadow/v1"
RULE = "push_same_tree_as_merged_pull_request"
RECORD_FILE = "l9-push-reuse-shadow.json"
RECORD_DIR = "l9-push-reuse-shadow"
SHADOW_WORKFLOW = ".github/workflows/push-reuse-shadow.yml"
#: The two workflows a push to main runs again (self-ci.yml, self-analysis.yml).
WORKFLOWS = ("self-ci.yml", "self-analysis.yml")
SOURCE_EVENT = "pull_request"
PUSH_EVENT = "push"
#: What a later decision must settle and this record cannot: the runs API names
#: neither the image a run used nor the merge commit a pull-request run checked
#: out (``refs/pull/N/merge``), only the pull request's head.
NOT_COMPARED = (
    "the runner image of the source runs",
    "the tree of the merge ref the pull-request runs checked out",
)


def _reason(error: Exception) -> str:
    """One line: a refusal's own words, or the kind of failure."""

    text = str(error)
    if not isinstance(error, ReuseRefused):
        text = f"{type(error).__name__}: {text}"
    return " ".join(text.split())[:300]


def _same(left: Any, right: str) -> bool:
    return isinstance(left, str) and left.lower() == right.lower()


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def merged_pull_request(
    api: Any, repository: str, branch: str, sha: str
) -> tuple[int, str]:
    """``(number, head revision)`` of the one pull request ``sha`` merged, or raise."""

    pulls = api.json(f"repos/{repository}/commits/{sha}/pulls")
    if not isinstance(pulls, list):
        raise ReuseRefused("GitHub's answer for the pushed revision is not a list")
    merged = [
        pull
        for pull in pulls
        if isinstance(pull, dict)
        and pull.get("merged_at")
        and pull.get("merge_commit_sha") == sha
    ]
    if len(merged) != 1:
        raise ReuseRefused(
            f"the pushed revision merged {len(merged)} pull requests, not one"
        )
    pull = merged[0]
    base = _object(pull.get("base"))
    head = _object(pull.get("head"))
    base_repository = _object(base.get("repo"))
    head_repository = _object(head.get("repo"))
    if not _same(base_repository.get("full_name"), repository):
        raise ReuseRefused("the merged pull request's base is not this repository")
    if base.get("ref") != branch:
        raise ReuseRefused(f"the merged pull request's base is not {branch}")
    if not _same(head_repository.get("full_name"), repository):
        raise ReuseRefused("the merged pull request's head is not in this repository")
    number = pull.get("number")
    revision = head.get("sha")
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise ReuseRefused("the merged pull request has no number")
    if not isinstance(revision, str) or not receipt_reuse.SHA.match(revision):
        raise ReuseRefused("the merged pull request has no head revision")
    return number, revision


def newest_run(
    api: Any, repository: str, workflow: str, sha: str, event: str
) -> dict[str, Any] | None:
    """The newest run of ``workflow`` for ``event`` on ``sha``, or ``None``.

    Raises when the listing is unreadable or longer than one page, since the
    newest run could then be one that was not read."""

    query = urllib.parse.urlencode(
        {"head_sha": sha, "event": event, "per_page": receipt_reuse.RUNS_PAGE}
    )
    listing = api.json(f"repos/{repository}/actions/workflows/{workflow}/runs?{query}")
    runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
    total = listing.get("total_count") if isinstance(listing, dict) else None
    if not isinstance(runs, list) or not isinstance(total, int):
        raise ReuseRefused(f"the run list of {workflow} is unreadable")
    if isinstance(total, bool) or total > len(runs):
        raise ReuseRefused(f"the run list of {workflow} does not fit one page")
    kept = []
    for run in runs:
        if not isinstance(run, dict):
            raise ReuseRefused(f"the run list of {workflow} holds a non-object")
        number = run.get("id")
        if not isinstance(number, int) or isinstance(number, bool):
            raise ReuseRefused(f"a run of {workflow} has no id")
        head = run.get("head_repository")
        if (
            run.get("head_sha") == sha
            and run.get("event") == event
            and run.get("path") == f".github/workflows/{workflow}"
            and isinstance(head, dict)
            and _same(head.get("full_name"), repository)
        ):
            kept.append(run)
    return max(kept, key=lambda run: int(run["id"])) if kept else None


def _described(run: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "run_id": run.get("id"),
        "run_attempt": run.get("run_attempt"),
        "status": run.get("status"),
        "conclusion": run.get("conclusion"),
        "created_at": run.get("created_at"),
    }


def source_refusal(run: Mapping[str, Any] | None, now: datetime.datetime) -> str:
    """Why ``run`` proves nothing for the push, or ``""``."""

    if run is None:
        return "no pull-request run on the pull request's head"
    if run.get("status") != "completed":
        return f"the newest run is {run.get('status')!r}, not completed"
    if run.get("conclusion") != "success":
        return f"the newest run concluded {run.get('conclusion')!r}, not success"
    created = receipt_reuse._timestamp(run.get("created_at"))
    if created is None:
        return "the newest run has no readable creation time"
    age = now - created
    limit = datetime.timedelta(days=receipt_reuse.MAX_SOURCE_AGE_DAYS)
    if age > limit or age < datetime.timedelta(0):
        return f"the newest run is not from the last {limit.days} days"
    return ""


def decide(
    api: Any, repository: str, branch: str, sha: str, now: datetime.datetime
) -> dict[str, Any]:
    """The record's decision half. Never raises; a doubt is ``would_reuse: false``."""

    record: dict[str, Any] = {
        "schema": SCHEMA,
        "rule": RULE,
        "repository": repository,
        "branch": branch,
        "pushed_sha": sha,
        "pushed_tree": None,
        "pull_request": None,
        "pull_request_head": None,
        "pull_request_head_tree": None,
        "same_tree": None,
        "sources": {},
        "not_compared": list(NOT_COMPARED),
        "would_reuse": False,
        "reasons": [],
    }
    reasons: list[str] = record["reasons"]
    try:
        if not receipt_reuse.SHA.match(sha):
            raise ReuseRefused("the pushed revision is not a full revision")
        if not receipt_reuse.REPOSITORY.match(repository) or not branch:
            raise ReuseRefused("the repository or its default branch is not named")
        number, head = merged_pull_request(api, repository, branch, sha)
        record["pull_request"], record["pull_request_head"] = number, head
        record["pushed_tree"] = receipt_reuse._commit_tree(api, repository, sha)
        record["pull_request_head_tree"] = receipt_reuse._commit_tree(
            api, repository, head
        )
        record["same_tree"] = record["pushed_tree"] == record["pull_request_head_tree"]
        if not record["same_tree"]:
            reasons.append("the pushed tree is not the pull request head's tree")
        for workflow in WORKFLOWS:
            try:
                run = newest_run(api, repository, workflow, head, SOURCE_EVENT)
                refusal = source_refusal(run, now)
                entry = _described(run) if run is not None else {}
            except Exception as error:  # noqa: BLE001 - one unread source refuses
                refusal, entry = _reason(error), {}
            record["sources"][workflow] = {**entry, "refusal": refusal or None}
            if refusal:
                reasons.append(f"{workflow}: {refusal}")
    except Exception as error:  # noqa: BLE001 - a record is all this makes
        reasons.append(_reason(error))
    # True only on proof: both trees read and equal, and every source accepted.
    record["would_reuse"] = (
        not reasons
        and record["same_tree"] is True
        and set(record["sources"]) == set(WORKFLOWS)
    )
    return record


def actual(api: Any, repository: str, sha: str) -> dict[str, Any]:
    """What the push's own runs of the two workflows say now. Never raises."""

    out: dict[str, Any] = {}
    for workflow in WORKFLOWS:
        try:
            run = newest_run(api, repository, workflow, sha, PUSH_EVENT)
            out[workflow] = _described(run) if run is not None else {"status": None}
        except Exception as error:  # noqa: BLE001 - recorded, never decided on
            out[workflow] = {"status": None, "unreadable": _reason(error)}
    return out


def agreement(would_reuse: bool, runs: Mapping[str, Mapping[str, Any]]) -> bool | None:
    """Whether a push that would have been reused passed; ``None`` when no reuse
    was proposed or one of its runs has not finished with a verdict."""

    if not would_reuse:
        return None
    verdicts = [(run.get("status"), run.get("conclusion")) for run in runs.values()]
    if any(verdict == ("completed", "failure") for verdict in verdicts):
        return False
    if all(verdict == ("completed", "success") for verdict in verdicts):
        return True
    return None


def build(
    api: Any, repository: str, branch: str, sha: str, now: datetime.datetime
) -> dict[str, Any]:
    record = decide(api, repository, branch, sha, now)
    record["actual"] = actual(api, repository, sha)
    record["agrees"] = agreement(record["would_reuse"], record["actual"])
    record["recorded_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return record


def summary(record: Mapping[str, Any]) -> str:
    sha = str(record.get("pushed_sha"))[:12]
    if record.get("would_reuse"):
        word = {True: "agrees", False: "MISMATCH", None: "not yet comparable"}[
            record.get("agrees")
        ]
        return (
            f"push reuse shadow: {sha} would reuse pull request "
            f"#{record.get('pull_request')} (same tree, both runs green): {word}"
        )
    reasons = "; ".join(record.get("reasons") or ["no reason recorded"])
    return f"push reuse shadow: {sha} would not reuse: {reasons}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("record",))
    parser.parse_args(argv)
    env = dict(os.environ)
    try:
        record = build(
            receipt_reuse.Api("https://api.github.com", env.get("GH_TOKEN", "")),
            env.get("GITHUB_REPOSITORY", "").strip(),
            env.get("PUSH_BRANCH", "").strip(),
            env.get("PUSH_SHA", "").strip(),
            datetime.datetime.now(datetime.timezone.utc),
        )
        out = Path(env["RUNNER_TEMP"]) / RECORD_DIR
        out.mkdir(parents=True, exist_ok=True)
        (out / RECORD_FILE).write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        line = summary(record)
        print(line)
        if env.get("GITHUB_STEP_SUMMARY"):
            with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception as error:  # noqa: BLE001 - a record is all this makes
        print(f"push reuse shadow: not recorded: {_reason(error)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

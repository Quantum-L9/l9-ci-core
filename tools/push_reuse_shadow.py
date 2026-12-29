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
* the newest ``pull_request`` run of each of the two workflows on that head;
* for ``self-ci.yml``, the selection each test lane of that pull-request run
  uploaded (``l9-test-selection-<lane>``, written by
  ``tools/render_test_modules.py --select``): how many of the lane's modules it
  ran, on which tree, and which it left out.

Each workflow gets its own decision in ``decisions``, ``would_reuse`` or
``would_run`` with named ``reason_codes``:

``self-ci.yml``
    ``would_reuse`` only when the trees are equal, the pull-request run completed
    with ``success`` no more than seven days ago, and every lane the push runs
    was run in full (N of N modules) on the pushed tree. A scoped lane is
    refused by the rule live reuse already holds
    (``receipt_reuse.check_scope``: a scoped source proves no push) and the
    record keeps its complement: the modules and tests the pull request did not
    run, which is what running only the complement on push could save.
``self-analysis.yml``
    ``would_run``, ``profile_differs``: the push runs profile ``merge`` and the
    pull request ``pr_fast``, and nothing in Core shows one proves the other.

``would_reuse`` at the top is true only when every workflow would reuse.
Anything missing, unreadable or unexpected is ``would_run`` with the reason;
nothing is ever assumed. ``actual`` is what the push's own runs concluded, and
each decision's ``comparison`` says whether a proposed reuse agreed with it
(``agrees``, ``mismatch``, ``push_run_cancelled``, ``push_run_unfinished``, or
``not_proposed``). ``push_duties`` names what a reused push would still owe.

``record`` always exits 0: a record is all it makes. ``summarize`` reads a
directory of records and reports, per workflow, how often reuse was sound and
what the complement adds up to.
"""

from __future__ import annotations

import argparse
import datetime
import io
import json
import os
import sys
import urllib.parse
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import receipt_reuse  # noqa: E402
import render_test_modules  # noqa: E402
from receipt_reuse import ReuseRefused  # noqa: E402

SCHEMA = "l9.push-reuse-shadow/v2"
#: Superseded: a v1 record decided from run conclusions alone and never read what
#: the pull-request run selected, so its ``would_reuse`` is unqualified. Four of
#: the first day's eight were scoped runs (docs/receipt-reuse.md, 2026-12-29).
OLD_SCHEMAS = frozenset({"l9.push-reuse-shadow/v1"})
SUMMARY_SCHEMA = "l9.push-reuse-shadow-summary/v1"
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
#: The second is compared once every lane's selection names the tree it ran on.
MERGE_REF_TREE = NOT_COMPARED[1]
SELF_CI = "self-ci.yml"
SELF_ANALYSIS = "self-analysis.yml"
#: The lanes a push of self-ci.yml runs whole, and the artifact each lane's job
#: uploads its selection in (self-ci.yml "Keep the selection").
LANES = render_test_modules.LANES
SELECTION_SCHEMA = render_test_modules.SELECTION_SCHEMA
SELECTION_ARTIFACT_PREFIX = "l9-test-selection-"
MAX_SELECTION_BYTES = 1024 * 1024
#: self-analysis.yml's ``profile:`` expression, by event.
PROFILES = {SOURCE_EVENT: "pr_fast", PUSH_EVENT: "merge"}
#: What a push whose self-ci.yml run was reused would still have to run or
#: carry: its Sonar job reads the coverage reports of that same run.
PUSH_DUTIES = ("sonar_coverage",)
WOULD_REUSE = "would_reuse"
WOULD_RUN = "would_run"
# Reason codes of a ``would_run``.
PUSH_NOT_BOUND = "push_not_bound"
TREE_DIFFERS = "tree_differs"
SOURCE_RUN_NOT_PASSED = "source_run_not_passed"
SELECTION_UNREADABLE = "selection_unreadable"
SELECTION_OTHER_TREE = "selection_other_tree"
SCOPED_PULL_REQUEST_RUN = "scoped_pull_request_run"
PROFILE_DIFFERS = "profile_differs"
# What a proposed reuse is compared with.
AGREES = "agrees"
MISMATCH = "mismatch"
PUSH_RUN_CANCELLED = "push_run_cancelled"
PUSH_RUN_UNFINISHED = "push_run_unfinished"
NOT_PROPOSED = "not_proposed"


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


def _count(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def lane_selection(
    api: Any, repository: str, run: Mapping[str, Any], lane: str
) -> dict[str, Any]:
    """What ``run`` selected of ``lane``, from the artifact its job uploaded, or raise.

    Only a pull-request selection whose numbers agree with each other is
    returned: ``full`` is believed only with N of N modules and none left out."""

    run_id = run.get("id")
    name = f"{SELECTION_ARTIFACT_PREFIX}{lane}"
    listing = api.json(
        f"repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100"
    )
    artifacts = listing.get("artifacts") if isinstance(listing, dict) else None
    matches = [
        item
        for item in artifacts or []
        if isinstance(item, dict) and item.get("name") == name
    ]
    if len(matches) != 1:
        raise ReuseRefused(f"run {run_id} has no single artifact {name}")
    if matches[0].get("expired"):
        raise ReuseRefused(f"artifact {name} has expired")
    data = api.read(
        f"repos/{repository}/actions/artifacts/{matches[0].get('id')}/zip",
        MAX_SELECTION_BYTES,
    )
    member = f"{lane}.json"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.getinfo(member).file_size > MAX_SELECTION_BYTES:
                raise ReuseRefused(f"{member} is too large")
            selection = json.loads(archive.read(member))
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as error:
        raise ReuseRefused(f"artifact {name} holds no readable {member}") from error
    if not isinstance(selection, dict) or selection.get("schema") != SELECTION_SCHEMA:
        raise ReuseRefused(f"{member} is not a {SELECTION_SCHEMA} record")
    if selection.get("lane") != lane or selection.get("event") != SOURCE_EVENT:
        raise ReuseRefused(f"{member} is not this lane's pull-request selection")
    selected, total = _count(selection.get("selected")), _count(selection.get("total"))
    left, full = selection.get("not_selected"), selection.get("full")
    if selected is None or not total or selected > total or not isinstance(full, bool):
        raise ReuseRefused(f"{member} does not say how much of the lane ran")
    if not isinstance(left, list) or not all(isinstance(item, str) for item in left):
        raise ReuseRefused(f"{member} does not list what it left out")
    if len(left) != total - selected or full != (selected == total):
        raise ReuseRefused(f"{member} disagrees with itself")
    tree = selection.get("tree")
    if not isinstance(tree, str) or not receipt_reuse.SHA.match(tree):
        raise ReuseRefused(f"{member} names no tree")
    return selection


def scope_refusal(record: Mapping[str, Any], lane: str, full: bool) -> str:
    """Why a pull-request lane run of this scope proves no push, or ``""``.

    The rule is live reuse's own (``receipt_reuse.check_scope``), asked as a
    push asks it: the key carries the Core tree only a push has."""

    tree = str(record.get("pushed_tree"))
    key = receipt_reuse.Key(
        repository=str(record.get("repository")),
        pull_request=int(record.get("pull_request") or 0),
        tree=tree,
        core_sha=str(record.get("pushed_sha")),
        matrix_id=lane,
        runner_image="",
        core_tree=tree,
        source_head_sha=str(record.get("pull_request_head")),
    )
    source = receipt_reuse.Source(
        0,
        "",
        str(record.get("pull_request_head")),
        tree,
        scope_rule="full" if full else "scoped",
    )
    try:
        receipt_reuse.check_scope(key, source)
    except ReuseRefused as refusal:
        return str(refusal)
    return ""


def judge_lane(
    record: Mapping[str, Any], lane: str, selection: Mapping[str, Any]
) -> dict[str, Any]:
    """One lane of the pull-request run against the push that runs it whole."""

    selected, total = int(selection["selected"]), int(selection["total"])
    counted = selection.get("tests_defined")
    ran = _count(counted.get("selected")) if isinstance(counted, dict) else None
    every = _count(counted.get("total")) if isinstance(counted, dict) else None
    tests = every - ran if ran is not None and every is not None else None
    entry: dict[str, Any] = {
        "selected": selected,
        "total": total,
        "full": bool(selection["full"]),
        "tree": selection["tree"],
        "reason": str(selection.get("reason"))[:300],
        # What the pull request did not run of this lane; unknown is None.
        "complement": {
            "modules": total - selected,
            "tests_defined": tests if tests is None or tests >= 0 else None,
        },
        "refusal": None,
        "detail": None,
    }
    if selection["tree"] != record.get("pushed_tree"):
        entry["refusal"] = SELECTION_OTHER_TREE
        entry["detail"] = "the pull-request run tested another tree than the push"
        return entry
    refusal = scope_refusal(record, lane, entry["full"])
    if refusal:
        entry["refusal"], entry["detail"] = SCOPED_PULL_REQUEST_RUN, refusal
    return entry


def judge_self_ci(
    api: Any, record: Mapping[str, Any], run: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """Every lane's entry for an accepted pull-request run. Never raises."""

    lanes: dict[str, dict[str, Any]] = {}
    for lane in LANES:
        try:
            selection = lane_selection(api, str(record["repository"]), run, lane)
            lanes[lane] = judge_lane(record, lane, selection)
        except Exception as error:  # noqa: BLE001 - an unread lane is not full
            lanes[lane] = {"refusal": SELECTION_UNREADABLE, "detail": _reason(error)}
    return lanes


def _add(codes: list[str], code: str) -> None:
    if code not in codes:
        codes.append(code)


def decide(
    api: Any, repository: str, branch: str, sha: str, now: datetime.datetime
) -> dict[str, Any]:
    """The record's decision half. Never raises; a doubt is ``would_run``."""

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
        "decisions": {},
        "push_duties": list(PUSH_DUTIES),
        "profiles": {SELF_ANALYSIS: dict(PROFILES)},
        "not_compared": list(NOT_COMPARED),
        "would_reuse": False,
        "reasons": [],
    }
    reasons: list[str] = record["reasons"]
    codes: dict[str, list[str]] = {workflow: [] for workflow in WORKFLOWS}
    lanes: dict[str, dict[str, Any]] = {}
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
                _add(codes[workflow], TREE_DIFFERS)
        for workflow in WORKFLOWS:
            run = None
            try:
                run = newest_run(api, repository, workflow, head, SOURCE_EVENT)
                refusal = source_refusal(run, now)
                entry = _described(run) if run is not None else {}
            except Exception as error:  # noqa: BLE001 - one unread source refuses
                refusal, entry = _reason(error), {}
            record["sources"][workflow] = {**entry, "refusal": refusal or None}
            if refusal:
                reasons.append(f"{workflow}: {refusal}")
                _add(codes[workflow], SOURCE_RUN_NOT_PASSED)
            elif workflow == SELF_CI and run is not None:
                lanes = judge_self_ci(api, record, run)
                for lane, judged in lanes.items():
                    if judged["refusal"]:
                        reasons.append(f"{workflow}: {lane}: {judged['detail']}")
                        _add(codes[workflow], judged["refusal"])
        if PROFILES[SOURCE_EVENT] != PROFILES[PUSH_EVENT]:
            reasons.append(
                f"{SELF_ANALYSIS}: the push runs profile {PROFILES[PUSH_EVENT]}, "
                f"the pull request {PROFILES[SOURCE_EVENT]}"
            )
            _add(codes[SELF_ANALYSIS], PROFILE_DIFFERS)
    except Exception as error:  # noqa: BLE001 - a record is all this makes
        reasons.append(_reason(error))
        for workflow in WORKFLOWS:
            _add(codes[workflow], PUSH_NOT_BOUND)
    # Reuse only on proof: both trees read and equal, the source accepted, and
    # for self-ci.yml every lane read and run in full on the pushed tree.
    for workflow in WORKFLOWS:
        proven = (
            not codes[workflow]
            and record["same_tree"] is True
            and workflow in record["sources"]
            and (workflow != SELF_CI or set(lanes) == set(LANES))
        )
        if not proven and not codes[workflow]:
            codes[workflow].append(PUSH_NOT_BOUND)
        record["decisions"][workflow] = {
            "decision": WOULD_REUSE if proven else WOULD_RUN,
            "reason_codes": list(codes[workflow]),
        }
    record["decisions"][SELF_CI]["lanes"] = lanes
    if lanes and all("tree" in judged for judged in lanes.values()):
        record["not_compared"].remove(MERGE_REF_TREE)
    record["complement"] = complement(lanes)
    record["would_reuse"] = all(
        decision["decision"] == WOULD_REUSE for decision in record["decisions"].values()
    )
    return record


def complement(lanes: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """What the pull-request run left out, over the lanes that were read.

    ``tests_defined`` is ``None`` when a lane that left modules out did not
    count their tests: an unknown is never added up as zero."""

    read = [judged["complement"] for judged in lanes.values() if "complement" in judged]
    tests = [part["tests_defined"] for part in read if part["modules"]]
    return {
        "lanes_read": len(read),
        "modules": sum(part["modules"] for part in read),
        "tests_defined": None if None in tests else sum(tests),
    }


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


def comparison(proposed: bool, runs: Iterable[Mapping[str, Any]]) -> str:
    """A proposed reuse against what the push's own runs concluded.

    A push run the next push cancelled has no verdict: it is named
    (``push_run_cancelled``), never counted as agreement or as a mismatch."""

    if not proposed:
        return NOT_PROPOSED
    verdicts = [(run.get("status"), run.get("conclusion")) for run in runs]
    if any(verdict == ("completed", "failure") for verdict in verdicts):
        return MISMATCH
    if verdicts and all(verdict == ("completed", "success") for verdict in verdicts):
        return AGREES
    if any(verdict == ("completed", "cancelled") for verdict in verdicts):
        return PUSH_RUN_CANCELLED
    return PUSH_RUN_UNFINISHED


def agreement(would_reuse: bool, runs: Mapping[str, Mapping[str, Any]]) -> bool | None:
    """Whether a push that would have been reused passed; ``None`` when no reuse
    was proposed or one of its runs has not finished with a verdict."""

    return {AGREES: True, MISMATCH: False}.get(comparison(would_reuse, runs.values()))


def build(
    api: Any, repository: str, branch: str, sha: str, now: datetime.datetime
) -> dict[str, Any]:
    record = decide(api, repository, branch, sha, now)
    record["actual"] = actual(api, repository, sha)
    for workflow, decision in record["decisions"].items():
        decision["comparison"] = comparison(
            decision["decision"] == WOULD_REUSE, [record["actual"].get(workflow) or {}]
        )
    record["comparison"] = comparison(record["would_reuse"], record["actual"].values())
    record["agrees"] = agreement(record["would_reuse"], record["actual"])
    record["recorded_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return record


def summary(record: Mapping[str, Any]) -> str:
    sha = str(record.get("pushed_sha"))[:12]
    parts = []
    for workflow, decision in (record.get("decisions") or {}).items():
        if decision.get("decision") == WOULD_REUSE:
            word = str(decision.get("comparison") or "not yet compared")
            if word == MISMATCH:
                word = "MISMATCH"
            parts.append(f"{workflow} would reuse ({word})")
        else:
            codes = ", ".join(decision.get("reason_codes") or ["no reason recorded"])
            parts.append(f"{workflow} would run ({codes})")
    left = record.get("complement") or {}
    if left.get("modules"):
        tests = left.get("tests_defined")
        parts.append(
            f"the pull request left out {left['modules']} modules "
            f"({'an unknown number of' if tests is None else tests} tests defined)"
        )
    if not parts:
        parts = list(record.get("reasons") or ["no reason recorded"])
    return (
        f"push reuse shadow: {sha} pull request #{record.get('pull_request')}: "
        + "; ".join(parts)
    )


# --- a directory of records ------------------------------------------------------


def load_records(folder: Path) -> tuple[list[dict[str, Any]], int]:
    """Every record under ``folder``, and how many files were not one."""

    records, unread = [], 0
    for path in sorted(folder.rglob("*.json")):
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unread += 1
            continue
        known = isinstance(loaded, dict) and (
            loaded.get("schema") == SCHEMA or loaded.get("schema") in OLD_SCHEMAS
        )
        if known and isinstance(loaded.get("pushed_sha"), str):
            records.append(loaded)
        else:
            unread += 1
    return records, unread


def _finished(record: Mapping[str, Any]) -> int:
    runs = record.get("actual")
    values = runs.values() if isinstance(runs, dict) else []
    return sum(1 for run in values if _object(run).get("status") == "completed")


def latest_per_push(records: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """One record per pushed revision: this schema before a superseded one, then
    the one that saw more of the push's runs finish, then the later one."""

    best: dict[str, Mapping[str, Any]] = {}
    for record in records:
        rank = (
            record.get("schema") == SCHEMA,
            _finished(record),
            str(record.get("recorded_at")),
        )
        held = best.get(str(record["pushed_sha"]))
        if held is None or rank > (
            held.get("schema") == SCHEMA,
            _finished(held),
            str(held.get("recorded_at")),
        ):
            best[str(record["pushed_sha"])] = record
    return [best[sha] for sha in sorted(best)]


def aggregate(records: Sequence[Mapping[str, Any]], unread: int = 0) -> dict[str, Any]:
    """What a set of records says: per workflow, how often whole-run reuse was
    proposed and whether the push agreed; why the others would run; and what the
    scoped pull-request runs left out, which is what running only the complement
    on push could save.

    A push counts once under each of its reason codes. A superseded record's
    ``would_reuse`` was decided without reading scope: it is counted apart
    (``unqualified``) and never as a reuse."""

    pushes = latest_per_push(records)
    workflows: dict[str, dict[str, Any]] = {
        workflow: {
            WOULD_REUSE: 0,
            WOULD_RUN: 0,
            "would_run_by_reason": {},
            "comparison": {},
            "unsound": 0,
        }
        for workflow in WORKFLOWS
    }
    lanes: dict[str, dict[str, int]] = {
        lane: {"scoped_pushes": 0, "modules": 0, "tests_defined": 0, "uncounted": 0}
        for lane in LANES
    }
    out: dict[str, Any] = {
        "schema": SUMMARY_SCHEMA,
        "records": len(records),
        "unread_files": unread,
        "pushes": len(pushes),
        "unqualified": 0,
        "whole_push_would_reuse": 0,
        "workflows": workflows,
        "complement": {"scoped_pushes": 0, "modules": 0, "tests_defined": 0},
        "complement_by_lane": lanes,
        "push_duties": {duty: 0 for duty in PUSH_DUTIES},
    }
    for record in pushes:
        if record.get("schema") != SCHEMA:
            out["unqualified"] += 1
            continue
        out["whole_push_would_reuse"] += record.get("would_reuse") is True
        decisions = _object(record.get("decisions"))
        for workflow, tally in workflows.items():
            decision = _object(decisions.get(workflow))
            if decision.get("decision") == WOULD_REUSE:
                tally[WOULD_REUSE] += 1
                word = str(decision.get("comparison") or PUSH_RUN_UNFINISHED)
                tally["comparison"][word] = tally["comparison"].get(word, 0) + 1
                tally["unsound"] += word == MISMATCH
                continue
            tally[WOULD_RUN] += 1
            for code in decision.get("reason_codes") or [PUSH_NOT_BOUND]:
                by_reason = tally["would_run_by_reason"]
                by_reason[str(code)] = by_reason.get(str(code), 0) + 1
        if _object(decisions.get(SELF_CI)).get("decision") == WOULD_REUSE:
            for duty in record.get("push_duties") or []:
                if duty in out["push_duties"]:
                    out["push_duties"][duty] += 1
        scoped = False
        for lane, judged in _object(
            _object(decisions.get(SELF_CI)).get("lanes")
        ).items():
            left = _object(_object(judged).get("complement"))
            modules = _count(left.get("modules"))
            if lane not in lanes or not modules:
                continue
            scoped = True
            lanes[lane]["scoped_pushes"] += 1
            lanes[lane]["modules"] += modules
            tests = _count(left.get("tests_defined"))
            lanes[lane]["tests_defined"] += tests or 0
            lanes[lane]["uncounted"] += tests is None
            out["complement"]["modules"] += modules
            out["complement"]["tests_defined"] += tests or 0
        out["complement"]["scoped_pushes"] += scoped
    return out


def report(total: Mapping[str, Any]) -> str:
    lines = [
        f"push reuse shadow: {total['pushes']} pushes in {total['records']} records"
        f" ({total['unqualified']} only in superseded records, not judged;"
        f" {total['unread_files']} files unread)",
        f"whole push would reuse: {total['whole_push_would_reuse']}",
    ]
    for workflow, tally in total["workflows"].items():
        compared = ", ".join(
            f"{word} {count}" for word, count in sorted(tally["comparison"].items())
        )
        reasons = ", ".join(
            f"{code} {count}"
            for code, count in sorted(tally["would_run_by_reason"].items())
        )
        lines.append(
            f"{workflow}: would reuse {tally[WOULD_REUSE]} ({compared or 'none'});"
            f" unsound {tally['unsound']};"
            f" would run {tally[WOULD_RUN]} ({reasons or 'none'})"
        )
    left = total["complement"]
    lines.append(
        f"complement: {left['scoped_pushes']} pushes followed a scoped pull-request"
        f" run that left out {left['modules']} modules,"
        f" {left['tests_defined']} tests defined"
    )
    for lane, tally in total["complement_by_lane"].items():
        lines.append(
            f"  {lane}: {tally['scoped_pushes']} pushes, {tally['modules']} modules,"
            f" {tally['tests_defined']} tests defined"
            f" ({tally['uncounted']} lanes uncounted)"
        )
    for duty, count in total["push_duties"].items():
        lines.append(
            f"still owed by a reused self-ci.yml push: {duty} ({count} pushes)"
        )
    return "\n".join(lines)


def record_command(env: Mapping[str, str]) -> int:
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("record", "summarize"))
    parser.add_argument("--records", type=Path, help="summarize: a folder of records")
    parser.add_argument("--json", action="store_true", help="summarize: print JSON")
    arguments = parser.parse_args(argv)
    if arguments.command == "record":
        return record_command(dict(os.environ))
    if arguments.records is None or not arguments.records.is_dir():
        print("push reuse shadow: --records must name a folder of records")
        return 2
    total = aggregate(*load_records(arguments.records))
    print(
        json.dumps(total, indent=2, sort_keys=True) if arguments.json else report(total)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

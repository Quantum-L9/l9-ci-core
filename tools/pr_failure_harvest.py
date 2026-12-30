#!/usr/bin/env python3
"""Record what the Resolver would build from failed pull-request runs.

Record only (docs/pr-failure-harvest.md, AGENTS.md section 103, 2026-12-29):
nothing here is sent to the Intelligence ingress, and no check, ruleset, merge
gate or nightly verdict reads what it writes.

A pull-request or merge-queue run of Core's check executes in the consumer
repository, so a ``workflow_run`` listener in Core never sees it, and only
Core's two nightly workflows reach the corpus. ``pr-failure-harvest.yml`` runs
this tool once a day, outside every verdict:

``plan``
    For each repository of the nightly set (``tools/nightly_sink.py``
    ``nightly_entries``, the one reading of ``.l9/promotion-canary.json``) that
    is proven public (``tools/target_visibility.py``),
    lists the runs of event ``pull_request`` or ``merge_group`` created in the
    look-back window that completed with ``failure``. The runs API reports a
    run at its latest attempt, so a run is planned once, at that attempt.
    Newest first, at most :data:`PER_REPOSITORY_CAP` per repository and
    :data:`TOTAL_CAP` in all; what a cap drops is counted and named. A
    repository that cannot be listed is ``not_harvested`` with the reason,
    never zero failures. Writes the matrix (empty string when nothing is
    planned, which the workflow's ``if:`` reads) and a plan record.

``artifacts``
    Counts this run's ``resolver-feedback-built-*`` artifacts, so the workflow
    downloads only when there is one.

``record``
    Joins the plan record, each leg's conclusion and the reduced records the
    Resolver's build-only call uploaded into ONE nightly record: per
    repository the failed runs seen, the runs handed on, the events built per
    category, the legs that built nothing and why, and what was not harvested.
    Every value copied from a reduced record is checked against its contract
    shape first. No log text, path or branch name is read or written.

``compare``
    Sets a hand classification (a TSV with ``run_id`` and ``class``) beside a
    directory of nightly records: per run whether it was harvested, the built
    categories, and whether :data:`CLASS_CATEGORIES` makes them agree. Also
    lists every failure fingerprint that carries more than one event id.

``mode``
    Prints the mode ``.l9/pr-failure-harvest.json`` declares. ``forward`` is
    refused: forwarding is not built.

Reads api.github.com only, with read-only tokens. Standard library only.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly_apply  # noqa: E402
import nightly_sink  # noqa: E402
import target_visibility  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CONFIG = Path(".l9/pr-failure-harvest.json")
CONFIG_SCHEMA = "l9.pr-failure-harvest/v1"
PLAN_SCHEMA = "l9.pr-failure-harvest-plan/v1"
RECORD_SCHEMA = "l9.pr-failure-harvest-record/v1"
COMPARE_SCHEMA = "l9.pr-failure-harvest-compare/v1"
#: The Resolver's reduced record (resolver-feedback.yml, ``publish: false``).
BUILT_SCHEMA = "l9.resolver-feedback-built-record/v1"
BUILT_PREFIX = "resolver-feedback-built-"
MODE_OFF = "off"
MODE_RECORD = "record"
#: Named so the loader can refuse it by name. It is not a mode of this tool.
MODE_FORWARD = "forward"
MODES = (MODE_OFF, MODE_RECORD)
EVENTS = ("pull_request", "merge_group")
DEFAULT_HOURS = 24
MAX_HOURS = 168
PER_REPOSITORY_CAP = 25
#: GitHub refuses a matrix of more than 256 jobs.
TOTAL_CAP = 100
#: Run objects are large; the transport reads at most 5 MB of one response.
PAGE_SIZE = 50
PAGES = 4
PUBLIC_TOKEN_ENV = "L9_HARVEST_TOKEN"
PRIVATE_TOKEN_ENV = "L9_HARVEST_PRIVATE_TOKEN"
#: The calling job's name in pr-failure-harvest.yml; ``record`` finds a leg's
#: conclusion by it. tests/tools/test_pr_failure_harvest.py holds the two equal.
LEG_NAME = "Harvest {slug} {run_id}"
LEG_NAME_EXPRESSION = "Harvest ${{ matrix.slug }} ${{ matrix.run_id }}"

REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
SHA = re.compile(r"[0-9a-f]{40}")
RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
WORKFLOW_PATH = re.compile(r"\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml")
NAME = re.compile(r"[a-z][a-z0-9_]{0,99}")
EVENT_ID = re.compile(r"feedback_event_[0-9a-f]{64}")
FINGERPRINT = re.compile(r"failure_[0-9a-f]{64}")
COUNTS = (
    "finding_count",
    "contract_count",
    "entity_count",
    "related_test_count",
    "limitation_count",
)
EVENT_NAMES = (
    "event_type",
    "category",
    "confidence_bucket",
    "terminal_state",
    "validation_result",
)

#: The Resolver's closed category vocabulary
#: (schemas/resolver/ci-failure-classification.schema.json).
CATEGORIES = frozenset(
    {
        "test_failure",
        "lint_failure",
        "type_failure",
        "compilation",
        "dependency",
        "configuration",
        "generated_file_drift",
        "infrastructure",
        "security_failure",
        "code_scanning_ratchet",
        "unsupported",
    }
)
#: Hand class -> the categories that agree with it. A category in
#: :data:`UNDECIDABLE` for the class neither agrees nor disagrees: the Resolver
#: reads one run, so it cannot tell a flake from a real test failure, and
#: ``unsupported`` is a failure it did not classify.
CLASS_CATEGORIES: dict[str, frozenset[str]] = {
    "real defect": frozenset(
        {
            "test_failure",
            "lint_failure",
            "type_failure",
            "compilation",
            "dependency",
            "configuration",
            "generated_file_drift",
            "security_failure",
        }
    ),
    "flake": frozenset({"infrastructure"}),
    "infrastructure": frozenset({"infrastructure"}),
    "policy gate": frozenset({"code_scanning_ratchet", "security_failure"}),
}
UNDECIDABLE: dict[str, frozenset[str]] = {
    "real defect": frozenset({"unsupported"}),
    "flake": frozenset({"unsupported", "test_failure"}),
    "infrastructure": frozenset({"unsupported"}),
    "policy gate": frozenset({"unsupported"}),
}

Transport = nightly_apply.Transport
TransportFor = Callable[[str, bool], Transport | None]


class HarvestError(Exception):
    """The harvest cannot be planned, recorded or compared as asked."""


# --- mode -----------------------------------------------------------------------


def load_mode(root: Path = ROOT) -> str:
    """``off`` or ``record``. A set kill switch is ``off``; ``forward`` is refused."""
    try:
        data = json.loads((root / CONFIG).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise HarvestError(f"{CONFIG} unreadable: {error}") from error
    if (
        not isinstance(data, dict)
        or set(data) != {"schema", "kill_switch", "mode"}
        or data["schema"] != CONFIG_SCHEMA
        or not isinstance(data["kill_switch"], bool)
        or not isinstance(data["mode"], str)
    ):
        raise HarvestError(
            f"{CONFIG} must be exactly schema {CONFIG_SCHEMA}, kill_switch "
            "(true or false) and mode"
        )
    if data["mode"] == MODE_FORWARD:
        raise HarvestError(
            f"{CONFIG} mode {MODE_FORWARD!r} is refused: forwarding harvested "
            "events is not built (docs/pr-failure-harvest.md, switch-on evidence)"
        )
    if data["mode"] not in MODES:
        raise HarvestError(f"{CONFIG} mode must be one of {', '.join(MODES)}")
    return MODE_OFF if data["kill_switch"] else str(data["mode"])


# --- plan -----------------------------------------------------------------------


def slug_of(repository: str) -> str:
    """Core's matrix slug; the Resolver names its artifact with the same one."""
    return re.sub(r"[^a-z0-9]+", "-", repository.lower()).strip("-")


def _stamp(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _refusal(status: int) -> str:
    return "network" if status == 0 else f"http_{status}"


def list_failed_runs(
    transport: Transport, repository: str, since: str
) -> tuple[list[dict[str, Any]] | None, str]:
    """The window's failed pull-request and merge-queue runs, or why not.

    ``None`` with a reason when any page cannot be read or is not the runs
    listing: a partial listing is never passed off as the whole one.
    """
    found: dict[str, dict[str, Any]] = {}
    for event in EVENTS:
        for page in range(1, PAGES + 1):
            status, response = transport(
                "GET",
                f"/repos/{repository}/actions/runs?event={event}&status=failure"
                f"&created=%3E%3D{since}&per_page={PAGE_SIZE}&page={page}",
                None,
            )
            if status != 200:
                return None, _refusal(status)
            batch = (
                response.get("workflow_runs") if isinstance(response, dict) else None
            )
            if not isinstance(batch, list):
                return None, "unexpected_response"
            for run in batch:
                planned = _planned_run(run, since)
                if planned is not None:
                    found[planned["run_id"]] = planned
            if len(batch) < PAGE_SIZE:
                break
        else:
            return None, "too_many_runs_to_list"
    ordered = sorted(
        found.values(),
        key=lambda run: (run["created_at"], int(run["run_id"])),
        reverse=True,
    )
    return ordered, ""


def _planned_run(run: Any, since: str) -> dict[str, Any] | None:
    """One completed failed run of a harvested event, or None.

    The listing is filtered by the API; every condition is checked again here,
    so a cancelled, successful or running run never reaches a leg.
    """
    if not isinstance(run, dict):
        return None
    run_id, attempt = run.get("id"), run.get("run_attempt")
    created = run.get("created_at")
    if (
        run.get("status") != "completed"
        or run.get("conclusion") != "failure"
        or run.get("event") not in EVENTS
        or isinstance(run_id, bool)
        or not isinstance(run_id, int)
        or not RUN_ID.fullmatch(str(run_id))
        or isinstance(attempt, bool)
        or not isinstance(attempt, int)
        or attempt < 1
        or not isinstance(created, str)
        or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created)
        or created < since
        or not SHA.fullmatch(str(run.get("head_sha")))
    ):
        return None
    path = str(run.get("path") or "").split("@", 1)[0]
    return {
        "run_id": str(run_id),
        "attempt": attempt,
        "event": str(run["event"]),
        "head_sha": str(run["head_sha"]),
        "workflow_path": path if WORKFLOW_PATH.fullmatch(path) else "",
        "created_at": created,
    }


def env_transports(env: Mapping[str, str]) -> TransportFor:
    """Each repository read with its declared token, bound to its own path."""

    def transport_for(repository: str, private: bool) -> Transport | None:
        token = env.get(PRIVATE_TOKEN_ENV if private else PUBLIC_TOKEN_ENV, "")
        if not token:
            return None
        return nightly_apply.http_transport(token, f"/repos/{repository}/")

    return transport_for


def plan(
    root: Path,
    only: str,
    hours: int,
    now: datetime.datetime,
    transport_for: TransportFor,
    visibility: target_visibility.Visibility,
    own: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The matrix and the plan record.

    On a public host only repositories proven public are read, planned or named
    (AGENTS.md §111); ``targets_omitted`` counts the rest. ``own`` is the calling
    repository, harvested alone when it runs this on itself (§113).
    """
    if isinstance(hours, bool) or not 1 <= hours <= MAX_HOURS:
        raise HarvestError(f"hours must be 1 to {MAX_HOURS}")
    mode = load_mode(root)
    since = _stamp(now - datetime.timedelta(hours=hours))
    record: dict[str, Any] = {
        "schema": PLAN_SCHEMA,
        "mode": mode,
        "forwarded": False,
        "window": {"since": since, "until": _stamp(now), "hours": hours},
        "caps": {"per_repository": PER_REPOSITORY_CAP, "total": TOTAL_CAP},
        "targets_omitted": 0,
        "repositories": [],
    }
    if mode == MODE_OFF:
        return {"include": []}, record
    try:
        chosen = target_visibility.select(
            [own] if own else nightly_sink.nightly_entries(root, only), visibility
        )
    except nightly_sink.SinkError as error:
        raise HarvestError(str(error)) from error
    record["targets_omitted"] = chosen.omitted
    kept: list[tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]] = []
    for entry in chosen.kept:
        repository, private = str(entry["repository"]), bool(entry["private"])
        row: dict[str, Any] = {"repository": repository, "private": private}
        record["repositories"].append(row)
        transport = transport_for(repository, private)
        runs, reason = (
            (None, "no_token")
            if transport is None
            else list_failed_runs(transport, repository, since)
        )
        if runs is None:
            # Never a zero: the counts stay absent.
            row.update(state="not_harvested", reason=reason)
            continue
        row.update(
            state="harvested",
            failed_runs=len(runs),
            runs=[],
            dropped=[
                {"run_id": run["run_id"], "reason": "per_repository_cap"}
                for run in runs[PER_REPOSITORY_CAP:]
            ],
        )
        kept.append((entry, row, runs[:PER_REPOSITORY_CAP]))
    include: list[dict[str, Any]] = []
    # Rank by rank across repositories, so the total cap takes each
    # repository's newest runs before any repository's older ones.
    for rank in range(PER_REPOSITORY_CAP):
        for entry, row, runs in kept:
            if rank >= len(runs):
                continue
            run = runs[rank]
            if len(include) >= TOTAL_CAP:
                row["dropped"].append({"run_id": run["run_id"], "reason": "total_cap"})
                continue
            private = bool(entry["private"])
            row["runs"].append(
                {
                    "run_id": run["run_id"],
                    "attempt": run["attempt"],
                    "event": run["event"],
                }
            )
            include.append(
                {
                    "repository": entry["repository"],
                    "slug": slug_of(str(entry["repository"])),
                    "run_id": run["run_id"],
                    "attempt": run["attempt"],
                    # A private repository's workflow file name stays out of
                    # this public repository's run.
                    "workflow_path": "" if private else run["workflow_path"],
                    "head_sha": run["head_sha"],
                    "private": private,
                }
            )
    for _, row, _ in kept:
        row["planned"] = len(row["runs"])
        row["dropped_by_cap"] = len(row["dropped"])
    return {"include": include}, record


# --- record ---------------------------------------------------------------------


def _count(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def read_built(path: Path) -> dict[str, Any] | None:
    """One reduced record, every field checked; None when it is not one.

    Only fields of the closed shapes are copied on: nothing free-text from a
    harvested repository can reach the nightly record through here.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        target, events = data["target"], data["events"]
        if (
            data["schema"] != BUILT_SCHEMA
            or data["published"] is not False
            or not REPOSITORY.fullmatch(target["repository"])
            or not RUN_ID.fullmatch(target["run_id"])
            or not _count(target["run_attempt"])
            or not isinstance(events, list)
        ):
            return None
        state = data["acquisition"]["terminal_state"]
        if state is not None and not NAME.fullmatch(state):
            return None
        built = []
        for event in events:
            if (
                not EVENT_ID.fullmatch(event["event_id"])
                or not FINGERPRINT.fullmatch(event["fingerprint"])
                or not all(NAME.fullmatch(event[key]) for key in EVENT_NAMES)
                or not all(_count(event[key]) for key in COUNTS)
            ):
                return None
            built.append({key: event[key] for key in ("event_id", "fingerprint")})
            built[-1].update({key: event[key] for key in (*EVENT_NAMES, *COUNTS)})
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {
        "repository": target["repository"],
        "run_id": target["run_id"],
        "attempt": target["run_attempt"],
        "acquisition": state,
        "events": sorted(built, key=lambda event: str(event["event_id"])),
    }


def read_built_directory(directory: Path) -> tuple[list[dict[str, Any]], int]:
    """Every reduced record under ``directory``, and how many files were refused."""
    found, refused = [], 0
    for path in sorted(directory.rglob("*.json")) if directory.is_dir() else []:
        built = read_built(path)
        if built is None:
            refused += 1
        else:
            found.append(built)
    return found, refused


def leg_conclusion(jobs: Sequence[Mapping[str, Any]] | None, name: str) -> str:
    """A leg's conclusion from the run's jobs; ``unknown`` when they were not read.

    GitHub joins a called workflow's job to its caller's with `` / ``, on both sides
    here: the leg calls the Resolver, and a repository may call this workflow.
    """
    if jobs is None:
        return "unknown"
    found = {
        str(job.get("conclusion") or job.get("status") or "unknown")
        for job in jobs
        if name in str(job.get("name", "")).split(" / ")
    }
    if not found:
        return "not_run"
    for worst in ("failure", "timed_out", "cancelled", "skipped"):
        if worst in found:
            return worst
    return "success" if found == {"success"} else sorted(found)[0]


def _why_nothing_built(built: Mapping[str, Any] | None, conclusion: str) -> str:
    if built is None:
        # The call ended before the Resolver wrote its record.
        return f"leg_{conclusion}_without_record"
    state = built["acquisition"]
    if state is None:
        return "acquisition_without_report"
    if state != "evidence_ready":
        # insufficient_log_evidence: incomplete or expired logs.
        # remote_operation_failed: the run could not be read.
        return f"acquisition_{state}"
    return "evidence_ready_but_no_event_built"


def record(
    plan_record: Mapping[str, Any],
    built: Sequence[Mapping[str, Any]],
    jobs: Sequence[Mapping[str, Any]] | None,
    *,
    refused_files: int = 0,
    generated_at: str = "",
    source_run: str = "",
) -> dict[str, Any]:
    """The nightly record."""
    if plan_record.get("schema") != PLAN_SCHEMA:
        raise HarvestError(f"the plan record must declare schema {PLAN_SCHEMA}")
    omitted = plan_record.get("targets_omitted", 0)
    if not _count(omitted):
        raise HarvestError("the plan record's targets_omitted is not a count")
    by_target = {
        (str(b["repository"]).lower(), b["run_id"], b["attempt"]): b for b in built
    }
    repositories = []
    totals: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    for planned in plan_record["repositories"]:
        repository = str(planned["repository"])
        if planned["state"] != "harvested":
            totals["repositories_not_harvested"] += 1
            repositories.append(
                {
                    "repository": repository,
                    "state": "not_harvested",
                    "reason": planned["reason"],
                }
            )
            continue
        runs, not_built = [], []
        per_category: Counter[str] = Counter()
        for run in planned["runs"]:
            found = by_target.get((repository.lower(), run["run_id"], run["attempt"]))
            conclusion = leg_conclusion(
                jobs,
                LEG_NAME.format(slug=slug_of(repository), run_id=run["run_id"]),
            )
            events = list(found["events"]) if found else []
            row = {
                "run_id": run["run_id"],
                "attempt": run["attempt"],
                "event": run["event"],
                "leg": conclusion,
                "state": "built" if events else "not_built",
                "events": events,
            }
            if not events:
                row["reason"] = _why_nothing_built(found, conclusion)
                not_built.append({"run_id": run["run_id"], "reason": row["reason"]})
            per_category.update(str(event["category"]) for event in events)
            runs.append(row)
        built_runs = sum(1 for row in runs if row["state"] == "built")
        events_built = sum(per_category.values())
        repositories.append(
            {
                "repository": repository,
                "state": "harvested",
                "failed_runs_seen": planned["failed_runs"],
                "runs_handed_on": len(runs),
                "runs_built": built_runs,
                "events_built": events_built,
                "events_by_category": dict(sorted(per_category.items())),
                "not_built": not_built,
                "dropped_by_cap": len(planned["dropped"]),
                "dropped": list(planned["dropped"]),
                "runs": runs,
            }
        )
        totals["repositories_harvested"] += 1
        totals["failed_runs_seen"] += planned["failed_runs"]
        totals["runs_handed_on"] += len(runs)
        totals["runs_built"] += built_runs
        totals["runs_not_built"] += len(not_built)
        totals["events_built"] += events_built
        totals["dropped_by_cap"] += len(planned["dropped"])
        categories.update(per_category)
    keys = (
        "repositories_harvested",
        "repositories_not_harvested",
        "failed_runs_seen",
        "runs_handed_on",
        "runs_built",
        "runs_not_built",
        "events_built",
        "dropped_by_cap",
    )
    return {
        "schema": RECORD_SCHEMA,
        "mode": plan_record["mode"],
        "forwarded": False,
        "generated_at": generated_at,
        "source_run": source_run,
        "window": plan_record["window"],
        # False: the totals cover the harvested repositories only.
        "complete": totals["repositories_not_harvested"] == 0
        and omitted == 0
        and jobs is not None,
        # Repositories this public repository may not name (AGENTS.md §111).
        "targets_omitted": omitted,
        "legs_read": jobs is not None,
        "reduced_records_refused": refused_files,
        "totals": {key: totals[key] for key in keys},
        "events_by_category": dict(sorted(categories.items())),
        "repositories": repositories,
    }


def summary(night: Mapping[str, Any]) -> str:
    """The step-summary table of one nightly record."""
    lines = [
        "## Pull-request failure harvest (record only; nothing is forwarded)",
        "",
        f"Mode `{night['mode']}`, window {night['window']['since']} to "
        f"{night['window']['until']}.",
        "",
        "| Repository | Failed runs | Handed on | Built | Events | Not built | Capped |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in night["repositories"]:
        if row["state"] != "harvested":
            lines.append(
                f"| {row['repository']} | not harvested: {row['reason']} | | | | | |"
            )
            continue
        why = Counter(item["reason"] for item in row["not_built"])
        reasons = ", ".join(f"{reason} ({n})" for reason, n in sorted(why.items()))
        lines.append(
            f"| {row['repository']} | {row['failed_runs_seen']} | "
            f"{row['runs_handed_on']} | {row['runs_built']} | {row['events_built']} | "
            f"{reasons or '0'} | {row['dropped_by_cap']} |"
        )
    by_category = ", ".join(
        f"{category} {n}" for category, n in night["events_by_category"].items()
    )
    lines += ["", f"Events by category: {by_category or 'none'}."]
    if not night["legs_read"]:
        lines.append("The legs' conclusions could not be read; each is `unknown`.")
    return "\n".join(lines) + "\n"


# --- compare --------------------------------------------------------------------


def normal_class(value: str) -> str:
    return " ".join(re.sub(r"[_-]+", " ", value).lower().split())


def read_classification(path: Path) -> list[dict[str, str]]:
    """The hand classification: a TSV whose header names ``run_id`` and ``class``."""
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            if not {"run_id", "class"} <= set(reader.fieldnames or ()):
                raise HarvestError(f"{path} needs the columns run_id and class")
            rows = [
                {
                    "run_id": (row.get("run_id") or "").strip(),
                    "class": normal_class(row.get("class") or ""),
                }
                for row in reader
            ]
    except (OSError, csv.Error, UnicodeDecodeError) as error:
        raise HarvestError(f"{path} unreadable: {error}") from error
    for row in rows:
        if not RUN_ID.fullmatch(row["run_id"]):
            raise HarvestError(f"{path}: run_id {row['run_id']!r} is not a run id")
    return rows


def read_records(directory: Path) -> list[dict[str, Any]]:
    """Every nightly record under ``directory``, oldest first."""
    found = []
    for path in sorted(directory.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("schema") == RECORD_SCHEMA:
            found.append(data)
    return sorted(found, key=lambda data: str(data.get("generated_at", "")))


def agreement(hand: str, categories: Sequence[str]) -> str:
    """``agree``, ``disagree``, ``undecidable`` or ``unknown_class``."""
    if hand not in CLASS_CATEGORIES:
        return "unknown_class"
    if any(category in CLASS_CATEGORIES[hand] for category in categories):
        return "agree"
    if all(category in UNDECIDABLE[hand] for category in categories):
        return "undecidable"
    return "disagree"


def compare(
    classification: Sequence[Mapping[str, str]], records: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The hand classes beside what the records hold for the same run ids."""
    seen: dict[str, dict[str, Any]] = {}
    fingerprints: dict[str, dict[str, set[str]]] = {}
    for night in records:
        for repository in night.get("repositories", []):
            if repository.get("state") != "harvested":
                continue
            for dropped in repository["dropped"]:
                seen.setdefault(
                    dropped["run_id"],
                    {"harvested": False, "reason": dropped["reason"], "events": []},
                )
            for run in repository["runs"]:
                # A later record of the same run replaces an earlier one.
                seen[run["run_id"]] = {
                    "harvested": run["state"] == "built",
                    "reason": run.get("reason", ""),
                    "events": run["events"],
                }
                for event in run["events"]:
                    ids = fingerprints.setdefault(event["fingerprint"], {})
                    ids.setdefault(event["event_id"], set()).add(run["run_id"])
    rows = []
    tally: Counter[str] = Counter()
    for entry in classification:
        found = seen.get(entry["run_id"])
        categories = sorted(
            {str(event["category"]) for event in (found or {}).get("events", [])}
        )
        if found is None:
            verdict, why = "not_harvested", "not_in_any_record"
        elif not found["harvested"]:
            verdict, why = "not_harvested", str(found["reason"])
        else:
            verdict, why = agreement(entry["class"], categories), ""
        tally[verdict] += 1
        rows.append(
            {
                "run_id": entry["run_id"],
                "class": entry["class"],
                "harvested": bool(found and found["harvested"]),
                "reason": why,
                "categories": categories,
                "agreement": verdict,
            }
        )
    duplicates = [
        {
            "fingerprint": fingerprint,
            "event_ids": sorted(ids),
            "run_ids": sorted({run for runs in ids.values() for run in runs}, key=int),
        }
        for fingerprint, ids in sorted(fingerprints.items())
        if len(ids) > 1
    ]
    verdicts = ("agree", "disagree", "undecidable", "unknown_class", "not_harvested")
    return {
        "schema": COMPARE_SCHEMA,
        "records": len(records),
        "classified_runs": len(rows),
        "totals": {verdict: tally[verdict] for verdict in verdicts},
        "disagreements": [row for row in rows if row["agreement"] == "disagree"],
        "duplicate_fingerprints": duplicates,
        "runs": rows,
    }


# --- command line ---------------------------------------------------------------


def _write_output(values: Mapping[str, str]) -> None:
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    target = os.environ.get("GITHUB_OUTPUT", "")
    if target:
        with open(target, "a", encoding="utf-8") as stream:
            stream.write(lines)
    else:
        sys.stdout.write(lines)


def _write_json(path: str, data: Mapping[str, Any]) -> None:
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def _hours(value: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,2}", value.strip()):
        raise HarvestError(f"hours must be 1 to {MAX_HOURS}")
    return int(value)


def _cmd_plan(args: argparse.Namespace) -> int:
    only = args.repository.strip()
    if only and not REPOSITORY.fullmatch(only):
        raise HarvestError("repository must be owner/name")
    try:
        own = target_visibility.own_target(os.environ, PUBLIC_TOKEN_ENV)
    except target_visibility.VisibilityError as error:
        raise HarvestError(str(error)) from error
    now = datetime.datetime.now(datetime.timezone.utc)
    matrix, plan_record = plan(
        ROOT,
        only,
        _hours(args.hours),
        now,
        env_transports(os.environ),
        target_visibility.from_env(os.environ, PUBLIC_TOKEN_ENV),
        own,
    )
    _write_json(args.output, plan_record)
    if plan_record.get("targets_omitted"):
        print(
            "::warning title=Pull-request failure harvest::"
            f"{plan_record['targets_omitted']} declared target(s) left out: not "
            "proven public"
        )
    for row in plan_record["repositories"]:
        if row["state"] == "harvested":
            print(
                f"{row['repository']}: {row['failed_runs']} failed, "
                f"{row['planned']} planned, {row['dropped_by_cap']} over the cap"
            )
        else:
            print(
                f"::warning title=Pull-request failure harvest::{row['repository']} "
                f"was not harvested: {row['reason']}"
            )
    # Empty string, never an empty include: the harvest job's `if:` reads it,
    # as nightly-sink.yml's does.
    _write_output(
        {
            "matrix": json.dumps(matrix, separators=(",", ":"))
            if matrix["include"]
            else "",
            "mode": plan_record["mode"],
        }
    )
    return 0


def _own_run(args: argparse.Namespace) -> tuple[Transport, str] | None:
    token = os.environ.get(PUBLIC_TOKEN_ENV, "")
    if (
        not token
        or not REPOSITORY.fullmatch(args.host_repository)
        or not RUN_ID.fullmatch(args.host_run_id)
    ):
        return None
    base = f"/repos/{args.host_repository}/actions/runs/{args.host_run_id}"
    return nightly_apply.http_transport(token, base), base


def _pages(transport: Transport, path: str, key: str) -> list[dict[str, Any]] | None:
    found: list[dict[str, Any]] = []
    for page in range(1, 11):
        status, response = transport("GET", f"{path}per_page=100&page={page}", None)
        batch = response.get(key) if isinstance(response, dict) else None
        if status != 200 or not isinstance(batch, list):
            return None
        found.extend(item for item in batch if isinstance(item, dict))
        if len(batch) < 100:
            return found
    return None


def _cmd_artifacts(args: argparse.Namespace) -> int:
    own = _own_run(args)
    artifacts = _pages(own[0], f"{own[1]}/artifacts?", "artifacts") if own else None
    if artifacts is None:
        print(
            "::warning title=Pull-request failure harvest::this run's artifacts "
            "could not be listed; no reduced record is read"
        )
    found = sum(
        str(artifact.get("name", "")).startswith(BUILT_PREFIX)
        for artifact in artifacts or []
    )
    print(f"reduced records: {found}")
    _write_output({"found": str(found)})
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    try:
        plan_record = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise HarvestError(f"plan record {args.plan} unreadable: {error}") from error
    if not isinstance(plan_record, dict):
        raise HarvestError(f"plan record {args.plan} is not an object")
    own = _own_run(args)
    jobs = _pages(own[0], f"{own[1]}/jobs?filter=latest&", "jobs") if own else None
    built, refused = read_built_directory(Path(args.built))
    night = record(
        plan_record,
        built,
        jobs,
        refused_files=refused,
        generated_at=_stamp(datetime.datetime.now(datetime.timezone.utc)),
        source_run=args.host_run_id if own else "",
    )
    _write_json(args.output, night)
    text = summary(night)
    target = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if target:
        with open(target, "a", encoding="utf-8") as stream:
            stream.write(text)
    else:
        sys.stdout.write(text)
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    report = compare(
        read_classification(Path(args.classification)),
        read_records(Path(args.records)),
    )
    _write_json(args.output, report)
    totals = report["totals"]
    print(
        f"{report['classified_runs']} classified run(s) against "
        f"{report['records']} record(s): "
        + ", ".join(f"{key} {value}" for key, value in totals.items())
        + f"; {len(report['duplicate_fingerprints'])} fingerprint(s) with more "
        "than one event id",
        file=sys.stderr,
    )
    return 0


def _cmd_mode(args: argparse.Namespace) -> int:
    del args
    print(load_mode(ROOT))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    planner = commands.add_parser("plan")
    planner.add_argument("--repository", default="")
    planner.add_argument("--hours", default=str(DEFAULT_HOURS))
    planner.add_argument("--output", default="")
    planner.set_defaults(run=_cmd_plan)
    for name, run in (("artifacts", _cmd_artifacts), ("record", _cmd_record)):
        command = commands.add_parser(name)
        command.add_argument("--host-repository", default="")
        command.add_argument("--host-run-id", default="")
        command.set_defaults(run=run)
        if name == "record":
            command.add_argument("--plan", required=True)
            command.add_argument("--built", required=True)
            command.add_argument("--output", default="")
    comparer = commands.add_parser("compare")
    comparer.add_argument("--classification", required=True)
    comparer.add_argument("--records", required=True)
    comparer.add_argument("--output", default="")
    comparer.set_defaults(run=_cmd_compare)
    commands.add_parser("mode").set_defaults(run=_cmd_mode)
    args = parser.parse_args(argv)
    try:
        return int(args.run(args))
    except HarvestError as error:
        print(f"::error title=Pull-request failure harvest::{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

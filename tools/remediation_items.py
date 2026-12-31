#!/usr/bin/env python3
"""Remediation items: one GitHub issue per actionable nightly failure.

The nightly sink keeps one rolling tracker per repository
(``tools/nightly_sink.py``). A tracker says how much is open; it is not a unit
of work. This module publishes the units: one issue per failure a person or an
agent can fix on its own, found again by a key and closed by later evidence.

Three feeds use the one engine (:func:`reconcile`):

``run``
    A completed workflow run, read after the fact through the REST API. Every
    job that did not succeed is one item, keyed by workflow and job, whatever
    step it stopped at: a failure before any verdict or receipt exists is still
    a failed job. A later run in which the same job succeeds closes the item.
    For a nightly full suite leg the Analyze receipt is the authority
    (``analyze_receipt.enforce``): it classifies the failure, and a leg whose
    receipt proves no suite ran never closes an item. A failure-harvest leg in
    a repository's own night is no item (AGENTS.md section 103): it is counted in
    the run's summary, and an item an earlier version opened for one is closed.

``security``
    The counted code scanning alerts and known vulnerabilities of one
    repository, grouped by scanner and rule. Advisory and waived findings are
    excluded by the sink before they reach this module. A successful scan with
    no occurrence left in a group closes its item.

Deterministic throughout: no model, no heuristics over text. Identity is a
SHA-256 over fixed fields; the same input always yields the same issues.

An item is recognised by its hidden marker and its creator, across every page
of the repository's issues, open or closed. A recurrence reopens the same
issue; it never opens a second one. The body is rewritten in place; a comment
is written only when an item opens again or closes, so a job that fails every
thirty minutes adds nothing after the first failure.

Standard library only; run with ``python3 -I``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import analyze_receipt  # noqa: E402
import nightly_apply  # noqa: E402

Transport = nightly_apply.Transport

TOKEN_ENV = "L9_REMEDIATION_ITEMS_TOKEN"
#: Optional second token that reads the run and its jobs, when the token that
#: writes issues is not granted Actions read.
READ_TOKEN_ENV = "L9_REMEDIATION_ITEMS_READ_TOKEN"
SCHEMA = "l9-remediation-item/v1"
MARKER = re.compile(
    r"<!-- l9-remediation-item/v1 kind=([a-z-]+) key=([0-9a-f]{64}) -->"
)
KINDS = ("run", "security")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
#: A matrix leg names the repository it ran for at the end of its job name
#: ("Full suite Quantum-L9/SEO-Bot", "Nightly Quantum-L9/l9-deploy").
LEG = re.compile(r"(?:^|\s)([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+)$")
#: Conclusions that mean the job did not do its work.
FAILED = frozenset({"failure", "timed_out", "cancelled", "startup_failure"})
#: Events a fork cannot cause. ``workflow_run`` matches a workflow by name
#: only, so a pull request's same-named workflow must never open or close an
#: item (the reasoning of core-nightly-feedback.yml).
TRUSTED_EVENTS = frozenset({"schedule", "workflow_dispatch", "repository_dispatch"})
#: A job that says in its own name that it does not block is not actionable.
ADVISORY = "(advisory)"
WHOLE_RUN = "(workflow run)"
CORE_REPOSITORY = "Quantum-L9/l9-ci-core"
SUITE_LEG = "Full suite "
#: A nightly leg's name and the Core workflow whose job it is.
CORE_LEGS = {
    SUITE_LEG: ".github/workflows/nightly-full-suite.yml",
    "Nightly ": ".github/workflows/nightly-sink.yml",
}
#: The harvest as a run of a repository's own night names it (REST
#: ``referenced_workflows``), and the job of ``self-nightly.yml`` that calls it.
HARVEST_WORKFLOW = f"{CORE_REPOSITORY}/.github/workflows/pr-failure-harvest.yml@"
HARVEST_JOB = "harvest"
#: The leg's own name, ``pr-failure-harvest.yml`` ``jobs.harvest.name``.
HARVEST_LEG = re.compile(r"Harvest (?P<slug>[a-z0-9]+(?:-[a-z0-9]+)*) [1-9][0-9]{0,19}")
#: The end of the first line of a run item's body (:func:`_job_item`).
ITEM_JOB_END = "** did not succeed."
#: Labels applied when the target repository already has them. None is
#: created: whether the publishing identity may create labels is not assumed.
LABELS = {"run": ("ci", "bug"), "security": ("security",)}
MAX_BODY = 60_000
MAX_LISTED = 50
#: New issues one reconcile may open in one repository. GitHub limits content
#: creation; the rest open on later runs, in the same deterministic order.
MAX_NEW = 20
RECEIPT_PREFIX = "l9-core-analyze-receipt-"
FAILURE_SIDECAR = "l9-repository-verification-failure.json"
RATE_LIMITED = frozenset({403, 429})


class ItemError(Exception):
    """A remediation item could not be read or written."""


@dataclass(frozen=True)
class Item:
    """One remediation item as it should stand after this evidence."""

    kind: str
    key: str
    title: str
    body: str
    #: One line of evidence, written as a comment when the item opens again.
    evidence: str = ""
    #: Sort order among items to open when the per-run limit applies.
    weight: int = 0


@dataclass
class Plan:
    """What one piece of evidence says about one repository's items."""

    desired: list[Item] = field(default_factory=list)
    #: (kind, key) -> the evidence that the failure is gone.
    resolved: dict[tuple[str, str], str] = field(default_factory=dict)
    #: Why an item the creator opened should never have been one, or ``""``.
    retired: Callable[[Mapping[str, Any]], str] | None = None


def item_key(kind: str, *parts: str) -> str:
    """The identity of an item: SHA-256 over its kind and fixed fields."""
    if kind not in KINDS:
        raise ItemError(f"unknown item kind {kind!r}")
    text = "\n".join((SCHEMA, kind, *parts))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def marker(kind: str, key: str) -> str:
    return f"<!-- {SCHEMA} kind={kind} key={key} -->"


def _bounded(text: str) -> str:
    return text if len(text) <= MAX_BODY else text[: MAX_BODY - 20] + "\n\n(truncated)"


def full_body(item: Item) -> str:
    """The issue body: the item's text, then its marker."""
    return _bounded(item.body.rstrip()) + "\n\n" + marker(item.kind, item.key) + "\n"


def _reason(status: int, response: Any) -> str:
    message = ""
    if isinstance(response, Mapping) and isinstance(response.get("message"), str):
        message = ": " + " ".join(response["message"].split())[:300]
    return f"HTTP {status}{message}"


# --- reading what exists ------------------------------------------------------


def existing_items(
    transport: Transport, repository: str, creator: str, inherited: str = ""
) -> dict[tuple[str, str], dict[str, Any]]:
    """Every item this creator opened in the repository, open or closed.

    Keyed by (kind, key). Two issues with one key should never exist; if they
    do, the newest wins, as the rolling tracker's lookup decides. ``inherited`` is
    the identity that opened them before the repository ran its own nightly.
    """
    found = existing_items(transport, repository, inherited) if inherited else {}
    page = 1
    while True:
        status, response = transport(
            "GET",
            f"/repos/{repository}/issues?state=all"
            f"&creator={nightly_apply._quote(creator)}&per_page=100&page={page}",
            None,
        )
        if status != 200 or not isinstance(response, list):
            raise ItemError(
                f"cannot list issues of {repository} ({_reason(status, response)})"
            )
        for issue in response:
            if not isinstance(issue, dict) or "pull_request" in issue:
                continue
            match = MARKER.search(str(issue.get("body") or ""))
            if match is None:
                continue
            identity = (match.group(1), match.group(2))
            held = found.get(identity)
            if held is None or int(issue["number"]) > int(held["number"]):
                found[identity] = issue
        if len(response) < 100:
            return found
        page += 1


def _existing_labels(transport: Transport, repository: str) -> set[str]:
    """The repository's label names; an unreadable list is no labels."""
    names: set[str] = set()
    page = 1
    while page <= 10:
        status, response = transport(
            "GET", f"/repos/{repository}/labels?per_page=100&page={page}", None
        )
        if status != 200 or not isinstance(response, list):
            return names
        names.update(str(label.get("name")) for label in response if label.get("name"))
        if len(response) < 100:
            break
        page += 1
    return names


# --- the engine ---------------------------------------------------------------


def _comment(transport: Transport, repository: str, number: int, text: str) -> None:
    status, response = transport(
        "POST", f"/repos/{repository}/issues/{number}/comments", {"body": text}
    )
    if status != 201:
        raise ItemError(
            f"cannot comment on {repository}#{number} ({_reason(status, response)})"
        )


def _patch(
    transport: Transport, repository: str, number: int, change: Mapping[str, object]
) -> None:
    status, response = transport(
        "PATCH", f"/repos/{repository}/issues/{number}", change
    )
    if status != 200:
        raise ItemError(
            f"cannot update {repository}#{number} ({_reason(status, response)})"
        )


def reconcile(
    transport: Transport,
    repository: str,
    creator: str,
    plan: Plan,
    *,
    authoritative: Sequence[str] = (),
    close_evidence: str = "",
    max_new: int = MAX_NEW,
    inherited: str = "",
) -> dict[str, Any]:
    """Make the repository's items match the plan; report what changed.

    ``authoritative`` names kinds whose desired set is complete: an open item
    of such a kind that the plan no longer desires is closed with
    ``close_evidence``. For every other kind only ``plan.resolved`` closes, and
    ``plan.retired`` closes an item of ``creator`` that should not exist.
    """
    if not REPOSITORY.fullmatch(repository):
        raise ItemError(f"invalid repository {repository!r}")
    held = existing_items(transport, repository, creator, inherited)
    desired = {(item.kind, item.key): item for item in plan.desired}
    result: dict[str, Any] = {
        "repository": repository,
        "opened": [],
        "reopened": [],
        "updated": [],
        "unchanged": [],
        "closed": [],
        "deferred": 0,
        "rate_limited": False,
    }
    to_open: list[Item] = []
    for identity, item in sorted(desired.items()):
        issue = held.get(identity)
        if issue is None:
            to_open.append(item)
            continue
        number = int(issue["number"])
        body = full_body(item)
        if issue.get("state") == "closed":
            _patch(
                transport,
                repository,
                number,
                {"title": item.title, "body": body, "state": "open"},
            )
            _comment(
                transport,
                repository,
                number,
                "Reopened: the failure recurred. " + item.evidence,
            )
            result["reopened"].append(number)
        elif str(issue.get("body") or "") != body or issue.get("title") != item.title:
            _patch(transport, repository, number, {"title": item.title, "body": body})
            result["updated"].append(number)
        else:
            result["unchanged"].append(number)

    closing: dict[tuple[str, str], str] = {
        identity: evidence
        for identity, evidence in plan.resolved.items()
        if identity not in desired
    }
    for identity in held:
        if identity[0] in authoritative and identity not in desired:
            closing.setdefault(identity, close_evidence)
    for identity, evidence in sorted(closing.items()):
        issue = held.get(identity)
        if issue is None or issue.get("state") != "open":
            continue
        number = int(issue["number"])
        _comment(
            transport,
            repository,
            number,
            "Closed by evidence: " + (evidence or "the failure no longer occurs."),
        )
        _patch(
            transport,
            repository,
            number,
            {"state": "closed", "state_reason": "completed"},
        )
        result["closed"].append(number)

    for identity, issue in sorted(held.items()) if plan.retired else ():
        if (
            identity in desired
            or issue.get("state") != "open"
            or (issue.get("user") or {}).get("login") != creator
        ):
            continue
        why = plan.retired(issue) if plan.retired else ""
        if not why:
            continue
        number = int(issue["number"])
        _comment(transport, repository, number, "Closed: " + why)
        _patch(
            transport,
            repository,
            number,
            {"state": "closed", "state_reason": "not_planned"},
        )
        result["closed"].append(number)

    to_open.sort(key=lambda item: (-item.weight, item.kind, item.key))
    labels: set[str] | None = None
    for index, item in enumerate(to_open):
        if index >= max_new:
            result["deferred"] = len(to_open) - index
            break
        if labels is None:
            labels = _existing_labels(transport, repository)
        payload: dict[str, object] = {"title": item.title, "body": full_body(item)}
        wanted = [name for name in LABELS.get(item.kind, ()) if name in labels]
        if wanted:
            payload["labels"] = wanted
        status, response = transport("POST", f"/repos/{repository}/issues", payload)
        if status in RATE_LIMITED and result["opened"]:
            # Content creation is rate limited. What is left opens on the
            # next run; nothing already written is lost.
            result["rate_limited"] = True
            result["deferred"] = len(to_open) - index
            break
        if status != 201 or not isinstance(response, dict):
            raise ItemError(
                f"cannot open an item in {repository} ({_reason(status, response)})"
            )
        result["opened"].append(int(response["number"]))
    return result


# --- feed: a completed workflow run -------------------------------------------


def eligible(
    run: Mapping[str, Any], default_branch: str, current: str = ""
) -> tuple[bool, str]:
    """Whether a run may open or close items, and why not.

    ``current`` is the run this tool runs in, as its last job: that one is still
    going, and its finished jobs are read (AGENTS.md §113).
    """
    if run.get("status") != "completed" and str(run.get("id")) != current:
        return False, "the run is not completed"
    if run.get("event") not in TRUSTED_EVENTS:
        return False, f"event {run.get('event')!r} can be caused from a fork"
    head = run.get("head_repository") or {}
    home = run.get("repository") or {}
    if head.get("full_name") != home.get("full_name"):
        return False, "the run's head is another repository"
    if run.get("head_branch") != default_branch:
        return False, f"the run is not on {default_branch}"
    return True, ""


def run_key(source: str, path: str, name: str) -> str:
    """The identity of one job's item.

    A leg of a Core nightly keeps the key it has in Core's own run wherever it runs:
    GitHub puts the calling job's name before it, and the run is another
    repository's, but it is the same failure.
    """
    leaf = name.rsplit(" / ", 1)[-1]
    for start, workflow in CORE_LEGS.items():
        if leaf.startswith(start) and LEG.search(leaf):
            return item_key("run", CORE_REPOSITORY.lower(), workflow, leaf)
    return item_key("run", source.lower(), path, name)


def _calls_harvest(run: Mapping[str, Any]) -> bool:
    """Whether the run is a repository's own night that calls Core's harvest."""
    called = run.get("referenced_workflows")
    return isinstance(called, list) and any(
        isinstance(entry, Mapping)
        and str(entry.get("path") or "").startswith(HARVEST_WORKFLOW)
        for entry in called
    )


def _is_harvest_leg(source: str, name: str) -> bool:
    """Whether ``name`` is a harvest leg's job in ``source``'s own night.

    GitHub joins the names of the calling jobs and the job with `` / ``:
    ``<caller> / harvest / Harvest <slug> <run id>``, then the Resolver's one job
    when the leg started. The leg reads only the repository it runs in, so any other
    slug is another job.
    """
    parts = name.split(" / ")
    for at in (len(parts) - 2, len(parts) - 1):
        if at < 2 or parts[at - 1] != HARVEST_JOB:
            continue
        found = HARVEST_LEG.fullmatch(parts[at])
        if found and found["slug"] == re.sub(r"[^a-z0-9]+", "-", source.lower()).strip(
            "-"
        ):
            return True
    return False


def harvest_legs(
    run: Mapping[str, Any], jobs: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The harvest legs among a run's jobs; none unless the run calls the harvest."""
    if not _calls_harvest(run):
        return []
    source = str((run.get("repository") or {}).get("full_name") or "")
    return [job for job in jobs if _is_harvest_leg(source, str(job.get("name") or ""))]


def _item_job(body: str) -> str:
    """The job a run item's first line names (:func:`_job_item`), or ``""``."""
    first = body.split("\n", 1)[0]
    if not first.startswith("**") or not first.endswith(ITEM_JOB_END):
        return ""
    return first.removesuffix(ITEM_JOB_END).partition("** / **")[2]


def _retired_leg(source: str, path: str) -> Callable[[Mapping[str, Any]], str]:
    """Recognizes an item opened for a harvest leg of the workflow at ``path``.

    The body names the job, and the marker's key proves that name: it is the key
    this tool gives to exactly that job.
    """

    def why(issue: Mapping[str, Any]) -> str:
        body = str(issue.get("body") or "")
        name = _item_job(body)
        marked = MARKER.search(body)
        if marked is None or not _is_harvest_leg(source, name):
            return ""
        if marked.groups() != ("run", run_key(source, path, name)):
            return ""
        return (
            "this job is a harvest leg, and a harvest leg opens no remediation item. "
            "Its name carries the id of the run it read, so no later job could close "
            "this issue. The nightly record (artifact `pr-failure-harvest-record-*` "
            "of the night's run) says why a leg built nothing."
        )

    return why


def _leg_repository(job_name: str, owner: str) -> str | None:
    match = LEG.search(job_name)
    if match is None:
        return None
    repository = match.group(1)
    return repository if repository.split("/")[0].lower() == owner.lower() else None


def _receipt_directory(receipts: Path | None, repository: str) -> Path | None:
    """The downloaded receipt artifact of the leg that ran this repository."""
    if receipts is None or not receipts.is_dir():
        return None
    slug = "-" + repository.lower().replace("/", "-")
    matches = sorted(
        path
        for path in receipts.iterdir()
        if path.is_dir()
        and path.name.startswith(RECEIPT_PREFIX)
        and path.name.endswith(slug)
        and (path / analyze_receipt.RECEIPT_FILE).is_file()
    )
    # Two legs for one repository would be ambiguous evidence: use neither.
    return matches[0] if len(matches) == 1 else None


def _failed_tests(directory: Path) -> list[str]:
    """Test ids the leg's session lines record as failed or errored."""
    found: set[str] = set()
    for path in sorted(directory.glob("pytest-sessions-*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                outcomes = json.loads(line).get("outcomes")
            except (ValueError, AttributeError):
                continue
            if not isinstance(outcomes, Mapping):
                continue
            for name in ("failed", "errored"):
                values = outcomes.get(name)
                if isinstance(values, list):
                    found.update(str(value) for value in values)
    return sorted(found)


def _receipt_facts(directory: Path) -> dict[str, Any]:
    """What the leg's receipt says, with ``enforce`` as the verdict."""
    accepted, lines = analyze_receipt.enforce(directory)
    facts: dict[str, Any] = {"accepted": accepted, "lines": lines}
    try:
        receipt = json.loads(
            (directory / analyze_receipt.RECEIPT_FILE).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return facts
    verdict = receipt.get("verdict") if isinstance(receipt, Mapping) else None
    if isinstance(verdict, Mapping):
        facts["failure_kind"] = str(verdict.get("failure_kind") or "")
        facts["not_applicable"] = (
            verdict.get("repository_verification") == "not_applicable"
        )
    for name in ("tested_revision", "core_sha", "run_id"):
        value = receipt.get(name) if isinstance(receipt, Mapping) else None
        if isinstance(value, (str, int)):
            facts[name] = str(value)
    facts["failed_tests"] = _failed_tests(directory)
    try:
        sidecar = json.loads((directory / FAILURE_SIDECAR).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sidecar = None
    if isinstance(sidecar, Mapping):
        facts["command"] = " ".join(str(sidecar.get("command") or "").split())[:300]
        facts["phase"] = str(sidecar.get("phase") or "")
        facts["exit"] = str(
            sidecar.get("exit") if sidecar.get("exit") is not None else ""
        )
    return facts


def classify(
    conclusion: str, failed_steps: Sequence[str], facts: Mapping[str, Any] | None
) -> str:
    """The failure class of one job. Fixed rules, in this order."""
    if conclusion == "timed_out":
        return "timed-out"
    if conclusion == "cancelled":
        return "cancelled"
    if conclusion == "startup_failure":
        return "infrastructure"
    if facts is not None:
        kind = str(facts.get("failure_kind") or "")
        if kind in ("contract", "command", "infrastructure"):
            return kind
        if not facts.get("accepted", True):
            return "receipt-incomplete"
    return "step-failure" if failed_steps else "no-step-reported"


def _job_item(
    run: Mapping[str, Any],
    job: Mapping[str, Any],
    source: str,
    facts: Mapping[str, Any] | None,
    leg: bool,
) -> Item:
    name = str(job.get("name") or "")
    conclusion = str(job.get("conclusion") or "")
    steps = [
        str(step.get("name"))
        for step in job.get("steps") or []
        if isinstance(step, Mapping) and step.get("conclusion") in FAILED
    ]
    kind_of_failure = classify(conclusion, steps, facts)
    if (
        leg
        and facts is None
        and kind_of_failure in ("step-failure", "no-step-reported")
    ):
        kind_of_failure = "missing-evidence"
    workflow = str(run.get("name") or run.get("path") or "")
    lines = [
        f"**{workflow}** / **{name}** did not succeed.",
        "",
        f"- Class: `{kind_of_failure}`",
        f"- Conclusion: `{conclusion}`",
        f"- Workflow: `{source}` `{run.get('path')}`",
        f"- Revision: `{run.get('head_sha')}`",
        f"- Run: {job.get('html_url') or run.get('html_url')}",
    ]
    if steps:
        lines.append("- Failed steps: " + "; ".join(f"`{step}`" for step in steps))
    else:
        lines.append(
            "- Failed steps: none reported (the job stopped before a step failed)"
        )
    if facts is not None:
        if facts.get("tested_revision"):
            lines.append(f"- Tested revision: `{facts['tested_revision']}`")
        if facts.get("phase") or facts.get("command"):
            lines.append(
                f"- Failed command: phase `{facts.get('phase', '')}`, "
                f"`{facts.get('command', '')}` exited `{facts.get('exit', '')}`"
            )
        lines += ["", "Analyze receipt:"]
        lines += [f"- {line}" for line in facts.get("lines", [])]
        tests = list(facts.get("failed_tests") or [])
        if tests:
            lines += ["", f"Failed or errored tests ({len(tests)}):"]
            lines += [f"- `{test}`" for test in tests[:MAX_LISTED]]
            if len(tests) > MAX_LISTED:
                lines.append(f"- and {len(tests) - MAX_LISTED} more")
    elif leg:
        lines += [
            "",
            "No Analyze receipt of this leg was found: the leg left no evidence.",
        ]
    lines += [
        "",
        "This issue is maintained by `tools/remediation_items.py` in "
        "Quantum-L9/l9-ci-core. It is rewritten in place while the job keeps "
        "failing and is closed when the same job next succeeds.",
    ]
    return Item(
        kind="run",
        key=run_key(source, str(run.get("path")), name),
        title=f"CI run failure: {workflow} / {name}"[:240],
        body="\n".join(lines),
        evidence=f"Run: {job.get('html_url') or run.get('html_url')}",
    )


def run_plans(
    run: Mapping[str, Any],
    jobs: Sequence[Mapping[str, Any]],
    *,
    route_legs: bool = False,
    receipts: Path | None = None,
) -> dict[str, Plan]:
    """Per target repository, what one completed run says about its items.

    With ``route_legs`` a matrix leg's item lands in the repository the leg ran
    for; otherwise every item lands in the repository that owns the workflow.
    With ``receipts`` (the run's downloaded Analyze receipt artifacts) a leg is
    judged by its receipt.
    """
    source = str((run.get("repository") or {}).get("full_name") or "")
    if not REPOSITORY.fullmatch(source):
        raise ItemError("the run names no repository")
    owner = source.split("/")[0]
    plans: dict[str, Plan] = {}
    failed_any = False
    calls_harvest = _calls_harvest(run)
    for job in sorted(jobs, key=lambda entry: str(entry.get("name") or "")):
        name = str(job.get("name") or "")
        conclusion = str(job.get("conclusion") or "")
        if not name or ADVISORY in name:
            continue
        if calls_harvest and _is_harvest_leg(source, name):
            failed_any = failed_any or conclusion in FAILED
            continue
        routed = _leg_repository(name, owner) if route_legs else None
        target = routed or source
        # Only the full suite's legs write receipts; a repository that runs both
        # nightlies in one run has other legs beside them.
        judged = routed if SUITE_LEG in name else None
        directory = _receipt_directory(receipts, judged) if judged else None
        facts = _receipt_facts(directory) if directory is not None else None
        leg = judged is not None and receipts is not None
        plan = plans.setdefault(target, Plan())
        identity = ("run", run_key(source, str(run.get("path")), name))
        if conclusion in FAILED:
            failed_any = True
            plan.desired.append(_job_item(run, job, source, facts, leg))
        elif conclusion == "success":
            url = str(job.get("html_url") or run.get("html_url") or "")
            if not leg:
                plan.resolved[identity] = f"the job succeeded in {url}"
            elif (
                facts is not None
                and facts["accepted"]
                and not facts.get("not_applicable")
            ):
                plan.resolved[identity] = (
                    f"the leg is green on valid evidence in {url}: "
                    + "; ".join(facts["lines"])
                    + f" (tested revision {facts.get('tested_revision', 'n/a')}, "
                    f"Core {facts.get('core_sha', 'n/a')})"
                )
            # A green leg with no receipt, or one whose receipt says no suite
            # ran, proves nothing: the item stays as it is.
    whole = ("run", item_key("run", source.lower(), str(run.get("path")), WHOLE_RUN))
    plan = plans.setdefault(source, Plan())
    if calls_harvest:
        plan.retired = _retired_leg(source, str(run.get("path")))
    if run.get("conclusion") == "success":
        plan.resolved[whole] = f"the run succeeded: {run.get('html_url')}"
    elif run.get("conclusion") in FAILED and not failed_any:
        # The run failed and no job says why: it never started its jobs.
        stub: dict[str, Any] = {
            "name": WHOLE_RUN,
            "conclusion": run.get("conclusion"),
            "steps": [],
        }
        plan.desired.append(_job_item(run, stub, source, None, False))
    return plans


# --- feed: security findings --------------------------------------------------

SEVERITY_WEIGHT = {"critical": 4, "high": 3, "error": 3, "medium": 2, "warning": 2}


def security_plan(
    repository: str,
    alerts: Mapping[int, Mapping[str, str]],
    excluded: Iterable[int],
    vulnerabilities: Mapping[str, Mapping[str, Any]],
    waived_vulnerabilities: Iterable[str],
    tool_of: Any,
    category_name: Any,
    run_url: str,
) -> Plan:
    """One item per scanner and rule over the counted findings of a repository.

    ``excluded`` are the alert numbers the sink does not count (advisory or
    waived); ``waived_vulnerabilities`` the dependency keys the ledger waives.
    The plan is complete for kind ``security``: reconcile it as authoritative.
    """
    skip = set(excluded)
    groups: dict[tuple[str, str, str], list[tuple[int, Mapping[str, str]]]] = {}
    for number, alert in alerts.items():
        if number in skip:
            continue
        category = category_name(str(alert.get("category") or ""))
        rule = str(alert.get("rule") or "?")
        groups.setdefault((tool_of(category), category, rule), []).append(
            (number, alert)
        )
    plan = Plan()
    for (tool, category, rule), members in sorted(groups.items()):
        members.sort(key=lambda entry: entry[0])
        weight = max(
            SEVERITY_WEIGHT.get(str(alert.get("severity") or "").lower(), 1)
            for _, alert in members
        )
        lines = [
            f"`{rule}` ({tool}, category `{category}`) has "
            f"{len(members)} open counted finding(s) in `{repository}`.",
            "",
            "Open code scanning alerts:",
        ]
        for number, alert in members[:MAX_LISTED]:
            severity = f" ({alert['severity']})" if alert.get("severity") else ""
            lines.append(
                f"- [#{number}]({alert.get('url', '')}){severity} in "
                f"`{alert.get('path', '')}`"
            )
        if len(members) > MAX_LISTED:
            lines.append(f"- and {len(members) - MAX_LISTED} more")
        lines += [
            "",
            "Advisory findings and findings covered by a live entry of the "
            "central finding-waiver ledger are not listed and not counted.",
            "",
            "This issue is maintained by the nightly findings sink of "
            "Quantum-L9/l9-ci-core. It is rewritten in place each night and "
            "closed by the first successful scan that finds none of these.",
        ]
        plan.desired.append(
            Item(
                kind="security",
                key=item_key("security", repository.lower(), "alert", category, rule),
                title=f"Security finding: {rule} ({tool})"[:240],
                body="\n".join(lines),
                evidence=f"Scan: {run_url or 'n/a'}",
                weight=weight * 1000 + min(len(members), 999),
            )
        )
    waived = set(waived_vulnerabilities)
    packages: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for key, vuln in vulnerabilities.items():
        if key in waived:
            continue
        packages.setdefault((str(vuln["name"]), str(vuln["id"])), []).append(vuln)
    for (name, identifier), affected in sorted(packages.items()):
        versions = sorted({str(vuln["version"]) for vuln in affected})
        fixes = sorted(
            {fix for vuln in affected for fix in vuln.get("fix_versions", [])}
        )
        lines = [
            f"`{name}` ({', '.join(versions)}) is affected by `{identifier}` "
            f"in the lock of `{repository}`.",
            "",
            f"- Advisory: https://osv.dev/vulnerability/{identifier}",
            "- Fixed in: "
            + (", ".join(fixes) if fixes else "no fixed version reported"),
            "",
            "This issue is maintained by the nightly findings sink of "
            "Quantum-L9/l9-ci-core and is closed by the first audit that no "
            "longer reports this vulnerability.",
        ]
        plan.desired.append(
            Item(
                kind="security",
                key=item_key(
                    "security", repository.lower(), "pip-audit", name, identifier
                ),
                title=f"Vulnerable dependency: {name} ({identifier})"[:240],
                body="\n".join(lines),
                evidence=f"Audit: {run_url or 'n/a'}",
                weight=3000,
            )
        )
    return plan


# --- command line -------------------------------------------------------------


def _get(transport: Transport, path: str) -> Any:
    status, response = transport("GET", path, None)
    if status != 200:
        raise ItemError(f"cannot read {path} ({_reason(status, response)})")
    return response


def _jobs(transport: Transport, repository: str, run_id: int) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    page = 1
    while True:
        response = _get(
            transport,
            f"/repos/{repository}/actions/runs/{run_id}/jobs"
            f"?filter=latest&per_page=100&page={page}",
        )
        batch = response.get("jobs") if isinstance(response, Mapping) else None
        if not isinstance(batch, list):
            raise ItemError("the run's jobs cannot be read")
        jobs.extend(job for job in batch if isinstance(job, dict))
        if len(batch) < 100:
            return jobs
        page += 1


def _report_harvest(run: Mapping[str, Any], jobs: Sequence[Mapping[str, Any]]) -> None:
    """Say how many harvest legs failed: they open no item, and the run stays red."""
    legs = harvest_legs(run, jobs)
    if not legs:
        return
    failed = sum(1 for leg in legs if leg.get("conclusion") in FAILED)
    text = (
        f"{failed} of {len(legs)} harvest legs failed. A harvest leg opens no "
        "remediation item; the nightly record says why a leg built nothing "
        f"(artifact `pr-failure-harvest-record-{run.get('id')}-"
        f"{run.get('run_attempt') or 1}`)."
    )
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"### Remediation items\n\n{text}\n")


def _cmd_run(args: argparse.Namespace) -> int:
    if not REPOSITORY.fullmatch(args.repository):
        raise ItemError(f"invalid repository {args.repository!r}")
    token = os.environ.get(TOKEN_ENV, "")
    if not token:
        raise ItemError(f"{TOKEN_ENV} is not set")
    owner = args.repository.split("/")[0]
    transport = nightly_apply.http_transport(token, f"/repos/{owner}/")
    reader = nightly_apply.http_transport(
        os.environ.get(READ_TOKEN_ENV, "") or token, f"/repos/{args.repository}"
    )
    run = _get(reader, f"/repos/{args.repository}/actions/runs/{int(args.run_id)}")
    home = _get(reader, f"/repos/{args.repository}")
    accepted, why = eligible(
        run,
        str(home.get("default_branch") or ""),
        os.environ.get("GITHUB_RUN_ID", "") if args.current else "",
    )
    if not accepted:
        print(f"::notice title=Remediation items::run {args.run_id} is not read: {why}")
        return 0
    # Receipts judge only the workflow that writes them: for any other run a
    # leg is an ordinary job.
    receipts = (
        Path(args.receipts)
        if args.receipts and (args.current or run.get("path") == args.receipt_workflow)
        else None
    )
    jobs = _jobs(reader, args.repository, int(args.run_id))
    _report_harvest(run, jobs)
    plans = run_plans(
        run,
        jobs,
        route_legs=args.route_legs,
        receipts=receipts,
    )
    failed = False
    for repository, plan in sorted(plans.items()):
        if not plan.desired and not plan.resolved and plan.retired is None:
            continue
        if args.dry_run:
            # What would be asked of the repository; nothing is read from or
            # written to its issues.
            print(
                json.dumps(
                    {
                        "repository": repository,
                        "desired": [item.title for item in plan.desired],
                        "resolved": len(plan.resolved),
                    },
                    sort_keys=True,
                )
            )
            continue
        try:
            result = reconcile(
                transport, repository, args.creator, plan, inherited=args.inherited
            )
        except ItemError as error:
            # One repository that refuses does not stop the others; the run
            # still fails, so the refusal is itself a visible failure.
            print(f"::error title=Remediation items::{repository}: {error}")
            failed = True
            continue
        print(json.dumps(result, sort_keys=True))
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="publish the items of one completed run")
    run.add_argument("--repository", required=True, help="the run's repository")
    run.add_argument("--run-id", required=True)
    run.add_argument("--creator", required=True, help="login that owns the items")
    run.add_argument(
        "--inherited-creator",
        dest="inherited",
        default="",
        help="login that opened the items before the repository ran its own nightly",
    )
    run.add_argument(
        "--current",
        action="store_true",
        help="the run is this job's own: read its finished jobs",
    )
    run.add_argument("--receipts", default="", help="downloaded receipt artifacts")
    run.add_argument(
        "--receipt-workflow",
        default=".github/workflows/nightly-full-suite.yml",
        help="path of the workflow whose legs upload Analyze receipts",
    )
    run.add_argument(
        "--route-legs",
        action="store_true",
        help="open a matrix leg's item in the repository the leg ran for",
    )
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="print each repository's plan; read and write no issue",
    )
    run.set_defaults(handler=_cmd_run)
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except ItemError as error:
        print(f"::error title=Remediation items::{error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

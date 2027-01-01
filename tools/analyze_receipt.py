#!/usr/bin/env python3
"""Write and validate the Analyze receipt (CORE-RECEIPT, l9-ci-core#447).

Every job of the required check (``.l9/org-runtime-contract.yaml``
``entrypoint.required_check``, org-ci.yml's ``analyze``) ends with this tool (``org-ci.yml``, step
``Write the Analyze receipt``) and uploads its output directory as the artifact
``l9-core-analyze-receipt-<run_id>-<run_attempt>-<matrix_id>``. The receipt
(``l9.core-analyze-receipt/v3``, ``.l9/core-analyze-receipt.schema.json``) binds
the run to what it tested, without the job log:

* ``tested_revision``: the commit the workspace has checked out (``git
  rev-parse HEAD``). ``requested_revision`` is the revision the job asked for.
* ``base``: from the event payload, and only when the event describes the
  checked-out revision (``GITHUB_SHA`` is ``HEAD``); a canary leg tests a
  consumer's head inside a Core run, so its base is ``null`` with a reason.
* ``core_sha`` (``github.workflow_sha``) and ``workflow_blob``, the blob of the
  workflow file that ran, read from Core's tree at ``core_sha``.
* ``class``/``mode``: the CI-CLASS step's own outputs. ``selected_suite``: the
  test-scope decision ``run-repository-verification`` recorded.
* ``phases``: every phase the repository-verification step planned
  (``phases.json``), each with its status and its own ``counts``, summed from
  that phase's pytest session lines (``pytest-sessions-<phase>.jsonl``), never
  from log text. A phase without them is listed with counts ``unknown`` and the
  reason; counts are never guessed, a phase is never omitted, and a missing
  report is never ``pass``. Without a phase record ``phases`` is empty and
  ``phases_reason`` says why.
* ``completeness``: whether the test phase collected every test the tested
  revision defines under the repository's declared ``test_roots`` (Core's
  ``.l9/pr-classes.json`` at ``core_sha``). The expected set is derived from
  the git tree at ``tested_revision`` (``tools/expected_tests.py``), never from
  the report or the run's configuration; ``missing`` is expected minus
  collected and ``uncovered_roots`` the declared roots no collected test came
  from. ``complete`` is true only when neither has an entry and the run was
  full and not partial. Whatever cannot be derived or compared is
  ``unknown`` with the reason, never complete.
* ``obligations``: ``revision_bound``, ``scope_recorded``, ``expected_derived``,
  ``collection_complete`` and ``tests_passed``, each satisfied, unsatisfied or
  unknown.
* ``verdict``: ``result`` is ``pass`` only when every obligation is satisfied
  (``incomplete`` for a green job whose receipt cannot prove the run whole),
  with the job's own status and the verification step's typed outputs.
* ``raw_report``: the structured report files, copied beside the receipt with
  their sha256.

Subcommands (stdlib only; run with ``python3 -I``):

``write --out DIR [--core DIR]``
    Read the job's context from the environment (below) and write
    ``DIR/l9-core-analyze-receipt.json`` with the report files beside it. It
    always writes a receipt: an unexpected error is recorded in ``errors`` and
    the phases' counts become unknown. It exits 1 (with ``::error``) only when nothing
    could be written. Beside the receipt it writes the identity of the job that
    wrote it, ``DIR/l9-core-analyze-receipt-job.json`` (:func:`job_identity`).
``validate FILE``
    Check a receipt against ``l9.core-analyze-receipt/v4``, and the job identity
    beside it when there is one: exit 0 valid, 1 invalid (each problem
    printed), 2 unreadable.

Environment for ``write`` (set by the org-ci step): ``RECEIPT_REPOSITORY``,
``RECEIPT_REVISION``, ``RECEIPT_MATRIX_ID``, ``RECEIPT_WORKSPACE``,
``RECEIPT_CLASS``, ``RECEIPT_CLASS_MODE``, ``RECEIPT_JOB_STATUS``,
``RECEIPT_VERIFY_STATUS``, ``RECEIPT_VERIFY_OUTCOME``, ``RECEIPT_VERIFY_MODE``,
``RECEIPT_VERIFY_FAILURE``, ``RECEIPT_CHECK_RUN_ID`` (``job.check_run_id``),
``CORE_SHA``; and the runner's own ``GITHUB_REPOSITORY``,
``GITHUB_RUN_ID``, ``GITHUB_RUN_ATTEMPT``, ``GITHUB_JOB``, ``GITHUB_EVENT_NAME``,
``GITHUB_EVENT_PATH``, ``GITHUB_SHA``, ``GITHUB_WORKFLOW_REF``, ``RUNNER_TEMP``.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = "l9.core-analyze-receipt/v4"
SESSION_SCHEMAS = ("l9.analyze-pytest-session/v1", "l9.analyze-pytest-session/v2")
SESSION_SCHEMA = SESSION_SCHEMAS[-1]
EXPECTED_FILE = "expected-tests.json"
PR_CLASSES_FILE = ".l9/pr-classes.json"
EXPECTED_SCHEMA = "l9.analyze-expected-tests/v1"
COMPLETENESS = ("complete_scoped", "omitted", "unscoped", "unknown")
#: The scope record's ``selection`` when the scope tool's decision is the test
#: set itself (CCVC L3, ``run-repository-verification/run.py``). Only such a
#: record's ``omitted`` fails the job (:func:`omission_gate`).
SELECTION_AUTHORITATIVE = "authoritative"
SELECTIONS = (SELECTION_AUTHORITATIVE,)
#: ``verdict.omission_gate``: ``fails`` (an authoritative selection omitted a
#: test; the job fails), ``reported`` (omitted, but the record predates the
#: authoritative selector, so it is reported, not enforced), or ``None``.
OMISSION_GATES = ("fails", "reported")
OBLIGATIONS = (
    "revision_bound",
    "scope_recorded",
    "expected_derived",
    "collection_complete",
    "tests_passed",
)
OBLIGATION_STATUSES = ("satisfied", "unsatisfied", "unknown")
MISSING_SAMPLE = 50
RECEIPT_FILE = "l9-core-analyze-receipt.json"
#: The identity of the job that wrote the receipt, beside it in the artifact.
#: Its own document, not a receipt field: deployed readers hold the v4 receipt
#: to its closed schema and refuse any other key
#: (docs/specs/RECEIPT-JOB-IDENTITY-AND-RUNNERS.md).
JOB_FILE = "l9-core-analyze-receipt-job.json"
JOB_SCHEMA = "l9.core-analyze-receipt-job/v1"
#: Written by .github/actions/run-repository-verification/run.py.
REPORT_DIR = "l9-analyze-report"
PHASES_RECORD_FILE = "phases.json"
SCOPE_RECORD_FILE = "test-scope.json"
#: Written by run.py only when the declared external checkout was withheld.
EXTERNAL_RECORD_FILE = "external-checkout.json"
EXTERNAL_WITHHELD = (
    "the declared external checkout was withheld (AGENTS.md section 111), so what "
    "needs it was not verified"
)
PHASE_STATUSES = ("pass", "fail", "not_run", "unknown")
CORE_REPOSITORY = "Quantum-L9/l9-ci-core"
SHA = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
COUNT_FIELDS = (
    "collected",
    "executed",
    "passed",
    "failed",
    "errored",
    "skipped",
    "deselected",
)
OUTCOMES = ("passed", "failed", "errored", "skipped")
#: ``nightly`` (AGENTS.md §85): the event ran no test phase on purpose.
#: ``generated_site`` (docs/generated-site.md): the repository holds no test suite.
ACTIONS = (
    "full",
    "scoped",
    "none",
    "nightly",
    "generated_site",
    "not_run",
    "unknown",
)
NO_TEST_SUITE = "a generated site holds no test suite: no test ran and none is claimed"
#: The actions whose receipt proves no test, so it is never ``pass``.
UNTESTED_ACTIONS = ("nightly", "generated_site")
DEFERRED = "the test phase did not run: this event leaves it to the nightly full suite"
RESULTS = ("pass", "fail", "cancelled", "incomplete", "unknown")
GIT_TIMEOUT_SECONDS = 30


class ReceiptError(Exception):
    """A receipt or report that cannot be read."""


def _load_deriver() -> Any:
    """``tools/expected_tests.py``, beside this file (``python3 -I`` keeps the
    script's directory off ``sys.path``, so it is loaded by path)."""

    path = Path(__file__).resolve().with_name("expected_tests.py")
    spec = importlib.util.spec_from_file_location("l9_expected_tests", path)
    if spec is None or spec.loader is None:  # pragma: no cover - a broken checkout
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


expected_tests = _load_deriver()


# --- reading the job's context -------------------------------------------------


def _sha(value: str | None) -> str | None:
    value = (value or "").strip()
    return value if SHA.match(value) else None


def _git(*args: str, cwd: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def _event(env: Mapping[str, str]) -> dict[str, Any]:
    path = env.get("GITHUB_EVENT_PATH", "").strip()
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _get(data: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def resolve_base(env: Mapping[str, str], tested: str | None) -> dict[str, Any]:
    """The event's base, only when the event describes the tested revision."""

    event_name = env.get("GITHUB_EVENT_NAME", "").strip()
    event_sha = _sha(env.get("GITHUB_SHA"))
    if tested is None:
        return {"sha": None, "source": None, "reason": "tested revision unknown"}
    if event_sha != tested:
        return {
            "sha": None,
            "source": None,
            "reason": "the event does not describe the tested revision "
            "(a canary or nightly leg checks out another repository's head)",
        }
    payload = _event(env)
    if event_name == "pull_request":
        source, value = (
            "pull_request.base.sha",
            _get(payload, "pull_request", "base", "sha"),
        )
    elif event_name == "merge_group":
        source, value = "merge_group.base_sha", _get(payload, "merge_group", "base_sha")
    elif event_name == "push":
        source, value = "push.before", payload.get("before")
        if isinstance(value, str) and set(value) == {"0"}:
            return {
                "sha": None,
                "source": source,
                "reason": "a new branch has no predecessor",
            }
    else:
        return {
            "sha": None,
            "source": None,
            "reason": f"event {event_name or 'unknown'} has no base",
        }
    sha = _sha(value if isinstance(value, str) else None)
    if sha is None:
        return {
            "sha": None,
            "source": source,
            "reason": "the event payload carries no base",
        }
    return {"sha": sha, "source": source, "reason": None}


def resolve_workflow(
    env: Mapping[str, str], core: Path | None, core_sha: str | None
) -> tuple[str | None, str | None, str | None]:
    """``(path, blob, reason)`` of the workflow file that ran."""

    # A called workflow states its own ref (job.workflow_ref): GitHub's variable is
    # the calling repository's (AGENTS.md section 113).
    ref = (
        env.get("RECEIPT_WORKFLOW_REF", "").strip()
        or env.get("GITHUB_WORKFLOW_REF", "").strip()
    )
    location, _at, version = ref.rpartition("@")
    owner, _slash, rest = location.partition("/")
    name, _slash, path = rest.partition("/")
    if not (owner and name and path and version):
        return None, None, f"workflow ref unreadable: {ref!r}"
    repository = f"{owner}/{name}"
    if repository.lower() != CORE_REPOSITORY.lower():
        return path, None, f"the workflow is {repository}'s, not Core's"
    if core is None or core_sha is None:
        return path, None, "no Core checkout at the workflow sha"
    blob = _sha(_git("rev-parse", f"{core_sha}:{path}", cwd=core))
    if blob is None:
        return path, None, f"{path} is not in Core at {core_sha}"
    return path, blob, None


# --- the structured report ------------------------------------------------------


def _int(value: Any) -> int | None:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else None
    )


def read_sessions(path: Path) -> list[dict[str, Any]]:
    """The session lines; :class:`ReceiptError` names the first bad one."""

    lines: list[dict[str, Any]] = []
    text = path.read_text(encoding="utf-8")
    for number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except ValueError as error:
            raise ReceiptError(
                f"{path.name} line {number} is not JSON ({error})"
            ) from error
        if not isinstance(line, dict) or line.get("schema") not in SESSION_SCHEMAS:
            raise ReceiptError(
                f"{path.name} line {number} is not one of {list(SESSION_SCHEMAS)}"
            )
        if line.get("role") not in ("session", "worker"):
            raise ReceiptError(f"{path.name} line {number} has no known role")
        lines.append(line)
    return lines


def _unknown(reason: str, sessions: int | None = None) -> dict[str, Any]:
    return {
        "status": "unknown",
        "reason": reason,
        "sessions": sessions,
        "partial": None,
        **dict.fromkeys(COUNT_FIELDS),
    }


def _session_counts(
    session: dict[str, Any], workers: dict[str, list[dict[str, Any]]]
) -> dict[str, int] | list[str]:
    """One session's counts, or the fields it did not record."""

    values: dict[str, int | None] = {
        name: _int(session.get(name))
        for name in ("selected", "deselected", "collection_errors", *OUTCOMES)
    }
    if session.get("xdist") is True:
        uid = str(session.get("testrunuid") or "")
        found = [_int(worker.get("deselected")) for worker in workers.get(uid, [])]
        known = [value for value in found if value is not None]
        # Every worker collects and deselects the same items.
        values["deselected"] = (
            max(known) if known and len(known) == len(found) else None
        )
    missing = [name for name, value in values.items() if value is None]
    if missing:
        return missing
    counts = {name: int(value or 0) for name, value in values.items()}
    errored = counts["errored"] + counts["collection_errors"]
    return {
        "collected": counts["selected"] + counts["deselected"],
        "deselected": counts["deselected"],
        "passed": counts["passed"],
        "failed": counts["failed"],
        "errored": errored,
        "skipped": counts["skipped"],
        "executed": counts["passed"] + counts["failed"] + errored,
    }


#: A session line's ``stopped`` (pytest_report/l9_analyze_report.py ``STOPPED``).
STOPPED_BY = {
    "interrupt": "an interrupt",
    "exit": "pytest.exit",
    "collection": "collection errors",
    "limit": "its own stop condition (such as --maxfail)",
}


@dataclass(frozen=True)
class Unended:
    """How many of a phase's pytest sessions began and did not end, from the files the
    plugin leaves beside the report: killed before their line, or after it."""

    lost: int = 0
    died: int = 0


def session_stop(session: Mapping[str, Any]) -> str | None:
    """How a session ended before its end, in words, or ``None`` when it did not."""

    listed = _get(session, "outcomes", "unreported")
    never = len(listed) if isinstance(listed, list) else 0
    by = STOPPED_BY.get(str(session.get("stopped")))
    parts = []
    # A stop condition met by the last test stopped nothing.
    if by is not None and (never or session["stopped"] != "limit"):
        parts.append(f"stopped by {by}")
    if never:
        parts.append(f"{never} selected test(s) never ran")
    return "; ".join(parts) or None


def _stops(sessions: Sequence[dict[str, Any]], unended: Unended) -> list[str]:
    """One sentence for each way the phase's sessions did not run to their end."""

    stops = [
        f"pytest session {index} of {len(sessions)} did not run to its end: {stop}"
        for index, session in enumerate(sessions, 1)
        if (stop := session_stop(session)) is not None
    ]
    if unended.died:
        stops.append(
            f"{unended.died} pytest session(s) died after the last test, before the end"
        )
    return stops


def summarise(
    lines: Sequence[dict[str, Any]], action: str, unended: Unended = Unended()
) -> dict[str, Any]:
    """Counts over every recorded pytest session of the test phase."""

    sessions = [line for line in lines if line["role"] == "session"]
    workers: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        if line["role"] == "worker":
            workers.setdefault(str(line.get("testrunuid") or ""), []).append(line)
    if unended.lost:
        return _unknown(
            f"{unended.lost} pytest session(s) started and never recorded an end (the "
            "process was killed or died), so what ran is unknown",
            len(sessions),
        )
    if not sessions and action == "none":
        return {
            "status": "known",
            "reason": "the test phase was skipped (scope: no affected tests)",
            "sessions": 0,
            "partial": True,
            **dict.fromkeys(COUNT_FIELDS, 0),
        }
    if not sessions:
        return _unknown(
            "no pytest session was recorded (the test phase ran no pytest, "
            "or ran it where the report plugin was not loaded)",
            0,
        )
    totals = dict.fromkeys(COUNT_FIELDS, 0)
    stops = _stops(sessions, unended)
    for index, session in enumerate(sessions, 1):
        counts = _session_counts(session, workers)
        if isinstance(counts, list):
            reason = f"pytest session {index} of {len(sessions)} recorded no {', '.join(counts)}"
            return _unknown("; ".join([*stops, reason]), len(sessions))
        for name in COUNT_FIELDS:
            totals[name] += counts[name]
    partial = (
        action in ("scoped", "none")
        or totals["deselected"] > 0
        or totals["executed"] + totals["skipped"] < totals["collected"]
        or bool(stops)
    )
    return {
        "status": "known",
        "reason": "; ".join(stops) or None,
        "sessions": len(sessions),
        "partial": partial,
        **totals,
    }


def _attach(source: Path, out: Path) -> dict[str, Any] | None:
    if not source.is_file():
        return None
    target = out / source.name
    shutil.copyfile(source, target)
    data = target.read_bytes()
    return {
        "file": source.name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    }


def selected_suite(scope: dict[str, Any] | None, verify_outcome: str) -> dict[str, Any]:
    if scope is None:
        action = "not_run" if verify_outcome in ("skipped", "cancelled") else "unknown"
        reason = (
            f"repository verification {verify_outcome}"
            if action == "not_run"
            else "no test-scope record (the verification action at this pin writes none, "
            "the contract is not V2, or verification stopped before its test phase)"
        )
        return {
            "action": action,
            "phase": None,
            "scope_mode": None,
            "selection": None,
            "selected_files": None,
            "total_files": None,
            "reason": reason,
        }
    recorded = scope.get("action")
    selection = scope.get("selection")
    return {
        # "nightly" (TEST-NIGHTLY): the event ran no test phase on purpose; the
        # nightly full suite runs it. Recorded as such, never as a missing scope.
        "action": recorded
        if recorded in ("full", "scoped", "none", "nightly", "generated_site")
        else "unknown",
        "phase": scope.get("phase") if isinstance(scope.get("phase"), str) else None,
        "scope_mode": scope.get("scope_mode")
        if isinstance(scope.get("scope_mode"), str)
        else None,
        "selection": selection if selection in SELECTIONS else None,
        "selected_files": _int(scope.get("selected_files")),
        "total_files": _int(scope.get("total_files")),
        "reason": scope.get("reason") if isinstance(scope.get("reason"), str) else None,
    }


PHASE_NAME = re.compile(r"[a-z][a-z0-9-]*")
SESSION_FILE = re.compile(r"pytest-sessions-([a-z][a-z0-9-]*)\.jsonl")


def phase_report_file(phase: str) -> str:
    """The session file run-repository-verification writes for one phase."""

    if PHASE_NAME.fullmatch(phase) is None:
        raise ValueError(f"not a phase name: {phase!r}")
    return f"pytest-sessions-{phase}.jsonl"


def session_files(report: Path) -> dict[str, Path]:
    """The per-phase session files in ``report``, keyed by phase.

    Paths come from the directory listing, never from the phase record's
    content, so a phase name can only select a file that is already there.
    """

    if not report.is_dir():
        return {}
    found: dict[str, Path] = {}
    for path in report.iterdir():
        match = SESSION_FILE.fullmatch(path.name)
        if match is not None and path.is_file():
            found[match.group(1)] = path
    return found


#: How the counts reason of a phase Core stopped at its ceiling begins
#: (run-repository-verification records ``stopped`` on the phase).
STOPPED_AT_CEILING = "the phase ran and was stopped at its ceiling"


def stopped_reason(stopped: Mapping[str, Any]) -> str:
    """Why a stopped phase's counts are unknown, with what its record does know."""

    ceiling = _int(stopped.get("ceiling_seconds"))
    passed = _int(stopped.get("passed"))
    limit = "" if ceiling is None else f" of {ceiling} s"
    if "passed" not in stopped and "deferred" in stopped:
        # A phase that is not the test phase (`validate`): no test count is claimed.
        ran = ""
    elif passed is None:
        ran = "; how many tests had passed is unknown"
    else:
        ran = f"; {passed} test(s) had passed"
        # Said only of a record that carries the count (2026-12-31).
        if "not_run" in stopped:
            left = _int(stopped["not_run"])
            ran += (
                " and how many selected tests never ran is unknown"
                if left is None
                else f" and {left} selected test(s) never ran"
            )
    return (
        f"{STOPPED_AT_CEILING}{limit}{ran}; the rest is left to the nightly "
        "and nothing here is a pass"
    )


def stopped_early(
    phases: Sequence[dict[str, Any]], suite: Mapping[str, Any]
) -> list[str]:
    """The phases Core stopped at a ceiling, the suite's own test phase aside.

    That one is the selected suite's deferral (``action: nightly``). Any other,
    ``validate`` on a judged event, ran and was left unfinished: the run cannot
    say it passed.
    """

    return [
        phase["phase"]
        for phase in phases
        if phase["status"] == "not_run"
        and phase["phase"] != suite.get("phase")
        and str((phase.get("counts") or {}).get("reason") or "").startswith(
            STOPPED_AT_CEILING
        )
    ]


def unended_sessions(report: Path, phase: str) -> Unended:
    """The phase's pytest sessions that began and did not end."""

    name = phase_report_file(phase)
    lost, died = (
        len(list(report.glob(f"{name}.*.{state}"))) for state in ("open", "ending")
    )
    return Unended(lost, died)


def counts_for_phase(
    sessions_file: Path | None,
    entry: dict[str, Any],
    action: str,
    errors: list[str],
    *,
    empty_selection: bool = False,
    unended: Unended = Unended(),
) -> dict[str, Any]:
    """One phase's counts, from its own session file and nothing else.
    ``empty_selection``: this is the final phase of an authoritative empty
    selection (:func:`is_empty_selection`)."""

    status = entry.get("phase_status")
    if status == "not_run":
        if empty_selection:
            # #575: an authoritative empty selection ran nothing and selected
            # nothing: zero is known. The phase stays `not_run`.
            return summarise([], "none")
        stopped = entry.get("stopped")
        if isinstance(stopped, dict):
            # The phase ran and Core stopped it at its ceiling. It stays
            # `not_run` and its counts stay unknown: a stop is never a pass.
            return _unknown(stopped_reason(stopped))
        return _unknown(
            "the phase did not run (an earlier phase failed or the job stopped)"
        )
    if status not in ("pass", "fail"):
        return _unknown("the phase did not finish")
    recorded = entry.get("report")
    if isinstance(recorded, str) and recorded.startswith("unavailable"):
        return _unknown(f"no structured report: {recorded}")
    if sessions_file is None and unended.lost:
        return summarise([], action, unended)
    if sessions_file is None:
        if action == "none":
            return summarise([], action)
        return _unknown(
            "no structured report: the phase ran no pytest or unittest session "
            "the report saw (it ran no tests, or ran them with another runner, such "
            "as node, a container or a custom unittest runner)"
        )
    try:
        lines = read_sessions(sessions_file)
    except (OSError, UnicodeDecodeError, ReceiptError) as error:
        errors.append(str(error))
        return _unknown(f"the structured report is unreadable: {error}")
    return summarise(lines, action, unended)


def read_phases(
    report: Path, scope: dict[str, Any] | None, out: Path, errors: list[str]
) -> tuple[list[dict[str, Any]], str | None]:
    """Every planned phase with its counts, or none and the reason."""

    record_file = report / PHASES_RECORD_FILE
    if not record_file.is_file():
        return [], (
            "no phase record (the verification action at this pin writes none, the "
            "contract is not V2, or verification stopped before its phases)"
        )
    try:
        loaded = json.loads(record_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        errors.append(f"{PHASES_RECORD_FILE} unreadable: {error}")
        return [], f"the phase record is unreadable: {error}"
    entries = [
        entry
        for entry in (loaded if isinstance(loaded, list) else [])
        if isinstance(entry, dict)
        and isinstance(entry.get("phase"), str)
        and PHASE_NAME.fullmatch(entry["phase"])
    ]
    if not entries:
        return [], "the phase record names no phase"
    final = entries[-1]["phase"]
    action = str((scope or {}).get("action") or "full")
    empty = is_empty_selection(scope)
    files = session_files(report)
    phases = [
        _phase_entry(
            entry,
            files.get(entry["phase"]),
            action if entry["phase"] == final else "full",
            out,
            errors,
            empty_selection=empty and entry["phase"] == final,
            unended=unended_sessions(report, entry["phase"]),
        )
        for entry in entries
    ]
    return phases, None


def is_empty_selection(scope: Mapping[str, Any] | None) -> bool:
    """#575: the scope tool authoritatively selected no test (``action: none``,
    ``selection: authoritative``, CCVC L3), so the test phase rightly ran
    nothing. A ``none`` the selector did not decide is not this."""

    return bool(
        scope
        and scope.get("action") == "none"
        and scope.get("selection") == SELECTION_AUTHORITATIVE
    )


def _phase_entry(
    entry: dict[str, Any],
    sessions_file: Path | None,
    action: str,
    out: Path,
    errors: list[str],
    *,
    empty_selection: bool = False,
    unended: Unended = Unended(),
) -> dict[str, Any]:
    """One phase of the receipt, from its record entry and its session file."""

    status = entry.get("phase_status")
    report_state = entry.get("report")
    return {
        "phase": entry["phase"],
        "status": status if status in PHASE_STATUSES else "unknown",
        "report": report_state if isinstance(report_state, str) else None,
        "counts": counts_for_phase(
            sessions_file,
            entry,
            action,
            errors,
            empty_selection=empty_selection,
            unended=unended,
        ),
        "raw_report": None if sessions_file is None else _attach(sessions_file, out),
    }


# --- collection completeness ----------------------------------------------------


def _no_completeness(
    reason: str,
    phase: str | None,
    action: str | None,
    roots: Sequence[str] | None = None,
) -> dict[str, Any]:
    return {
        "status": "unknown",
        "complete": "unknown",
        "reason": reason,
        "phase": phase,
        "scope": action,
        "partial": None,
        "expected": None,
        "collected": None,
        "missing": None,
        "missing_sample": [],
        "declared_roots": None if roots is None else list(roots),
        "uncovered_roots": [],
        "empty_roots": [],
    }


def declared_roots(
    core: Path | None, core_sha: str | None, repository: str
) -> tuple[list[str] | None, str]:
    """The repository's ``test_roots`` in Core's ``.l9/pr-classes.json`` at
    ``core_sha``: the declaration the run itself cannot narrow (PEC-CORE-5)."""

    if core is None or core_sha is None:
        return (
            None,
            "no Core checkout at the workflow sha to read declared test roots from",
        )
    text = _git("show", f"{core_sha}:{PR_CLASSES_FILE}", cwd=core)
    if text is None:
        return None, f"Core's {PR_CLASSES_FILE} is unreadable at {core_sha}"
    try:
        data = json.loads(text)
    except ValueError as error:
        return None, f"Core's {PR_CLASSES_FILE} is not JSON: {error}"
    entry = _get(data, "repositories", repository)
    roots = entry.get("test_roots") if isinstance(entry, dict) else None
    if (
        not isinstance(roots, list)
        or not roots
        or not all(isinstance(root, str) and root for root in roots)
    ):
        return None, (
            f"no declared test roots for {repository} in Core's {PR_CLASSES_FILE}, "
            "so nothing independent says which tests must run"
        )
    return list(roots), ""


TEST_RUNNERS = ("pytest", *expected_tests.FILE_RUNNERS)


def declared_test_runner(
    core: Path | None, core_sha: str | None, repository: str
) -> tuple[str, str]:
    """The repository's ``test_runner`` in Core's ``.l9/pr-classes.json`` at
    ``core_sha`` (``pytest`` when undeclared), and why a declaration could not
    be read. A runner Core does not know is a reason, and completeness is then
    unknown rather than judged by the wrong rules."""

    if core is None or core_sha is None:
        return "pytest", ""
    text = _git("show", f"{core_sha}:{PR_CLASSES_FILE}", cwd=core)
    try:
        data = json.loads(text) if text is not None else None
    except ValueError:
        data = None
    entry = _get(data, "repositories", repository) if data is not None else None
    if not isinstance(entry, dict) or "test_runner" not in entry:
        return "pytest", ""
    runner = entry["test_runner"]
    if runner not in TEST_RUNNERS:
        return "pytest", (
            f"the declared test_runner {runner!r} for {repository} in Core's "
            f"{PR_CLASSES_FILE} is not one of {list(TEST_RUNNERS)}"
        )
    return str(runner), ""


@dataclass(frozen=True)
class Exclusion:
    """Tests a repository deliberately leaves out of its suite, and why
    (``test_exclusions`` in Core's ``.l9/pr-classes.json``, CI-RECEIPT-INTEGRITY)."""

    paths: tuple[str, ...]
    why: str


def declared_exclusions(
    core: Path | None, core_sha: str | None, repository: str
) -> tuple[tuple[Exclusion, ...], str]:
    """The repository's ``test_exclusions`` in Core's ``.l9/pr-classes.json`` at
    ``core_sha``, and why a declaration could not be read (``""`` when it was,
    or when there is none). An unreadable declaration declares nothing: every
    missing test then stays an undeclared shortfall."""

    if core is None or core_sha is None:
        return (), ""
    return exclusions_in(
        _git("show", f"{core_sha}:{PR_CLASSES_FILE}", cwd=core), repository
    )


def exclusions_in(
    text: str | None, repository: str
) -> tuple[tuple[Exclusion, ...], str]:
    """:func:`declared_exclusions` of the declaration's own ``text``."""

    try:
        data = json.loads(text) if text is not None else None
    except ValueError:
        data = None
    entry = _get(data, "repositories", repository) if data is not None else None
    if not isinstance(entry, dict) or "test_exclusions" not in entry:
        return (), ""
    value = entry["test_exclusions"]
    malformed = (
        f"the declared test_exclusions for {repository} in Core's "
        f"{PR_CLASSES_FILE} are malformed, so none is honoured"
    )
    if not isinstance(value, list) or not value:
        return (), malformed
    parsed = [_exclusion(item) for item in value]
    if any(exclusion is None for exclusion in parsed):
        return (), malformed
    return tuple(exclusion for exclusion in parsed if exclusion is not None), ""


def _exclusion(item: object) -> Exclusion | None:
    """One declared exclusion, or ``None`` when it is malformed."""

    if not isinstance(item, dict) or set(item) != {"paths", "why"}:
        return None
    paths, why = item["paths"], item["why"]
    if not isinstance(paths, list) or not paths:
        return None
    if not all(isinstance(path, str) and path for path in paths):
        return None
    if not isinstance(why, str) or not why.strip():
        return None
    return Exclusion(tuple(paths), why.strip())


def account_exclusions(
    missing: Sequence[str],
    exclusions: Sequence[Exclusion],
    root: str,
    always_run: Sequence[str] = (),
) -> tuple[list[dict[str, Any]], list[str]]:
    """Each missing test assigned to the first declared exclusion whose paths
    hold its file, and the missing tests no exclusion declares. Ids are
    relative to ``root``; exclusion globs to the repository. No exclusion
    declares a test of an ``always_run`` file."""

    accounted: list[list[str]] = [[] for _ in exclusions]
    undeclared: list[str] = []
    for ident in missing:
        path = _repository_path(root, ident.split("::", 1)[0])
        index = next(
            (
                position
                for position, exclusion in enumerate(exclusions)
                if path not in always_run
                and expected_tests.in_roots(path, exclusion.paths)
            ),
            None,
        )
        if index is None:
            undeclared.append(ident)
        else:
            accounted[index].append(ident)
    rows = [
        {
            "paths": list(exclusion.paths),
            "why": exclusion.why,
            "missing": len(ids),
            "missing_sample": ids[:MISSING_SAMPLE],
        }
        for exclusion, ids in zip(exclusions, accounted, strict=True)
    ]
    return rows, undeclared


def _declared_reason(rows: Sequence[dict[str, Any]], undeclared: int) -> str:
    """The receipt's own words for a shortfall its exclusions account for."""

    named = [
        f"{row['missing']} under {', '.join(row['paths'])} ({row['why']})"
        for row in rows
        if row["missing"]
    ]
    text = "declared exclusions: " + "; ".join(named) if named else ""
    if undeclared:
        text += ("; " if text else "") + f"{undeclared} undeclared"
    elif named:
        text += "; none undeclared"
    return text


def declared_test_phase(
    core: Path | None, core_sha: str | None, repository: str
) -> tuple[str | None, str]:
    """The repository's ``test_phase`` in Core's ``.l9/pr-classes.json`` at
    ``core_sha``: the phase whose sessions measure completeness, or ``None``
    for the final phase. A declaration that cannot be read is the reason."""

    if core is None or core_sha is None:
        return None, ""
    text = _git("show", f"{core_sha}:{PR_CLASSES_FILE}", cwd=core)
    try:
        data = json.loads(text) if text is not None else None
    except ValueError:
        data = None
    entry = _get(data, "repositories", repository) if data is not None else None
    if not isinstance(entry, dict) or "test_phase" not in entry:
        return None, ""
    phase = entry["test_phase"]
    if not isinstance(phase, str) or not PHASE_NAME.fullmatch(phase):
        return None, (
            f"the declared test_phase {phase!r} for {repository} in Core's "
            f"{PR_CLASSES_FILE} is not a phase name"
        )
    return phase, ""


def _collected_by_root(
    sessions_file: Path | None, workspace: Path
) -> dict[str, set[str]]:
    """The test identities the phase's own pytest sessions selected, by the
    session rootdir (relative to ``workspace``, ``""`` for the workspace
    itself) their node ids are relative to.

    A phase may run several pytest sessions from different rootdirs (a
    repository with a nested project, CICV-M34 A-b); sessions sharing a
    rootdir are merged. Every rootdir must lie inside the workspace."""

    if sessions_file is None:
        raise ReceiptError(
            "no structured report for the test phase (it ran no pytest session "
            "the report plugin saw)"
        )
    lines = [
        line for line in read_sessions(sessions_file) if line.get("role") == "session"
    ]
    if not lines:
        raise ReceiptError("the test phase's report has no controlling session")
    if any(not isinstance(line.get("items"), list) for line in lines):
        raise ReceiptError(
            "the report names no test identities (a session line older than "
            f"{SESSION_SCHEMA})"
        )
    by_root: dict[str, set[str]] = {}
    base = workspace.resolve()
    for line in lines:
        rootdir = line.get("rootdir")
        if not isinstance(rootdir, str) or not rootdir:
            raise ReceiptError(f"a session names no pytest rootdir: {rootdir!r}")
        try:
            relative = Path(rootdir).resolve().relative_to(base)
        except ValueError as error:
            raise ReceiptError(
                f"the pytest rootdir {rootdir} is outside the workspace"
            ) from error
        root = "" if str(relative) == "." else relative.as_posix()
        # A file-grained runner's tests are compared by their file
        # (expected_tests.FILE_RUNNERS, CI-RECEIPT-INTEGRITY).
        by_file = line.get("runner") in expected_tests.FILE_RUNNERS
        by_root.setdefault(root, set()).update(
            str(nodeid).split("::", 1)[0]
            if by_file
            else expected_tests.identity(str(nodeid))
            for nodeid in line["items"]
            if isinstance(nodeid, str)
        )
    return by_root


def _scope_filter(
    action: str, scope: dict[str, Any] | None, root: str
) -> Callable[[str], bool] | None:
    if action == "full":
        return None
    paths = (scope or {}).get("selected_paths")
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        raise ReceiptError("the scoped run recorded no list of selected test files")
    selected = set(paths)
    prefix = f"{root}/" if root else ""
    return lambda path: f"{prefix}{path}" in selected


def _write_expected(out: Path, document: dict[str, Any]) -> dict[str, Any]:
    target = out / EXPECTED_FILE
    data = (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")
    target.write_bytes(data)
    return {
        "file": EXPECTED_FILE,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    }


@dataclass(frozen=True)
class CompletenessInput:
    """What completeness is judged from; ``roots`` is ``None`` when no root is
    declared, and ``roots_reason`` then says why."""

    workspace: Path
    tested: str | None
    phases: Sequence[dict[str, Any]]
    scope: dict[str, Any] | None
    action: str
    report: Path
    out: Path
    roots: Sequence[str] | None
    roots_reason: str = ""
    #: The declared phase that measures completeness (``None``: the final
    #: phase), and why a declaration could not be read.
    test_phase: str | None = None
    test_phase_reason: str = ""
    #: The repository's declared exclusions (CI-RECEIPT-INTEGRITY), and why a
    #: declaration could not be read.
    exclusions: Sequence[Exclusion] = ()
    exclusions_reason: str = ""
    #: The repository's declared test runner, and why a declaration could not
    #: be read.
    runner: str = "pytest"
    runner_reason: str = ""


def _repository_path(root: str, path: str) -> str:
    return f"{root}/{path}" if root else path


def _root_coverage(
    roots: Sequence[str], root: str, expected: frozenset[str], collected: set[str]
) -> tuple[list[str], list[str]]:
    """The declared roots holding expected tests that no collected test came
    from (uncovered), and those holding no expected test at all (empty)."""

    def files(ids: Iterable[str]) -> set[str]:
        return {_repository_path(root, ident.split("::", 1)[0]) for ident in ids}

    expected_files, collected_files = files(expected), files(collected)
    uncovered, empty = [], []
    for declared in roots:
        if not any(expected_tests.in_roots(f, [declared]) for f in expected_files):
            empty.append(declared)
        elif not any(expected_tests.in_roots(f, [declared]) for f in collected_files):
            uncovered.append(declared)
    return uncovered, empty


def _unscoped_reasons(
    partial: bool,
    missing: Sequence[str],
    uncovered: Sequence[str],
    stop: str | None = None,
) -> list[str]:
    """Why an unscoped (full) run is not whole; empty when it is."""

    reasons = []
    if missing:
        reasons.append(f"{len(missing)} expected test(s) not collected")
    if uncovered:
        reasons.append(
            f"declared root(s) {', '.join(uncovered)} contributed no collected test"
        )
    if partial:
        reasons.append(
            f"the run was partial ({stop})"
            if stop
            else "the run was partial (tests deselected or the run stopped early)"
        )
    return reasons


def _state(
    action: str,
    partial: bool,
    missing: Sequence[str],
    uncovered: Sequence[str],
    stop: str | None = None,
) -> tuple[str, bool, str | None]:
    """``(status, complete, reason)`` (CCVC L3).

    A scoped run (``scoped`` or ``none``) is judged against its own selection:
    ``complete_scoped`` when every selected test was collected, ``omitted``
    when any was not. A full run is ``unscoped``; it is complete only when it
    is whole, and what it misses is reported, never enforced.
    """

    if action in ("scoped", "none"):
        if missing:
            return "omitted", False, f"{len(missing)} selected test(s) not collected"
        return "complete_scoped", True, None
    reasons = _unscoped_reasons(partial, missing, uncovered, stop)
    return "unscoped", not reasons, "; ".join(reasons) or None


@dataclass(frozen=True)
class Measured:
    """What the phase collected and what its revision expects, in one id space:
    relative to ``root`` (one session rootdir), or to the workspace (``root``
    ``""``) when the sessions ran from several rootdirs, whose per-rootdir
    collection rules are then ``session_roots``."""

    collected: set[str]
    root: str
    expected: Any  # expected_tests.Expected (a module loaded at run time)
    session_roots: tuple[dict[str, Any], ...] = ()


def _derive_for_root(given: CompletenessInput, action: str, root: str) -> Any:
    """The tests the configuration at ``root`` expects under the declared roots
    in the selected scope, relative to ``root``."""

    assert given.roots is not None and given.tested is not None
    deriver = (
        expected_tests.derive_files
        if given.runner in expected_tests.FILE_RUNNERS
        else expected_tests.derive
    )
    return deriver(
        given.workspace,
        given.tested,
        roots=given.roots,
        root=root,
        only=_scope_filter(action, given.scope, root),
    )


def _measure(given: CompletenessInput, phase: str, action: str) -> Measured:
    """Collected and expected tests of the measured phase. With one session
    rootdir, ids are relative to it, exactly as before. With several (CICV-M34
    A-b), each rootdir's configuration is applied to its whole subtree and the
    expected set is the union of all of them, every id on both sides made
    relative to the workspace: a configuration only ever widens what is
    expected (an outer rootdir's rules still apply to a nested project's
    files), and same-named files under different rootdirs stay distinct."""

    by_root = _collected_by_root(
        session_files(given.report).get(phase), given.workspace
    )
    roots = sorted(by_root)
    if len(roots) == 1:
        [root] = roots
        return Measured(by_root[root], root, _derive_for_root(given, action, root))
    tests: set[str] = set()
    files: set[str] = set()
    per_root: list[dict[str, Any]] = []
    first: Any = None
    for root in roots:
        part = _derive_for_root(given, action, root)
        first = first or part.rules
        tests.update(_repository_path(root, ident) for ident in part.tests)
        files.update(_repository_path(root, path) for path in part.files)
        per_root.append({"root": root, "rules": part.rules.as_dict()})
    collected = {
        _repository_path(root, ident)
        for root, idents in by_root.items()
        for ident in idents
    }
    assert first is not None
    expected = expected_tests.Expected(first, tuple(sorted(files)), frozenset(tests))
    return Measured(collected, "", expected, tuple(per_root))


def _why_unknown(
    given: CompletenessInput, counts: Mapping[str, Any], action: str
) -> str | None:
    """Why completeness cannot be judged at all, or ``None`` when it can."""

    if given.tested is None:
        return "no tested revision"
    if not given.phases:
        return "no phase record"
    if given.roots is None:
        return given.roots_reason
    if given.test_phase_reason:
        return given.test_phase_reason
    if given.runner_reason:
        return given.runner_reason
    if given.test_phase is not None and not any(
        p["phase"] == given.test_phase for p in given.phases
    ):
        return f"the declared test phase {given.test_phase!r} is not a planned phase"
    if action not in ("full", "scoped", "none"):
        return f"the test scope is {action}"
    if counts.get("status") != "known":
        return f"the test phase's counts are unknown: {counts.get('reason')}"
    return None


def measured_phase(
    phases: Sequence[dict[str, Any]], declared: str | None
) -> dict[str, Any] | None:
    """The phase whose sessions measure completeness: the declared one, or the
    final phase when none is declared."""

    if not phases:
        return None
    if declared is None:
        return phases[-1]
    return next((p for p in phases if p["phase"] == declared), None)


def _with_exclusions(
    reason: str | None,
    given: CompletenessInput,
    rows: Sequence[dict[str, Any]],
    undeclared: int,
    missing: bool,
) -> str | None:
    """The completeness reason with the declared exclusions that explain a
    shortfall (they never make it complete) and any unreadable declaration."""

    if missing and given.exclusions:
        declared = _declared_reason(rows, undeclared)
        reason = f"{reason}; {declared}" if reason else declared
    if given.exclusions_reason:
        reason = "; ".join(part for part in (reason, given.exclusions_reason) if part)
    return reason


def completeness_for(
    given: CompletenessInput,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Whether the test phase collected every test the tested revision defines
    under the repository's declared test roots, and the attached expected set.

    The expected set comes from the source tree at ``tested``
    (``tools/expected_tests.py``), bounded by the declared roots, never from
    the report or the run's own configuration. ``complete`` is ``True`` only
    when nothing expected is missing, every declared root that holds tests
    contributed a collected test, and the run was full and not partial.
    Whatever cannot be established is ``unknown`` with the reason, never
    complete.
    """

    phases, roots = given.phases, given.roots
    measured = measured_phase(phases, given.test_phase)
    phase = str(measured["phase"]) if measured else given.test_phase
    counts = measured["counts"] if measured else {}
    # The scope decides only the final phase; an earlier phase always runs whole.
    action = given.action if measured is None or measured is phases[-1] else "full"
    unknown = _why_unknown(given, counts, action)
    if unknown is not None:
        return _no_completeness(unknown, phase, action, roots), None
    assert roots is not None and given.tested is not None and phase is not None
    if action == "none":
        # The selection is empty: nothing was expected, nothing ran.
        return {
            "status": "complete_scoped",
            "complete": True,
            "reason": None,
            "phase": phase,
            "scope": action,
            "partial": bool(counts["partial"]),
            "expected": 0,
            "collected": 0,
            "missing": 0,
            "missing_sample": [],
            "declared_roots": list(roots),
            "uncovered_roots": [],
            "empty_roots": [],
        }, None
    try:
        measurement = _measure(given, phase, action)
    except (OSError, UnicodeDecodeError, ReceiptError) as error:
        return _no_completeness(str(error), phase, action, roots), None
    except expected_tests.DerivationError as error:
        return _no_completeness(
            f"expected tests not derivable: {error}", phase, action, roots
        ), None
    collected, root, derived = (
        measurement.collected,
        measurement.root,
        measurement.expected,
    )
    if not derived.tests:
        reason = (
            "the revision defines no test under the declared roots in the selected "
            f"scope ({len(collected)} collected)"
        )
        return _no_completeness(reason, phase, action, roots), None
    missing = sorted(derived.tests - collected)
    expected = len(derived.tests)
    uncovered, empty = _root_coverage(roots, root, derived.tests, collected)
    if action == "scoped":
        # A declared root the selection does not reach is not a gap of the run.
        uncovered = []
    partial = bool(counts["partial"])
    listed = (given.scope or {}).get("always_run")
    always_run = listed if action == "scoped" and isinstance(listed, list) else []
    exclusions, undeclared = account_exclusions(
        missing, given.exclusions, root, always_run
    )
    shortfall = bool(missing)
    if action == "scoped":
        # A selected file may hold tests the repository's suite leaves out on purpose
        # (docs/pr-test-scope.md, 2027-01-01). This run never owed those: they are named
        # in the reason and counted nowhere. Any other missing test is still omitted.
        expected -= len(missing) - len(undeclared)
        missing = undeclared
    status, complete, state_reason = _state(
        action, partial, missing, uncovered, counts.get("reason")
    )
    state_reason = _with_exclusions(
        state_reason, given, exclusions, len(undeclared), shortfall
    )
    document: dict[str, Any] = {
        "schema": EXPECTED_SCHEMA,
        "revision": given.tested,
        "root": root,
        "scope": {
            "action": action,
            "paths": (given.scope or {}).get("selected_paths"),
        },
        "rules": derived.rules.as_dict(),
        "files": list(derived.files),
        "tests": sorted(derived.tests),
        "missing": missing,
        "uncovered_roots": uncovered,
        "empty_roots": empty,
        # CI-RECEIPT-INTEGRITY: the declared exclusions each missing test falls
        # under, and the ones none declares (an undeclared shortfall).
        "exclusions": exclusions,
        "undeclared_missing": undeclared,
    }
    if measurement.session_roots:
        # Several session rootdirs: ids are workspace-relative, and each
        # rootdir's own collection rules are recorded ("rules" is the first's).
        document["session_roots"] = list(measurement.session_roots)
    attachment = _write_expected(given.out, document)
    return {
        "status": status,
        "complete": complete,
        "reason": state_reason,
        "phase": phase,
        "scope": action,
        "partial": partial,
        "expected": expected,
        "collected": expected - len(missing),
        "missing": len(missing),
        "missing_sample": missing[:MISSING_SAMPLE],
        "declared_roots": list(roots),
        "uncovered_roots": uncovered,
        "empty_roots": empty,
    }, attachment


def _tests_passed(
    job_status: str | None,
    phases: Sequence[dict[str, Any]],
    declared: str | None = None,
    empty_selection: bool = False,
    deferred: bool = False,
    stopped: Sequence[str] = (),
    untested: str = "",
) -> tuple[str, str]:
    """``empty_selection``: the scope tool authoritatively selected no test
    (#575). Its final phase is truthfully ``not_run``; on a successful job
    with no failure anywhere that is the selection's result, not an omission,
    and the phase ran no test that could fail.

    ``deferred``: the event left the test phase to the nightly (AGENTS.md §85).
    Whatever tests an earlier phase ran, that phase did not run, so a run
    without a failure proves nothing about it.

    ``stopped``: the phases Core stopped at a ceiling (:func:`stopped_early`).
    A run that left one unfinished is never a pass, whatever its tests did.

    ``untested``: why the repository has no test to pass (a generated site)."""

    final = phases[-1] if phases else None
    measured = measured_phase(phases, declared) if declared else final
    # `.github` declares `validate`, which a judged event leaves to the nightly too.
    if declared and measured is None and not deferred:
        return "unknown", f"the declared test phase {declared!r} is not a planned phase"
    counts = (measured or {}).get("counts") or {}
    failures = (counts.get("failed") or 0) + (counts.get("errored") or 0)
    failed = any(p and p["status"] == "fail" for p in (final, measured))
    if job_status == "failure" or failed or failures:
        stop = counts.get("reason") if counts.get("status") == "known" else None
        if not stop:
            return "unsatisfied", "the job or its test phase failed"
        said = f"{failures} failed or errored" if failures else "no test had failed"
        return "unsatisfied", f"the test phase was stopped ({stop}); {said}"
    if untested:
        return "unknown", untested
    if stopped:
        left = (
            f"phase {', '.join(stopped)} was stopped at its ceiling and left to the "
            "nightly full suite; a stopped phase is never a pass"
        )
        return "unknown", f"{left}; {DEFERRED}" if deferred else left
    if deferred:
        return "unknown", DEFERRED

    def ran_or_selected_none(phase: dict[str, Any] | None) -> bool:
        if phase is None:
            return False
        if phase["status"] == "pass":
            return True
        return empty_selection and phase is final and phase["status"] == "not_run"

    passed = all(ran_or_selected_none(p) for p in (final, measured))
    if job_status == "success" and passed:
        if counts.get("status") != "known":
            return "unknown", "the test phase passed but its counts are unknown"
        if final is not None and final["status"] == "not_run":
            return (
                "satisfied",
                "authoritative empty selection: no test was selected and none ran",
            )
        return "satisfied", "the test phase passed with no failure or error"
    return "unknown", f"job {job_status or 'unknown'}"


def _without_external(status: str, detail: str) -> tuple[str, str]:
    """``tests_passed`` of a run whose declared external checkout was withheld: a
    failure stays one, and anything else is unknown."""

    if status == "unsatisfied":
        return status, detail
    rest = "" if status == "satisfied" else f"; {detail}"
    return "unknown", EXTERNAL_WITHHELD + rest


def obligations_for(
    tested: str | None,
    suite: dict[str, Any],
    completeness: dict[str, Any],
    job_status: str | None,
    phases: Sequence[dict[str, Any]],
    declared: str | None = None,
    requested: str | None = None,
    withheld: bool = False,
) -> list[dict[str, Any]]:
    """Each obligation a passing receipt has to hold, with its status.
    ``declared`` is the repository's declared test phase, if any.
    ``requested`` is the revision the job asked for (``RECEIPT_REVISION``):
    when it is set and the workspace has another revision checked out, the run
    tested a different subject than the one it is bound to, and
    ``revision_bound`` is unsatisfied (CICV-A1).
    ``withheld``: the declared external checkout was not fetched. Tests that need
    it cannot have passed, so ``tests_passed`` is unknown unless one failed."""

    if completeness["status"] == "unknown":
        collection = "unknown"
    else:
        collection = "satisfied" if completeness["complete"] is True else "unsatisfied"
    passed, passed_detail = _tests_passed(
        job_status,
        phases,
        declared,
        empty_selection=suite.get("action") == "none"
        and suite.get("selection") == SELECTION_AUTHORITATIVE,
        deferred=suite.get("action") == "nightly",
        stopped=stopped_early(phases, suite),
        untested=NO_TEST_SUITE if suite.get("action") == "generated_site" else "",
    )
    if withheld:
        passed, passed_detail = _without_external(passed, passed_detail)
    if not tested:
        bound, bound_detail = "unsatisfied", "no tested revision"
    elif requested and requested != tested:
        bound, bound_detail = (
            "unsatisfied",
            f"tested {tested} is not the requested revision {requested}",
        )
    else:
        bound, bound_detail = "satisfied", tested
    rows = [
        ("revision_bound", bound, bound_detail),
        ("scope_recorded",
         "satisfied"
         if suite["action"] in ("full", "scoped", "none", "nightly", "generated_site")
         else "unknown",
         f"selected suite {suite['action']}"),
        ("expected_derived",
         "satisfied" if completeness["status"] != "unknown" else "unknown",
         completeness["reason"] or "derived from the tested revision"),
        ("collection_complete", collection,
         completeness["reason"] or "every expected test was collected"),
        ("tests_passed", passed, passed_detail),
    ]  # fmt: skip
    return [
        {"id": ident, "status": status, "detail": detail}
        for ident, status, detail in rows
    ]


def omission_gate(suite: dict[str, Any], completeness: dict[str, Any]) -> str | None:
    """``fails`` when an authoritative selection omitted a test (the job
    fails), ``reported`` when an older record's run omitted one, else ``None``.

    Only a scope record that ``run.py`` marks ``selection: authoritative``
    (CCVC L3) is held to its selection: a consumer whose pinned verification
    action predates that selector cannot add a test, so its omissions are
    reported until its pin advances (docs/analyze-receipt.md).
    """

    if completeness["status"] != "omitted":
        return None
    return "fails" if suite.get("selection") == SELECTION_AUTHORITATIVE else "reported"


def final_result(
    job_status: str | None,
    obligations: Sequence[dict[str, Any]],
    gate: str | None = None,
) -> str:
    """``pass`` only when every obligation is satisfied; never on unknown.
    ``fail`` when the omission gate fails."""

    statuses = {row["id"]: row["status"] for row in obligations}
    if job_status == "cancelled":
        return "cancelled"
    if (
        job_status == "failure"
        or statuses.get("tests_passed") == "unsatisfied"
        or gate == "fails"
    ):
        return "fail"
    if all(status == "satisfied" for status in statuses.values()):
        return "pass"
    return "incomplete" if job_status == "success" else "unknown"


def verdict_for(env: Mapping[str, str]) -> dict[str, Any]:
    job_status = env.get("RECEIPT_JOB_STATUS", "").strip() or None
    result = {"success": "pass", "failure": "fail", "cancelled": "cancelled"}.get(
        job_status or "", "unknown"
    )
    return {
        "result": result,
        "job_status": job_status,
        "repository_verification": env.get("RECEIPT_VERIFY_STATUS", "").strip() or None,
        "verification_outcome": env.get("RECEIPT_VERIFY_OUTCOME", "").strip() or None,
        "contract_mode": env.get("RECEIPT_VERIFY_MODE", "").strip() or None,
        "failure_kind": env.get("RECEIPT_VERIFY_FAILURE", "").strip() or None,
        "omission_gate": None,
    }


def _positive(value: str | None) -> int:
    try:
        number = int((value or "").strip())
    except ValueError as error:
        raise ReceiptError(f"not a positive integer: {value!r}") from error
    if number < 1:
        raise ReceiptError(f"not a positive integer: {value!r}")
    return number


def build(env: Mapping[str, str], out: Path, core: Path | None) -> dict[str, Any]:
    """The receipt for this job; report files are copied into ``out``."""

    errors: list[str] = []
    repository = env.get("RECEIPT_REPOSITORY", "").strip()
    if not REPOSITORY.match(repository):
        raise ReceiptError(f"RECEIPT_REPOSITORY is not owner/name: {repository!r}")
    run_id = _positive(env.get("GITHUB_RUN_ID"))
    run_attempt = _positive(env.get("GITHUB_RUN_ATTEMPT"))
    workspace = Path(env.get("RECEIPT_WORKSPACE", "").strip() or ".")
    tested = _sha(_git("rev-parse", "HEAD", cwd=workspace))
    if tested is None:
        errors.append(f"the workspace {workspace} has no readable HEAD")
    core_sha = _sha(env.get("CORE_SHA"))
    workflow_path, workflow_blob, workflow_reason = resolve_workflow(
        env, core, core_sha
    )
    if workflow_reason:
        errors.append(f"workflow_blob: {workflow_reason}")
    temp = env.get("RUNNER_TEMP", "").strip()
    report = Path(temp, REPORT_DIR) if temp else Path(REPORT_DIR)
    scope: dict[str, Any] | None = None
    scope_file = report / SCOPE_RECORD_FILE
    if scope_file.is_file():
        try:
            loaded = json.loads(scope_file.read_text(encoding="utf-8"))
            scope = loaded if isinstance(loaded, dict) else None
        except (OSError, ValueError) as error:
            errors.append(f"{SCOPE_RECORD_FILE} unreadable: {error}")
    verify_outcome = env.get("RECEIPT_VERIFY_OUTCOME", "").strip()
    suite = selected_suite(scope, verify_outcome)
    out.mkdir(parents=True, exist_ok=True)
    phases, phases_reason = read_phases(report, scope, out, errors)
    if not phases and verify_outcome in ("skipped", "cancelled"):
        phases_reason = f"repository verification {verify_outcome}"
    roots, roots_reason = declared_roots(core, core_sha, repository)
    test_phase, test_phase_reason = declared_test_phase(core, core_sha, repository)
    exclusions, exclusions_reason = declared_exclusions(core, core_sha, repository)
    if exclusions_reason:
        errors.append(exclusions_reason)
    runner, runner_reason = declared_test_runner(core, core_sha, repository)
    completeness, expected_attachment = completeness_for(
        CompletenessInput(
            workspace, tested, phases, scope, suite["action"], report, out,
            roots, roots_reason, test_phase, test_phase_reason,
            exclusions, exclusions_reason, runner, runner_reason,
        )
    )  # fmt: skip
    verdict = verdict_for(env)
    requested = _sha(env.get("RECEIPT_REVISION"))
    obligations = obligations_for(
        tested,
        suite,
        completeness,
        verdict["job_status"],
        phases,
        test_phase,
        requested,
        withheld=(report / EXTERNAL_RECORD_FILE).exists(),
    )
    verdict["omission_gate"] = omission_gate(suite, completeness)
    verdict["result"] = final_result(
        verdict["job_status"], obligations, verdict["omission_gate"]
    )
    return {
        "schema": SCHEMA,
        "repository": repository,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "job": env.get("GITHUB_JOB", "").strip(),
        "matrix_id": env.get("RECEIPT_MATRIX_ID", "").strip(),
        "event": env.get("GITHUB_EVENT_NAME", "").strip(),
        "tested_revision": tested,
        "requested_revision": requested,
        "base": resolve_base(env, tested),
        "core_sha": core_sha,
        "workflow_path": workflow_path,
        "workflow_blob": workflow_blob,
        "class": env.get("RECEIPT_CLASS", "").strip() or None,
        "mode": env.get("RECEIPT_CLASS_MODE", "").strip() or None,
        "selected_suite": suite,
        "phases": phases,
        "phases_reason": phases_reason,
        "completeness": completeness,
        "obligations": obligations,
        "verdict": verdict,
        "raw_report": {
            "phases": _attach(report / PHASES_RECORD_FILE, out),
            "test_scope": _attach(scope_file, out),
            "expected_tests": expected_attachment,
        },
        "errors": errors,
    }


def fallback(env: Mapping[str, str], error: BaseException) -> dict[str, Any]:
    """A receipt that records why the full one could not be built."""

    def number(name: str) -> int:
        try:
            return max(1, int(env.get(name, "").strip()))
        except ValueError:
            return 1

    repository = env.get("RECEIPT_REPOSITORY", "").strip()
    suite = selected_suite(None, "")
    completeness = _no_completeness("the receipt could not be built", None, None)
    verdict = verdict_for(env)
    obligations = obligations_for(None, suite, completeness, verdict["job_status"], [])
    verdict["result"] = final_result(verdict["job_status"], obligations)
    return {
        "schema": SCHEMA,
        "repository": repository if REPOSITORY.match(repository) else "unknown/unknown",
        "run_id": number("GITHUB_RUN_ID"),
        "run_attempt": number("GITHUB_RUN_ATTEMPT"),
        "job": env.get("GITHUB_JOB", "").strip(),
        "matrix_id": env.get("RECEIPT_MATRIX_ID", "").strip(),
        "event": env.get("GITHUB_EVENT_NAME", "").strip(),
        "tested_revision": None,
        "requested_revision": _sha(env.get("RECEIPT_REVISION")),
        "base": {"sha": None, "source": None, "reason": "receipt incomplete"},
        "core_sha": _sha(env.get("CORE_SHA")),
        "workflow_path": None,
        "workflow_blob": None,
        "class": env.get("RECEIPT_CLASS", "").strip() or None,
        "mode": env.get("RECEIPT_CLASS_MODE", "").strip() or None,
        "selected_suite": suite,
        "phases": [],
        "phases_reason": f"the receipt could not be built: {error}",
        "completeness": completeness,
        "obligations": obligations,
        "verdict": verdict,
        "raw_report": {"phases": None, "test_scope": None, "expected_tests": None},
        "errors": [f"{type(error).__name__}: {error}"],
    }


# --- validation ----------------------------------------------------------------


Rule = tuple[Callable[[Any], bool], str]


def _nullable(value: Any, kind: type) -> bool:
    return value is None or (isinstance(value, kind) and not isinstance(value, bool))


def _optional_string(value: Any) -> bool:
    return _nullable(value, str)


def _optional_sha(value: Any) -> bool:
    return value is None or (isinstance(value, str) and bool(SHA.match(value)))


def _positive_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _count(value: Any) -> bool:
    return _int(value) is not None


def _optional_count(value: Any) -> bool:
    return value is None or _count(value)


def _attachment(value: Any) -> bool:
    return value is None or (
        isinstance(value, dict)
        and set(value) == {"file", "sha256", "bytes"}
        and isinstance(value["file"], str)
        and isinstance(value["sha256"], str)
        and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is not None
        and _count(value["bytes"])
    )


STRING: Rule = (lambda value: isinstance(value, str), "a string")
OPTIONAL_STRING: Rule = (_optional_string, "a string or null")
OPTIONAL_SHA: Rule = (_optional_sha, "a full lowercase sha or null")
POSITIVE: Rule = (_positive_integer, "a positive integer")
OPTIONAL_COUNT: Rule = (_optional_count, "a non-negative integer or null")
RECEIPT_RULES: dict[str, Rule] = {
    "schema": (lambda value: value == SCHEMA, SCHEMA),
    "repository": (
        lambda value: isinstance(value, str) and bool(REPOSITORY.match(value)),
        "owner/name",
    ),
    "run_id": POSITIVE,
    "run_attempt": POSITIVE,
    "job": STRING,
    "matrix_id": STRING,
    "event": STRING,
    "tested_revision": OPTIONAL_SHA,
    "requested_revision": OPTIONAL_SHA,
    "core_sha": OPTIONAL_SHA,
    "workflow_path": OPTIONAL_STRING,
    "workflow_blob": OPTIONAL_SHA,
    "class": OPTIONAL_STRING,
    "mode": OPTIONAL_STRING,
    "errors": (
        lambda value: (
            isinstance(value, list) and all(isinstance(i, str) for i in value)
        ),
        "a list of strings",
    ),
}
BASE_RULES: dict[str, Rule] = {
    "sha": OPTIONAL_SHA,
    "source": OPTIONAL_STRING,
    "reason": OPTIONAL_STRING,
}
SUITE_RULES: dict[str, Rule] = {
    "action": (lambda value: value in ACTIONS, f"one of {list(ACTIONS)}"),
    "phase": OPTIONAL_STRING,
    "scope_mode": OPTIONAL_STRING,
    "selection": (
        lambda value: value is None or value in SELECTIONS,
        f"null or one of {list(SELECTIONS)}",
    ),
    "selected_files": OPTIONAL_COUNT,
    "total_files": OPTIONAL_COUNT,
    "reason": OPTIONAL_STRING,
}
VERDICT_RULES: dict[str, Rule] = {
    "result": (lambda value: value in RESULTS, f"one of {list(RESULTS)}"),
    "job_status": OPTIONAL_STRING,
    "repository_verification": OPTIONAL_STRING,
    "verification_outcome": OPTIONAL_STRING,
    "contract_mode": OPTIONAL_STRING,
    "failure_kind": OPTIONAL_STRING,
    "omission_gate": (
        lambda value: value is None or value in OMISSION_GATES,
        f"null or one of {list(OMISSION_GATES)}",
    ),
}
ATTACHMENT = "null or {file, sha256, bytes}"
RAW_RULES: dict[str, Rule] = {
    "phases": (_attachment, ATTACHMENT),
    "test_scope": (_attachment, ATTACHMENT),
    "expected_tests": (_attachment, ATTACHMENT),
}


def _string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


STRING_LIST: Rule = (_string_list, "a list of strings")
COMPLETENESS_RULES: dict[str, Rule] = {
    "status": (lambda value: value in COMPLETENESS, f"one of {list(COMPLETENESS)}"),
    "complete": (
        lambda value: value in (True, False, "unknown"),
        "true, false or unknown",
    ),
    "partial": (
        lambda value: value is None or isinstance(value, bool),
        "true, false or null",
    ),
    "declared_roots": (
        lambda value: value is None or _string_list(value),
        "null or a list of globs",
    ),
    "uncovered_roots": STRING_LIST,
    "empty_roots": STRING_LIST,
    "reason": OPTIONAL_STRING,
    "phase": OPTIONAL_STRING,
    "scope": (
        lambda value: value is None or value in ACTIONS,
        f"null or one of {list(ACTIONS)}",
    ),
    "expected": OPTIONAL_COUNT,
    "collected": OPTIONAL_COUNT,
    "missing": OPTIONAL_COUNT,
    "missing_sample": (
        lambda value: (
            isinstance(value, list)
            and len(value) <= MISSING_SAMPLE
            and all(isinstance(item, str) for item in value)
        ),
        f"a list of at most {MISSING_SAMPLE} test ids",
    ),
}
OBLIGATION_RULES: dict[str, Rule] = {
    "id": (lambda value: value in OBLIGATIONS, f"one of {list(OBLIGATIONS)}"),
    "status": (
        lambda value: value in OBLIGATION_STATUSES,
        f"one of {list(OBLIGATION_STATUSES)}",
    ),
    "detail": STRING,
}
PHASE_RULES: dict[str, Rule] = {
    "phase": (
        lambda value: (
            isinstance(value, str) and PHASE_NAME.fullmatch(value) is not None
        ),
        "a make target name",
    ),
    "status": (lambda value: value in PHASE_STATUSES, f"one of {list(PHASE_STATUSES)}"),
    "report": OPTIONAL_STRING,
    "raw_report": (_attachment, ATTACHMENT),
}
KNOWN_COUNT_RULES: dict[str, Rule] = {
    **{name: (_count, "a non-negative integer when known") for name in COUNT_FIELDS},
    "sessions": (_count, "a non-negative integer when known"),
    "partial": (lambda value: isinstance(value, bool), "true or false when known"),
    "reason": OPTIONAL_STRING,
}
UNKNOWN_COUNT_RULES: dict[str, Rule] = {
    **{
        name: (lambda value: value is None, "null when unknown")
        for name in COUNT_FIELDS
    },
    "partial": (lambda value: value is None, "null when unknown"),
    "sessions": OPTIONAL_COUNT,
    "reason": (
        lambda value: isinstance(value, str) and bool(value),
        "a reason when unknown",
    ),
}


def _check(value: Any, rules: dict[str, Rule], label: str, problems: list[str]) -> None:
    """``value`` must be an object with exactly the rules' keys, each valid."""

    if not isinstance(value, dict) or set(value) != set(rules):
        problems.append(f"{label} must hold exactly {sorted(rules)}")
        return
    for name, (valid, description) in rules.items():
        if not valid(value[name]):
            problems.append(f"{label}.{name} must be {description}")


def _check_counts(counts: Any, label: str, problems: list[str]) -> None:
    keys = {"status", *KNOWN_COUNT_RULES}
    if not isinstance(counts, dict) or set(counts) != keys:
        problems.append(f"{label} must hold exactly {sorted(keys)}")
        return
    if counts["status"] not in ("known", "unknown"):
        problems.append(f"{label}.status must be known or unknown")
        return
    rules = KNOWN_COUNT_RULES if counts["status"] == "known" else UNKNOWN_COUNT_RULES
    for name, (valid, description) in rules.items():
        if not valid(counts[name]):
            problems.append(f"{label}.{name} must be {description}")


def _check_phase(entry: Any, label: str, problems: list[str]) -> bool:
    """Check one phase entry; True when it has the right shape."""

    keys = {*PHASE_RULES, "counts"}
    if not isinstance(entry, dict) or set(entry) != keys:
        problems.append(f"{label} must hold exactly {sorted(keys)}")
        return False
    for name, (valid, description) in PHASE_RULES.items():
        if not valid(entry[name]):
            problems.append(f"{label}.{name} must be {description}")
    _check_counts(entry["counts"], f"{label}.counts", problems)
    return True


def _check_phases(phases: Any, reason: Any, problems: list[str]) -> None:
    if not isinstance(phases, list):
        problems.append("phases must be a list")
        return
    if not phases and not (isinstance(reason, str) and reason):
        problems.append("phases_reason must say why no phase is recorded")
    if phases and reason is not None:
        problems.append("phases_reason must be null when phases are recorded")
    names = [
        entry["phase"]
        for index, entry in enumerate(phases)
        if _check_phase(entry, f"phases[{index}]", problems)
    ]
    if len(names) != len(set(names)):
        problems.append("phases must name each phase once")


def _check_unknown_state(value: dict[str, Any], problems: list[str]) -> None:
    numbers = [value[name] for name in ("expected", "collected", "missing")]
    if not value["reason"] or any(number is not None for number in numbers):
        problems.append("completeness unknown needs a reason and null counts")
    if value["complete"] != "unknown":
        problems.append("completeness.complete is unknown when the status is")


def _check_known_counts(value: dict[str, Any], problems: list[str]) -> bool:
    """The counts a known state needs; ``False`` when they are absent."""

    numbers = [value[name] for name in ("expected", "collected", "missing")]
    if any(number is None for number in numbers) or value["partial"] is None:
        problems.append("completeness known needs its counts and partial")
        return False
    if value["declared_roots"] is None:
        problems.append("completeness known needs the declared roots")
    if value["expected"] != value["collected"] + value["missing"]:
        problems.append("completeness.expected must be collected + missing")
    return True


def _check_scoped_state(value: dict[str, Any], problems: list[str]) -> None:
    """``complete_scoped`` and ``omitted``: a scoped run, judged by its selection."""

    scope, missing = value["scope"], value["missing"]
    if value["status"] == "complete_scoped":
        if scope not in ("scoped", "none") or missing != 0:
            problems.append(
                "completeness complete_scoped is a scoped run that missed nothing"
            )
        if value["complete"] is not True:
            problems.append("completeness complete_scoped is complete")
        return
    if scope != "scoped" or missing < 1:
        problems.append(
            "completeness omitted is a scoped run that missed a selected test"
        )
    if value["complete"] is not False:
        problems.append("completeness omitted is not complete")


def _check_unscoped_state(value: dict[str, Any], problems: list[str]) -> None:
    whole = (
        value["missing"] == 0
        and not value["uncovered_roots"]
        and value["partial"] is False
    )
    if value["scope"] != "full":
        problems.append("completeness unscoped is a full run")
    if value["complete"] is not whole:
        problems.append(
            "completeness unscoped is complete exactly when nothing is missing, "
            "no declared root is uncovered, and the run was not partial"
        )


def _check_completeness(value: Any, problems: list[str]) -> None:
    before = len(problems)
    _check(value, COMPLETENESS_RULES, "completeness", problems)
    if len(problems) > before:
        return
    if value["status"] == "unknown":
        _check_unknown_state(value, problems)
        return
    if not _check_known_counts(value, problems):
        return
    if value["status"] in ("complete_scoped", "omitted"):
        _check_scoped_state(value, problems)
    else:
        _check_unscoped_state(value, problems)


def _check_obligations(value: Any, problems: list[str]) -> None:
    if not isinstance(value, list) or len(value) != len(OBLIGATIONS):
        problems.append(f"obligations must list {list(OBLIGATIONS)}")
        return
    for index, (row, ident) in enumerate(zip(value, OBLIGATIONS)):
        label = f"obligations[{index}]"
        _check(row, OBLIGATION_RULES, label, problems)
        if isinstance(row, dict) and row.get("id") != ident:
            problems.append(f"{label}.id must be {ident}")


def _check_result(receipt: dict[str, Any], problems: list[str]) -> None:
    verdict, obligations = receipt["verdict"], receipt["obligations"]
    if not isinstance(verdict, dict) or verdict.get("result") != "pass":
        return
    satisfied = isinstance(obligations, list) and all(
        isinstance(row, dict) and row.get("status") == "satisfied"
        for row in obligations
    )
    complete = (
        isinstance(receipt["completeness"], dict)
        and receipt["completeness"].get("complete") is True
    )
    if not (satisfied and complete):
        problems.append(
            "verdict.result is pass only when every obligation is satisfied"
        )


def _check_deferred(receipt: dict[str, Any], problems: list[str]) -> None:
    """A receipt whose test phase was left to the nightly, or whose repository
    holds no test suite, proves no test."""

    suite, obligations = receipt["selected_suite"], receipt["obligations"]
    if not isinstance(suite, dict) or suite.get("action") not in UNTESTED_ACTIONS:
        return
    why = (
        "the tests were deferred"
        if suite["action"] == "nightly"
        else "the repository holds no test suite"
    )
    verdict = receipt["verdict"]
    if isinstance(verdict, dict) and verdict.get("result") == "pass":
        problems.append(f"verdict.result is never pass when {why}")
    if isinstance(obligations, list) and any(
        isinstance(row, dict)
        and row.get("id") == "tests_passed"
        and row.get("status") == "satisfied"
        for row in obligations
    ):
        problems.append(f"tests_passed is never satisfied when {why}")


def _check_gate(receipt: dict[str, Any], problems: list[str]) -> None:
    verdict, suite = receipt["verdict"], receipt["selected_suite"]
    completeness = receipt["completeness"]
    if not all(isinstance(part, dict) for part in (verdict, suite, completeness)):
        return
    if "status" not in completeness:
        return
    if verdict.get("omission_gate") != omission_gate(suite, completeness):
        problems.append(
            "verdict.omission_gate is fails exactly for an omitted authoritative "
            "selection, reported for any other omitted run, and null otherwise"
        )
    elif verdict.get("omission_gate") == "fails" and verdict.get("result") != "fail":
        problems.append("verdict.result is fail when the omission gate fails")


def validate(receipt: Any) -> list[str]:
    """Every way ``receipt`` differs from ``l9.core-analyze-receipt/v4``."""

    if not isinstance(receipt, dict):
        return ["a receipt is a JSON object"]
    nested = {
        "base",
        "selected_suite",
        "phases",
        "phases_reason",
        "completeness",
        "obligations",
        "verdict",
        "raw_report",
    }
    required = set(RECEIPT_RULES) | nested
    if set(receipt) != required:
        missing = sorted(required - set(receipt))
        extra = sorted(set(receipt) - required)
        return [f"keys differ (missing {missing}, unexpected {extra})"]
    problems: list[str] = []
    for name, (valid, description) in RECEIPT_RULES.items():
        if not valid(receipt[name]):
            problems.append(f"{name} must be {description}")
    _check(receipt["base"], BASE_RULES, "base", problems)
    _check(receipt["selected_suite"], SUITE_RULES, "selected_suite", problems)
    _check_phases(receipt["phases"], receipt["phases_reason"], problems)
    _check_completeness(receipt["completeness"], problems)
    _check_obligations(receipt["obligations"], problems)
    _check(receipt["verdict"], VERDICT_RULES, "verdict", problems)
    _check(receipt["raw_report"], RAW_RULES, "raw_report", problems)
    _check_result(receipt, problems)
    _check_deferred(receipt, problems)
    _check_gate(receipt, problems)
    return problems


# --- the job that wrote the receipt ---------------------------------------------


JOB_RULES: dict[str, Rule] = {
    "schema": (lambda value: value == JOB_SCHEMA, JOB_SCHEMA),
    "run_repository": RECEIPT_RULES["repository"],
    "run_id": POSITIVE,
    "run_attempt": POSITIVE,
    "check_run_id": POSITIVE,
    "receipt_sha256": (
        lambda value: (
            isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
        ),
        "a lowercase sha256",
    ),
}


def job_identity(env: Mapping[str, str], receipt: bytes) -> dict[str, Any] | None:
    """The job that wrote ``receipt``, or ``None`` when the runner names none.

    ``check_run_id`` is ``job.check_run_id``, the id GitHub's REST API gives the
    same job (``/actions/jobs/<id>``). ``run_repository`` is the repository the
    run belongs to: a nightly or canary leg's receipt names the repository it
    tested instead. The digest binds the document to one receipt. Nothing is
    guessed: an absent or malformed value gives no identity at all."""

    try:
        document = {
            "schema": JOB_SCHEMA,
            "run_repository": env.get("GITHUB_REPOSITORY", "").strip(),
            "run_id": _positive(env.get("GITHUB_RUN_ID")),
            "run_attempt": _positive(env.get("GITHUB_RUN_ATTEMPT")),
            "check_run_id": _positive(env.get("RECEIPT_CHECK_RUN_ID")),
            "receipt_sha256": hashlib.sha256(receipt).hexdigest(),
        }
    except ReceiptError:
        return None
    return None if validate_job_identity(document, receipt) else document


def validate_job_identity(document: Any, receipt: bytes) -> list[str]:
    """Every way ``document`` fails to name the job that wrote ``receipt``."""

    problems: list[str] = []
    _check(document, JOB_RULES, "job identity", problems)
    if problems:
        return problems
    if document["receipt_sha256"] != hashlib.sha256(receipt).hexdigest():
        return ["job identity.receipt_sha256 is another receipt's"]
    named = json.loads(receipt)
    return [
        f"job identity.{name} is not the receipt's"
        for name in ("run_id", "run_attempt")
        if document[name] != named.get(name)
    ]


def _write_job_identity(env: Mapping[str, str], out: Path, receipt: bytes) -> str:
    """Write the identity beside the receipt; the line that says what happened.
    A receipt without one stays valid, so nothing here fails the job."""

    document = job_identity(env, receipt)
    if document is None:
        return "job identity not recorded (the runner named no check run)"
    try:
        (out / JOB_FILE).write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    except OSError as error:
        return f"job identity not recorded ({error})"
    return f"job identity: check run {document['check_run_id']}"


# --- command line --------------------------------------------------------------


def _write(args: argparse.Namespace) -> int:
    out = Path(args.out)
    env = dict(os.environ)
    try:
        receipt = build(env, out, Path(args.core) if args.core else None)
    except Exception as error:  # noqa: BLE001 — a receipt is always written
        print(f"::error title=Analyze receipt::the receipt is incomplete: {error}")
        receipt = fallback(env, error)
    problems = validate(receipt)
    if problems:
        print("::error title=Analyze receipt::" + "; ".join(problems))
        receipt = fallback(env, ReceiptError("; ".join(problems)))
    data = (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        out.mkdir(parents=True, exist_ok=True)
        (out / RECEIPT_FILE).write_bytes(data)
    except OSError as error:
        print(f"::error title=Analyze receipt::no receipt could be written: {error}")
        return 1
    lines = [
        f"Analyze receipt: {receipt['repository']} run {receipt['run_id']} attempt "
        f"{receipt['run_attempt']}, tested {receipt['tested_revision'] or 'unknown'}, "
        f"verdict {receipt['verdict']['result']}"
        + ("" if receipt["phases"] else f", no phases ({receipt['phases_reason']})")
    ]
    lines += [_phase_summary(entry) for entry in receipt["phases"]]
    lines.append(_completeness_summary(receipt["completeness"]))
    lines.append(_write_job_identity(env, out, data))
    print("\n".join(lines))
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as stream:
            stream.write("".join(f"- {line}\n" for line in lines))
    if receipt["verdict"].get("omission_gate") == "fails":
        completeness = receipt["completeness"]
        sample = ", ".join(completeness["missing_sample"][:5])
        print(
            "::error title=Analyze receipt::the selected test set was not run: "
            f"{completeness['missing']} selected test(s) not collected ({sample})"
        )
        return 1
    return 0


def _completeness_summary(completeness: dict[str, Any]) -> str:
    if completeness["status"] == "unknown":
        return f"completeness unknown: {completeness['reason']}"
    return (
        f"completeness {completeness['status']}: {completeness['collected']} of "
        f"{completeness['expected']} expected test(s) collected, "
        f"{completeness['missing']} missing"
    )


def _phase_summary(entry: dict[str, Any]) -> str:
    counts = entry["counts"]
    head = f"  phase {entry['phase']} ({entry['status']}): counts {counts['status']}"
    if counts["status"] != "known":
        return f"{head} ({counts['reason']})"
    return (
        f"{head} (collected {counts['collected']}, executed {counts['executed']}, "
        f"passed {counts['passed']}, failed {counts['failed']}, errored "
        f"{counts['errored']}, skipped {counts['skipped']}, deselected "
        f"{counts['deselected']}{', partial' if counts['partial'] else ''}"
        f"{'; ' + counts['reason'] if counts['reason'] else ''})"
    )


# --- enforcement (CI-RECEIPT-INTEGRITY) ---------------------------------------

#: Written beside the receipt by tools/receipt_reuse.py ``key``.
REUSE_KEY_FILE = "l9-core-reuse-key.json"
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReceiptError(f"{path.name} unreadable: {error}") from error


def _reused_source(directory: Path) -> str | None:
    """The proving run a reused leg names in its reuse key, or ``None``."""

    try:
        key = _read_json(directory / REUSE_KEY_FILE)
    except ReceiptError:
        return None
    source = key.get("reused_from") if isinstance(key, dict) else None
    if not isinstance(source, dict):
        return None
    run_id, digest = source.get("run_id"), source.get("receipt_sha256")
    if not str(run_id or "").strip() or not SHA256.match(str(digest or "")):
        return None
    return f"run {run_id} (receipt sha256:{digest})"


def _counts_problem(receipt: dict[str, Any]) -> str | None:
    """Why the measured phase's counts do not show a whole run, or None."""

    completeness = receipt["completeness"]
    phase = next(
        (p for p in receipt["phases"] if p["phase"] == completeness["phase"]), None
    )
    counts = (phase or {}).get("counts") or {}
    if counts.get("status") != "known":
        return "the measured phase's counts are unknown"
    if counts.get("reason"):
        return str(counts["reason"])
    ran = counts["executed"] + counts["skipped"]
    if ran < counts["collected"] - counts["deselected"]:
        return "the test phase stopped before running every collected test"
    return None


def _expected_record(
    receipt: dict[str, Any], directory: Path
) -> tuple[dict[str, Any] | None, str | None]:
    """The expected-tests record the receipt binds by sha256, or why not."""

    attachment = receipt["raw_report"].get("expected_tests")
    if not isinstance(attachment, dict) or attachment.get("file") != EXPECTED_FILE:
        return None, "the receipt attaches no expected-tests record"
    try:
        data = (directory / EXPECTED_FILE).read_bytes()
    except OSError as error:
        return None, f"{EXPECTED_FILE} unreadable: {error}"
    if hashlib.sha256(data).hexdigest() != attachment.get("sha256"):
        return None, f"{EXPECTED_FILE} does not match the receipt's sha256"
    try:
        document = json.loads(data)
    except ValueError as error:
        return None, f"{EXPECTED_FILE} is not JSON: {error}"
    if not isinstance(document, dict):
        return None, f"{EXPECTED_FILE} is not an object"
    return document, None


def _accounting_problems(document: dict[str, Any], missing: int) -> list[str]:
    """Why the record's exclusion accounting does not declare every missing
    test; empty when it does."""

    undeclared = document.get("undeclared_missing")
    rows = document.get("exclusions")
    if not isinstance(undeclared, list) or not isinstance(rows, list):
        return [
            f"{EXPECTED_FILE} records no exclusion accounting (written before "
            "CI-RECEIPT-INTEGRITY), so the shortfall is undeclared"
        ]
    problems = []
    if undeclared:
        sample = ", ".join(str(ident) for ident in undeclared[:5])
        problems.append(
            f"{len(undeclared)} missing test(s) fall under no declared exclusion "
            f"({sample})"
        )
    declared = sum(
        int(row.get("missing") or 0) for row in rows if isinstance(row, dict)
    )
    if declared + len(undeclared) != missing:
        problems.append(
            f"the exclusion accounting ({declared} declared, {len(undeclared)} "
            f"undeclared) does not add up to {missing} missing"
        )
    return problems


def _declared_shortfall(receipt: dict[str, Any], directory: Path) -> list[str]:
    """Why an ``incomplete`` receipt's shortfall is not wholly declared;
    empty when every missing test falls under a declared exclusion."""

    problems = [
        f"obligation {row['id']} is {row['status']}: {row['detail']}"
        for row in receipt["obligations"]
        if row["id"] != "collection_complete" and row["status"] != "satisfied"
    ]
    completeness = receipt["completeness"]
    if completeness["status"] != "unscoped":
        problems.append(
            f"completeness is {completeness['status']}: {completeness['reason']}"
        )
        return problems
    counts = _counts_problem(receipt)
    if counts is not None:
        problems.append(counts)
    document, record = _expected_record(receipt, directory)
    if document is None:
        problems.append(str(record))
        return problems
    return problems + _accounting_problems(document, completeness["missing"])


def enforce(directory: Path) -> tuple[bool, list[str]]:
    """Whether a leg's receipt lets the leg stand green, and why.

    A leg is green only on valid verification evidence (founder decision
    2026-12-20): a ``pass`` receipt; a reused leg whose reuse key names the
    proving run; or an ``incomplete`` receipt whose only unmet obligation is
    ``collection_complete``, from a full run that did not stop early, every
    missing test of which falls under a declared exclusion. The receipt still
    reads ``incomplete``: an exclusion is declared, never counted as passed.
    Everything else (``fail``, ``unknown``, an undeclared shortfall, counts
    that cannot be read) is not green.
    """

    try:
        receipt = _read_json(directory / RECEIPT_FILE)
    except ReceiptError as error:
        return False, [str(error)]
    problems = validate(receipt)
    if problems:
        return False, [f"the receipt is invalid: {problem}" for problem in problems]
    verdict = receipt["verdict"]
    result = verdict["result"]
    if result == "pass":
        return True, ["receipt pass: every obligation is satisfied"]
    if verdict.get("verification_outcome") == "skipped":
        source = _reused_source(directory)
        if source is not None:
            return True, [f"verification reused the passing evidence of {source}"]
        return False, ["verification was skipped and no proving run is named"]
    if (
        verdict.get("repository_verification") == "not_applicable"
        and verdict.get("job_status") == "success"
    ):
        # The repository declares no verification contract: nothing claims a
        # suite ran, and the receipt says so (nightly-full-suite.yml warns).
        return True, ["no repository verification contract: no suite is claimed"]
    if result != "incomplete":
        return False, [f"receipt {result}: {receipt['completeness']['reason'] or ''}"]
    problems = _declared_shortfall(receipt, directory)
    if problems:
        return False, [f"receipt incomplete: {problem}" for problem in problems]
    return True, [
        f"receipt incomplete with declared exclusions only: "
        f"{receipt['completeness']['reason']}"
    ]


def _enforce(args: argparse.Namespace) -> int:
    accepted, lines = enforce(Path(args.directory))
    for line in lines:
        if accepted:
            print(f"::notice title=Analyze receipt::{line}")
        else:
            print(f"::error title=Analyze receipt::{line}")
    return 0 if accepted else 1


def _validate(args: argparse.Namespace) -> int:
    path = Path(args.file)
    try:
        data = path.read_bytes()
        receipt = json.loads(data)
    except (OSError, ValueError) as error:
        print(f"::error::{args.file} unreadable: {error}")
        return 2
    problems = validate(receipt)
    beside = path.with_name(JOB_FILE)
    if not problems and beside.is_file():
        try:
            problems = validate_job_identity(
                json.loads(beside.read_text(encoding="utf-8")), data
            )
        except (OSError, ValueError) as error:
            problems = [f"job identity unreadable: {error}"]
    for problem in problems:
        print(f"::error::{args.file}: {problem}")
    if problems:
        return 1
    print(f"{args.file}: valid {SCHEMA}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    write = sub.add_parser("write", help="write this job's receipt")
    write.add_argument("--out", required=True)
    write.add_argument("--core", default="")
    write.set_defaults(func=_write)
    check = sub.add_parser("validate", help="validate a receipt")
    check.add_argument("file")
    check.set_defaults(func=_validate)
    judge = sub.add_parser(
        "enforce",
        help="exit 1 unless the receipt in DIRECTORY is valid evidence for a green leg",
    )
    judge.add_argument("directory")
    judge.set_defaults(func=_enforce)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

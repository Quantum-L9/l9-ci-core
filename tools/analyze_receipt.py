#!/usr/bin/env python3
"""Write and validate the Analyze receipt (CORE-RECEIPT, l9-ci-core#447).

Every job of the required check (``.l9/org-runtime-contract.yaml``
``entrypoint.required_check``, org-ci.yml's ``analyze``) ends with this tool (``org-ci.yml``, step
``Write the Analyze receipt``) and uploads its output directory as the artifact
``l9-core-analyze-receipt-<run_id>-<run_attempt>-<matrix_id>``. The receipt
(``l9.core-analyze-receipt/v2``, ``.l9/core-analyze-receipt.schema.json``) binds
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
* ``verdict``: the job's own status when the step ran, with the verification
  step's typed outputs.
* ``raw_report``: the structured report files, copied beside the receipt with
  their sha256.

Subcommands (stdlib only; run with ``python3 -I``):

``write --out DIR [--core DIR]``
    Read the job's context from the environment (below) and write
    ``DIR/l9-core-analyze-receipt.json`` with the report files beside it. It
    always writes a receipt: an unexpected error is recorded in ``errors`` and
    the phases' counts become unknown. It exits 1 (with ``::error``) only when nothing
    could be written.
``validate FILE``
    Check a receipt against ``l9.core-analyze-receipt/v2``: exit 0 valid, 1
    invalid (each problem printed), 2 unreadable.

Environment for ``write`` (set by the org-ci step): ``RECEIPT_REPOSITORY``,
``RECEIPT_REVISION``, ``RECEIPT_MATRIX_ID``, ``RECEIPT_WORKSPACE``,
``RECEIPT_CLASS``, ``RECEIPT_CLASS_MODE``, ``RECEIPT_JOB_STATUS``,
``RECEIPT_VERIFY_STATUS``, ``RECEIPT_VERIFY_OUTCOME``, ``RECEIPT_VERIFY_MODE``,
``RECEIPT_VERIFY_FAILURE``, ``CORE_SHA``; and the runner's own
``GITHUB_RUN_ID``, ``GITHUB_RUN_ATTEMPT``, ``GITHUB_JOB``, ``GITHUB_EVENT_NAME``,
``GITHUB_EVENT_PATH``, ``GITHUB_SHA``, ``GITHUB_WORKFLOW_REF``, ``RUNNER_TEMP``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA = "l9.core-analyze-receipt/v2"
SESSION_SCHEMA = "l9.analyze-pytest-session/v1"
RECEIPT_FILE = "l9-core-analyze-receipt.json"
#: Written by .github/actions/run-repository-verification/run.py.
REPORT_DIR = "l9-analyze-report"
PHASES_RECORD_FILE = "phases.json"
SCOPE_RECORD_FILE = "test-scope.json"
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
ACTIONS = ("full", "scoped", "none", "not_run", "unknown")
RESULTS = ("pass", "fail", "cancelled", "unknown")
GIT_TIMEOUT_SECONDS = 30


class ReceiptError(Exception):
    """A receipt or report that cannot be read."""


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

    ref = env.get("GITHUB_WORKFLOW_REF", "").strip()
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
        if not isinstance(line, dict) or line.get("schema") != SESSION_SCHEMA:
            raise ReceiptError(f"{path.name} line {number} is not {SESSION_SCHEMA}")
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


def summarise(lines: Sequence[dict[str, Any]], action: str) -> dict[str, Any]:
    """Counts over every recorded pytest session of the test phase."""

    sessions = [line for line in lines if line["role"] == "session"]
    workers: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        if line["role"] == "worker":
            workers.setdefault(str(line.get("testrunuid") or ""), []).append(line)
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
    for index, session in enumerate(sessions, 1):
        counts = _session_counts(session, workers)
        if isinstance(counts, list):
            return _unknown(
                f"pytest session {index} of {len(sessions)} recorded no {', '.join(counts)}",
                len(sessions),
            )
        for name in COUNT_FIELDS:
            totals[name] += counts[name]
    partial = (
        action in ("scoped", "none")
        or totals["deselected"] > 0
        or totals["executed"] + totals["skipped"] < totals["collected"]
    )
    return {
        "status": "known",
        "reason": None,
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
            "selected_files": None,
            "total_files": None,
            "reason": reason,
        }
    recorded = scope.get("action")
    return {
        "action": recorded if recorded in ("full", "scoped", "none") else "unknown",
        "phase": scope.get("phase") if isinstance(scope.get("phase"), str) else None,
        "scope_mode": scope.get("scope_mode")
        if isinstance(scope.get("scope_mode"), str)
        else None,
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


def counts_for_phase(
    sessions_file: Path | None,
    entry: dict[str, Any],
    action: str,
    errors: list[str],
) -> dict[str, Any]:
    """One phase's counts, from its own session file and nothing else."""

    status = entry.get("phase_status")
    if status == "not_run":
        return _unknown(
            "the phase did not run (an earlier phase failed or the job stopped)"
        )
    if status not in ("pass", "fail"):
        return _unknown("the phase did not finish")
    recorded = entry.get("report")
    if isinstance(recorded, str) and recorded.startswith("unavailable"):
        return _unknown(f"no structured report: {recorded}")
    if sessions_file is None:
        if action == "none":
            return summarise([], action)
        return _unknown(
            "no structured report: the phase ran no pytest session the report "
            "plugin saw (it ran no tests, or ran them with another runner, such as "
            "unittest, node or a container)"
        )
    try:
        lines = read_sessions(sessions_file)
    except (OSError, UnicodeDecodeError, ReceiptError) as error:
        errors.append(str(error))
        return _unknown(f"the structured report is unreadable: {error}")
    return summarise(lines, action)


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
    files = session_files(report)
    phases = [
        _phase_entry(
            entry,
            files.get(entry["phase"]),
            action if entry["phase"] == final else "full",
            out,
            errors,
        )
        for entry in entries
    ]
    return phases, None


def _phase_entry(
    entry: dict[str, Any],
    sessions_file: Path | None,
    action: str,
    out: Path,
    errors: list[str],
) -> dict[str, Any]:
    """One phase of the receipt, from its record entry and its session file."""

    status = entry.get("phase_status")
    report_state = entry.get("report")
    return {
        "phase": entry["phase"],
        "status": status if status in PHASE_STATUSES else "unknown",
        "report": report_state if isinstance(report_state, str) else None,
        "counts": counts_for_phase(sessions_file, entry, action, errors),
        "raw_report": None if sessions_file is None else _attach(sessions_file, out),
    }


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
    return {
        "schema": SCHEMA,
        "repository": repository,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "job": env.get("GITHUB_JOB", "").strip(),
        "matrix_id": env.get("RECEIPT_MATRIX_ID", "").strip(),
        "event": env.get("GITHUB_EVENT_NAME", "").strip(),
        "tested_revision": tested,
        "requested_revision": _sha(env.get("RECEIPT_REVISION")),
        "base": resolve_base(env, tested),
        "core_sha": core_sha,
        "workflow_path": workflow_path,
        "workflow_blob": workflow_blob,
        "class": env.get("RECEIPT_CLASS", "").strip() or None,
        "mode": env.get("RECEIPT_CLASS_MODE", "").strip() or None,
        "selected_suite": suite,
        "phases": phases,
        "phases_reason": phases_reason,
        "verdict": verdict_for(env),
        "raw_report": {
            "phases": _attach(report / PHASES_RECORD_FILE, out),
            "test_scope": _attach(scope_file, out),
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
        "selected_suite": selected_suite(None, ""),
        "phases": [],
        "phases_reason": f"the receipt could not be built: {error}",
        "verdict": verdict_for(env),
        "raw_report": {"phases": None, "test_scope": None},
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
}
ATTACHMENT = "null or {file, sha256, bytes}"
RAW_RULES: dict[str, Rule] = {
    "phases": (_attachment, ATTACHMENT),
    "test_scope": (_attachment, ATTACHMENT),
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


def validate(receipt: Any) -> list[str]:
    """Every way ``receipt`` differs from ``l9.core-analyze-receipt/v2``."""

    if not isinstance(receipt, dict):
        return ["a receipt is a JSON object"]
    nested = {
        "base",
        "selected_suite",
        "phases",
        "phases_reason",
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
    _check(receipt["verdict"], VERDICT_RULES, "verdict", problems)
    _check(receipt["raw_report"], RAW_RULES, "raw_report", problems)
    return problems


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
    try:
        out.mkdir(parents=True, exist_ok=True)
        (out / RECEIPT_FILE).write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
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
    print("\n".join(lines))
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as stream:
            stream.write("".join(f"- {line}\n" for line in lines))
    return 0


def _phase_summary(entry: dict[str, Any]) -> str:
    counts = entry["counts"]
    head = f"  phase {entry['phase']} ({entry['status']}): counts {counts['status']}"
    if counts["status"] != "known":
        return f"{head} ({counts['reason']})"
    return (
        f"{head} (collected {counts['collected']}, executed {counts['executed']}, "
        f"passed {counts['passed']}, failed {counts['failed']}, errored "
        f"{counts['errored']}, skipped {counts['skipped']}, deselected "
        f"{counts['deselected']}{', partial' if counts['partial'] else ''})"
    )


def _validate(args: argparse.Namespace) -> int:
    try:
        receipt = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"::error::{args.file} unreadable: {error}")
        return 2
    problems = validate(receipt)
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
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

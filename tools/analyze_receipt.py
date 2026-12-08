#!/usr/bin/env python3
"""Write and validate the Analyze receipt (CORE-RECEIPT, l9-ci-core#447).

Every job of the required check (``.l9/org-runtime-contract.yaml``
``entrypoint.required_check``, org-ci.yml's ``analyze``) ends with this tool (``org-ci.yml``, step
``Write the Analyze receipt``) and uploads its output directory as the artifact
``l9-core-analyze-receipt-<run_id>-<run_attempt>-<matrix_id>``. The receipt
(``l9.core-analyze-receipt/v1``, ``.l9/core-analyze-receipt.schema.json``) binds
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
* ``counts``: summed from the pytest session lines the repository-verification
  step wrote (``pytest-sessions.jsonl``), never from log text. Without them the
  counts are ``unknown`` with the reason; they are never guessed, and a missing
  report is never ``pass``.
* ``verdict``: the job's own status when the step ran, with the verification
  step's typed outputs.
* ``raw_report``: the structured report files, copied beside the receipt with
  their sha256.

Subcommands (stdlib only; run with ``python3 -I``):

``write --out DIR [--core DIR]``
    Read the job's context from the environment (below) and write
    ``DIR/l9-core-analyze-receipt.json`` with the report files beside it. It
    always writes a receipt: an unexpected error is recorded in ``errors`` and
    the counts become unknown. It exits 1 (with ``::error``) only when nothing
    could be written.
``validate FILE``
    Check a receipt against ``l9.core-analyze-receipt/v1``: exit 0 valid, 1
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
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA = "l9.core-analyze-receipt/v1"
SESSION_SCHEMA = "l9.analyze-pytest-session/v1"
RECEIPT_FILE = "l9-core-analyze-receipt.json"
#: Written by .github/actions/run-repository-verification/run.py.
REPORT_DIR = "l9-analyze-report"
PYTEST_REPORT_FILE = "pytest-sessions.jsonl"
SCOPE_RECORD_FILE = "test-scope.json"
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
    match = re.match(r"^([^/]+/[^/]+)/(.+)@.+$", ref)
    if not match:
        return None, None, f"workflow ref unreadable: {ref!r}"
    repository, path = match.groups()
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


def summarise(lines: Sequence[dict[str, Any]], action: str) -> dict[str, Any]:
    """Counts over every recorded pytest session of the test phase."""

    sessions = [line for line in lines if line["role"] == "session"]
    workers: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        if line["role"] == "worker":
            workers.setdefault(str(line.get("testrunuid") or ""), []).append(line)
    if not sessions:
        if action == "none":
            return {
                "status": "known",
                "reason": "the test phase was skipped (scope: no affected tests)",
                "sessions": 0,
                "partial": True,
                **dict.fromkeys(COUNT_FIELDS, 0),
            }
        return _unknown(
            "no pytest session was recorded (the test phase ran no pytest, "
            "or ran it where the report plugin was not loaded)",
            0,
        )
    totals = dict.fromkeys(COUNT_FIELDS, 0)
    for index, session in enumerate(sessions, 1):
        selected = _int(session.get("selected"))
        deselected = _int(session.get("deselected"))
        if session.get("xdist") is True:
            uid = str(session.get("testrunuid") or "")
            values = [_int(worker.get("deselected")) for worker in workers.get(uid, [])]
            known = [value for value in values if value is not None]
            # Every worker collects and deselects the same items.
            deselected = max(known) if known and len(known) == len(values) else None
        outcomes = {name: _int(session.get(name)) for name in OUTCOMES}
        collection_errors = _int(session.get("collection_errors"))
        missing = [
            name
            for name, value in (
                ("selected", selected),
                ("deselected", deselected),
                ("collection_errors", collection_errors),
                *outcomes.items(),
            )
            if value is None
        ]
        if missing:
            return _unknown(
                f"pytest session {index} of {len(sessions)} recorded no {', '.join(missing)}",
                len(sessions),
            )
        assert (
            selected is not None
            and deselected is not None
            and collection_errors is not None
        )
        passed, failed, errored, skipped = (
            int(outcomes[name] or 0) for name in OUTCOMES
        )
        errored += collection_errors
        totals["collected"] += selected + deselected
        totals["deselected"] += deselected
        totals["passed"] += passed
        totals["failed"] += failed
        totals["errored"] += errored
        totals["skipped"] += skipped
        totals["executed"] += passed + failed + errored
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


def counts_for(
    report: Path, scope: dict[str, Any] | None, suite: dict[str, Any], errors: list[str]
) -> dict[str, Any]:
    if suite["action"] == "not_run":
        return _unknown(f"no test phase ran ({suite['reason']})")
    if scope is None:
        return _unknown(f"no structured report: {suite['reason']}")
    status = scope.get("report")
    if isinstance(status, str) and status.startswith("unavailable"):
        return _unknown(f"no structured report: {status}")
    sessions_file = report / PYTEST_REPORT_FILE
    if not sessions_file.is_file():
        return summarise([], suite["action"])
    try:
        lines = read_sessions(sessions_file)
    except (OSError, UnicodeDecodeError, ReceiptError) as error:
        errors.append(str(error))
        return _unknown(f"the structured report is unreadable: {error}")
    return summarise(lines, suite["action"])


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
    counts = counts_for(report, scope, suite, errors)
    out.mkdir(parents=True, exist_ok=True)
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
        "counts": counts,
        "verdict": verdict_for(env),
        "raw_report": {
            "pytest_sessions": _attach(report / PYTEST_REPORT_FILE, out),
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
        "counts": _unknown(f"the receipt could not be built: {error}"),
        "verdict": verdict_for(env),
        "raw_report": {"pytest_sessions": None, "test_scope": None},
        "errors": [f"{type(error).__name__}: {error}"],
    }


# --- validation ----------------------------------------------------------------


def _nullable(value: Any, kind: type) -> bool:
    return value is None or (isinstance(value, kind) and not isinstance(value, bool))


def _check_counts(counts: Any, problems: list[str]) -> None:
    keys = {"status", "reason", "sessions", "partial", *COUNT_FIELDS}
    if not isinstance(counts, dict) or set(counts) != keys:
        problems.append(f"counts must hold exactly {sorted(keys)}")
        return
    if counts["status"] == "known":
        for name in COUNT_FIELDS:
            if _int(counts[name]) is None:
                problems.append(
                    f"counts.{name} must be a non-negative integer when known"
                )
        if _int(counts["sessions"]) is None:
            problems.append("counts.sessions must be a non-negative integer when known")
        if not isinstance(counts["partial"], bool):
            problems.append("counts.partial must be true or false when known")
        if not _nullable(counts["reason"], str):
            problems.append("counts.reason must be a string or null")
    elif counts["status"] == "unknown":
        if not isinstance(counts["reason"], str) or not counts["reason"]:
            problems.append("unknown counts must carry a reason")
        for name in (*COUNT_FIELDS, "partial"):
            if counts[name] is not None:
                problems.append(f"counts.{name} must be null when unknown")
        if counts["sessions"] is not None and _int(counts["sessions"]) is None:
            problems.append("counts.sessions must be a non-negative integer or null")
    else:
        problems.append("counts.status must be known or unknown")


def _check_attachment(value: Any, name: str, problems: list[str]) -> None:
    if value is None:
        return
    if (
        not isinstance(value, dict)
        or set(value) != {"file", "sha256", "bytes"}
        or not isinstance(value["file"], str)
        or not (
            isinstance(value["sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", value["sha256"])
        )
        or _int(value["bytes"]) is None
    ):
        problems.append(f"raw_report.{name} must be null or {{file, sha256, bytes}}")


def validate(receipt: Any) -> list[str]:
    """Every way ``receipt`` differs from ``l9.core-analyze-receipt/v1``."""

    problems: list[str] = []
    required = {
        "schema", "repository", "run_id", "run_attempt", "job", "matrix_id", "event",
        "tested_revision", "requested_revision", "base", "core_sha", "workflow_path",
        "workflow_blob", "class", "mode", "selected_suite", "counts", "verdict",
        "raw_report", "errors",
    }  # fmt: skip
    if not isinstance(receipt, dict):
        return ["a receipt is a JSON object"]
    if set(receipt) != required:
        missing = sorted(required - set(receipt))
        extra = sorted(set(receipt) - required)
        problems.append(f"keys differ (missing {missing}, unexpected {extra})")
        return problems
    if receipt["schema"] != SCHEMA:
        problems.append(f"schema must be {SCHEMA}")
    if not (
        isinstance(receipt["repository"], str)
        and REPOSITORY.match(receipt["repository"])
    ):
        problems.append("repository must be owner/name")
    for name in ("run_id", "run_attempt"):
        value = receipt[name]
        if not (isinstance(value, int) and not isinstance(value, bool) and value >= 1):
            problems.append(f"{name} must be a positive integer")
    for name in ("job", "matrix_id", "event"):
        if not isinstance(receipt[name], str):
            problems.append(f"{name} must be a string")
    for name in ("tested_revision", "requested_revision", "core_sha", "workflow_blob"):
        value = receipt[name]
        if value is not None and not (isinstance(value, str) and SHA.match(value)):
            problems.append(f"{name} must be a full lowercase sha or null")
    for name in ("workflow_path", "class", "mode"):
        if not _nullable(receipt[name], str):
            problems.append(f"{name} must be a string or null")
    base = receipt["base"]
    if not isinstance(base, dict) or set(base) != {"sha", "source", "reason"}:
        problems.append("base must hold exactly sha, source, reason")
    else:
        if base["sha"] is not None and not (
            isinstance(base["sha"], str) and SHA.match(base["sha"])
        ):
            problems.append("base.sha must be a full lowercase sha or null")
        for name in ("source", "reason"):
            if not _nullable(base[name], str):
                problems.append(f"base.{name} must be a string or null")
    suite = receipt["selected_suite"]
    suite_keys = {
        "action",
        "phase",
        "scope_mode",
        "selected_files",
        "total_files",
        "reason",
    }
    if not isinstance(suite, dict) or set(suite) != suite_keys:
        problems.append(f"selected_suite must hold exactly {sorted(suite_keys)}")
    else:
        if suite["action"] not in ACTIONS:
            problems.append(f"selected_suite.action must be one of {list(ACTIONS)}")
        for name in ("phase", "scope_mode", "reason"):
            if not _nullable(suite[name], str):
                problems.append(f"selected_suite.{name} must be a string or null")
        for name in ("selected_files", "total_files"):
            if suite[name] is not None and _int(suite[name]) is None:
                problems.append(
                    f"selected_suite.{name} must be a non-negative integer or null"
                )
    _check_counts(receipt["counts"], problems)
    verdict = receipt["verdict"]
    verdict_keys = {
        "result", "job_status", "repository_verification", "verification_outcome",
        "contract_mode", "failure_kind",
    }  # fmt: skip
    if not isinstance(verdict, dict) or set(verdict) != verdict_keys:
        problems.append(f"verdict must hold exactly {sorted(verdict_keys)}")
    else:
        if verdict["result"] not in RESULTS:
            problems.append(f"verdict.result must be one of {list(RESULTS)}")
        for name in verdict_keys - {"result"}:
            if not _nullable(verdict[name], str):
                problems.append(f"verdict.{name} must be a string or null")
    raw = receipt["raw_report"]
    if not isinstance(raw, dict) or set(raw) != {"pytest_sessions", "test_scope"}:
        problems.append("raw_report must hold exactly pytest_sessions, test_scope")
    else:
        for name in ("pytest_sessions", "test_scope"):
            _check_attachment(raw[name], name, problems)
    errors = receipt["errors"]
    if not isinstance(errors, list) or not all(
        isinstance(item, str) for item in errors
    ):
        problems.append("errors must be a list of strings")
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
    counts = receipt["counts"]
    summary = (
        f"Analyze receipt: {receipt['repository']} run {receipt['run_id']} attempt "
        f"{receipt['run_attempt']}, tested {receipt['tested_revision'] or 'unknown'}, "
        f"verdict {receipt['verdict']['result']}, counts {counts['status']}"
    )
    if counts["status"] == "known":
        summary += (
            f" (collected {counts['collected']}, executed {counts['executed']}, "
            f"passed {counts['passed']}, failed {counts['failed']}, errored "
            f"{counts['errored']}, skipped {counts['skipped']}, deselected "
            f"{counts['deselected']}{', partial' if counts['partial'] else ''})"
        )
    else:
        summary += f" ({counts['reason']})"
    print(summary)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as stream:
            stream.write(f"- {summary}\n")
    return 0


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

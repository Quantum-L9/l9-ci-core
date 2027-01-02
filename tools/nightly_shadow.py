#!/usr/bin/env python3
"""Shadow evaluation of the nightly sink's own observations (CICV-A2).

The nightly findings sink (``nightly-sink.yml``) uploads one SDK observation
artifact per planned repository,
``l9-assurance-observations-shadow-nightly-<slug>-<attempt>``. Its ``shadow`` job
downloads them from the same run (no network collector, no token, no new
schedule) and runs this tool over them, offline:

* **Subject.** Each subject is bound from the run's own plan
  (``needs.plan.outputs.matrix``: repository and revision), never from the
  observations.
* **Harness** (``l9-harness``, pinned by full SHA). It runs ``collect`` twice
  over the original observation bytes, then ``replay`` on the two indexes, and
  ``package`` twice; both packages must be byte-identical. A partial collection
  (Harness found invalid observations) is invalid evidence.
* **Assurance** (released ``l9-assurance``, pinned by full SHA).
  ``evidence admit`` runs on the original bytes, ``evaluate`` runs twice with
  one evidence-derived evaluation time (the latest ``execution.completedAt``),
  ``verify`` checks the decision, and the two decisions must be byte-identical.

Each subject lands in exactly one category:

``agreement`` / ``disagreement``
    The decision is determinate and an authoritative leg verdict to compare it
    with exists. The sink's legs publish no receipt, and a workflow job
    conclusion is corroboration only, never a verdict (CTO ANSWER CICV-M4). So
    this job has nothing authoritative to compare with, and produces neither
    category today. The comparison is reported as ``not_comparable`` with the
    reason.
``not-comparable``
    The decision is determinate (its verdict is recorded) but nothing
    authoritative exists to compare it with. Never counted as missing evidence:
    the evidence was there and Assurance decided (CICV-M24).
``missing-evidence``
    The plan names the subject but no artifact exists, or the decision is
    ``indeterminate`` and every undecided control's unknowns (``unknownRefs``
    into the decision's ``unknowns``) are ``missing-evidence``.
``inconclusive-evidence``
    The decision is ``indeterminate`` and some undecided control has an
    unknown that is not ``missing-evidence``: its evidence was present
    but reported an error, a skip, or a status the control does not admit
    (``CONTROL_EVIDENCE_ERROR``, ``CONTROL_EVIDENCE_SKIPPED``). The detail names
    each undecided control with its reason codes.
``invalid-evidence``
    The artifact is not a flat set of bounded JSON observations, Harness found
    invalid observations, Assurance rejected or quarantined one, an artifact
    names no planned subject, or two artifacts name one subject.
``malfunction``
    A tool behaved outside its contract: an unexpected exit code, a missing or
    unverifiable decision, a replay that is not identical, or a package that is
    not byte-identical.

Full-suite join (``--source full-suite``)
    ``nightly-full-suite.yml`` legs upload their Analyze receipt
    (``l9.core-analyze-receipt/v4``). Its ``shadow`` job downloads this run's
    receipts and this tool projects each planned subject's receipt with the
    admitted SDK (``l9-ci observation project-tests``, ``--mode shadow``) into
    one ``l9.tests`` observation,
    ``<output>/observations/l9-assurance-observations-shadow-fullsuite-<slug>-<attempt>``,
    before evaluating it as above. No receipt (or two) for a planned subject is
    ``missing-evidence``; a receipt for the planned repository that was
    requested or tested at another revision is revision drift (CICV-M34 A-c):
    ``not-comparable``, naming both revisions, and nothing is projected; a
    receipt the SDK refuses (exit 5 or 6: it binds no
    single subject) is ``invalid-evidence``; any other projector exit is a
    ``malfunction``. The receipt's ``verdict.result`` IS the authoritative leg
    verdict (CICV-M4), so the comparison is made at the one control the
    observation feeds, ``L9.CI.TESTS``, never at the whole profile (whose
    other controls have no evidence in that run):

    * control ``pass`` or ``fail`` with a receipt for the planned subject:
      ``agreement`` when the receipt's verdict is the same word, otherwise
      ``disagreement`` (an Assurance ``pass`` over a receipt that is not
      ``pass`` is a disagreement, never an agreement by default);
    * control ``indeterminate``: ``missing-evidence`` or
      ``inconclusive-evidence`` from that control's unknown category;
    * any other control status: ``not-comparable``, with the status named;
    * no ``L9.CI.TESTS`` result in the decision: ``malfunction``.

Pull-request receipt (``--source pr-receipt``)
    One Analyze receipt of an earlier ``org-ci.yml`` run, evaluated exactly as
    a full-suite leg is, so the evidence a pull request already produced
    reaches the independent evaluator without rerunning anything. The one
    subject (``--repository``, ``--revision``), the run (``--run-id``,
    ``--attempt``) and the run's execution times (``--started-at``,
    ``--completed-at``) are given by the trusted caller, which reads them from
    GitHub's record of that run; nothing is bound from the receipt, and a
    receipt requested or tested at another revision (a branch head is not a
    merge revision) is revision drift, never relabelled. The observation
    carries the run's own times, not the wall clock, so replaying the same
    receipt yields the same bytes. Each record also carries ``routing``, the
    engineering response its category calls for (``ROUTING``); it is advice
    to a reviewer and never a rerun, a merge signal or a readiness override.

Shadow only. Nothing here is a required check, and no result reaches the
sink's or the suite's verdict. The exit status is 0 unless an input cannot be read (2) or any
subject is a malfunction (3); only the shadow job itself turns red then.

Stdlib only; run with ``python3 -I``.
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
from datetime import datetime, timezone
from typing import Any, NamedTuple

SCHEMA = "l9.core-nightly-shadow/v1"
ARTIFACT_PREFIX = "l9-assurance-observations-shadow-nightly-"
#: Each source's observation artifact prefix; nothing else is accepted.
SOURCES = {
    "nightly": ARTIFACT_PREFIX,
    "full-suite": "l9-assurance-observations-shadow-fullsuite-",
    "pr-receipt": "l9-assurance-observations-shadow-prreceipt-",
}
#: The sources whose observation is projected from an Analyze receipt.
PROJECTED = ("full-suite", "pr-receipt")
PR_RECEIPT = "pr-receipt"
RECEIPT_SCHEMA = "l9.core-analyze-receipt/v4"
RECEIPT_FILE = "l9-core-analyze-receipt.json"
TESTS_CONTROL = "L9.CI.TESTS"
MAX_RECEIPT_BYTES = 4 * 1024 * 1024
OBSERVATIONS_DIR = "observations"
TESTS_FILE = "tests.json"
#: l9-ci exits for a receipt the projector refused (ARTIFACT_VALIDATION_FAILURE,
#: UNRESOLVED_STRICT_CONTRACT, ``l9_ci/cli/exit_codes.py``): it binds no single
#: subject. Any other non-zero exit is outside the projector's contract.
SDK_REFUSED = {5, 6}
PROFILE = "l9.pull-request"
POLICY = "l9.organization-default"
MAX_MEMBERS = 32
SUBJECT_FILE = "subject.json"
HARNESS_SUBJECT_FILE = "harness-subject.json"
#: A plan slug names a directory, so it may hold nothing but these.
SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
#: A full lowercase commit SHA (a plan revision, a receipt's revisions).
FULL_SHA = re.compile(r"[0-9a-f]{40}")
#: A run id or a run attempt: a positive decimal with no leading zero.
POSITIVE = re.compile(r"[1-9]\d*")
#: A sha256 in lowercase hex (a configuration digest).
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
MAX_MEMBER_BYTES = 8 * 1024 * 1024
#: l9-assurance exit codes (``src/l9_assurance/constants.py`` EXIT_CODES).
DETERMINATE_EXITS = {0: "pass", 10: "conditional", 20: "fail", 30: "indeterminate"}
#: l9-harness exit codes (``cli/app.py``): pass, partial.
HARNESS_PASS, HARNESS_PARTIAL = 0, 10
CATEGORIES = (
    "agreement",
    "disagreement",
    "not-comparable",
    "missing-evidence",
    "inconclusive-evidence",
    "invalid-evidence",
    "malfunction",
)
NOT_COMPARABLE = (
    "no authoritative leg verdict: the sink's legs publish no receipt, and a "
    "workflow job conclusion is corroboration only"
)
NO_RECEIPT = "no Analyze receipt of this run is bound to the planned revision"
TWO_RECEIPTS = "two Analyze receipts of this run name the planned subject"
#: An ISO 8601 UTC instant to the second, as GitHub records a run's times.
INSTANT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
#: The engineering response a pull-request receipt's outcome calls for. Keyed
#: by category, then by the receipt verdict where the category alone does not
#: decide it. Advice to a reviewer only.
ROUTING: dict[str, str | dict[str, str]] = {
    "agreement": {
        "pass": "tests demonstrated for this revision; nothing to investigate",
        "fail": "diagnose the measured test failure of this revision",
    },
    "disagreement": "investigate: the independent decision contradicts the receipt",
    "inconclusive-evidence": (
        "investigate qualification coverage: the run does not demonstrate its "
        "tests; compare once, at this revision, with the repository's own and "
        "deep test evidence"
    ),
    "missing-evidence": "no admissible test evidence for this revision; not qualified",
    "not-comparable": "not qualified: the evidence does not decide this revision",
    "invalid-evidence": "qualification refused: the evidence does not bind this revision",
    "malfunction": "no statement about this revision: a tool malfunctioned",
}


class Receipt(NamedTuple):
    """One leg's Analyze receipt: where it is, the verdict it records, and the
    revisions it was asked for and tested."""

    path: Path
    verdict: str | None
    requested: str = ""
    tested: str | None = None


class Projector(NamedTuple):
    """The admitted SDK, and what every projection is bound to."""

    executable: str
    configuration_digest: str
    run_id: str
    #: The execution times every projection carries; empty means "now" (the
    #: full suite projects inside the run it reads).
    started_at: str = ""
    completed_at: str = ""


Runner = Callable[[str, Sequence[str]], "subprocess.CompletedProcess[str]"]


class InputError(RuntimeError):
    """An input of the job itself cannot be read; not a statement about evidence."""


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def canonical(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def run_tool(executable: str, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run one tool; a tool that cannot start or does not finish exits 127."""
    try:
        return subprocess.run(
            [executable, *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess([executable, *args], 127, "", str(error))


def plan_subjects(matrix: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    """``slug -> (owner/name, revision)`` from the plan the scan ran on."""
    subjects: dict[str, tuple[str, str]] = {}
    for leg in matrix.get("include") or []:
        repository = str(leg.get("repository") or "")
        revision = str(leg.get("revision") or "")
        slug = str(leg.get("slug") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise InputError(f"plan leg repository is not owner/name: {repository!r}")
        if not FULL_SHA.fullmatch(revision):
            raise InputError(f"plan leg {repository} revision is not a full SHA")
        if not SLUG.fullmatch(slug) or slug in subjects:
            raise InputError(f"plan leg {repository} has no unique slug")
        subjects[slug] = (repository, revision)
    return subjects


def observation_files(directory: Path) -> list[Path]:
    """The artifact's observations: a flat, bounded set of JSON files."""
    members = sorted(directory.iterdir())
    if not members or len(members) > MAX_MEMBERS:
        raise ValueError(f"artifact holds {len(members)} members")
    for member in members:
        if member.is_symlink() or not member.is_file() or member.suffix != ".json":
            raise ValueError(f"unexpected artifact member {member.name!r}")
        if member.stat().st_size > MAX_MEMBER_BYTES:
            raise ValueError(f"artifact member {member.name!r} is too large")
    return members


def evaluation_time(files: Sequence[Path]) -> str | None:
    completed = []
    for path in files:
        try:
            value = json.loads(path.read_bytes())["execution"]["completedAt"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(value, str) and value:
            completed.append(value)
    return max(completed) if completed else None


class Outcome(Exception):
    """A subject's category, raised from the step that decides it."""

    def __init__(self, category: str, detail: str) -> None:
        super().__init__(detail)
        self.category = category
        self.detail = detail


def _harness_steps(
    directory: Path, artifact: Path, harness: str, run: Runner
) -> dict[str, str]:
    """Collect twice and replay, package twice; byte-identical or a malfunction."""
    indexes = []
    for attempt in (1, 2):
        index = directory / f"harness-index-{attempt}.json"
        done = run(harness, ["--json", "collect", "--subject", str(directory / HARNESS_SUBJECT_FILE),
                             "--observations", str(artifact), "--output", str(index)])  # fmt: skip
        if done.returncode == HARNESS_PARTIAL:
            raise Outcome("invalid-evidence", "Harness found invalid observations")
        if done.returncode != HARNESS_PASS or not index.is_file():
            raise Outcome("malfunction", f"l9-harness collect exited {done.returncode}")
        indexes.append(index)
    replay = run(harness, ["--json", "replay", "--expected", str(indexes[0]),
                           "--actual", str(indexes[1])])  # fmt: skip
    if replay.returncode != HARNESS_PASS:
        raise Outcome("malfunction", f"l9-harness replay exited {replay.returncode}")
    packages = []
    for attempt in (1, 2):
        package = directory / f"harness-package-{attempt}.zip"
        done = run(harness, ["--json", "package", "--source", str(artifact),
                             "--output", str(package)])  # fmt: skip
        if done.returncode != HARNESS_PASS or not package.is_file():
            raise Outcome("malfunction", f"l9-harness package exited {done.returncode}")
        packages.append(package.read_bytes())
    if packages[0] != packages[1]:
        raise Outcome("malfunction", "Harness packaging is not byte-identical")
    return {"index": sha256(indexes[0].read_bytes()), "package": sha256(packages[0])}


def _admit(
    directory: Path, artifact: Path, when: str, assurance: str, run: Runner
) -> dict[str, Any]:
    """Admit the original bytes; a rejection is invalid evidence."""
    admitted = directory / "admitted"
    admit = run(assurance, ["evidence", "admit", "--subject", str(directory / SUBJECT_FILE),
                            "--input", str(artifact), "--received-at", when,
                            "--output", str(admitted)])  # fmt: skip
    report_path = admitted / "admission-report.json"
    if admit.returncode != 0 or not report_path.is_file():
        raise Outcome(
            "malfunction", f"l9-assurance evidence admit exited {admit.returncode}"
        )
    try:
        report = json.loads(report_path.read_bytes())
    except ValueError:
        raise Outcome("malfunction", "the admission report is not JSON") from None
    admission = {
        "accepted": len(report.get("accepted", [])),
        "rejected": report.get("rejectedCount"),
        "quarantined": report.get("quarantinedCount"),
        "report": sha256(report_path.read_bytes()),
    }
    if report.get("rejectedCount") or report.get("quarantinedCount"):
        raise Outcome(
            "invalid-evidence", "Assurance rejected or quarantined an observation"
        )
    return admission


def _decide(directory: Path, when: str, assurance: str, run: Runner) -> dict[str, Any]:
    """Evaluate twice at one time, require identical bytes, verify the decision."""
    decisions = []
    for attempt in (1, 2):
        out = directory / f"evaluation-{attempt}"
        done = run(assurance, ["evaluate", "--subject", str(directory / SUBJECT_FILE),
                               "--evidence", str(directory / "admitted" / "accepted"),
                               "--profile", PROFILE, "--policy", POLICY,
                               "--evaluation-time", when, "--output", str(out)])  # fmt: skip
        decision = out / "decision.json"
        if done.returncode not in DETERMINATE_EXITS or not decision.is_file():
            raise Outcome(
                "malfunction", f"l9-assurance evaluate exited {done.returncode}"
            )
        decisions.append((done.returncode, decision.read_bytes()))
    if decisions[0][1] != decisions[1][1]:
        raise Outcome("malfunction", "the two evaluations are not byte-identical")
    verify = run(
        assurance,
        ["verify", "--decision", str(directory / "evaluation-1" / "decision.json")],
    )
    try:
        verified = json.loads(verify.stdout)
    except ValueError:
        verified = {}
    if (
        verify.returncode != 0
        or not isinstance(verified, dict)
        or verified.get("valid") is not True
    ):
        raise Outcome("malfunction", "the decision did not verify")
    try:
        decision = json.loads(decisions[0][1])
        verdict = decision["verdict"]
    except (ValueError, KeyError, TypeError):
        raise Outcome("malfunction", "the decision carries no verdict") from None
    if DETERMINATE_EXITS[decisions[0][0]] != verdict:
        raise Outcome(
            "malfunction", f"exit {decisions[0][0]} disagrees with verdict {verdict}"
        )
    return {
        "verdict": verdict,
        "decision": sha256(decisions[0][1]),
        "decisionDigest": verified.get("digest"),
        "replayByteIdentical": True,
        "controls": {
            str(item.get("controlId")): _control(item, decision.get("unknowns"))
            for item in decision.get("controlResults") or []
            if isinstance(item, dict)
        },
    }


def _control(item: Mapping[str, Any], unknowns: Any) -> dict[str, Any]:
    """One control's status, reason codes and, when undecided, why.

    A control result carries no category. It names entries of the decision's
    ``unknowns`` in ``unknownRefs``, and those hold it (P2 L-J C1). A reference
    to no entry is ``unknown``, so it never reads as missing evidence."""
    control: dict[str, Any] = {
        "status": str(item.get("status")),
        "reasons": [
            str(reason.get("code"))
            for reason in item.get("reasons") or []
            if isinstance(reason, dict)
        ],
    }
    held = {
        str(entry.get("unknownId")): str(entry.get("category") or "unknown")
        for entry in unknowns or []
        if isinstance(entry, dict)
    }
    named = {held.get(str(ref), "unknown") for ref in item.get("unknownRefs") or []}
    if named:
        control["unknownCategory"] = "+".join(sorted(named))
    return control


def indeterminate_outcome(controls: Mapping[str, Mapping[str, Any]]) -> "Outcome":
    """The category and detail of an ``indeterminate`` decision, from its
    undecided controls' unknown categories and reason codes, never from the
    verdict alone (CICV-M24)."""
    undecided = {
        ident: control
        for ident, control in sorted(controls.items())
        if control.get("status") == "indeterminate"
    }
    named = "; ".join(
        f"{ident} ({control.get('unknownCategory', 'unknown')}: "
        f"{', '.join(control.get('reasons') or []) or 'no reason code'})"
        for ident, control in undecided.items()
    )
    if undecided and all(
        control.get("unknownCategory") == "missing-evidence"
        for control in undecided.values()
    ):
        return Outcome("missing-evidence", "no admissible evidence: " + named)
    return Outcome(
        "inconclusive-evidence",
        "undecided: " + (named or "the decision names no undecided control"),
    )


def _subject_files(directory: Path, repository: str, revision: str) -> None:
    owner, name = repository.split("/", 1)
    subject = {
        "kind": "git-revision",
        "repository": {"host": "github.com", "owner": owner, "name": name},
        "revision": {"commit": revision},
    }
    directory.mkdir(parents=True, exist_ok=True)
    (directory / SUBJECT_FILE).write_text(canonical(subject), encoding="utf-8")
    (directory / HARNESS_SUBJECT_FILE).write_text(
        canonical({"subject": subject}), encoding="utf-8"
    )


def _read_receipt(
    path: Path, run_id: str, attempt: str
) -> tuple[tuple[str, str], Receipt] | None:
    """``path`` as this run's receipt, keyed by its subject, or ``None``."""
    if path.is_symlink() or not path.is_file():
        return None
    if path.stat().st_size > MAX_RECEIPT_BYTES:
        return None
    try:
        receipt = json.loads(path.read_bytes())
    except ValueError:
        return None
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema") != RECEIPT_SCHEMA
        or str(receipt.get("run_id")) != run_id
        or str(receipt.get("run_attempt")) != attempt
    ):
        return None
    requested = str(receipt.get("requested_revision") or "")
    if not FULL_SHA.fullmatch(requested):
        return None
    verdict = receipt.get("verdict")
    result = verdict.get("result") if isinstance(verdict, dict) else None
    tested = str(receipt.get("tested_revision") or "")
    key = (str(receipt.get("repository") or ""), requested)
    return key, Receipt(
        path,
        str(result) if result else None,
        requested,
        tested if FULL_SHA.fullmatch(tested) else None,
    )


def receipts_by_subject(
    root: Path, run_id: str, attempt: str
) -> dict[tuple[str, str], Receipt | None]:
    """This run's Analyze receipts by ``(repository, requested_revision)``.

    Each downloaded receipt artifact is a directory holding
    ``l9-core-analyze-receipt.json``. Only a v4 receipt of this run and
    attempt whose requested revision is a full SHA counts. Two receipts for one
    subject map to ``None``: neither is authoritative.
    """
    found: dict[tuple[str, str], Receipt | None] = {}
    if not root.is_dir():
        return found
    for directory in sorted(root.iterdir()):
        read = _read_receipt(directory / RECEIPT_FILE, run_id, attempt)
        if read is not None:
            key, receipt = read
            found[key] = None if key in found else receipt
    return found


def _drift(
    repository: str,
    revision: str,
    receipts: Mapping[tuple[str, str], Receipt | None],
) -> dict[str, Any] | None:
    """A drift outcome when this run's receipts name the planned repository
    only at other revisions (the leg tested a head the plan did not name), or
    ``None`` when none names it at all."""
    others = [
        {"requested": receipt.requested, "tested": receipt.tested}
        if receipt is not None
        else {"requested": requested, "tested": None}
        for (name, requested), receipt in sorted(receipts.items())
        if name == repository and requested != revision
    ]
    if not others:
        return None
    return {"status": "drift", "plannedRevision": revision, "receiptRevisions": others}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bound_receipt(
    repository: str,
    revision: str,
    receipts: Mapping[tuple[str, str], Receipt | None],
) -> Receipt | dict[str, Any]:
    """The unique receipt for this planned subject, or a terminal outcome."""
    key = (repository, revision)
    if key not in receipts:
        return _drift(repository, revision, receipts) or {
            "status": "absent",
            "detail": NO_RECEIPT,
        }
    receipt = receipts[key]
    if receipt is None:
        return {"status": "absent", "detail": TWO_RECEIPTS}
    if receipt.tested != revision:
        # Asked for the planned revision, tested another: it binds no
        # planned subject (CICV-M34 A-c), whatever its verdict says.
        return {
            "status": "drift",
            "plannedRevision": revision,
            "receiptRevisions": [{"requested": receipt.requested,
                                  "tested": receipt.tested}],
        }  # fmt: skip
    return receipt


def _project_bound_receipt(
    receipt: Receipt,
    slug: str,
    repository: str,
    revision: str,
    observations: Path,
    attempt: str,
    projector: Projector,
    run: Runner,
    now: Callable[[], str],
    prefix: str,
) -> dict[str, Any]:
    """Project one bound receipt into ``observations`` and record the outcome."""
    directory = observations / f"{prefix}{slug}-{attempt}"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / TESTS_FILE
    when = "" if projector.started_at and projector.completed_at else now()
    done = run(projector.executable, ["observation", "project-tests",
               "--input", str(receipt.path), "--repository", repository,
               "--revision", revision,
               "--configuration-digest", projector.configuration_digest,
               "--run-id", projector.run_id, "--attempt", attempt,
               "--started-at", projector.started_at or when,
               "--completed-at", projector.completed_at or when, "--mode", "shadow",
               "--output", str(target), "--format", "json"])  # fmt: skip
    outcome: dict[str, Any] = {
        "receipt": sha256(receipt.path.read_bytes()),
        "exit": done.returncode,
    }
    if done.returncode == 0 and target.is_file():
        outcome["status"] = "projected"
        return outcome
    shutil.rmtree(directory)
    outcome["status"] = "refused" if done.returncode in SDK_REFUSED else "malfunction"
    return outcome


def project_receipts(
    subjects: Mapping[str, tuple[str, str]],
    receipts: Mapping[tuple[str, str], Receipt | None],
    observations: Path,
    attempt: str,
    projector: Projector,
    run: Runner,
    now: Callable[[], str] = utc_now,
    prefix: str = SOURCES["full-suite"],
) -> dict[str, dict[str, Any]]:
    """Each planned subject's receipt, projected into one ``l9.tests``
    observation artifact under ``observations``; the outcome per slug."""
    outcomes: dict[str, dict[str, Any]] = {}
    for slug, (repository, revision) in sorted(subjects.items()):
        bound = _bound_receipt(repository, revision, receipts)
        if isinstance(bound, dict):
            outcomes[slug] = bound
            continue
        outcomes[slug] = _project_bound_receipt(
            bound,
            slug,
            repository,
            revision,
            observations,
            attempt,
            projector,
            run,
            now,
            prefix,
        )
    return outcomes


def projection_outcome(
    projection: Mapping[str, Any], record: dict[str, Any] | None = None
) -> "Outcome":
    """The category of a subject whose receipt yielded no observation.

    Revision drift (CICV-M34 A-c) is ``not-comparable``, naming both the
    planned revision and the receipt's: the receipt is evidence about another
    subject, neither missing nor invalid, and never compared with this one."""
    status = projection.get("status")
    if status == "drift":
        planned = projection.get("plannedRevision")
        seen = projection.get("receiptRevisions") or []
        named = "; ".join(
            f"requested {item.get('requested')} tested {item.get('tested')}"
            for item in seen
        )
        detail = f"revision drift: planned {planned}, Analyze receipt {named}"
        if record is not None:
            record["comparison"] = {
                "status": "not_comparable",
                "reason": "revision drift",
                "plannedRevision": planned,
                "receiptRevisions": list(seen),
            }
        return Outcome("not-comparable", detail)
    if status == "refused":
        return Outcome(
            "invalid-evidence",
            f"the SDK refused the Analyze receipt (exit {projection['exit']}): "
            "it binds no single planned subject",
        )
    if status == "malfunction":
        return Outcome(
            "malfunction",
            f"l9-ci observation project-tests exited {projection.get('exit')}",
        )
    return Outcome("missing-evidence", str(projection.get("detail") or NO_RECEIPT))


def tests_comparison(record: dict[str, Any], verdict: str | None) -> "Outcome":
    """The full-suite category: L9.CI.TESTS against the receipt's verdict."""
    control = record.get("controls", {}).get(TESTS_CONTROL)
    if control is None:
        return Outcome("malfunction", f"the decision carries no {TESTS_CONTROL} result")
    status = control.get("status")
    comparison: dict[str, Any] = {
        "control": TESTS_CONTROL,
        "controlStatus": status,
        "receiptVerdict": verdict,
    }
    record["comparison"] = comparison
    if status == "indeterminate":
        comparison.update(
            status="not_comparable", reason=f"{TESTS_CONTROL} is undecided"
        )
        return indeterminate_outcome({TESTS_CONTROL: control})
    if status not in ("pass", "fail"):
        reason = f"{TESTS_CONTROL} status {status!r} has no receipt counterpart"
        comparison.update(status="not_comparable", reason=reason)
        return Outcome("not-comparable", reason)
    if verdict is None:
        comparison.update(status="not_comparable", reason=NO_RECEIPT)
        return Outcome("not-comparable", f"{TESTS_CONTROL} {status}; {NO_RECEIPT}")
    detail = f"{TESTS_CONTROL} {status}; Analyze receipt verdict {verdict}"
    if verdict == status:
        comparison["status"] = "agreement"
        return Outcome("agreement", detail)
    comparison["status"] = "disagreement"
    return Outcome("disagreement", detail)


def routing(record: Mapping[str, Any]) -> str:
    """The response a pull-request receipt's record calls for (``ROUTING``)."""
    route = ROUTING[record["category"]]
    if isinstance(route, str):
        return route
    verdict = (record.get("comparison") or {}).get("receiptVerdict")
    return route.get(str(verdict), str(ROUTING["not-comparable"]))


def evaluate_subject(
    slug: str,
    repository: str,
    revision: str,
    artifact: Path | None,
    work: Path,
    assurance: str,
    harness: str,
    run: Runner,
    receipts: Mapping[tuple[str, str], Receipt | None] | None = None,
    projection: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One subject's record. ``receipts`` and ``projection`` are given only
    for the full suite."""
    record: dict[str, Any] = {
        "slug": slug,
        "repository": repository,
        "revision": revision,
        "artifact": artifact.name if artifact else None,
        "comparison": {"status": "not_comparable", "reason": NOT_COMPARABLE},
    }
    try:
        if projection is not None:
            record["projection"] = dict(projection)
        if artifact is None and projection is not None:
            raise projection_outcome(projection, record)
        if artifact is None:
            raise Outcome(
                "missing-evidence", "the plan names the subject; no artifact exists"
            )
        try:
            files = observation_files(artifact)
        except (OSError, ValueError) as error:
            raise Outcome("invalid-evidence", f"artifact refused: {error}") from None
        record["observations"] = {
            path.name: sha256(path.read_bytes()) for path in files
        }
        when = evaluation_time(files)
        if when is None:
            raise Outcome(
                "invalid-evidence", "no observation carries execution.completedAt"
            )
        record["evaluationTime"] = when
        directory = work / slug
        _subject_files(directory, repository, revision)
        record["harness"] = _harness_steps(directory, artifact, harness, run)
        record["admission"] = _admit(directory, artifact, when, assurance, run)
        record.update(_decide(directory, when, assurance, run))
        if receipts is not None:
            receipt = receipts.get((repository, revision))
            raise tests_comparison(record, receipt.verdict if receipt else None)
        if record["verdict"] == "indeterminate":
            raise indeterminate_outcome(record["controls"])
        raise Outcome(
            "not-comparable", f"Assurance {record['verdict']}; " + NOT_COMPARABLE
        )
    except Outcome as outcome:
        record.update({"category": outcome.category, "detail": outcome.detail})
    return record


def artifacts_by_slug(
    root: Path, attempt: str, prefix: str = ARTIFACT_PREFIX
) -> tuple[dict[str, Path], set[str]]:
    """This attempt's observation artifacts by slug, and slugs named twice."""
    found: dict[str, Path] = {}
    duplicates: set[str] = set()
    if not root.is_dir():
        return found, duplicates
    suffix = f"-{attempt}"
    for path in sorted(root.iterdir()):
        name = path.name
        if (
            not path.is_dir()
            or not name.startswith(prefix)
            or not name.endswith(suffix)
        ):
            continue
        slug = name[len(prefix) : -len(suffix)]
        if slug in found:
            duplicates.add(slug)
        found[slug] = path
    return found, duplicates


def evaluate(
    matrix: Mapping[str, Any],
    artifacts: Path,
    attempt: str,
    assurance: str,
    harness: str,
    output: Path,
    run: Runner = run_tool,
    source: str = "nightly",
    receipts: Mapping[tuple[str, str], Receipt | None] | None = None,
    projector: Projector | None = None,
) -> dict[str, Any]:
    """Evaluate every planned subject. For the full suite and a pull-request
    receipt, ``artifacts`` is ignored: the observations are projected from
    ``receipts`` by ``projector`` into ``output/observations`` first."""
    full = source in PROJECTED
    if full != (receipts is not None) or full != (projector is not None):
        raise InputError(
            "receipts and the SDK are read for, and only for, the full suite "
            "and a pull-request receipt"
        )
    subjects = plan_subjects(matrix)
    projections: dict[str, dict[str, Any]] = {}
    if receipts is not None and projector is not None:
        artifacts = output / OBSERVATIONS_DIR
        projections = project_receipts(
            subjects, receipts, artifacts, attempt, projector, run,
            prefix=SOURCES[source],
        )  # fmt: skip
    found, duplicates = artifacts_by_slug(artifacts, attempt, SOURCES[source])
    work = output / "subjects"
    records: list[dict[str, Any]] = []
    for slug, (repository, revision) in sorted(subjects.items()):
        if slug in duplicates:
            records.append({"slug": slug, "repository": repository, "revision": revision,
                            "artifact": None, "category": "invalid-evidence",
                            "detail": "two artifacts name this subject",
                            "comparison": {"status": "not_comparable", "reason": NOT_COMPARABLE}})  # fmt: skip
            continue
        records.append(
            evaluate_subject(
                slug,
                repository,
                revision,
                found.get(slug),
                work,
                assurance,
                harness,
                run,
                receipts,
                projections.get(slug),
            )  # fmt: skip
        )
    for slug in sorted(set(found) - set(subjects)):
        records.append({"slug": slug, "repository": None, "revision": None,
                        "artifact": found[slug].name, "category": "invalid-evidence",
                        "detail": "no planned subject matches the artifact",
                        "comparison": {"status": "not_comparable", "reason": NOT_COMPARABLE}})  # fmt: skip
    counts = dict.fromkeys(CATEGORIES, 0)
    for record in records:
        counts[record["category"]] += 1
        if source == PR_RECEIPT:
            record["routing"] = routing(record)
    result = {
        "schema": SCHEMA,
        "source": source,
        "attempt": attempt,
        "counts": counts,
        "subjects": records,
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "shadow.json").write_text(canonical(result), encoding="utf-8")
    return result


def summary(result: Mapping[str, Any], sink_result: str) -> str:
    counts = result["counts"]
    source = result.get("source")
    whose = {"full-suite": "suite", PR_RECEIPT: "run"}.get(str(source), "sink")
    lines = [
        f"### Shadow evaluation (advisory; never the {whose}'s verdict)",
        "",
        "- " + ", ".join(f"{name} {counts[name]}" for name in CATEGORIES),
        f"- {whose.capitalize()} job conclusion (corroboration only, not compared): `{sink_result or 'unknown'}`",
        "",
        "| Subject | Revision | Category | Verdict | Detail |",
        "|---|---|---|---|---|",
    ]
    for record in result["subjects"]:
        revision = (record.get("revision") or "")[:12]
        lines.append(
            f"| {record.get('repository') or record.get('artifact')} | `{revision}` | "
            f"{record['category']} | {record.get('verdict', '')} | {record['detail']} |"
        )
    if source == PR_RECEIPT:
        lines += ["", "Routing (advice to a reviewer; no rerun, merge signal or "
                  "readiness override):", ""]  # fmt: skip
        lines += [
            f"- `{(record.get('revision') or '')[:12]}` {record['category']}: "
            f"{record['routing']}"
            for record in result["subjects"]
        ]
    return "\n".join(lines) + "\n"


#: The one workflow whose runs carry a pull-request receipt, and the events it
#: tests a revision on. A pull request is tested at its merge commit.
RECEIPT_WORKFLOW = ".github/workflows/org-ci.yml"
RECEIPT_EVENTS = ("pull_request", "merge_group")


def ordered(started: str, completed: str) -> bool:
    """Both are UTC instants and the second is not before the first."""
    return bool(
        INSTANT.fullmatch(started)
        and INSTANT.fullmatch(completed)
        and started <= completed
    )


def _run_record(run: Mapping[str, Any]) -> tuple[str, str, str, str]:
    """The run's attempt, start, end and conclusion, each in its plain form."""
    attempt = str(run.get("run_attempt") or "")
    started = str(run.get("run_started_at") or "")
    completed = str(run.get("updated_at") or "")
    conclusion = str(run.get("conclusion") or "unknown")
    if not POSITIVE.fullmatch(attempt):
        raise InputError("the run records no attempt")
    if not ordered(started, completed):
        raise InputError("the run records no ordered UTC start and end")
    if not re.fullmatch(r"[a-z_]+", conclusion):
        raise InputError("the run's conclusion is not a plain word")
    return attempt, started, completed, conclusion


def bind_run(
    run: Mapping[str, Any], revision: str, parents: Sequence[str]
) -> dict[str, str]:
    """What a pull-request receipt's evaluation is bound to, from GitHub's
    record of the run (``GET /repos/{owner}/{repo}/actions/runs/{id}``) and
    git's record of ``revision`` (``parents``: ``git rev-list --parents -n 1``,
    the revision first). Refuses a run that is not a completed ``org-ci.yml``
    run, and a revision that run did not test: for a pull request the revision
    must be a merge commit whose second parent is the run's head, or the run's
    head itself when GitHub reports the tested merge commit as ``head_sha``
    (a branch head is never relabelled as the merge revision it was tested
    in); for a merge group it is the run's head itself."""
    if run.get("path") != RECEIPT_WORKFLOW:
        raise InputError(f"the run is not a {RECEIPT_WORKFLOW} run")
    if run.get("status") != "completed":
        raise InputError("the run has not completed")
    event = run.get("event")
    if event not in RECEIPT_EVENTS:
        raise InputError(f"the run's event {event!r} tests no pull-request revision")
    head = str(run.get("head_sha") or "")
    if not FULL_SHA.fullmatch(revision) or not FULL_SHA.fullmatch(head):
        raise InputError("the revision and the run's head must be full SHAs")
    if not parents or parents[0] != revision:
        raise InputError("the parents given are not the revision's")
    if event == "pull_request":
        # GitHub reports a pull-request run's head_sha as the tested merge
        # commit (run 53188206777: head_sha is the merge commit itself), so
        # the identity form binds too: revision == head, a merge commit.
        # The branch-head form (second parent is the head) still binds, and
        # a branch head is never relabelled as the merge revision.
        identity = revision == head and len(parents) == 3
        if not identity and not (len(parents) == 3 and parents[2] == head):
            raise InputError(
                f"{revision} is not a merge commit of the run's head {head}"
            )
    elif revision != head:
        raise InputError(f"{revision} is not the run's head {head}")
    attempt, started, completed, conclusion = _run_record(run)
    return {
        "attempt": attempt,
        "started-at": started,
        "completed-at": completed,
        "conclusion": conclusion,
        "revision": revision,
    }


def bind_run_main(argv: Sequence[str]) -> int:
    """``bind-run``: print ``bind_run``'s result as ``key=value`` lines (a
    step's outputs), or exit 2 naming what does not bind."""
    parser = argparse.ArgumentParser(prog="nightly_shadow.py bind-run")
    parser.add_argument(
        "--run", required=True, help="the run, as the REST API served it"
    )
    parser.add_argument("--revision", required=True)
    parser.add_argument(
        "--parents", required=True, help="git rev-list --parents -n 1 <revision>"
    )
    args = parser.parse_args(argv)
    try:
        # The run file is the workflow's own download; like every other input
        # it is read only from inside the runner's temporary directory.
        run = json.loads(confined(args.run, input_roots()).read_text(encoding="utf-8"))
        if not isinstance(run, dict):
            raise InputError("the run is not an object")
        bound = bind_run(run, args.revision, args.parents.split())
    except (OSError, ValueError, InputError) as error:
        print(f"::error title=Pull-request receipt::{error}")
        return 2
    for key, value in bound.items():
        print(f"{key}={value}")
    return 0


def input_roots() -> list[Path]:
    """Where this job's own files may live: the runner's temporary directory,
    or the working directory when there is none."""
    temp = os.environ.get("RUNNER_TEMP", "").strip()
    return [Path(temp)] if temp else [Path.cwd()]


def confined(path: str, roots: Sequence[Path]) -> Path:
    """``path`` resolved, refused unless it lies inside one of ``roots``.

    The plan is read, the output directory replaced and the summary appended
    to, so none may resolve outside the runner's temporary directory (or the
    working directory when there is none).
    """
    resolved = Path(path).resolve()
    for root in roots:
        if resolved.is_relative_to(root.resolve()):
            return resolved
    raise InputError(f"{path} lies outside {', '.join(str(r) for r in roots)}")


def _pr_receipt_inputs(
    args: argparse.Namespace, full_only: Sequence[str], pr_only: Sequence[str]
) -> tuple[dict[tuple[str, str], Receipt | None], Projector]:
    """The named run's receipts and the projector bound to that run, or an
    ``InputError`` naming everything a pull-request receipt needs."""
    bound = (
        all(full_only)
        and all(pr_only)
        and not args.artifacts
        and not args.plan
        and POSITIVE.fullmatch(args.run_id)
        and SHA256_HEX.fullmatch(args.configuration_digest)
        and ordered(args.started_at, args.completed_at)
    )
    if not bound:
        raise InputError(
            "a pull-request receipt needs --receipts, a numeric --run-id, "
            "--project-with, a sha256 --configuration-digest, --repository, "
            "--revision and UTC --started-at and --completed-at in order, "
            "and reads no --plan and no --artifacts"
        )
    receipts = receipts_by_subject(Path(args.receipts), args.run_id, args.attempt)
    projector = Projector(args.project_with, args.configuration_digest,
                          args.run_id, args.started_at, args.completed_at)  # fmt: skip
    return receipts, projector


def _shadow_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--plan", default="", help="file holding needs.plan.outputs.matrix"
    )
    parser.add_argument(
        "--artifacts", default="", help="download-artifact directory (sink only)"
    )
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--assurance", required=True)
    parser.add_argument("--harness", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--sink-result", default="")
    parser.add_argument("--summary", default="")
    parser.add_argument("--source", choices=sorted(SOURCES), default="nightly")
    parser.add_argument(
        "--receipts", default="", help="this run's Analyze receipts (full suite only)"
    )
    parser.add_argument("--run-id", default="", help="this run's id (full suite only)")
    parser.add_argument(
        "--project-with", default="", help="the admitted l9-ci (full suite only)"
    )
    parser.add_argument(
        "--configuration-digest", default="", help="sha256 hex (full suite only)"
    )
    parser.add_argument(
        "--repository", default="", help="owner/name (pull-request receipt only)"
    )
    parser.add_argument(
        "--revision", default="", help="tested full SHA (pull-request receipt only)"
    )
    parser.add_argument(
        "--started-at", default="", help="the run's start (pull-request receipt only)"
    )
    parser.add_argument(
        "--completed-at", default="", help="the run's end (pull-request receipt only)"
    )
    return parser


def _full_suite_inputs(
    args: argparse.Namespace, full_only: Sequence[str]
) -> tuple[dict[tuple[str, str], Receipt | None], Projector]:
    if (
        not all(full_only)
        or args.artifacts
        or not POSITIVE.fullmatch(args.run_id)
        or not SHA256_HEX.fullmatch(args.configuration_digest)
    ):
        raise InputError(
            "the full suite needs --receipts, a numeric --run-id, "
            "--project-with and a sha256 --configuration-digest, "
            "and reads no --artifacts"
        )
    receipts = receipts_by_subject(Path(args.receipts), args.run_id, args.attempt)
    projector = Projector(args.project_with, args.configuration_digest, args.run_id)
    return receipts, projector


def _cli_source_binding(
    args: argparse.Namespace,
) -> tuple[
    dict[tuple[str, str], Receipt | None] | None,
    Projector | None,
]:
    """Receipts and projector for this source, or ``InputError``."""
    pr_only = (args.repository, args.revision, args.started_at, args.completed_at)
    full_only = (
        args.receipts,
        args.run_id,
        args.project_with,
        args.configuration_digest,
    )
    if args.source != PR_RECEIPT and any(pr_only):
        raise InputError(
            "--repository, --revision, --started-at and --completed-at are "
            "read for, and only for, a pull-request receipt"
        )
    if args.source != PR_RECEIPT and not args.plan:
        raise InputError("the sink and the full suite need --plan")
    if args.source == PR_RECEIPT:
        return _pr_receipt_inputs(args, full_only, pr_only)
    if args.source == "full-suite":
        return _full_suite_inputs(args, full_only)
    if any(full_only) or not args.artifacts:
        raise InputError(
            "the sink reads --artifacts and none of the full suite's arguments"
        )
    return None, None


def _cli_plan_text(args: argparse.Namespace, roots: Sequence[Path]) -> str:
    if args.source == PR_RECEIPT:
        # One subject, named by the caller; plan_subjects refuses anything
        # but owner/name at a full SHA.
        slug = re.sub(r"[^a-z0-9]+", "-", args.repository.lower()).strip("-")
        return json.dumps({"include": [{"repository": args.repository,
                                        "revision": args.revision, "slug": slug}]})  # fmt: skip
    return confined(args.plan, roots).read_text(encoding="utf-8").strip()


def _evaluate_cli(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], Path | None]:
    receipts, projector = _cli_source_binding(args)
    roots = input_roots()
    text = _cli_plan_text(args, roots)
    matrix = json.loads(text) if text else {"include": []}
    if not isinstance(matrix, dict):
        raise InputError("the plan matrix is not an object")
    output = confined(args.output, roots)
    summary_path = confined(args.summary, roots) if args.summary else None
    if output.exists():
        shutil.rmtree(output)
    result = evaluate(matrix, Path(args.artifacts), args.attempt, args.assurance,
                      args.harness, output, source=args.source,
                      receipts=receipts, projector=projector)  # fmt: skip
    return result, summary_path


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["bind-run"]:
        return bind_run_main(argv[1:])
    args = _shadow_parser().parse_args(argv)
    try:
        result, summary_path = _evaluate_cli(args)
    except (OSError, ValueError, InputError) as error:
        print(f"::error title=Shadow evaluation::input unreadable: {error}")
        return 2
    text = summary(result, args.sink_result)
    print(text)
    if summary_path is not None:
        with summary_path.open("a", encoding="utf-8") as stream:
            stream.write(text)
    if result["counts"]["malfunction"]:
        print(
            f"::error title=Shadow evaluation::{result['counts']['malfunction']} subject(s) malfunctioned"
        )
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())

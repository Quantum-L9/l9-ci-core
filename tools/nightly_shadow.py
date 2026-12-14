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
    ``indeterminate`` and every undecided control's ``unknownCategory`` is
    ``missing-evidence`` (no admissible evidence).
``inconclusive-evidence``
    The decision is ``indeterminate`` and some undecided control's
    ``unknownCategory`` is not ``missing-evidence``: its evidence was present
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

Shadow only. Nothing here is a required check, and no result reaches the
sink's verdict. The exit status is 0 unless an input cannot be read (2) or any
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
from typing import Any

SCHEMA = "l9.core-nightly-shadow/v1"
ARTIFACT_PREFIX = "l9-assurance-observations-shadow-nightly-"
PROFILE = "l9.pull-request"
POLICY = "l9.organization-default"
MAX_MEMBERS = 32
SUBJECT_FILE = "subject.json"
HARNESS_SUBJECT_FILE = "harness-subject.json"
#: A plan slug names a directory, so it may hold nothing but these.
SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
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
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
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
            str(item.get("controlId")): _control(item)
            for item in decision.get("controlResults") or []
            if isinstance(item, dict)
        },
    }


def _control(item: Mapping[str, Any]) -> dict[str, Any]:
    """One control's status, reason codes and, when undecided, why."""
    control: dict[str, Any] = {
        "status": str(item.get("status")),
        "reasons": [
            str(reason.get("code"))
            for reason in item.get("reasons") or []
            if isinstance(reason, dict)
        ],
    }
    if item.get("unknownCategory") is not None:
        control["unknownCategory"] = str(item.get("unknownCategory"))
    return control


def indeterminate_outcome(controls: Mapping[str, Mapping[str, Any]]) -> "Outcome":
    """The category and detail of an ``indeterminate`` decision, from its
    undecided controls' ``unknownCategory`` and reason codes, never from the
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


def evaluate_subject(
    slug: str,
    repository: str,
    revision: str,
    artifact: Path | None,
    work: Path,
    assurance: str,
    harness: str,
    run: Runner,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "slug": slug,
        "repository": repository,
        "revision": revision,
        "artifact": artifact.name if artifact else None,
        "comparison": {"status": "not_comparable", "reason": NOT_COMPARABLE},
    }
    try:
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
        if record["verdict"] == "indeterminate":
            raise indeterminate_outcome(record["controls"])
        raise Outcome(
            "not-comparable", f"Assurance {record['verdict']}; " + NOT_COMPARABLE
        )
    except Outcome as outcome:
        record.update({"category": outcome.category, "detail": outcome.detail})
    return record


def artifacts_by_slug(root: Path, attempt: str) -> tuple[dict[str, Path], set[str]]:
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
            or not name.startswith(ARTIFACT_PREFIX)
            or not name.endswith(suffix)
        ):
            continue
        slug = name[len(ARTIFACT_PREFIX) : -len(suffix)]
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
) -> dict[str, Any]:
    subjects = plan_subjects(matrix)
    found, duplicates = artifacts_by_slug(artifacts, attempt)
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
    result = {
        "schema": SCHEMA,
        "attempt": attempt,
        "counts": counts,
        "subjects": records,
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "shadow.json").write_text(canonical(result), encoding="utf-8")
    return result


def summary(result: Mapping[str, Any], sink_result: str) -> str:
    counts = result["counts"]
    lines = [
        "### Shadow evaluation (advisory; never the sink's verdict)",
        "",
        "- " + ", ".join(f"{name} {counts[name]}" for name in CATEGORIES),
        f"- Sink job conclusion (corroboration only, not compared): `{sink_result or 'unknown'}`",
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
    return "\n".join(lines) + "\n"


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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--plan", required=True, help="file holding needs.plan.outputs.matrix"
    )
    parser.add_argument(
        "--artifacts", required=True, help="download-artifact directory"
    )
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--assurance", required=True)
    parser.add_argument("--harness", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--sink-result", default="")
    parser.add_argument("--summary", default="")
    args = parser.parse_args(argv)
    try:
        temp = os.environ.get("RUNNER_TEMP", "").strip()
        roots = [Path(temp)] if temp else [Path.cwd()]
        text = confined(args.plan, roots).read_text(encoding="utf-8").strip()
        matrix = json.loads(text) if text else {"include": []}
        if not isinstance(matrix, dict):
            raise InputError("the plan matrix is not an object")
        output = confined(args.output, roots)
        summary_path = confined(args.summary, roots) if args.summary else None
        if output.exists():
            shutil.rmtree(output)
        result = evaluate(matrix, Path(args.artifacts), args.attempt, args.assurance,
                          args.harness, output)  # fmt: skip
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

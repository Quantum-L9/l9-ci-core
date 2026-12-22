"""One assurance decision per revision, over the night's findings and tests.

Founder decision 2026-12-22 (docs/revision-decision.md). The findings sink and the
full suite each hold part of the evidence for a revision. Judged apart, against the
same seven mandatory controls, neither can ever pass. This judges them once,
together, and keeps every control mandatory.

Evidence about two revisions is never combined. Each observation names the revision
it is about; unless every one names the planned revision, the subject is
``not-proven`` and nothing is evaluated.

``proven``      Assurance's verdict over both evidence sets is ``pass``.
``failed``      a mandatory control failed on evidence that is present.
``not-proven``  anything else: a control has no evidence or cannot decide, one run
                has no evidence for the subject, the runs judged different
                revisions, or a tool did not finish. The reason says which.

Advisory: it gates nothing and never fails its job. Admission, replay and the
verdict are ``tools/nightly_shadow.py``'s own steps with the pinned Assurance and
Harness; this module only decides which evidence belongs together.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly_shadow as shadow  # noqa: E402

SCHEMA = "l9.core-revision-decision/v1"
STATES = ("proven", "failed", "not-proven")
FINDINGS_WORKFLOW = ".github/workflows/nightly-sink.yml"
#: The suite runs about 90 minutes after the sink. An older findings run is
#: another night's: its revision would differ, or its waivers would be stale.
FINDINGS_MAX_AGE = timedelta(hours=24)


class NotProven(Exception):
    """Why a subject has no verdict over both evidence sets."""


def findings_run(listing: Mapping[str, Any], now: datetime) -> str:
    """The id of the night's findings run, or an empty string.

    The newest completed scheduled run of the sink on ``main`` in the last 24
    hours. Its conclusion is not read: a red ratchet is itself evidence, and a
    leg that did not finish has no observations, which reads as not proven."""

    found = []
    for run in listing.get("workflow_runs") or []:
        try:
            created = datetime.strptime(run["created_at"], "%Y-%m-%dT%H:%M:%SZ")
        except (KeyError, TypeError, ValueError):
            continue
        age = now - created.replace(tzinfo=timezone.utc)
        if (
            run.get("path") == FINDINGS_WORKFLOW
            and run.get("event") == "schedule"
            and run.get("status") == "completed"
            and run.get("head_branch") == "main"
            and timedelta(0) <= age <= FINDINGS_MAX_AGE
        ):
            found.append((created, str(run["id"])))
    return max(found)[1] if found else ""


def evidence_by_slug(root: Path, prefix: str) -> dict[str, Path]:
    """Each subject's observation artifact: its newest attempt.

    Re-running failed legs uploads only those legs again, so attempts mix within
    one run; every observation still names its own revision."""

    found: dict[str, tuple[int, Path]] = {}
    if root.is_dir():
        for path in sorted(root.iterdir()):
            match = re.fullmatch(re.escape(prefix) + r"(.+)-([1-9]\d*)", path.name)
            if match and path.is_dir():
                attempt = int(match.group(2))
                if attempt > found.get(match.group(1), (0, path))[0]:
                    found[match.group(1)] = (attempt, path)
    return {slug: path for slug, (_attempt, path) in found.items()}


def _observations(artifact: Path | None, what: str) -> dict[Path, tuple[str, str]]:
    """``file -> (owner/name, commit)``, read from each observation itself."""

    if artifact is None:
        raise NotProven(f"no {what} evidence for this repository")
    subjects = {}
    try:
        for path in shadow.observation_files(artifact):
            subject = json.loads(path.read_bytes())["subject"]
            name = subject["repository"]
            subjects[path] = (
                f"{name['owner']}/{name['name']}",
                str(subject["revision"]["commit"]),
            )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise NotProven(f"the {what} evidence is unreadable: {error}") from None
    return subjects


def _join(
    record: dict[str, Any],
    repository: str,
    revision: str,
    findings: Path | None,
    tests: Path | None,
    target: Path,
) -> None:
    """Copy both evidence sets into ``target``, or raise when they do not belong
    together. The files are copied byte for byte, never rewritten."""

    held = {
        "findings": _observations(findings, "findings"),
        "tests": _observations(tests, "test"),
    }
    seen = {
        what: sorted({commit for _name, commit in subjects.values()})
        for what, subjects in held.items()
    }
    record["revisions"] = seen
    if any(name != repository for s in held.values() for name, _commit in s.values()):
        raise NotProven("an observation names another repository")
    if seen["findings"] != seen["tests"]:
        raise NotProven(
            "the two runs judged different revisions, which are never combined: "
            f"findings at {', '.join(seen['findings'])}, "
            f"tests at {', '.join(seen['tests'])}"
        )
    if seen["tests"] != [revision]:
        raise NotProven(f"the evidence is about {', '.join(seen['tests'])}")
    target.mkdir(parents=True)
    for path in (path for subjects in held.values() for path in subjects):
        if (target / path.name).exists():
            raise NotProven(f"both evidence sets hold a file named {path.name}")
        shutil.copyfile(path, target / path.name)


def _state(record: Mapping[str, Any]) -> tuple[str, str]:
    """The subject's state and the controls that decide it."""

    def named(status: str) -> list[str]:
        return [
            f"{ident} ({control.get('unknownCategory') or status})"
            for ident, control in sorted(record["controls"].items())
            if control.get("status") == status
        ]

    if record["verdict"] == "pass":
        return "proven", "every mandatory control passed"
    undecided = [
        ident
        for status in ("indeterminate", "conditional", "skipped")
        for ident in named(status)
    ]
    open_ = "undecided: " + (", ".join(undecided) or record["verdict"])
    if record["verdict"] == "fail":
        # A failure does not hide what is also missing.
        failed = "failed: " + ", ".join(named("fail"))
        return "failed", failed + (f"; {open_}" if undecided else "")
    return "not-proven", open_


def decide_subject(
    slug: str,
    repository: str,
    revision: str,
    findings: Path | None,
    tests: Path | None,
    work: Path,
    assurance: str,
    harness: str,
    run: shadow.Runner,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "slug": slug,
        "repository": repository,
        "revision": revision,
    }
    directory = work / slug
    evidence = directory / "evidence"
    try:
        _join(record, repository, revision, findings, tests, evidence)
        files = shadow.observation_files(evidence)
        record["observations"] = {
            path.name: shadow.sha256(path.read_bytes()) for path in files
        }
        when = shadow.evaluation_time(files)
        if when is None:
            raise NotProven("no observation carries execution.completedAt")
        shadow._subject_files(directory, repository, revision)
        record["harness"] = shadow._harness_steps(directory, evidence, harness, run)
        record["admission"] = shadow._admit(directory, evidence, when, assurance, run)
        record.update(shadow._decide(directory, when, assurance, run))
        record["state"], record["reason"] = _state(record)
    except NotProven as error:
        record.update(state="not-proven", reason=str(error))
    except shadow.Outcome as error:
        # A tool that did not finish proves nothing; it is named, never a pass.
        reason = f"{error.category}: {error.detail}"
        record.update(state="not-proven", reason=reason)
    return record


def decide(
    matrix: Mapping[str, Any],
    findings_root: Path,
    tests_root: Path,
    findings_run_id: str,
    assurance: str,
    harness: str,
    output: Path,
    run: shadow.Runner = shadow.run_tool,
) -> dict[str, Any]:
    """One record per planned subject of the suite; written to ``output``."""

    findings = evidence_by_slug(findings_root, shadow.ARTIFACT_PREFIX)
    tests = evidence_by_slug(tests_root, shadow.SOURCES["full-suite"])
    subjects = [
        decide_subject(
            slug,
            repository,
            revision,
            findings.get(slug),
            tests.get(slug),
            output / "subjects",
            assurance,
            harness,
            run,
        )  # fmt: skip
        for slug, (repository, revision) in sorted(shadow.plan_subjects(matrix).items())
    ]
    result = {
        "schema": SCHEMA,
        "profile": shadow.PROFILE,
        "policy": shadow.POLICY,
        "findingsRun": findings_run_id or None,
        "counts": {s: sum(r["state"] == s for r in subjects) for s in STATES},
        "subjects": subjects,
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "decisions.json").write_text(shadow.canonical(result), encoding="utf-8")
    return result


def summary(result: Mapping[str, Any]) -> str:
    counts = result["counts"]
    lines = [
        "### One decision per revision (advisory)",
        "",
        "- " + ", ".join(f"{state} {counts[state]}" for state in STATES),
        f"- Findings run: {result['findingsRun'] or 'none in the last 24 hours'}",
        "",
        "| Repository | Revision | State | Why |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {r['repository']} | `{r['revision'][:12]}` | {r['state']} | {r['reason']} |"
        for r in result["subjects"]
    ]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    find = commands.add_parser("findings-run")
    find.add_argument("--runs", required=True, help="the sink's runs, as REST served")
    join = commands.add_parser("decide")
    for name in ("plan", "findings", "tests", "assurance", "harness", "output"):
        join.add_argument(f"--{name}", required=True)
    join.add_argument("--findings-run", default="")
    join.add_argument("--summary", required=True)
    args = parser.parse_args(argv)
    roots = shadow.input_roots()
    try:
        if args.command == "findings-run":
            listing = json.loads(shadow.confined(args.runs, roots).read_text("utf-8"))
            print(f"run-id={findings_run(listing, datetime.now(timezone.utc))}")
            return 0
        result = decide(
            json.loads(shadow.confined(args.plan, roots).read_text("utf-8")),
            shadow.confined(args.findings, roots),
            shadow.confined(args.tests, roots),
            args.findings_run,
            args.assurance,
            args.harness,
            shadow.confined(args.output, roots),
        )
        text = summary(result)
        print(text)
        with shadow.confined(args.summary, roots).open("a", encoding="utf-8") as out:
            out.write(text)
    except (OSError, ValueError, AttributeError, shadow.InputError) as error:
        print(f"revision decision: not made: {error}", file=sys.stderr)
        if args.command == "findings-run":
            print("run-id=")  # the step's output stays well formed
    return 0


if __name__ == "__main__":
    sys.exit(main())

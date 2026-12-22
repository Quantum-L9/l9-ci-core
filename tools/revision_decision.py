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
                revisions, the findings could not be read in full, or a tool did
                not finish. The reason says which.

A failed read is never reported as an absence: a lookup, listing or download of the
findings that did not work is named as that, in ``decisions.json`` and the summary.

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
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly_shadow as shadow  # noqa: E402

SCHEMA = "l9.core-revision-decision/v1"
STATES = ("proven", "failed", "not-proven")
#: What asking for the night's findings run answered.
LOOKUPS = ("found", "none", "failed")
FINDINGS_WORKFLOW = ".github/workflows/nightly-sink.yml"
#: The suite runs about 90 minutes after the sink. An older findings run is
#: another night's: its revision would differ, or its waivers would be stale.
FINDINGS_MAX_AGE = timedelta(hours=24)


class NotProven(Exception):
    """Why a subject has no verdict over both evidence sets."""


def findings_run(listing: Mapping[str, Any], now: datetime) -> str:
    """The id of the night's findings run, or an empty string when there is none.
    A listing that is not one (a failed or refused request) raises ``ValueError``.

    The newest completed scheduled run of the sink on ``main`` in the last 24
    hours. Its conclusion is not read: a red ratchet is itself evidence, and a
    leg that did not finish has no observations, which reads as not proven."""

    runs = listing.get("workflow_runs")
    if not isinstance(runs, list):
        raise ValueError("the runs listing holds no workflow_runs")
    found = []
    for run in runs:
        try:
            ident = str(run["id"])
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
            found.append((created, ident))
    return max(found)[1] if found else ""


def listed_findings(pages: Any) -> list[str]:
    """Every findings artifact of the run, from every page of its REST listing.

    ``total_count`` says how many artifacts the run has. Pages that hold another
    number are not the whole listing, which raises ``ValueError``."""

    if not isinstance(pages, list) or not pages:
        raise ValueError("the artifact listing holds no page")
    try:
        names = [str(item["name"]) for page in pages for item in page["artifacts"]]
        totals = {page["total_count"] for page in pages}
    except (KeyError, TypeError) as error:
        raise ValueError(f"the artifact listing is unreadable: {error!r}") from None
    if totals != {len(names)}:
        raise ValueError(f"the listing holds {len(names)} artifacts of {totals}")
    return sorted(name for name in names if name.startswith(shadow.ARTIFACT_PREFIX))


def _newest(names: Iterable[str], prefix: str) -> dict[str, str]:
    """Each subject's observation artifact: its newest attempt.

    Re-running failed legs uploads only those legs again, so attempts mix within
    one run; every observation still names its own revision."""

    found: dict[str, tuple[int, str]] = {}
    for name in names:
        match = re.fullmatch(re.escape(prefix) + r"(.+)-([1-9]\d*)", name)
        if match:
            slug, attempt = match.group(1), int(match.group(2))
            found[slug] = max(found.get(slug, (0, "")), (attempt, name))
    return {slug: name for slug, (_attempt, name) in found.items()}


def evidence_by_slug(root: Path, prefix: str) -> dict[str, Path]:
    held = [p.name for p in root.iterdir() if p.is_dir()] if root.is_dir() else []
    return {slug: root / name for slug, name in _newest(held, prefix).items()}


def _unread(
    lookup: str, listed: str | None, complete: bool, held: Path | None
) -> str | None:
    """Why a subject's findings evidence was not read, when that is not an absence."""

    if lookup == "failed":
        return "the findings run could not be looked up, so its evidence is unknown"
    if listed and (held is None or held.name != listed):
        return f"findings artifact {listed} is listed but was not downloaded"
    if lookup == "found" and not complete and held is None:
        return (
            "the findings run's artifacts could not be listed in full, "
            "so its evidence is unknown"
        )
    return None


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
    unread: str | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "slug": slug,
        "repository": repository,
        "revision": revision,
    }
    directory = work / slug
    evidence = directory / "evidence"
    try:
        if unread:
            raise NotProven(unread)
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
    *,
    lookup: str,
    listed: Sequence[str] | None,
) -> dict[str, Any]:
    """One record per planned subject of the suite; written to ``output``.

    ``lookup`` is one of ``LOOKUPS``; ``listed`` names the findings run's artifacts
    and is ``None`` when they were not listed in full."""

    findings = evidence_by_slug(findings_root, shadow.ARTIFACT_PREFIX)
    expected = _newest(listed or (), shadow.ARTIFACT_PREFIX)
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
            _unread(lookup, expected.get(slug), listed is not None, findings.get(slug)),
        )
        for slug, (repository, revision) in sorted(shadow.plan_subjects(matrix).items())
    ]
    result = {
        "schema": SCHEMA,
        "profile": shadow.PROFILE,
        "policy": shadow.POLICY,
        "findingsRun": findings_run_id or None,
        "findingsLookup": lookup,
        "findingsArtifacts": None
        if listed is None
        else {
            "listed": len(listed),
            "downloaded": sum((findings_root / name).is_dir() for name in listed),
        },
        "counts": {s: sum(r["state"] == s for r in subjects) for s in STATES},
        "subjects": subjects,
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "decisions.json").write_text(shadow.canonical(result), encoding="utf-8")
    return result


def _findings_lines(result: Mapping[str, Any]) -> list[str]:
    if result["findingsLookup"] != "found":
        answer = {
            "none": "none in the last 24 hours",
            "failed": "unknown, the lookup failed",
        }[result["findingsLookup"]]
        return [f"- Findings run: {answer}"]
    artifacts = result["findingsArtifacts"]
    held = (
        f"{artifacts['downloaded']} of {artifacts['listed']} downloaded"
        if artifacts
        else "unknown, they could not be listed in full"
    )
    return [
        f"- Findings run: {result['findingsRun']}",
        f"- Findings artifacts: {held}",
    ]


def summary(result: Mapping[str, Any]) -> str:
    counts = result["counts"]
    lines = [
        "### One decision per revision (advisory)",
        "",
        "- " + ", ".join(f"{state} {counts[state]}" for state in STATES),
        *_findings_lines(result),
        "",
        "| Repository | Revision | State | Why |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {r['repository']} | `{r['revision'][:12]}` | {r['state']} | {r['reason']} |"
        for r in result["subjects"]
    ]
    return "\n".join(lines) + "\n"


def _read_listed(path: Path) -> list[str] | None:
    try:
        return listed_findings(json.loads(path.read_text("utf-8")))
    except (OSError, ValueError) as error:
        print(f"revision decision: findings artifacts: {error}", file=sys.stderr)
        return None


def main(argv: Sequence[str] | None = None) -> None:
    """Returns normally whatever was decided: the tool is advisory (module docstring)."""

    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    find = commands.add_parser("findings-run")
    find.add_argument("--runs", required=True, help="the sink's runs, as REST served")
    join = commands.add_parser("decide")
    for name in ("plan", "findings", "tests", "assurance", "harness", "output"):
        join.add_argument(f"--{name}", required=True)
    join.add_argument("--findings-run", default="")
    join.add_argument("--findings-lookup", choices=LOOKUPS, required=True)
    join.add_argument(
        "--findings-artifacts",
        required=True,
        help="every page of the findings run's artifact listing, as REST served; "
        "read only when a run was found",
    )
    join.add_argument("--summary", required=True)
    args = parser.parse_args(argv)
    roots = shadow.input_roots()
    try:
        if args.command == "findings-run":
            listing = json.loads(shadow.confined(args.runs, roots).read_text("utf-8"))
            run_id = findings_run(listing, datetime.now(timezone.utc))
            print(f"run-id={run_id}\nlookup={'found' if run_id else 'none'}")
            return
        artifacts = shadow.confined(args.findings_artifacts, roots)
        result = decide(
            json.loads(shadow.confined(args.plan, roots).read_text("utf-8")),
            shadow.confined(args.findings, roots),
            shadow.confined(args.tests, roots),
            args.findings_run,
            args.assurance,
            args.harness,
            shadow.confined(args.output, roots),
            lookup=args.findings_lookup,
            listed=_read_listed(artifacts) if args.findings_lookup == "found" else None,
        )
        text = summary(result)
        print(text)
        with shadow.confined(args.summary, roots).open("a", encoding="utf-8") as out:
            out.write(text)
    except (OSError, ValueError, AttributeError, shadow.InputError) as error:
        print(f"revision decision: not made: {error}", file=sys.stderr)
        if args.command == "findings-run":
            # The step's output stays well formed, and says it was not answered.
            print("run-id=\nlookup=failed")


if __name__ == "__main__":
    main()

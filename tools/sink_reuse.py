"""What the nightly sink would save by not rescanning an unchanged revision.

A shadow (CI-SELECTIVE-REUSE-01 P2 L-G, docs/nightly-sink-reuse.md): it skips nothing
and changes no verdict. Each sink leg scans in full, then writes one key per
scanner: the scanned revision, the runner image and a digest of the steps that
decide what the scanner reports. When a sink run of the last 7 days on Core's
default branch has an equal key, it also compares what the two scans found. Equal
findings on every night are the evidence a later change needs before it may skip a
scan. A sink step nobody has placed is an error, never a silent omission. The runs
compared are those of the repository this run belongs to: Core, or the one that
calls Core's workflow (AGENTS.md §113).

Only scanners whose rules are pinned are listed. pip-audit and gitleaks are not:
an advisory database moves without the revision, and the secret scan stays live
(AGENTS.md §81). GitHub reads, the age bound and the runner image are
``tools/receipt_reuse.py``'s; this module adds no authority of its own.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly_sink  # noqa: E402
import receipt_reuse  # noqa: E402
from receipt_reuse import ReuseRefused  # noqa: E402

SCHEMA = "l9.sink-scan-key/v1"
RULE = "sink_same_revision"
KEY_FILE = "l9-sink-scan-key.json"
ARTIFACT_PREFIX = "l9-sink-scan-key-"
WORKFLOW = ".github/workflows/nightly-sink.yml"
CORE = "Quantum-L9/l9-ci-core"
EVENTS = frozenset({"schedule", "workflow_dispatch"})
STEP = "      - "

#: A step every scan depends on: it puts the scanned tree in the workspace.
CHECKOUT = "Checkout immutable event revision"
#: The interpreter the central toolchain runs on. It stays on PATH, so CodeQL's
#: Python extractor runs on it too.
LOCKED_PYTHON = "Set up locked Python for the central toolchain"
#: Each scanner's steps in nightly-sink.yml, by id, or by name when the step has no
#: id: every step that decides what the scanner reports, its SARIF projection
#: included. Their text is the scanner's input: versions, checksums, rule suites and
#: options are all written there. An action pinned to a Core revision is compared by
#: that pin, so a Core pin advance rescans; only CodeQL and bandit run without one.
SCANNERS: dict[str, frozenset[str]] = {
    "codeql": frozenset(
        {
            CHECKOUT,
            LOCKED_PYTHON,
            "codeql_scope",
            "codeql_install",
            "codeql_analyze",
            "Project CodeQL's SARIF for code scanning",
        }
    ),
    # pip_audit installs into the interpreter bandit is then installed into.
    "bandit": frozenset({CHECKOUT, "detect", "Set up Python", "pip_audit", "bandit"}),
    "biome": frozenset(
        {
            CHECKOUT,
            "biome_scope",
            "biome",
            "biome_check",
            "Project Biome's SARIF for code scanning",
        }
    ),
    "semgrep": frozenset(
        {
            CHECKOUT,
            LOCKED_PYTHON,
            "runtime",
            "consumer",
            "gov",
            "sdk",
            "language",
            "inventory",
            "plan",
            "semgrep",
            "bundle_run",
            "bundle_validate",
            "gate",
            "instances",
            "Project SARIF (SDK-owned)",
            "project_sarif",
        }
    ),
}
#: The sink's other steps: none decides what a listed scanner reports. A step in
#: neither table is an error (:func:`step_blocks`), so a new step is always placed.
OTHER_STEPS = frozenset(
    {
        # Before any scan: whether this repository may run the target at all.
        "target_visibility",
        # Judge, package or publish a Semgrep scan that is already complete.
        "Validate consumer waiver pointers",
        "names",
        "aggregate",
        "Project agent-review payload",
        "route",
        "Stage technical gate result",
        "Build artifact manifest",
        "upload",
        "Upload instance bundles",
        "handoff",
        "obs_findings",
        "obs_validation",
        "obs_metadata",
        "Upload assurance observations (shadow)",
        "Write central Semgrep summary",
        # Scanners with no key: they stay live, or are cheap.
        "gitleaks",
        "no_bytecode",
        "sha_pins",
        "actionlint_scope",
        "actionlint_install",
        "actionlint_check",
        "npm_audit",
        "Summarize the dependency audit",
        "Keep bandit's full JSON report",
        # The sink itself, after every scan.
        "sink_tool",
        "scan_key",
        "Keep the scan key (shadow)",
        "sink_token",
        "upload_sarif",
        "Update the nightly findings issue and apply the ratchet",
    }
)
#: The key of :func:`step_blocks` that holds the job's own settings.
JOB = "\0job"


def _step_label(block: str) -> str:
    """A step's id, or its name when it has no id."""

    for field in ("id", "name"):
        found = re.search(rf"^(?: {{6}}- | {{8}}){field}: (.+?)\s*$", block, re.M)
        if found:
            return found.group(1)
    raise ReuseRefused("a sink step has neither an id nor a name")


def step_blocks(workflow: str) -> dict[str, str]:
    """The sink job's steps in order, as their verbatim text, and its settings.

    Raises unless :data:`SCANNERS` and :data:`OTHER_STEPS` name exactly the steps
    the job has: a step nobody placed could decide a finding and be in no key."""

    if re.search(r"^(?:env|defaults):", workflow, re.M):
        raise ReuseRefused("nightly-sink.yml sets a workflow-wide env or defaults")
    start = workflow.find("\n  sink:\n")
    if start < 0:
        raise ReuseRefused("nightly-sink.yml has no sink job")
    body = workflow[start + 1 :]
    end = re.search(r"^ {2}[A-Za-z_][\w-]*:\s*$", body[len("  sink:\n") :], re.M)
    if end:
        body = body[: len("  sink:\n") + end.start()]
    job, *steps = re.split(rf"^(?={STEP}\S)", body, flags=re.M)
    blocks = {JOB: job}
    for block in steps:
        label = _step_label(block)
        if label in blocks:
            raise ReuseRefused(f"two sink steps are called {label!r}")
        blocks[label] = block
    placed = OTHER_STEPS.union(*SCANNERS.values())
    problems = [f"no sink step {label!r}" for label in sorted(placed - set(blocks))]
    problems += [
        f"sink step {label!r} is in no scanner's inputs and not in OTHER_STEPS"
        for label in blocks
        if label != JOB and label not in placed
    ]
    if problems:
        raise ReuseRefused("; ".join(problems))
    return blocks


def inputs_digest(blocks: Mapping[str, str], scanner: str) -> str:
    """``sha256:`` over the job's settings and, in order, every step that decides
    what ``scanner`` reports."""

    used = SCANNERS[scanner] | {JOB}
    text = "\0".join(f"{k}\0{block}" for k, block in blocks.items() if k in used)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def scanner_of(name: str) -> str | None:
    """Which listed scanner wrote ``nightly-sarif/<name>.sarif``, or None."""

    if name.startswith(nightly_sink.CODEQL_PREFIX):
        return "codeql"
    if name in SCANNERS:
        return name
    return None if name in nightly_sink.SINGLE_TOOL_CATEGORIES else "semgrep"


def _finding(name: str, result: Mapping[str, Any]) -> list[Any]:
    places = []
    for location in result.get("locations") or []:
        physical = location.get("physicalLocation") or {}
        region = physical.get("region") or {}
        uri = (physical.get("artifactLocation") or {}).get("uri")
        places.append([uri, region.get("startLine"), region.get("startColumn")])
    message = (result.get("message") or {}).get("text")
    return [name, result.get("ruleId"), result.get("level"), places, message]


def findings(sarif_dir: Path, workspace: Path) -> dict[str, dict[str, Any]]:
    """Per scanner that wrote SARIF: its files, its count and a digest of what it
    found in tracked files. The digest is all that leaves the leg."""

    tracked = nightly_sink.tracked_files(workspace)
    rows: dict[str, list[str]] = {}
    names: dict[str, list[str]] = {}
    for path in sorted(sarif_dir.glob("*.sarif")):
        scanner = scanner_of(path.stem)
        if scanner is None:
            continue
        sarif = json.loads(path.read_text(encoding="utf-8"))
        document, _dropped = nightly_sink.tracked_only(sarif, tracked)
        names.setdefault(scanner, []).append(path.stem)
        found = rows.setdefault(scanner, [])
        for run in document.get("runs") or []:
            for result in run.get("results") or []:
                found.append(json.dumps(_finding(path.stem, result), sort_keys=True))
    return {
        scanner: {
            "categories": names[scanner],
            "count": len(found),
            "findings": "sha256:"
            + hashlib.sha256("\n".join(sorted(found)).encode("utf-8")).hexdigest(),
        }
        for scanner, found in rows.items()
    }


def build(env: Mapping[str, str], core: Path, workspace: Path, sarif: Path) -> Any:
    """This leg's key: what it scanned, with what, and what each scanner found."""

    blocks = step_blocks((core / WORKFLOW).read_text(encoding="utf-8"))
    image = receipt_reuse.runner_image(env)
    revision = env.get("SCAN_REVISION", "").strip()
    if not image or not receipt_reuse.SHA.match(revision):
        raise ReuseRefused("the runner image or the scanned revision is unknown")
    scanners = findings(sarif, workspace)
    for scanner, record in scanners.items():
        record["inputs"] = inputs_digest(blocks, scanner)
    return {
        "schema": SCHEMA,
        "repository": env.get("SCAN_REPOSITORY", "").strip(),
        "revision": revision,
        "runner_image": image,
        "scanners": scanners,
    }


def artifact_name(revision: str, attempt: int, slug: str) -> str:
    """The artifact one leg's key is kept in (nightly-sink.yml renders the same).

    It names the revision, so one listing finds every key of that revision and a
    run that scanned another one costs no read. The attempt keeps a re-run's key
    beside the first one."""

    return f"{ARTIFACT_PREFIX}{revision}-{attempt}-{slug}"


def _rows(api: Any, path: str, field: str) -> list[dict[str, Any]]:
    listing = api.json(path)
    rows = listing.get(field) if isinstance(listing, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ReuseRefused(f"GitHub answered no {field} ({path})")
    return rows


def _source_key(
    api: Any, artifact: Mapping[str, Any], host: str = CORE
) -> dict[str, Any]:
    if artifact.get("expired"):
        raise ReuseRefused("the artifact has expired")
    data = api.read(f"repos/{host}/actions/artifacts/{artifact.get('id')}/zip")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise ReuseRefused(f"the artifact is not a zip: {error}") from error
    with archive:
        key = receipt_reuse._json_object(
            receipt_reuse._member(archive, KEY_FILE), KEY_FILE
        )
    scanners = key.get("scanners")
    if (
        key.get("schema") != SCHEMA
        or not isinstance(scanners, dict)
        or not all(isinstance(record, dict) for record in scanners.values())
    ):
        raise ReuseRefused(f"the artifact is not a {SCHEMA} key")
    return key


def _sources(
    api: Any,
    current: int,
    now: datetime.datetime,
    host: str = CORE,
    workflow: str = WORKFLOW,
) -> tuple[list[dict[str, Any]], bool]:
    """Sink runs of the last 7 days that GitHub records on ``host``'s default branch,
    newest first (F-685-2: a dispatch on another branch is never a source), and
    whether the listing reached the start of those 7 days."""

    described = api.json(f"repos/{host}")
    branch = described.get("default_branch") if isinstance(described, dict) else None
    if not isinstance(branch, str) or not branch:
        raise ReuseRefused("GitHub names no default branch for the host")
    listed = _rows(
        api,
        f"repos/{host}/actions/workflows/{workflow.rsplit('/', 1)[1]}/runs"
        f"?status=completed&per_page={receipt_reuse.RUNS_PAGE}",
        "workflow_runs",
    )
    oldest = now - datetime.timedelta(days=receipt_reuse.MAX_SOURCE_AGE_DAYS)
    kept = []
    whole = len(listed) < receipt_reuse.RUNS_PAGE
    for run in listed:
        stamp = receipt_reuse._timestamp(run.get("created_at"))
        if stamp is None:
            continue
        if stamp < oldest:
            whole = True
            continue
        if (
            isinstance(run.get("id"), int)
            and isinstance(run.get("run_attempt"), int)
            and run["id"] != current
            and run.get("event") in EVENTS
            and run.get("path") == workflow
            and run.get("head_branch") == branch
        ):
            kept.append(run)
    kept.sort(key=lambda run: str(run["created_at"]), reverse=True)
    return kept, whole


def _candidates(
    api: Any,
    runs: Sequence[Mapping[str, Any]],
    revision: str,
    slug: str,
    host: str = CORE,
) -> tuple[list[tuple[int, dict[str, Any]]], bool]:
    """Each of ``runs`` with this leg's newest key of ``revision``, in order, and
    whether GitHub listed every such key.

    A re-run of a run's failed legs raises its attempt and leaves the other legs'
    keys under the earlier one, so every attempt is looked up."""

    found: dict[int, dict[str, Any]] = {}
    whole = True
    for attempt in range(1, max((run["run_attempt"] for run in runs), default=0) + 1):
        name = artifact_name(revision, attempt, slug)
        rows = _rows(
            api,
            f"repos/{host}/actions/artifacts?per_page={receipt_reuse.RUNS_PAGE}"
            f"&name={name}",
            "artifacts",
        )
        whole = whole and len(rows) < receipt_reuse.RUNS_PAGE
        for artifact in rows:
            run = artifact.get("workflow_run")
            if artifact.get("name") == name and isinstance(run, dict):
                found[run.get("id", 0)] = artifact
    return [(run["id"], found[run["id"]]) for run in runs if run["id"] in found], whole


def compare(
    key: Mapping[str, Any],
    api: Any,
    current: int,
    slug: str,
    now: datetime.datetime,
    host: str = CORE,
    workflow: str = WORKFLOW,
) -> dict[str, Any]:
    """The comparison with earlier runs, and what it was based on.

    ``would_reuse`` holds, per scanner, the newest run with an equal key and whether
    it found the same. ``runs`` is how many runs were in scope, ``keys_read`` how
    many keys of this revision were read, and ``unread`` why anything in scope was
    not. Reading stops once every scanner has its answer."""

    runs, whole_runs = _sources(api, current, now, host, workflow)
    candidates, whole_keys = _candidates(api, runs, str(key["revision"]), slug, host)
    unread = []
    if not whole_runs:
        unread.append(f"runs older than the newest {receipt_reuse.RUNS_PAGE}")
    if not whole_keys:
        unread.append(f"keys older than the newest {receipt_reuse.RUNS_PAGE}")
    out: dict[str, dict[str, Any]] = {}
    read = 0
    for run_id, artifact in candidates:
        if set(out) == set(key["scanners"]):
            break
        try:
            source = _source_key(api, artifact, host)
        except ReuseRefused as error:
            unread.append(f"the key of run {run_id}: {error}")
            continue
        read += 1
        if any(
            source.get(field) != key[field]
            for field in ("repository", "revision", "runner_image")
        ):
            continue
        for scanner, record in key["scanners"].items():
            before = source["scanners"].get(scanner) or {}
            if scanner in out or before.get("inputs") != record["inputs"]:
                continue
            same = all(
                before.get(field) == record[field]
                for field in ("categories", "findings")
            )
            out[scanner] = {"run_id": run_id, "agrees": same}
    return {
        "rule": RULE,
        "compared": True,
        "runs": len(runs),
        "keys_read": read,
        "unread": unread,
        "would_reuse": out,
    }


def verdict(shadow: Mapping[str, Any], scanner: str) -> str:
    """What the comparison says about ``scanner``, and no more than it checked."""

    if not shadow["compared"]:
        return "recorded, not compared with earlier runs"
    hit = shadow["would_reuse"].get(scanner)
    if hit:
        word = "agrees" if hit["agrees"] else "MISMATCH"
        return f"{word}: run {hit['run_id']} scanned the same revision"
    line = (
        f"no equal scan among the {shadow['keys_read']} key(s) read for this "
        f"revision, from {shadow['runs']} other sink run(s) of the last "
        f"{receipt_reuse.MAX_SOURCE_AGE_DAYS} days"
    )
    if shadow["unread"]:
        line += f"; NOT READ: {'; '.join(shadow['unread'])}"
    return line


def record(
    env: Mapping[str, str],
    core: Path,
    workspace: Path,
    sarif: Path,
    out: Path,
    api: Any,
    now: Callable[[], datetime.datetime],
) -> dict[str, Any]:
    key: dict[str, Any] = build(env, core, workspace, sarif)
    shadow: dict[str, Any] = {
        "rule": RULE,
        "compared": False,
        "reason": "the comparison did not finish",
    }
    out.mkdir(parents=True, exist_ok=True)
    target = out / KEY_FILE

    def write() -> None:
        body = json.dumps({**key, "shadow": shadow}, indent=2, sort_keys=True)
        target.write_text(body, encoding="utf-8")

    # The key is written before anything is compared: tonight's record must not
    # depend on whether an older one can be read.
    write()
    current = int(env.get("GITHUB_RUN_ID", "0") or 0)
    host = env.get("GITHUB_REPOSITORY", "").strip() or CORE
    try:
        file = receipt_reuse.run_workflow(env, host, WORKFLOW.rsplit("/", 1)[1])
        workflow = f".github/workflows/{file}"
        slug = env.get("SCAN_SLUG", "")
        shadow = compare(key, api, current, slug, now(), host, workflow)
    except ReuseRefused as error:
        shadow = {"rule": RULE, "compared": False, "reason": str(error)}
        print(f"sink reuse shadow: key recorded; not compared: {error}")
    write()
    for scanner, record_ in sorted(key["scanners"].items()):
        count = record_["count"]
        line = f"{scanner}: {count} finding(s); {verdict(shadow, scanner)}"
        print(f"sink reuse shadow: {line}")
    return {**key, "shadow": shadow}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("record",))
    parser.parse_args(argv)
    env = dict(os.environ)
    temp = Path(env["RUNNER_TEMP"])
    api = receipt_reuse.Api("https://api.github.com", env.get("GH_TOKEN", ""))
    try:
        record(
            env,
            Path(__file__).resolve().parents[1],
            Path(env["GITHUB_WORKSPACE"]),
            temp / "nightly-sarif",
            temp / "l9-sink-scan-key",
            api,
            lambda: datetime.datetime.now(datetime.timezone.utc),
        )
    except (ReuseRefused, nightly_sink.SinkError, OSError, ValueError) as error:
        # A shadow never costs the night: say why there is no record and go on.
        print(f"sink reuse shadow: not recorded: {error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

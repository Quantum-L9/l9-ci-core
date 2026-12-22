"""What the nightly sink would save by not rescanning an unchanged revision.

A shadow (CI-SELECTIVE-REUSE-01 P2 L-G, docs/nightly-sink-reuse.md): it skips nothing
and changes no verdict. Each sink leg scans in full, then writes one key per
scanner: the scanned revision, the runner image and a digest of the steps that ran
the scanner. When a sink run of the last 7 days on Core's default branch has an
equal key, it also compares what the two scans found. Equal findings on every
night are the evidence a later change needs before it may skip a scan.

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

#: Each scanner's steps in nightly-sink.yml, by id. Their text is the scanner's
#: input: versions, checksums, rule suites and options are all written there. An
#: action pinned to a Core revision is compared by that pin, so a Core pin advance
#: rescans; only CodeQL and bandit run without one.
SCANNERS: dict[str, tuple[str, ...]] = {
    "codeql": ("codeql_scope", "codeql_install", "codeql_analyze"),
    "bandit": ("detect", "bandit"),
    "biome": ("biome_scope", "biome", "biome_check"),
    "semgrep": (
        "runtime",
        "consumer",
        "gov",
        "sdk",
        "language",
        "inventory",
        "plan",
        "semgrep",
        "bundle_run",
        "instances",
        "project_sarif",
    ),
}


def step_blocks(workflow: str) -> dict[str, str]:
    """The sink job's steps that have an id, as their verbatim text."""

    start = workflow.find("\n  sink:\n")
    if start < 0:
        raise ReuseRefused("nightly-sink.yml has no sink job")
    body = workflow[start + 1 :]
    end = re.search(r"^ {2}[A-Za-z_][\w-]*:\s*$", body[len("  sink:\n") :], re.M)
    if end:
        body = body[: len("  sink:\n") + end.start()]
    blocks: dict[str, str] = {}
    for block in re.split(rf"^(?={STEP}\S)", body, flags=re.M)[1:]:
        found = re.search(r"^(?:      - |        )id: (\S+)$", block, re.M)
        if found is None:
            continue
        if found.group(1) in blocks:
            raise ReuseRefused(f"two sink steps have the id {found.group(1)}")
        blocks[found.group(1)] = block
    return blocks


def inputs_digest(blocks: Mapping[str, str], scanner: str) -> str:
    """``sha256:`` over the text of every step that runs ``scanner``."""

    missing = [step for step in SCANNERS[scanner] if step not in blocks]
    if missing:
        raise ReuseRefused(f"{scanner}: no sink step {', '.join(missing)}")
    text = "\0".join(f"{step}\0{blocks[step]}" for step in SCANNERS[scanner])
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


def _source_key(api: Any, run: Mapping[str, Any], slug: str) -> dict[str, Any]:
    name = f"{ARTIFACT_PREFIX}{run['id']}-{run['run_attempt']}-{slug}"
    listing = api.json(
        f"repos/{CORE}/actions/runs/{run['id']}/artifacts?per_page=100&name={name}"
    )
    items = listing.get("artifacts") if isinstance(listing, dict) else None
    live = [item for item in items or [] if not item.get("expired")]
    if len(live) != 1:
        raise ReuseRefused(f"run {run['id']} has no single artifact {name}")
    try:
        data = api.read(f"repos/{CORE}/actions/artifacts/{live[0]['id']}/zip")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            key = json.loads(archive.read(KEY_FILE))
    except (KeyError, ValueError, zipfile.BadZipFile) as error:
        raise ReuseRefused(f"artifact {name} is unreadable: {error}") from error
    if not isinstance(key, dict) or key.get("schema") != SCHEMA:
        raise ReuseRefused(f"artifact {name} is not a {SCHEMA} key")
    return key


def _sources(api: Any, current: int, now: datetime.datetime) -> list[dict[str, Any]]:
    """Sink runs of the last 7 days that GitHub records on Core's default branch,
    newest first (F-685-2: a dispatch on another branch is never a source)."""

    described = api.json(f"repos/{CORE}")
    listing = api.json(
        f"repos/{CORE}/actions/workflows/nightly-sink.yml/runs"
        f"?status=completed&per_page={receipt_reuse.RUNS_PAGE}"
    )
    oldest = now - datetime.timedelta(days=receipt_reuse.MAX_SOURCE_AGE_DAYS)
    kept = []
    for run in listing.get("workflow_runs") or []:
        stamp = receipt_reuse._timestamp(run.get("created_at"))
        if (
            stamp is not None
            and stamp >= oldest
            and run.get("id") != current
            and run.get("event") in EVENTS
            and run.get("path") == WORKFLOW
            and run.get("head_branch") == described.get("default_branch")
        ):
            kept.append(run)
    kept.sort(key=lambda run: str(run["created_at"]), reverse=True)
    return kept[: receipt_reuse.MAX_SOURCES]


def compare(
    key: Mapping[str, Any], api: Any, current: int, slug: str, now: datetime.datetime
) -> dict[str, dict[str, Any]]:
    """Per scanner: the newest run with an equal key, and whether it found the same."""

    out: dict[str, dict[str, Any]] = {}
    for run in _sources(api, current, now):
        try:
            source = _source_key(api, run, slug)
        except ReuseRefused as error:
            print(f"sink reuse shadow: {error}")
            continue
        if any(
            source.get(field) != key[field]
            for field in ("repository", "revision", "runner_image")
        ):
            continue
        for scanner, record in key["scanners"].items():
            before = (source.get("scanners") or {}).get(scanner) or {}
            if scanner in out or before.get("inputs") != record["inputs"]:
                continue
            same = all(
                before.get(field) == record[field]
                for field in ("categories", "findings")
            )
            out[scanner] = {"run_id": run["id"], "agrees": same}
    return out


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
    out.mkdir(parents=True, exist_ok=True)
    target = out / KEY_FILE
    # The key is written before anything is compared: tonight's record must not
    # depend on whether an older one can be read.
    target.write_text(json.dumps(key, indent=2, sort_keys=True), encoding="utf-8")
    current = int(env.get("GITHUB_RUN_ID", "0") or 0)
    shadow = compare(key, api, current, env.get("SCAN_SLUG", ""), now())
    key["shadow"] = {"rule": RULE, "would_reuse": shadow}
    target.write_text(json.dumps(key, indent=2, sort_keys=True), encoding="utf-8")
    for scanner, record_ in sorted(key["scanners"].items()):
        hit = shadow.get(scanner)
        verdict = "no equal scan in the last 7 days"
        if hit:
            word = "agrees" if hit["agrees"] else "MISMATCH"
            verdict = f"{word}: run {hit['run_id']} scanned the same revision"
        print(f"sink reuse shadow: {scanner}: {record_['count']} finding(s); {verdict}")
    return key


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

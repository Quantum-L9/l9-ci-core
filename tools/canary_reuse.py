"""What the promotion canary would save by reusing a pull request's own legs.

A shadow (CI-SELECTIVE-REUSE-01 P2 L-E, docs/canary-reuse.md): every leg still
runs, and the verdict neither waits for this nor reads it. After the verdict, one
job records each leg's key and result. For each leg it then looks for an earlier
canary run of the **same pull request** whose leg had an equal key and passed, and
says whether this leg ended the same.

Only the same pull request: a pull request runs its own copy of the canary, so a
leg of another one is never a trusted source (docs/receipt-reuse.md, 2026-12-18).
Its own earlier leg gives it no power it does not already have over this one. A
merge group never reuses (AGENTS.md §77).

GitHub reads, the age bound and Core's executed inputs are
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
import urllib.parse
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import receipt_reuse  # noqa: E402
from receipt_reuse import ReuseRefused  # noqa: E402

SCHEMA = "l9.canary-reuse-key/v1"
RULE = "canary_same_pull_request"
KEY_FILE = "l9-canary-reuse-key.json"
ARTIFACT_PREFIX = "l9-canary-reuse-key-"
WORKFLOW = ".github/workflows/promotion-canary.yml"
CORE = "Quantum-L9/l9-ci-core"
#: A named Core file counts as read; a document named in a comment does not.
CODE = re.compile(r"/[^/]+\.(?:py|sh|mjs|json|ya?ml|toml)$")
#: What a leg's record must say, beside its key, for two legs to agree.
OUTCOME = ("status", "job_status", "independent_checks", "blocking_finding_ids")


def canary_inputs_digest(core: Path, revision: str) -> str:
    """Core's executed inputs for a canary leg at ``revision``.

    A nightly leg's inputs (``receipt_reuse.core_inputs_digest``) and what only a
    canary leg reads: the canary workflow, whose text holds every step and every
    pinned action revision, each Core file that text names, and every top-level
    tool, since org-ci's steps fetch Core and call them by name."""

    text = receipt_reuse._git_text(core, "show", f"{revision}:{WORKFLOW}")
    listing = receipt_reuse._git_text(core, "ls-tree", "-r", "-z", revision)
    if not text or not listing:
        raise ReuseRefused(f"the canary at {revision} could not be read")
    extra = []
    for line in filter(None, listing.split("\0")):
        head, _tab, path = line.partition("\t")
        named = (
            path == WORKFLOW
            or re.match(r"tools/[^/]+$", path) is not None
            or (CODE.search(path) is not None and path in text)
        )
        if named and not receipt_reuse.executed_by_a_leg(path):
            extra.append(f"{path}\0{head}\n")
    shared = receipt_reuse.core_inputs_digest(core, revision)
    body = shared + "\n" + "".join(sorted(extra))
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def leg_records(records: Path) -> dict[str, dict[str, Any]]:
    """This run's leg records by file stem (``<side>-<slug>``)."""

    found = {}
    for path in sorted(records.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(record, dict) and record.get("repository"):
            found[path.stem] = record
    return found


def build(env: Mapping[str, str], core: Path, records: Path, api: Any) -> Any:
    """The key document: one key and one outcome per leg of this run."""

    revision = receipt_reuse._git(core, "rev-parse", "--verify", "--quiet", "HEAD")
    pull = env.get("CANARY_PULL_REQUEST", "").strip()
    if env.get("GITHUB_EVENT_NAME", "").strip() != "pull_request" or not pull:
        raise ReuseRefused("only a pull request's canary is compared")
    if not revision:
        raise ReuseRefused("the canary's own revision is unreadable")
    inputs = canary_inputs_digest(core, revision)
    owner, ref = receipt_reuse.NIGHTLY_FLOATING_REFS[0]
    head = api.json(f"repos/{owner}/git/ref/{ref}")["object"]["sha"]
    legs = {}
    for name, record in leg_records(records).items():
        consumer = str(record["repository"])
        legs[name] = {
            "key": {
                "repository": consumer,
                "revision": record.get("revision"),
                "steps": record.get("digest"),
                "runner_image": record.get("runner_image") or None,
                "registry": receipt_reuse._registry_lifecycle(
                    api, core, consumer, head
                ),
                "core_inputs": inputs,
            },
            "outcome": {field: record.get(field) for field in OUTCOME},
        }
    return {"schema": SCHEMA, "pull_request": pull, "legs": legs}


def _source(api: Any, run: Mapping[str, Any], pull: str) -> dict[str, Any]:
    name = f"{ARTIFACT_PREFIX}{run['id']}-{run['run_attempt']}"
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
            document = json.loads(archive.read(KEY_FILE))
    except (KeyError, ValueError, zipfile.BadZipFile) as error:
        raise ReuseRefused(f"artifact {name} is unreadable: {error}") from error
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise ReuseRefused(f"artifact {name} is not a {SCHEMA} key")
    if document.get("pull_request") != pull:
        raise ReuseRefused(f"run {run['id']} belongs to another pull request")
    return document


def _runs(
    api: Any, branch: str, current: int, now: datetime.datetime
) -> list[dict[str, Any]]:
    """Finished canary runs of this branch, not a fork's, of the last 7 days."""

    query = urllib.parse.urlencode(
        {
            "event": "pull_request",
            "branch": branch,
            "status": "completed",
            "per_page": receipt_reuse.RUNS_PAGE,
        }
    )
    listing = api.json(
        f"repos/{CORE}/actions/workflows/promotion-canary.yml/runs?{query}"
    )
    oldest = now - datetime.timedelta(days=receipt_reuse.MAX_SOURCE_AGE_DAYS)
    kept = []
    for run in listing.get("workflow_runs") or []:
        stamp = receipt_reuse._timestamp(run.get("created_at"))
        if (
            stamp is not None
            and stamp >= oldest
            and run.get("id") != current
            and run.get("event") == "pull_request"
            and run.get("path") == WORKFLOW
            and run.get("head_branch") == branch
            and (run.get("head_repository") or {}).get("full_name") == CORE
        ):
            kept.append(run)
    kept.sort(key=lambda run: str(run["created_at"]), reverse=True)
    return kept


def compare(
    document: Mapping[str, Any],
    api: Any,
    branch: str,
    current: int,
    now: datetime.datetime,
) -> dict[str, dict[str, Any]]:
    """Per leg: the newest earlier pass with an equal key, and whether it agrees."""

    out: dict[str, dict[str, Any]] = {}
    read = 0
    for run in _runs(api, branch, current, now):
        if read == receipt_reuse.MAX_SOURCES:
            break
        try:
            source = _source(api, run, str(document["pull_request"]))
        except ReuseRefused as error:
            print(f"canary reuse shadow: {error}")
            continue
        read += 1
        for name, leg in document["legs"].items():
            before = (source.get("legs") or {}).get(name) or {}
            outcome = before.get("outcome") or {}
            passed = (outcome.get("status"), outcome.get("job_status"))
            if (
                name in out
                or None in leg["key"].values()
                or before.get("key") != leg["key"]
                or passed != ("pass", "success")
            ):
                continue
            out[name] = {"run_id": run["id"], "agrees": outcome == leg["outcome"]}
    return out


def record(
    env: Mapping[str, str],
    core: Path,
    records: Path,
    out: Path,
    api: Any,
    now: datetime.datetime,
) -> dict[str, Any]:
    document: dict[str, Any] = build(env, core, records, api)
    out.mkdir(parents=True, exist_ok=True)
    target = out / KEY_FILE
    # Written before anything is compared: this run's record must not depend on
    # whether an older one can be read.
    target.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")
    current = int(env.get("GITHUB_RUN_ID", "0") or 0)
    branch = env.get("GITHUB_HEAD_REF", "").strip()
    shadow = compare(document, api, branch, current, now)
    document["shadow"] = {"rule": RULE, "would_reuse": shadow}
    target.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")
    for name in sorted(document["legs"]):
        hit = shadow.get(name)
        verdict = "no equal passing leg of this pull request"
        if hit:
            word = "agrees" if hit["agrees"] else "MISMATCH"
            verdict = f"{word}: run {hit['run_id']} passed the same leg"
        print(f"canary reuse shadow: {name}: {verdict}")
    print(
        f"canary reuse shadow: {len(shadow)} of {len(document['legs'])} leg(s) would"
        " have been reused"
    )
    return document


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("record",))
    parser.parse_args(argv)
    env = dict(os.environ)
    temp = Path(env["RUNNER_TEMP"])
    try:
        record(
            env,
            Path(__file__).resolve().parents[1],
            temp / "promotion-canary",
            temp / "l9-canary-reuse-key",
            receipt_reuse.Api("https://api.github.com", env.get("GH_TOKEN", "")),
            datetime.datetime.now(datetime.timezone.utc),
        )
    except (ReuseRefused, OSError, ValueError, KeyError, TypeError) as error:
        # A shadow never costs the pull request: say why there is no record.
        print(f"canary reuse shadow: not recorded: {error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

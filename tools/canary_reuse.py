"""What the promotion canary would save by reusing a pull request's own legs.

A shadow (CI-SELECTIVE-REUSE-01 P2 L-E, docs/canary-reuse.md): every leg still
runs. A workflow of its own, ``canary-reuse-shadow.yml``, starts after a canary run
has completed and records each leg's key and result. For each leg it then looks for
an earlier canary run of the **same pull request** whose leg had an equal key and
passed, and says whether this leg ended the same. It is not part of the canary's
run, so nothing here can fail, delay or colour a canary (F-744-1).

It always runs the default branch's copy of this file. A pull request runs its own
copy of the canary, so what a canary run says about itself is only a claim:

* the revision it tested must be a merge GitHub itself made and signed, of that
  run's recorded head into the default branch (:func:`tested_revision`);
* Core's executed inputs are computed here from GitHub's record of that revision,
  for this run and again for every source (F-744-2). A run that edited its canary has
  other inputs than a run that did not, so its legs match nothing but its own kind;
* a source is a key document this workflow wrote on the default branch, never one a
  canary run uploaded.

Another pull request's leg is never a source (docs/receipt-reuse.md, 2026-12-18), and
a merge group reuses only its pull request's run (AGENTS.md §97). GitHub reads, the age bound and Core's
executed inputs are ``tools/receipt_reuse.py``'s; this module adds no authority of
its own and executes nothing it downloads.
"""

from __future__ import annotations

import argparse
import base64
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
#: One leg record per leg, uploaded by the canary run (promotion_canary.py LEG).
RECORD_PREFIX = "promotion-canary-"
WORKFLOW = ".github/workflows/promotion-canary.yml"
SHADOW_WORKFLOW = ".github/workflows/canary-reuse-shadow.yml"
CORE = "Quantum-L9/l9-ci-core"
#: Core references a consumer's own setup reads while a leg runs (F-744-4):
#: Cognitive.Engine.Graphs installs from both.
FLOATING_CORE = {"core_v2": "tags/v2", "core_main": "heads/main"}
#: Pages of 100 artifacts read of one canary run; a run has about 80.
ARTIFACT_PAGES = 5
#: A named Core file counts as read; a document named in a comment does not.
CODE = re.compile(r"/[^/]+\.(?:py|sh|mjs|json|ya?ml|toml)$")
#: What a leg's record must say, beside its key, for two legs to agree.
OUTCOME = ("status", "job_status", "independent_checks", "blocking_finding_ids")


def _object(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReuseRefused(f"{what} is not an object")
    return value


def _objects(value: Any, what: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ReuseRefused(f"{what} is not a list")
    return [_object(item, f"an entry of {what}") for item in value]


def _sha(value: Any, what: str) -> str:
    if not isinstance(value, str) or not receipt_reuse.SHA.match(value):
        raise ReuseRefused(f"{what} is not a full revision")
    return value


def _reason(error: Exception) -> str:
    """One line for the log: a refusal's own words, or the kind of failure."""

    text = str(error)
    if not isinstance(error, ReuseRefused):
        text = f"{type(error).__name__}: {text}"
    return " ".join(text.split())[:300]


# --- Core's executed inputs at a revision --------------------------------------


def canary_inputs_digest(api: Any, revision: str) -> str:
    """Core's executed inputs for a canary leg at ``revision``, as GitHub records it.

    A nightly leg's inputs (the digest ``receipt_reuse`` defines) and what only a
    canary leg reads: the canary workflow, whose text holds every step and every
    pinned action revision, each Core file that text names, and every top-level
    tool, since org-ci's steps fetch Core and call them by name."""

    answer = _object(
        api.json(f"repos/{CORE}/git/trees/{revision}?recursive=1"), "Core's tree"
    )
    if answer.get("truncated") is not False:
        raise ReuseRefused(f"GitHub lists no whole tree for Core {revision}")
    entries = [
        (str(item.get("path")), str(item.get("mode")), str(item.get("sha")))
        for item in _objects(answer.get("tree"), "Core's tree")
        if item.get("type") != "tree"
    ]
    canary = [sha for path, _mode, sha in entries if path == WORKFLOW]
    if len(canary) != 1:
        raise ReuseRefused(f"Core {revision} has no canary workflow")
    blob = _object(api.json(f"repos/{CORE}/git/blobs/{canary[0]}"), "the canary")
    text = base64.b64decode(str(blob.get("content"))).decode("utf-8")
    extra = sorted(
        f"{path}\0{mode}\0{sha}\n"
        for path, mode, sha in entries
        if not receipt_reuse.executed_by_a_leg(path)
        and (
            path == WORKFLOW
            or re.match(r"tools/[^/]+$", path) is not None
            or (CODE.search(path) is not None and path in text)
        )
    )
    body = receipt_reuse._inputs_digest(entries) + "\n" + "".join(extra)
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def tested_revision(api: Any, claimed: Any, head: Any, default: str) -> str:
    """The revision a canary run checked out, or raise.

    GitHub's run record names only the pull request's head, so the merge commit is
    read from the leg records and then proved: GitHub made and signed it (its own
    key; a pushed commit cannot carry it), it merges exactly the run's recorded
    head, and it merges it into a commit of the default branch. A commit that hides
    what the head changed can meet none of the three together. A pull request based
    on another branch is therefore never compared."""

    revision = _sha(claimed, "the tested revision")
    head = _sha(head, "the run's head")
    commit = _object(api.json(f"repos/{CORE}/git/commits/{revision}"), "the commit")
    parents = [
        _sha(parent.get("sha"), "a parent")
        for parent in _objects(commit.get("parents"), "the commit's parents")
    ]
    committer = _object(commit.get("committer"), "the committer")
    signed = _object(commit.get("verification"), "the signature").get("verified")
    if signed is not True or committer.get("email") != "noreply@github.com":
        raise ReuseRefused(f"{revision} is not a merge GitHub made")
    if len(parents) != 2 or parents[1] != head:
        raise ReuseRefused(f"{revision} does not merge the run's head {head}")
    branch = urllib.parse.quote(default, safe="")
    position = _object(
        api.json(f"repos/{CORE}/compare/{parents[0]}...{branch}?per_page=1"),
        "the comparison",
    )
    if position.get("behind_by") != 0 or isinstance(position["behind_by"], bool):
        raise ReuseRefused(f"{revision} merges into a commit {default} does not hold")
    return revision


# --- this run's key document ---------------------------------------------------


def _run_artifacts(api: Any, run_id: int) -> list[dict[str, Any]]:
    """Every live artifact of one run, newest first."""

    found: list[dict[str, Any]] = []
    for page in range(1, ARTIFACT_PAGES + 1):
        listing = _object(
            api.json(
                f"repos/{CORE}/actions/runs/{run_id}/artifacts"
                f"?per_page={receipt_reuse.RUNS_PAGE}&page={page}"
            ),
            "the artifact list",
        )
        items = _objects(listing.get("artifacts"), "the artifact list")
        found += [item for item in items if not item.get("expired")]
        if len(items) < receipt_reuse.RUNS_PAGE:
            break
    return sorted(found, key=lambda item: int(item.get("id") or 0), reverse=True)


def _document(api: Any, artifact: Mapping[str, Any], member: str) -> dict[str, Any]:
    """One JSON object from one artifact, read in memory, or a refusal."""

    data = api.read(f"repos/{CORE}/actions/artifacts/{artifact.get('id')}/zip")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, NotImplementedError) as error:
        raise ReuseRefused(f"{member}'s artifact is not a zip: {error}") from error
    found: dict[str, Any] = receipt_reuse._json_object(
        receipt_reuse._member(archive, member), member
    )
    return found


def leg_records(api: Any, run_id: int) -> dict[str, dict[str, Any]]:
    """A canary run's leg records by leg (``<side>-<slug>``). A re-run leg uploads
    again; the newest record counts. An unreadable record leaves its leg out."""

    found: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for artifact in _run_artifacts(api, run_id):
        name = str(artifact.get("name"))
        leg = name.removeprefix(RECORD_PREFIX)
        if leg == name or leg in seen:
            continue
        seen.add(leg)
        try:
            found[leg] = _document(api, artifact, f"{leg}.json")
        except Exception as error:  # noqa: BLE001 - one bad record, not the run
            print(f"canary reuse shadow: {leg}: no record: {_reason(error)}")
    return found


def _pull_number(run: Mapping[str, Any]) -> int:
    """The one pull request GitHub ties to the run."""

    head = run.get("head_repository")
    if (
        run.get("event") != "pull_request"
        or run.get("path") != WORKFLOW
        or not isinstance(head, dict)
        or head.get("full_name") != CORE
    ):
        raise ReuseRefused("only a pull request's own canary is compared")
    pulls = _objects(run.get("pull_requests"), "the run's pull requests")
    number = pulls[0].get("number") if len(pulls) == 1 else None
    if not isinstance(number, int) or isinstance(number, bool):
        raise ReuseRefused("the run belongs to no single pull request")
    return number


def build(run: Mapping[str, Any], core: Path, api: Any, default: str) -> dict[str, Any]:
    """The key document: one key and one outcome per leg of ``run``."""

    pull = _pull_number(run)
    records = leg_records(api, int(run["id"]))
    if not records:
        raise ReuseRefused("the canary ran no leg")
    claimed = {str(record.get("core_revision")) for record in records.values()}
    if len(claimed) != 1:
        raise ReuseRefused("the legs name different Core revisions")
    revision = tested_revision(api, claimed.pop(), run.get("head_sha"), default)
    shared = {"core_inputs": canary_inputs_digest(api, revision)}
    for field, ref in FLOATING_CORE.items():
        answer = _object(api.json(f"repos/{CORE}/git/ref/{ref}"), ref)
        shared[field] = _sha(_object(answer.get("object"), ref).get("sha"), ref)
    owner, ref = receipt_reuse.NIGHTLY_FLOATING_REFS[0]
    answer = _object(api.json(f"repos/{owner}/git/ref/{ref}"), ref)
    registry = _sha(_object(answer.get("object"), ref).get("sha"), ref)
    lifecycles: dict[str, str] = {}
    legs = {}
    for name, record in sorted(records.items()):
        consumer = str(record.get("repository"))
        if not receipt_reuse.REPOSITORY.match(consumer):
            print(f"canary reuse shadow: {name}: its record names no repository")
            continue
        if consumer not in lifecycles:
            lifecycles[consumer] = receipt_reuse._registry_lifecycle(
                api, core, consumer, registry
            )
        legs[name] = {
            "key": {
                "repository": consumer,
                "revision": record.get("revision"),
                "steps": record.get("digest"),
                "runner_image": record.get("runner_image") or None,
                "registry": lifecycles[consumer],
                **shared,
            },
            "outcome": {field: record.get(field) for field in OUTCOME},
        }
    return {
        "schema": SCHEMA,
        "run_id": run["id"],
        "run_attempt": run.get("run_attempt"),
        "pull_request": pull,
        "core_revision": revision,
        "legs": legs,
    }


# --- an earlier run of the same pull request ------------------------------------


def _source(
    api: Any, run: Mapping[str, Any], pull: int, default: str
) -> dict[str, dict[str, Any]]:
    """``run``'s legs from the key document this workflow wrote for it, or raise."""

    name = f"{ARTIFACT_PREFIX}{run.get('id')}-{run.get('run_attempt')}"
    listing = _object(
        api.json(f"repos/{CORE}/actions/artifacts?per_page=100&name={name}"),
        "the artifact list",
    )
    live = []
    for item in _objects(listing.get("artifacts"), "the artifact list"):
        writer = _object(item.get("workflow_run"), "the artifact's run")
        if not item.get("expired") and writer.get("head_branch") == default:
            live.append((int(item.get("id") or 0), item, writer))
    if not live:
        raise ReuseRefused(f"the default branch wrote no {name}")
    _id, artifact, writer = max(live, key=lambda entry: entry[0])
    made_by = _object(
        api.json(f"repos/{CORE}/actions/runs/{writer.get('id')}"), "the writing run"
    )
    if (
        made_by.get("path") != SHADOW_WORKFLOW
        or made_by.get("event") != "workflow_run"
        or made_by.get("head_branch") != default
    ):
        raise ReuseRefused(f"{name} was not written by {SHADOW_WORKFLOW}")
    document = _document(api, artifact, KEY_FILE)
    for field, value in (
        ("schema", SCHEMA),
        ("run_id", run.get("id")),
        ("run_attempt", run.get("run_attempt")),
        ("pull_request", pull),
    ):
        if document.get(field) != value:
            raise ReuseRefused(f"{name}'s {field} is not {value!r}")
    revision = tested_revision(
        api, document.get("core_revision"), run.get("head_sha"), default
    )
    inputs = canary_inputs_digest(api, revision)
    legs = _object(document.get("legs"), f"{name}'s legs")
    for leg, entry in legs.items():
        key = _object(_object(entry, leg).get("key"), f"{leg}'s key")
        _object(entry.get("outcome"), f"{leg}'s outcome")
        if key.get("core_inputs") != inputs:
            raise ReuseRefused(f"{name} claims other Core inputs than {revision} has")
    return legs


def _runs(
    api: Any, run: Mapping[str, Any], now: datetime.datetime
) -> list[dict[str, Any]]:
    """The newest finished canary runs of ``run``'s branch, not a fork's, of the last
    7 days: at most :data:`receipt_reuse.MAX_SOURCES`, readable or not, so the time
    this takes is bounded (F-744-1)."""

    branch = run.get("head_branch")
    query = urllib.parse.urlencode(
        {
            "event": "pull_request",
            "branch": branch,
            "status": "completed",
            "per_page": receipt_reuse.RUNS_PAGE,
        }
    )
    listing = _object(
        api.json(f"repos/{CORE}/actions/workflows/promotion-canary.yml/runs?{query}"),
        "the run list",
    )
    oldest = now - datetime.timedelta(days=receipt_reuse.MAX_SOURCE_AGE_DAYS)
    kept = []
    for earlier in _objects(listing.get("workflow_runs"), "the run list"):
        stamp = receipt_reuse._timestamp(earlier.get("created_at"))
        head = earlier.get("head_repository")
        if (
            stamp is not None
            and stamp >= oldest
            and isinstance(earlier.get("id"), int)
            and earlier["id"] < run["id"]
            and earlier.get("event") == "pull_request"
            and earlier.get("path") == WORKFLOW
            and earlier.get("head_branch") == branch
            and isinstance(head, dict)
            and head.get("full_name") == CORE
        ):
            kept.append(earlier)
    kept.sort(key=lambda earlier: int(earlier["id"]), reverse=True)
    return kept[: receipt_reuse.MAX_SOURCES]


def compare(
    document: Mapping[str, Any],
    run: Mapping[str, Any],
    api: Any,
    default: str,
    now: datetime.datetime,
) -> dict[str, Any]:
    """Per leg: the newest earlier pass with an equal key, and whether it agrees."""

    out: dict[str, dict[str, Any]] = {}
    refused = []
    for earlier in _runs(api, run, now):
        try:
            source = _source(api, earlier, document["pull_request"], default)
        except Exception as error:  # noqa: BLE001 - one bad source, not the rest
            refused.append({"run_id": earlier["id"], "reason": _reason(error)})
            continue
        for name, leg in document["legs"].items():
            before = source.get(name)
            if name in out or before is None or None in leg["key"].values():
                continue
            outcome = before["outcome"]
            passed = (outcome.get("status"), outcome.get("job_status"))
            if before["key"] == leg["key"] and passed == ("pass", "success"):
                agrees = outcome == leg["outcome"]
                out[name] = {"run_id": earlier["id"], "agrees": agrees}
    return {"rule": RULE, "would_reuse": out, "refused": refused}


def record(
    run_id: int, core: Path, out: Path, api: Any, now: datetime.datetime
) -> dict[str, Any]:
    """Write ``run_id``'s key document, then what an earlier run would have saved."""

    run = _object(api.json(f"repos/{CORE}/actions/runs/{run_id}"), "the canary run")
    described = _object(api.json(f"repos/{CORE}"), "the repository")
    default = described.get("default_branch")
    if run.get("id") != run_id or not isinstance(default, str) or not default:
        raise ReuseRefused("the canary run or the default branch is unreadable")
    document = build(run, core, api, default)
    out.mkdir(parents=True, exist_ok=True)
    target = out / KEY_FILE
    # Written before anything is compared: this run's record must not depend on
    # whether an older one can be read.
    target.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")
    shadow = compare(document, run, api, default, now)
    document["shadow"] = shadow
    target.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")
    for item in shadow["refused"]:
        print(f"canary reuse shadow: run {item['run_id']} refused: {item['reason']}")
    for name in sorted(document["legs"]):
        hit = shadow["would_reuse"].get(name)
        verdict = "no equal passing leg of this pull request"
        if hit:
            word = "agrees" if hit["agrees"] else "MISMATCH"
            verdict = f"{word}: run {hit['run_id']} passed the same leg"
        print(f"canary reuse shadow: {name}: {verdict}")
    print(
        f"canary reuse shadow: {len(shadow['would_reuse'])} of "
        f"{len(document['legs'])} leg(s) would have been reused"
    )
    return document


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("record",))
    parser.parse_args(argv)
    env = dict(os.environ)
    try:
        record(
            int(env["CANARY_RUN_ID"]),
            Path(__file__).resolve().parents[1],
            Path(env["RUNNER_TEMP"]) / "l9-canary-reuse-key",
            receipt_reuse.Api("https://api.github.com", env.get("GH_TOKEN", "")),
            datetime.datetime.now(datetime.timezone.utc),
        )
    except Exception as error:  # noqa: BLE001 - a record is all this makes
        print(f"canary reuse shadow: not recorded: {_reason(error)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

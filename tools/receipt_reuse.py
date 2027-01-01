#!/usr/bin/env python3
"""Reuse a pull request's own passing Analyze receipt (RECEIPT-REUSE).

Compute once, publish immutable evidence, let a bounded consumer reuse it
(docs/receipt-reuse.md). When a pull request's Analyze job already verified
the exact tree this job is about to verify, under the same Core revision,
matrix leg and runner image, running repository verification again proves
nothing new: same inputs, same deterministic contract. That repeat happens on
every pull-request re-run whose tree did not change (a body edit, a
re-request), and on every merge group whose base did not move since its pull
request was verified (AGENTS.md §99). A merge group reuses only a run that did
everything the group would do: the same tree, from the same base, at full
scope (:func:`check_scope`). This tool finds that earlier run and proves the match. org-ci then
skips repository verification for this job, says so in the job summary, and
records the source in the receipt artifact.

The reuse key is ``(repository, pull request, tested tree, core_sha, matrix
id, runner image)``. Each element is read independently by this run, never
taken from the earlier run's word alone:

* the tested tree is ``git rev-parse HEAD^{tree}`` here, and the earlier tested
  revision's tree comes from GitHub's git database (``git/commits/<sha>``),
  never from the earlier receipt;
* the earlier run must be this same required workflow (``workflow_id``, read
  from this run), on the ``pull_request`` event, for this pull request, from
  this repository (never a fork), concluded ``success``;
* its receipt artifact (``l9-core-analyze-receipt-<run>-<attempt>-<matrix>``)
  must hold a receipt that ``analyze_receipt.validate`` accepts, whose verdict
  is ``pass`` with repository verification ``pass``, whose raw report files
  match their recorded sha256, and a reuse key (``l9-core-reuse-key.json``,
  written by ``key`` below) that agrees with every element; an earlier run that
  itself reused evidence is never a source, so evidence is never laundered
  through a chain.

Anything unreadable, missing, malformed, expired or different is no reuse, with
the reason: the job then verifies as it always did. Reuse never turns a failure
into a pass and grants no authority; it only stops recomputing a pass the same
inputs already produced. The earlier run executed the same pull request's code
that this run would execute, so it can claim nothing this run could not claim
itself.

Subcommands (stdlib only; run with ``python3 -I``):

``locate``
    Decide reuse for the job checked out in ``GITHUB_WORKSPACE``, with Core's
    receipt validator from ``$RUNNER_TEMP/l9-ci-core-reuse`` (where org-ci
    fetched Core at ``github.workflow_sha``). Writes ``reused``, ``reason``,
    ``source-run-id`` and ``source-receipt-sha256`` to ``GITHUB_OUTPUT`` and
    the decision to ``$RUNNER_TEMP/l9-receipt-reuse.json``. Always exits 0
    once the decision is written: no reuse is a decision, not an error.
``key``
    Write this job's reuse key, ``$RUNNER_TEMP/l9-analyze-receipt/l9-core-reuse-key.json``,
    next to the Analyze receipt so a later run can reuse it. Exits 1 only when nothing
    could be written.

Environment: ``GH_TOKEN`` (``actions: read`` and ``contents: read``; ``locate``
only), ``CORE_SHA`` (``github.workflow_sha``), ``REUSE_MATRIX_ID``,
``GITHUB_WORKSPACE`` (``locate``), ``RECEIPT_WORKSPACE`` and
``RECEIPT_MATRIX_ID`` (``key``, run inside the
receipt step), ``ImageOS``/``ImageVersion`` (the runner
image), and the runner's own ``GITHUB_REPOSITORY``, ``GITHUB_RUN_ID``,
``GITHUB_EVENT_NAME``, ``GITHUB_EVENT_PATH``, ``GITHUB_API_URL``,
``GITHUB_OUTPUT`` and ``RUNNER_TEMP``.

``nightly``
    Decide for one nightly-full-suite leg (AGENTS.md §80): ``RECEIPT_REPOSITORY``,
    ``RECEIPT_REVISION`` and ``RECEIPT_WORKSPACE`` name the consumer leg; the
    decision has the ``locate`` shape and file, with ``rule`` ``nightly_same_tree``.
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
import datetime
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

KEY_SCHEMA = "l9.core-reuse-key/v1"
KEY_FILE = "l9-core-reuse-key.json"
DECISION_SCHEMA = "l9.core-receipt-reuse/v1"
DECISION_FILE = "l9-receipt-reuse.json"
#: Written by run-repository-verification (run.py) in ``RUNNER_TEMP`` only when
#: its test scope started from the decision's ``delta`` (R2). Its presence makes
#: this job's key name that source, so the job is never a source itself.
DELTA_USED_FILE = "l9-receipt-reuse-delta-used.json"
RECEIPT_FILE = "l9-core-analyze-receipt.json"
RECEIPT_ARTIFACT_PREFIX = "l9-core-analyze-receipt-"
#: Events whose job may reuse. A scheduled run verifies a branch head with no
#: pull request to bind to. A push binds only on its default branch, to the one
#: pull request GitHub says it merged (RECEIPT-REUSE push, AGENTS.md §78).
#: A merge group binds to the one pull request its queue ref names
#: (AGENTS.md §99, founder decision 2026-12-26). It takes an exact reuse from
#: an unscoped source on the same base, never an R2 delta.
REUSE_EVENTS = frozenset({"pull_request", "push", "merge_group"})
#: What tools/analyze_receipt.py leaves unknown, all three, when the test phase
#: did not run because the event leaves it to the nightly.
TEST_OBLIGATIONS = ("expected_derived", "collection_complete", "tests_passed")
#: How tools/analyze_receipt.py EXTERNAL_WITHHELD starts: a second gap beside the
#: deferred tests, so such a run is never a source.
EXTERNAL_WITHHELD = "the declared external checkout was withheld"
PUSH_EVENT = "push"
MERGE_GROUP_EVENT = "merge_group"
#: GitHub's merge-queue ref: the target branch, the queued pull request and the
#: revision the group was built on.
QUEUE_REF = re.compile(
    r"^refs/heads/gh-readonly-queue/(?P<base>.+)/pr-(?P<number>[1-9][0-9]*)-"
    r"(?P<sha>[0-9a-f]{40})$"
)
#: The workflow a push's source run must have run: Core's org-ci.yml itself,
#: not the push caller (whose run has another workflow id).
SOURCE_WORKFLOW_PATH = ".github/workflows/org-ci.yml"
#: The only event a source run may have: a pull request's own verification.
SOURCE_EVENT = "pull_request"
SHA = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
CORE_REPOSITORY = "Quantum-L9/l9-ci-core"
#: Bounds on what one decision reads.
RUNS_PAGE = 100
MAX_SOURCES = 5
#: A source run older than this proves nothing here, on any path (AGENTS.md
#: §82). Reuse never lifts an evidence age limit (Quantum-L9/.github
#: ``receipt_catalog.yaml`` ``reuse_rule``), and the organization's default is
#: seven days (``ORG_INVARIANTS.yaml`` ``evidence_freshness``).
MAX_SOURCE_AGE_DAYS = 7
MAX_ARTIFACT_BYTES = 50 * 1024 * 1024
HTTP_TIMEOUT_SECONDS = 30


class ReuseRefused(Exception):
    """One source run cannot be reused; the message is the reason."""


# --- the key -------------------------------------------------------------------


def _git(workspace: Path, *args: str) -> str | None:
    """A fixed git read in ``workspace``; every caller passes literal args."""

    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = completed.stdout.strip()
    return value if completed.returncode == 0 and SHA.match(value) else None


def tested_tree(workspace: Path) -> str | None:
    """The tree of the checked-out revision, or None when git cannot say."""

    return _git(workspace, "rev-parse", "--verify", "--quiet", "HEAD^{tree}")


def runner_image(env: Mapping[str, str]) -> str | None:
    """``<ImageOS>/<ImageVersion>`` of the hosted runner, or None."""

    image_os = env.get("ImageOS", "").strip()
    version = env.get("ImageVersion", "").strip()
    return f"{image_os}/{version}" if image_os and version else None


def _event(env: Mapping[str, str]) -> dict[str, Any]:
    path = env.get("GITHUB_EVENT_PATH", "").strip()
    if not path:
        return {}
    try:
        loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def pull_request_number(
    event_name: str, payload: Mapping[str, Any], repository: str
) -> tuple[int | None, str]:
    """The pull request this job verifies, or ``(None, reason)``.

    A pull request from a fork is never bound: its earlier runs are not this
    repository's."""

    if event_name == "pull_request":
        return _pull_request(payload, repository)
    if event_name == MERGE_GROUP_EVENT:
        return _queued_pull_request(payload)
    if event_name == PUSH_EVENT:
        # Bound from GitHub in decide() (:func:`bind_push`); 0 until then.
        return 0, ""
    return None, f"event {event_name or 'unknown'} is never reused"


def _queued_pull_request(payload: Mapping[str, Any]) -> tuple[int | None, str]:
    """The one pull request a merge group's queue ref names, or ``(None, reason)``.

    The ref must agree with the payload's own target branch and base revision.
    A fork's pull request is refused later: :func:`source_runs` takes only runs
    whose head is in this repository."""

    group = payload.get("merge_group")
    if not isinstance(group, dict):
        return None, "the merge_group payload names no merge group"
    found = QUEUE_REF.match(str(group.get("head_ref") or ""))
    if found is None:
        return None, "the merge group's head_ref is not a merge-queue ref"
    if group.get("base_ref") != f"refs/heads/{found['base']}":
        return None, "the merge group's head_ref and base_ref name two branches"
    if group.get("base_sha") != found["sha"]:
        return None, "the merge group was not built on the revision its ref names"
    return int(found["number"]), ""


def _head_repository(pull: Mapping[str, Any]) -> str | None:
    head = pull.get("head")
    head_repo = head.get("repo") if isinstance(head, dict) else None
    full_name = head_repo.get("full_name") if isinstance(head_repo, dict) else None
    return full_name if isinstance(full_name, str) else None


def _pull_request(
    payload: Mapping[str, Any], repository: str
) -> tuple[int | None, str]:
    pull = payload.get("pull_request")
    if not isinstance(pull, dict):
        return None, "the pull_request payload names no pull request"
    full_name = _head_repository(pull)
    if full_name is None or full_name.lower() != repository.lower():
        return None, "the pull request's head is not in this repository"
    number = pull.get("number")
    if isinstance(number, int) and not isinstance(number, bool) and number > 0:
        return number, ""
    return None, "the pull_request payload has no number"


@dataclass(frozen=True)
class Key:
    """The material coordinates of one verification."""

    repository: str
    pull_request: int
    tree: str
    core_sha: str
    matrix_id: str
    runner_image: str
    #: A push only: Core's tree at ``core_sha``. A push run's workflow_sha is
    #: the pushed commit and its pull request's run had the merge ref, so the
    #: two Core revisions never match; their trees must.
    core_tree: str | None = None
    #: A push only: the merged pull request's head, whose runs are the sources.
    source_head_sha: str | None = None
    #: A pull request or merge group: the revision its test scope diffs from. A
    #: source whose test phase was scoped proves this job only from the same
    #: base (:func:`check_scope`, AGENTS.md §82).
    scope_base: str | None = None
    #: The verified event is a merge group (AGENTS.md §99).
    merge_group: bool = False


def current_key(env: Mapping[str, str], workspace: Path) -> tuple[Key | None, str]:
    """This job's key, or ``(None, reason)`` when an element is unknown."""

    repository = env.get("GITHUB_REPOSITORY", "").strip()
    if not REPOSITORY.match(repository):
        return None, "GITHUB_REPOSITORY is not owner/name"
    event_name = env.get("GITHUB_EVENT_NAME", "").strip()
    if event_name not in REUSE_EVENTS:
        return None, f"event {event_name or 'unknown'} is never reused"
    if event_name == PUSH_EVENT:
        reason = _push_admissible(env)
        if reason:
            return None, reason
    number, reason = pull_request_number(event_name, _event(env), repository)
    if number is None:
        return None, reason
    core_sha = env.get("CORE_SHA", "").strip()
    if not SHA.match(core_sha):
        return None, "CORE_SHA is not a full lowercase revision"
    matrix_id = env.get("REUSE_MATRIX_ID", "").strip()
    if not matrix_id:
        return None, "REUSE_MATRIX_ID is empty"
    image = runner_image(env)
    if image is None:
        return None, "the runner image (ImageOS/ImageVersion) is unknown"
    tree = tested_tree(workspace)
    if tree is None:
        return None, f"the workspace {workspace} has no readable HEAD tree"
    scope_base, _why = scope_base_revision(env, workspace)
    return (
        Key(
            repository,
            number,
            tree,
            core_sha,
            matrix_id,
            image,
            scope_base=scope_base,
            merge_group=event_name == MERGE_GROUP_EVENT,
        ),
        "",
    )


def _push_admissible(env: Mapping[str, str]) -> str:
    """Why this push is never reused, or ``""``.

    Only the push caller's call (``inputs.event: push``) of a push to the
    repository's default branch, verifying the pushed commit itself."""

    if env.get("REUSE_INPUT_EVENT", "").strip() != PUSH_EVENT:
        return "a push reuses only through the push caller (inputs.event push)"
    payload = _event(env)
    repository = payload.get("repository")
    branch = repository.get("default_branch") if isinstance(repository, dict) else None
    if not isinstance(branch, str) or not branch:
        return "the push payload names no default branch"
    if payload.get("ref") != f"refs/heads/{branch}":
        return "a push off the default branch is never reused"
    after = payload.get("after")
    if not isinstance(after, str) or not SHA.match(after):
        return "the push payload names no pushed revision"
    if env.get("GITHUB_SHA", "").strip() != after:
        return "GITHUB_SHA is not the pushed revision"
    return ""


def bind_push(api: Api, key: Key, env: Mapping[str, str]) -> Key:
    """The push's key bound to the one pull request it merged, or raise.

    GitHub's ``commits/{sha}/pulls`` must name exactly one merged pull request
    of this repository whose merge commit is the pushed revision, from a head
    in this repository. Core's tree at ``core_sha`` is read for the comparison
    with the source's Core."""

    sha = env.get("GITHUB_SHA", "").strip()
    pulls = api.json(f"repos/{key.repository}/commits/{sha}/pulls")
    merged = [
        pull
        for pull in (pulls if isinstance(pulls, list) else [])
        if isinstance(pull, dict)
        and pull.get("merged_at")
        and pull.get("merge_commit_sha") == sha
        and str(
            ((pull.get("base") or {}).get("repo") or {}).get("full_name", "")
        ).lower()
        == key.repository.lower()
    ]
    if len(merged) != 1:
        raise ReuseRefused(
            f"the pushed revision merged {len(merged)} pull requests, not one"
        )
    pull = merged[0]
    if str(_head_repository(pull) or "").lower() != key.repository.lower():
        raise ReuseRefused("the merged pull request's head is not in this repository")
    number = pull.get("number")
    head = (pull.get("head") or {}).get("sha")
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise ReuseRefused("the merged pull request has no number")
    if not isinstance(head, str) or not SHA.match(head):
        raise ReuseRefused("the merged pull request has no head revision")
    return dataclasses.replace(
        key,
        pull_request=number,
        core_tree=_commit_tree(api, key.repository, key.core_sha),
        source_head_sha=head,
    )


def _commit_tree(api: Api, repository: str, revision: str) -> str:
    commit = api.json(f"repos/{repository}/git/commits/{revision}")
    tree = commit.get("tree") if isinstance(commit, dict) else None
    sha = tree.get("sha") if isinstance(tree, dict) else None
    if not isinstance(sha, str) or not SHA.match(sha):
        raise ReuseRefused(f"GitHub records no tree for {revision}")
    return sha


def _check_core(api: Api, key: Key, source_core: Any) -> None:
    """A push's source ran the same Core tree; otherwise the same Core sha
    was compared with the other fields."""

    if key.core_tree is None:
        return
    if not isinstance(source_core, str) or not SHA.match(source_core):
        raise ReuseRefused("the source names no full Core revision")
    if _commit_tree(api, key.repository, source_core) != key.core_tree:
        raise ReuseRefused("the source ran another Core tree")


# --- GitHub reads --------------------------------------------------------------


class Api:
    """Bounded, read-only GitHub REST reads with the job token."""

    def __init__(self, base: str, token: str) -> None:
        self.base = base.rstrip("/")
        self.token = token

    def _request(self, url: str) -> urllib.request.Request:
        request = urllib.request.Request(url)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        # Unredirected: the artifact download redirects to storage that must
        # never receive the token.
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        return request

    def read(self, path: str, limit: int = MAX_ARTIFACT_BYTES) -> bytes:
        url = path if path.startswith("https://") else f"{self.base}/{path.lstrip('/')}"
        try:
            with urllib.request.urlopen(  # noqa: S310 - https GitHub API only
                self._request(url), timeout=HTTP_TIMEOUT_SECONDS
            ) as response:
                body: bytes = response.read(limit + 1)
        except (OSError, ValueError) as error:  # URLError is an OSError
            raise ReuseRefused(f"GitHub read failed ({path}): {error}") from error
        if len(body) > limit:
            raise ReuseRefused(f"GitHub answer exceeds {limit} bytes ({path})")
        return body

    def json(self, path: str) -> Any:
        try:
            return json.loads(self.read(path, limit=8 * 1024 * 1024))
        except ValueError as error:
            raise ReuseRefused(f"GitHub answered non-JSON ({path}): {error}") from error


Validator = Callable[[Any], list[str]]


def load_validator(core: Path) -> Validator:
    """``analyze_receipt.validate`` from Core at this workflow's revision."""

    path = core / "tools" / "analyze_receipt.py"
    spec = importlib.util.spec_from_file_location("l9_reuse_analyze_receipt", path)
    if spec is None or spec.loader is None:
        raise ReuseRefused(f"Core's receipt validator is unreadable: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # noqa: BLE001 - any load failure is no reuse
        raise ReuseRefused(
            f"Core's receipt validator failed to load: {error}"
        ) from error
    validate = getattr(module, "validate", None)
    if not callable(validate):
        raise ReuseRefused("Core's receipt module has no validate()")
    return validate


# --- verifying one source run ---------------------------------------------------


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Archive(Protocol):
    """Where a receipt's files are read from: ``KeyError`` when one is absent."""

    def read(self, name: str) -> bytes: ...


def _member(archive: Archive, name: str) -> bytes:
    try:
        return archive.read(name)
    except KeyError:
        raise ReuseRefused(f"the receipt artifact holds no {name}") from None
    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        NotImplementedError,
        RuntimeError,
    ) as error:
        # A bad CRC, a corrupt deflate stream, a truncated member, an
        # unsupported compression, or a member with the encryption flag
        # (zipfile raises RuntimeError: "password required", F-684-1): the
        # artifact cannot be read, so it proves nothing. Refuse rather than
        # raise (prove_base never raises).
        raise ReuseRefused(
            f"{name} in the receipt artifact is unreadable: {error}"
        ) from error


def _json_object(data: bytes, name: str) -> dict[str, Any]:
    try:
        loaded = json.loads(data)
    except ValueError as error:
        raise ReuseRefused(f"{name} is not JSON: {error}") from error
    if not isinstance(loaded, dict):
        raise ReuseRefused(f"{name} is not a JSON object")
    return loaded


def check_receipt(
    receipt: Mapping[str, Any],
    run: Mapping[str, Any],
    key: Key,
    archive: zipfile.ZipFile,
    validate: Validator,
) -> None:
    """Raise :class:`ReuseRefused` unless the receipt proves a full pass."""

    expected = {
        "repository": key.repository,
        "run_id": run.get("id"),
        "run_attempt": run.get("run_attempt"),
        "event": SOURCE_EVENT,
        "matrix_id": key.matrix_id,
    }
    if key.core_tree is None:
        expected["core_sha"] = key.core_sha
    # A pull request and a merge group leave the test phase to the nightly
    # under one Core policy (docs/test-phase-nightly.md), and the source ran
    # this job's Core revision: what it left out, this job leaves out too. A
    # push names Core by tree and keeps the strict bar.
    check_pass(
        receipt, expected, archive, validate, tests_deferred=key.core_tree is None
    )


def _only_tests_deferred(receipt: Mapping[str, Any]) -> bool:
    """Whether the one thing keeping ``receipt`` from ``pass`` is the test phase
    Core left to its nightly by declaration: every obligation about those tests is
    unknown, not failed, and every other obligation is satisfied. A test phase that
    began and was stopped at its ceiling is not that, though its scope record says
    ``nightly`` too."""

    suite = receipt.get("selected_suite")
    if not isinstance(suite, dict) or suite.get("action") != "nightly":
        return False
    rows = receipt.get("obligations")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return False
    # A valid receipt lists every phase it began. A phase left to the nightly by
    # declaration never began, so one that did not pass is a second gap: a `validate`
    # or a test phase stopped at its ceiling (docs/test-phase-nightly.md).
    phases = receipt.get("phases")
    if any(
        not isinstance(phase, dict) or phase.get("status") != "pass"
        for phase in (phases if isinstance(phases, list) else [])
    ):
        return False
    if any(str(row.get("detail")).startswith(EXTERNAL_WITHHELD) for row in rows):
        return False
    status = {row.get("id"): row.get("status") for row in rows}
    tests = {status.pop(name, None) for name in TEST_OBLIGATIONS}
    return (
        len(status) + len(TEST_OBLIGATIONS) == len(rows)
        and tests == {"unknown"}
        and set(status.values()) == {"satisfied"}
    )


def reuse_statement(tests_deferred: bool) -> str:
    """What a reused run proved, in the words the log prints (``REUSED_LINE`` of
    tools/shadow_mismatch.py reads them). Only a run whose tests ran says passed."""

    if tests_deferred:
        return "verified this exact tree without its tests, which the nightly runs"
    return "passed this exact tree"


def check_pass(
    receipt: Mapping[str, Any],
    expected: Mapping[str, Any],
    archive: Archive,
    validate: Validator,
    *,
    tests_deferred: bool = False,
) -> None:
    """Raise unless ``receipt`` is valid, names ``expected`` and records a full
    pass whose raw report files match their recorded digests.

    ``tests_deferred`` also accepts an ``incomplete`` receipt whose only open
    obligations are about the test phase Core left to its nightly."""

    problems = validate(receipt)
    if problems:
        raise ReuseRefused("the receipt is invalid: " + "; ".join(problems[:3]))
    _require_fields(receipt, expected, "receipt")
    verdict = receipt.get("verdict")
    result = verdict.get("result") if isinstance(verdict, dict) else None
    if not isinstance(verdict, dict) or not (
        result == "pass"
        or tests_deferred
        and result == "incomplete"
        and _only_tests_deferred(receipt)
    ):
        raise ReuseRefused("the receipt's verdict is not pass")
    if verdict.get("repository_verification") != "pass":
        raise ReuseRefused("the source run did not run repository verification to pass")
    _check_raw_report(receipt.get("raw_report"), archive)


def _require_fields(
    document: Mapping[str, Any], expected: Mapping[str, Any], what: str
) -> None:
    for field, value in expected.items():
        if document.get(field) != value:
            raise ReuseRefused(
                f"{what} {field} {document.get(field)!r} is not {value!r}"
            )


def _check_raw_report(raw: Any, archive: Archive) -> None:
    """Every raw report file the receipt names matches its recorded sha256."""

    for entry in raw.values() if isinstance(raw, dict) else ():
        if entry is None:
            continue
        name = entry.get("file") if isinstance(entry, dict) else None
        if not isinstance(name, str):
            raise ReuseRefused("a raw report entry names no file")
        if _sha256(_member(archive, name)) != entry.get("sha256"):
            raise ReuseRefused(f"raw report {name} does not match its recorded sha256")


def check_source_key(
    source: Mapping[str, Any], receipt: Mapping[str, Any], key: Key
) -> None:
    """Raise unless the source run's own key names this verification, every
    element but the tree. The tree is bound separately (:func:`load_source`):
    equal is R1's exact reuse, different is R2's delta base."""

    if source.get("schema") != KEY_SCHEMA:
        raise ReuseRefused(f"the reuse key schema is not {KEY_SCHEMA}")
    if source.get("reused_from") is not None:
        raise ReuseRefused(
            "the source run reused evidence itself; it is never a source"
        )
    expected = {
        "repository": key.repository,
        "pull_request": key.pull_request,
        "matrix_id": key.matrix_id,
        "runner_image": key.runner_image,
        "tested_revision": receipt.get("tested_revision"),
    }
    if key.core_tree is None:
        expected["core_sha"] = key.core_sha
    elif source.get("core_sha") != receipt.get("core_sha"):
        raise ReuseRefused("the source's key and receipt name another Core")
    _require_fields(source, expected, "reuse key")


@dataclass(frozen=True)
class Source:
    """One earlier run proven to have passed, and the tree it passed on."""

    run_id: int
    receipt_sha256: str
    revision: str
    tree: str
    #: ``full`` or ``scoped``: what the source's test phase ran (its own
    #: hash-bound ``test-scope.json``), and the base a scoped phase diffed from.
    scope_rule: str = "full"
    scope_base: str | None = None
    #: The receipt is ``incomplete`` only for the test phase left to the nightly.
    tests_deferred: bool = False
    #: The test phase was a bounded catalog (:func:`_ran_bounded`).
    bounded: bool = False


def check_scope(key: Key, source: Source) -> None:
    """Raise unless the source's test phase covers this job's obligation.

    A narrower qualification never satisfies a stronger one (AGENTS.md §82).
    A source that ran the whole suite covers any job. A source whose test
    phase was scoped never covers a push, which is never scoped and owes the
    whole suite, and covers a pull request only when both diff from the same
    scope base. An unknown base on either side is a refusal.

    A merge group (AGENTS.md §99) takes no scoped or bounded source. It, and any
    job reusing a run that left its tests to the nightly, needs the source's
    base to be its own: a consumer's ``validate`` may choose its work from the
    change against that base, so an equal tree alone does not prove equal work."""

    if key.merge_group and (source.scope_rule != "full" or source.bounded):
        raise ReuseRefused(
            "the source narrowed its test phase; it proves no merge group "
            "(AGENTS.md §99)"
        )
    if (key.merge_group or source.tests_deferred) and (
        key.scope_base is None or source.scope_base != key.scope_base
    ):
        raise ReuseRefused(
            "the source verified this tree from another base "
            f"({source.scope_base!r}, not {key.scope_base!r})"
        )
    if source.scope_rule == "full":
        return
    if key.core_tree is not None:
        raise ReuseRefused(
            "the source ran a scoped test phase; it proves no push (AGENTS.md §82)"
        )
    if key.scope_base is None or source.scope_base != key.scope_base:
        raise ReuseRefused(
            "the source's scoped test phase started from another scope base "
            f"({source.scope_base!r}, not {key.scope_base!r})"
        )


def _receipt_archive(
    api: Api, repository: str, run: Mapping[str, Any], matrix_id: str
) -> tuple[zipfile.ZipFile, bytes, dict[str, Any]]:
    """``run``'s receipt artifact for ``matrix_id``: the archive, the receipt's
    bytes and the receipt, or raise."""

    run_id, attempt = run.get("id"), run.get("run_attempt")
    name = f"{RECEIPT_ARTIFACT_PREFIX}{run_id}-{attempt}-{matrix_id}"
    listing = api.json(
        f"repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100"
    )
    artifacts = listing.get("artifacts") if isinstance(listing, dict) else None
    matches = [
        item
        for item in artifacts or []
        if isinstance(item, dict) and item.get("name") == name
    ]
    if len(matches) != 1:
        raise ReuseRefused(f"run {run_id} has no single artifact {name}")
    artifact = matches[0]
    if artifact.get("expired"):
        raise ReuseRefused(f"artifact {name} has expired")
    data = api.read(f"repos/{repository}/actions/artifacts/{artifact.get('id')}/zip")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise ReuseRefused(f"artifact {name} is not a zip: {error}") from error
    receipt_bytes = _member(archive, RECEIPT_FILE)
    return archive, receipt_bytes, _json_object(receipt_bytes, RECEIPT_FILE)


def load_source(
    api: Api, run: Mapping[str, Any], key: Key, validate: Validator
) -> Source:
    """``run``'s proven pass and its tree, or raise.

    Every element of the key but the tree must match. The tree is read from
    GitHub's git database for the receipt's tested revision, never from the
    source's word, and must equal the tree the source's own key names."""

    archive, receipt_bytes, receipt = _receipt_archive(
        api, key.repository, run, key.matrix_id
    )
    check_receipt(receipt, run, key, archive, validate)
    source_key = _json_object(_member(archive, KEY_FILE), KEY_FILE)
    check_source_key(source_key, receipt, key)
    _check_core(api, key, receipt.get("core_sha"))
    revision = receipt.get("tested_revision")
    source_tree = source_key.get("tree")
    if not isinstance(revision, str) or not SHA.match(revision):
        raise ReuseRefused("the receipt's tested revision is not a full revision")
    if not isinstance(source_tree, str) or not SHA.match(source_tree):
        raise ReuseRefused("the reuse key names no full tree")
    # Independent of the source run's word: GitHub's git database says which
    # tree the source receipt's tested revision has.
    commit = api.json(f"repos/{key.repository}/git/commits/{revision}")
    tree = commit.get("tree") if isinstance(commit, dict) else None
    recorded = tree.get("sha") if isinstance(tree, dict) else None
    if recorded != source_tree:
        if source_tree == key.tree:
            raise ReuseRefused(
                f"tested revision {revision} does not have this job's tree"
            )
        raise ReuseRefused(
            f"reuse key tree {source_tree!r} is not the tree GitHub records "
            f"for {revision} ({recorded!r})"
        )
    run_id = run.get("id")
    if not isinstance(run_id, int):
        raise ReuseRefused("the source run has no id")
    source_base = source_key.get("scope_base")
    return Source(
        run_id,
        _sha256(receipt_bytes),
        revision,
        source_tree,
        scope_rule=_scope_rule(archive, receipt),
        scope_base=(
            source_base
            if isinstance(source_base, str) and SHA.match(source_base)
            else None
        ),
        tests_deferred=_only_tests_deferred(receipt),
        bounded=_ran_bounded(archive, receipt),
    )


def verify_source(
    api: Api, run: Mapping[str, Any], key: Key, validate: Validator
) -> str:
    """The source receipt's sha256 when ``run`` proves this exact tree, else
    raise."""

    source = load_source(api, run, key, validate)
    if source.tree != key.tree:
        raise ReuseRefused(f"reuse key tree {source.tree!r} is not {key.tree!r}")
    check_scope(key, source)
    return source.receipt_sha256


def source_runs(
    api: Api, key: Key, workflow_id: int | None, current_run: int
) -> list[dict[str, Any]]:
    """This required workflow's successful pull_request runs for this pull
    request, newest first, at most :data:`MAX_SOURCES`.

    A push (``workflow_id`` None) reads its merged pull request's runs at that
    pull request's head, of the workflow at :data:`SOURCE_WORKFLOW_PATH`."""

    query = f"?event={SOURCE_EVENT}&status=success&per_page={RUNS_PAGE}"
    if workflow_id is None:
        query += f"&head_sha={key.source_head_sha}"
    listing = api.json(f"repos/{key.repository}/actions/runs{query}")
    runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
    found: list[dict[str, Any]] = []
    for run in runs or []:
        if not isinstance(run, dict) or run.get("id") == current_run:
            continue
        head = run.get("head_repository")
        pulls = run.get("pull_requests")
        same_workflow = (
            run.get("path") == SOURCE_WORKFLOW_PATH
            and run.get("head_sha") == key.source_head_sha
            if workflow_id is None
            else run.get("workflow_id") == workflow_id
        )
        if (
            same_workflow
            and run.get("event") == SOURCE_EVENT
            and run.get("conclusion") == "success"
            and isinstance(head, dict)
            and str(head.get("full_name", "")).lower() == key.repository.lower()
            and isinstance(pulls, list)
            and any(
                isinstance(pull, dict) and pull.get("number") == key.pull_request
                for pull in pulls
            )
        ):
            found.append(run)
    found.sort(key=lambda run: str(run.get("created_at", "")), reverse=True)
    return found[:MAX_SOURCES]


def decide(
    env: Mapping[str, str],
    workspace: Path,
    api: Api | None,
    validate_loader: Callable[[], Validator],
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    """The reuse decision for this job; never raises.

    A source run older than :data:`MAX_SOURCE_AGE_DAYS`, or whose creation
    time is unreadable, is refused before its artifact is read: it is neither
    reused nor offered as a delta base."""

    decision: dict[str, Any] = {
        "schema": DECISION_SCHEMA,
        "reused": False,
        "reason": "",
        "key": None,
        "source_run_id": None,
        "source_receipt_sha256": None,
        "refused": [],
        "delta": None,
    }
    key, reason = current_key(env, workspace)
    if key is None:
        decision["reason"] = reason
        return decision
    decision["key"] = key.__dict__
    if api is None:
        decision["reason"] = "no GitHub token for this step"
        return decision
    try:
        current = int(env.get("GITHUB_RUN_ID", "").strip())
        validate = validate_loader()
        workflow_id: int | None = None
        if env.get("GITHUB_EVENT_NAME", "").strip() == PUSH_EVENT:
            key = bind_push(api, key, env)
            decision["key"] = key.__dict__
        else:
            this_run = api.json(f"repos/{key.repository}/actions/runs/{current}")
            found = this_run.get("workflow_id") if isinstance(this_run, dict) else None
            if not isinstance(found, int):
                raise ReuseRefused("this run's workflow_id is unreadable")
            workflow_id = found
        sources = source_runs(api, key, workflow_id, current)
    except (ReuseRefused, ValueError) as error:
        decision["reason"] = str(error)
        return decision
    if not sources:
        decision["reason"] = "no successful earlier run of this pull request"
        return decision
    delta: Source | None = None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    oldest = now - datetime.timedelta(days=MAX_SOURCE_AGE_DAYS)
    for run in sources:
        stamp = _timestamp(run.get("created_at"))
        if stamp is None or stamp < oldest:
            decision["refused"].append(
                {
                    "run_id": run.get("id"),
                    "reason": (
                        f"the source run is not known to be younger than "
                        f"{MAX_SOURCE_AGE_DAYS} days"
                    ),
                }
            )
            continue
        try:
            source = load_source(api, run, key, validate)
        except ReuseRefused as error:
            decision["refused"].append({"run_id": run.get("id"), "reason": str(error)})
            continue
        if source.tree != key.tree:
            # R2: the newest proven pass on another tree is the delta base,
            # but an older run may still prove this exact tree. A merge group
            # is never narrowed, so it is offered no delta, and a run that left
            # its tests to the nightly proved no test for a delta to build on.
            if delta is None and not key.merge_group and not source.tests_deferred:
                delta = source
            decision["refused"].append(
                {
                    "run_id": run.get("id"),
                    "reason": f"reuse key tree {source.tree!r} is not {key.tree!r}",
                }
            )
            continue
        try:
            check_scope(key, source)
        except ReuseRefused as error:
            decision["refused"].append({"run_id": run.get("id"), "reason": str(error)})
            continue
        decision.update(
            {
                "reused": True,
                "reason": f"run {run.get('id')} "
                + reuse_statement(source.tests_deferred),
                "tests_deferred": source.tests_deferred,
                "source_run_id": run.get("id"),
                "source_receipt_sha256": source.receipt_sha256,
            }
        )
        return decision
    decision["reason"] = "no earlier run proves this exact verification"
    if delta is not None:
        decision["delta"] = {
            "source_run_id": delta.run_id,
            "source_receipt_sha256": delta.receipt_sha256,
            "prev_revision": delta.revision,
            "prev_tree": delta.tree,
        }
    return decision


#: The scope base's proof is a merge_group run of this workflow: a protected
#: ref's run, whose code was reviewed (AGENTS.md §79). Record only.
BASE_PROOF_EVENT = "merge_group"
SCOPE_EVENTS = frozenset({"pull_request", "merge_group"})


def scope_base_revision(
    env: Mapping[str, str], workspace: Path
) -> tuple[str | None, str]:
    """The revision this job's test scope diffs from, as run.py ``scope_base``
    computes it, or ``(None, reason)``."""

    event = env.get("GITHUB_EVENT_NAME", "").strip()
    if event not in SCOPE_EVENTS:
        return None, f"event {event or 'unknown'} is never scoped"
    payload = _event(env)
    if event == "merge_group":
        group = payload.get("merge_group")
        sha = group.get("base_sha") if isinstance(group, dict) else None
        if isinstance(sha, str) and SHA.match(sha):
            return sha, ""
        return None, "merge_group.base_sha is not a full revision"
    pull = payload.get("pull_request")
    pull = pull if isinstance(pull, dict) else {}
    base = (
        (pull.get("base") or {}).get("sha")
        if isinstance(pull.get("base"), dict)
        else None
    )
    head = (
        (pull.get("head") or {}).get("sha")
        if isinstance(pull.get("head"), dict)
        else None
    )
    if not isinstance(base, str) or not SHA.match(base):
        return None, "the pull request payload names no full base revision"
    second = _git(workspace, "rev-parse", "--verify", "--quiet", "HEAD^2")
    if head and second == head:
        first = _git(workspace, "rev-parse", "--verify", "--quiet", "HEAD^1")
        if first:
            return first, ""
    return base, ""


def _scope_rule(archive: Archive, receipt: Mapping[str, Any]) -> str:
    """``scoped`` when the proving run tested a selection, else ``full``."""

    record = _scope_record(archive, receipt)
    return "scoped" if record.get("action") in ("scoped", "none") else "full"


def _ran_bounded(archive: Archive, receipt: Mapping[str, Any]) -> bool:
    """Whether the run's test phase was the bounded catalog of an unclear change,
    which leaves the whole suite to the nightly. A run with no test phase at all
    (action ``nightly``) narrowed nothing."""

    record = _scope_record(archive, receipt)
    return record.get("action") != "nightly" and record.get("whole_suite") == "nightly"


def _scope_record(archive: Archive, receipt: Mapping[str, Any]) -> dict[str, Any]:
    """The run's own hash-bound ``test-scope.json``, empty when it has none."""

    raw = receipt.get("raw_report")
    entry = raw.get("test_scope") if isinstance(raw, dict) else None
    name = entry.get("file") if isinstance(entry, dict) else None
    if not isinstance(name, str):
        return {}
    return _json_object(_member(archive, name), name)


def _hop(
    api: Api,
    repository: str,
    matrix_id: str,
    reused: Mapping[str, Any],
    tree: str,
    validate: Validator,
) -> None:
    """The one run a proving run reused must itself prove ``tree`` and reuse
    nothing: evidence is at most one link long."""

    run_id = reused.get("run_id")
    if not isinstance(run_id, int) or isinstance(run_id, bool):
        raise ReuseRefused("the proving run reused a run it does not name")
    run = api.json(f"repos/{repository}/actions/runs/{run_id}")
    if not isinstance(run, dict):
        raise ReuseRefused(f"run {run_id} is unreadable")
    archive, receipt_bytes, receipt = _receipt_archive(api, repository, run, matrix_id)
    if _sha256(receipt_bytes) != reused.get("receipt_sha256"):
        raise ReuseRefused(f"run {run_id}'s receipt is not the one that was reused")
    expected = {
        "repository": repository,
        "run_id": run_id,
        "run_attempt": run.get("run_attempt"),
        "matrix_id": matrix_id,
    }
    check_pass(receipt, expected, archive, validate)
    key = _json_object(_member(archive, KEY_FILE), KEY_FILE)
    if key.get("reused_from") is not None:
        raise ReuseRefused("the reused run reused evidence itself: two hops")
    if key.get("tree") != tree:
        raise ReuseRefused(f"the reused run {run_id} did not verify the base tree")


def _prove_run(
    api: Api,
    run: Mapping[str, Any],
    repository: str,
    matrix_id: str,
    revision: str,
    tree: str,
    validate: Validator,
) -> tuple[str, str]:
    """``(receipt_sha256, rule)`` when ``run`` proves ``revision`` passed."""

    archive, receipt_bytes, receipt = _receipt_archive(api, repository, run, matrix_id)
    expected = {
        "repository": repository,
        "run_id": run.get("id"),
        "run_attempt": run.get("run_attempt"),
        "event": BASE_PROOF_EVENT,
        "matrix_id": matrix_id,
        "tested_revision": revision,
    }
    check_pass(receipt, expected, archive, validate)
    key = _json_object(_member(archive, KEY_FILE), KEY_FILE)
    if key.get("schema") != KEY_SCHEMA:
        raise ReuseRefused(f"the reuse key schema is not {KEY_SCHEMA}")
    if key.get("tree") != tree or key.get("tested_revision") != revision:
        raise ReuseRefused("the proving run's key names another tree or revision")
    reused = key.get("reused_from")
    if reused is None:
        return _sha256(receipt_bytes), _scope_rule(archive, receipt)
    if not isinstance(reused, dict):
        raise ReuseRefused("the proving run's reused_from is not an object")
    if reused.get("rule") == "delta_scope":
        return _sha256(receipt_bytes), "scoped"
    _hop(api, repository, matrix_id, reused, tree, validate)
    return _sha256(receipt_bytes), "reused"


def prove_base(
    env: Mapping[str, str],
    workspace: Path,
    api: Api | None,
    validate_loader: Callable[[], Validator],
) -> dict[str, Any]:
    """Whether this job's scope base is a revision a protected-ref run passed.

    Record only: nothing runs differently. ``proven`` is true only when a
    successful ``merge_group`` run of this workflow at the base revision has a
    passing receipt for this matrix id, on the tree GitHub's git database
    records for that revision. Never raises."""

    proof: dict[str, Any] = {
        "proven": False,
        "revision": None,
        "tree": None,
        "run_id": None,
        "receipt_sha256": None,
        "rule": None,
        "reason": "",
        "refused": [],
    }
    revision, reason = scope_base_revision(env, workspace)
    if revision is None:
        proof["reason"] = reason
        return proof
    proof["revision"] = revision
    repository = env.get("GITHUB_REPOSITORY", "").strip()
    matrix_id = env.get("REUSE_MATRIX_ID", "").strip()
    if not REPOSITORY.match(repository) or not matrix_id:
        proof["reason"] = "the repository or matrix id is unknown"
        return proof
    if api is None:
        proof["reason"] = "no GitHub token for this step"
        return proof
    try:
        tree = _commit_tree(api, repository, revision)
        proof["tree"] = tree
        current = int(env.get("GITHUB_RUN_ID", "").strip())
        this_run = api.json(f"repos/{repository}/actions/runs/{current}")
        workflow_id = (
            this_run.get("workflow_id") if isinstance(this_run, dict) else None
        )
        if not isinstance(workflow_id, int):
            raise ReuseRefused("this run's workflow_id is unreadable")
        listing = api.json(
            f"repos/{repository}/actions/runs?event={BASE_PROOF_EVENT}"
            f"&head_sha={revision}&status=success&per_page={RUNS_PAGE}"
        )
        validate = validate_loader()
    except (ReuseRefused, ValueError) as error:
        proof["reason"] = str(error)
        return proof
    runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
    candidates = [
        run
        for run in runs or []
        if isinstance(run, dict)
        and run.get("workflow_id") == workflow_id
        and run.get("event") == BASE_PROOF_EVENT
        and run.get("conclusion") == "success"
        and run.get("head_sha") == revision
    ]
    candidates.sort(key=lambda run: str(run.get("created_at", "")), reverse=True)
    for run in candidates[:MAX_SOURCES]:
        try:
            digest, rule = _prove_run(
                api, run, repository, matrix_id, revision, tree, validate
            )
        except (ReuseRefused, ValueError) as error:
            proof["refused"].append({"run_id": run.get("id"), "reason": str(error)})
            continue
        proof.update(
            {
                "proven": True,
                "run_id": run.get("id"),
                "receipt_sha256": digest,
                "rule": rule,
                "reason": f"merge_group run {run.get('id')} passed {revision}",
            }
        )
        return proof
    proof["reason"] = (
        f"no merge_group run of this workflow proves {revision}"
        if not proof["refused"]
        else "no merge_group run at the base passes every check"
    )
    return proof


def _write_outputs(env: Mapping[str, str], decision: Mapping[str, Any]) -> None:
    lines = {
        "reused": "true" if decision["reused"] else "false",
        "reason": " ".join(str(decision["reason"]).split()),
        "source-run-id": str(decision["source_run_id"] or ""),
        "source-receipt-sha256": str(decision["source_receipt_sha256"] or ""),
        "statement": (
            reuse_statement(decision.get("tests_deferred") is True)
            if decision["reused"]
            else ""
        ),
        "delta-revision": str((decision.get("delta") or {}).get("prev_revision") or ""),
    }
    target = env.get("GITHUB_OUTPUT", "").strip()
    text = "".join(f"{name}={value}\n" for name, value in lines.items())
    if target:
        with open(target, "a", encoding="utf-8") as stream:
            stream.write(text)
    sys.stdout.write(text)


#: Where org-ci puts things; the tool takes no path from its arguments.
CORE_CHECKOUT = "l9-ci-core-reuse"
RECEIPT_DIR = "l9-analyze-receipt"


def _runner_temp(env: Mapping[str, str]) -> Path | None:
    temp = env.get("RUNNER_TEMP", "").strip()
    return Path(temp) if temp else None


def _workspace(env: Mapping[str, str], name: str) -> Path:
    return Path(env.get(name, "").strip() or ".")


def cmd_locate(env: Mapping[str, str]) -> int:
    """Decide reuse for the job in ``GITHUB_WORKSPACE``, with Core's validator
    from ``$RUNNER_TEMP/l9-ci-core-reuse`` (org-ci fetches it there)."""

    token = env.get("GH_TOKEN", "").strip()
    api_base = env.get("GITHUB_API_URL", "").strip() or "https://api.github.com"
    api = Api(api_base, token) if token else None
    temp = _runner_temp(env)
    core = temp / CORE_CHECKOUT if temp else Path(CORE_CHECKOUT)
    workspace = _workspace(env, "GITHUB_WORKSPACE")
    decision = decide(env, workspace, api, lambda: load_validator(core))
    try:
        decision["base_proof"] = prove_base(
            env, workspace, api, lambda: load_validator(core)
        )
    except Exception as error:  # noqa: BLE001
        # The proof is record only. Whatever reading a proving artifact
        # raises, the reuse decision above is still written (F-684-1).
        decision["base_proof"] = {
            "proven": False,
            "reason": f"the base proof could not be read: {type(error).__name__}",
        }
    if temp is not None:
        (temp / DECISION_FILE).write_text(
            json.dumps(decision, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    _write_outputs(env, decision)
    return 0


def _reused_from(env: Mapping[str, str]) -> dict[str, Any] | None:
    """The source this job reused, from its own decision file; None when it
    verified. An unreadable decision counts as reused: never a source."""

    temp = _runner_temp(env)
    path = temp / DECISION_FILE if temp else None
    if path is None or not path.is_file():
        return None
    try:
        decision = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        decision = None
    if isinstance(decision, dict) and decision.get("reused") is False:
        return _delta_used(temp)
    known = decision if isinstance(decision, dict) else {}
    reused = {
        "run_id": known.get("source_run_id"),
        "receipt_sha256": known.get("source_receipt_sha256"),
    }
    if known.get("rule") == NIGHTLY_RULE:
        reused["rule"] = NIGHTLY_RULE
    return reused


def _delta_used(temp: Path | None) -> dict[str, Any] | None:
    """R2: the source this job's test scope started from, or None.

    A job whose scope used an earlier pass leans on that pass, so it is never
    a source itself, and evidence stays one link long. Only a job that used
    the delta is marked: being offered one changes nothing. An unreadable
    marker counts as used."""

    path = temp / DELTA_USED_FILE if temp else None
    if path is None or not path.is_file():
        return None
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marker = None
    known = marker if isinstance(marker, dict) else {}
    return {
        "run_id": known.get("source_run_id"),
        "receipt_sha256": known.get("source_receipt_sha256"),
        "rule": "delta_scope",
    }


def build_key(env: Mapping[str, str]) -> dict[str, Any]:
    """This job's reuse key document (``l9.core-reuse-key/v1``)."""

    workspace = _workspace(env, "RECEIPT_WORKSPACE")
    # The verified repository: a nightly leg's consumer, not this Core run's
    # own repository (org-ci sets the two equal).
    repository = (
        env.get("RECEIPT_REPOSITORY", "").strip()
        or env.get("GITHUB_REPOSITORY", "").strip()
    )
    event_name = env.get("GITHUB_EVENT_NAME", "").strip()
    number, _reason = pull_request_number(event_name, _event(env), repository)
    core_sha = env.get("CORE_SHA", "").strip()
    matrix_id = (
        env.get("REUSE_MATRIX_ID", "").strip()
        or env.get("RECEIPT_MATRIX_ID", "").strip()
    )
    key = {
        "schema": KEY_SCHEMA,
        "repository": repository,
        "event": event_name,
        # A push names its pull request only in the reuse decision (bind_push).
        "pull_request": number or None,
        "tested_revision": _git(workspace, "rev-parse", "--verify", "--quiet", "HEAD"),
        "tree": tested_tree(workspace),
        "core_sha": core_sha if SHA.match(core_sha) else None,
        "matrix_id": matrix_id or None,
        "runner_image": runner_image(env),
        "reused_from": _reused_from(env),
        # AGENTS.md §82: the base this job's test scope diffed from; None for
        # an event that is never scoped.
        "scope_base": scope_base_revision(env, workspace)[0],
    }
    key.update(_nightly_key_fields(env))
    return key


def _nightly_key_fields(env: Mapping[str, str]) -> dict[str, Any]:
    """NIGHTLY-SKIP-SAFE: a nightly leg's key records its resolved drift (None
    when any input was unknown, so it is never a source), its class and
    whether ``force_full`` ran it. Other jobs' keys are unchanged."""

    temp = _runner_temp(env)
    path = temp / DECISION_FILE if temp else None
    if path is None or not path.is_file():
        return {}
    try:
        decision = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(decision, dict) or decision.get("rule") != NIGHTLY_RULE:
        return {}
    drift = decision.get("drift")
    shadow = decision.get("shadow")
    if not isinstance(shadow, dict):
        shadow = {}
    return {
        "drift": drift if isinstance(drift, dict) else None,
        "leg_class": decision.get("leg_class"),
        "force_full": decision.get("force_full") is True,
        "core_inputs": shadow.get("core_inputs"),
        "drift_inputs": shadow.get("drift_inputs"),
        "shadow_reuse": (
            {
                "run_id": shadow.get("source_run_id"),
                "receipt_sha256": shadow.get("source_receipt_sha256"),
                "rule": NIGHTLY_INPUTS_RULE,
            }
            if shadow.get("would_reuse") is True
            else None
        ),
    }


class _ReceiptDirectory:
    """This job's own receipt directory, read as a source's artifact is read."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self, name: str) -> bytes:
        try:
            return (self.path / name).read_bytes()
        except FileNotFoundError:
            raise KeyError(name) from None


def _full_run_refusal(env: Mapping[str, str], key: Mapping[str, Any]) -> str | None:
    """Why this leg's own receipt is not the pass a source needs, or None.

    The bar is a source's (:func:`check_pass`, a whole test phase), read from the
    receipt the step wrote just before: a leg whose make phases passed while
    selected tests went missing is not a pass."""

    status = env.get("RECEIPT_VERIFY_STATUS", "").strip() or "unavailable"
    if status != "pass":
        return f"verification ended {status}"
    temp = _runner_temp(env)
    if temp is None:
        return "RUNNER_TEMP is not set"
    archive = _ReceiptDirectory(temp / RECEIPT_DIR)
    fields = ("repository", "matrix_id", "tested_revision")
    try:
        receipt = _json_object(_member(archive, RECEIPT_FILE), RECEIPT_FILE)
        check_pass(
            receipt,
            {field: key.get(field) for field in fields},
            archive,
            load_validator(Path(__file__).resolve().parents[1]),
        )
        if _scope_rule(archive, receipt) != "full":
            return "it ran a scoped test phase, not the whole suite"
    except Exception as error:  # noqa: BLE001 - unproven is never "agrees"
        return str(error) or type(error).__name__
    return None


def _report_shadow(env: Mapping[str, str], key: Mapping[str, Any]) -> None:
    """One plain line when the shadow rule would have skipped this leg: whether
    the full run agrees with the pass it would have reused. Not an annotation,
    so the failure output the nightly feedback reads is unchanged."""

    shadow = key.get("shadow_reuse")
    if not isinstance(shadow, dict):
        return
    refusal = _full_run_refusal(env, key)
    verdict, ended = (
        ("agrees", "its receipt is a pass")
        if refusal is None
        else ("MISMATCH", "not a pass: " + " ".join(refusal.split()))
    )
    print(
        f"Receipt reuse shadow: {verdict}: {NIGHTLY_INPUTS_RULE} would have reused "
        f"run {shadow.get('run_id')}; this full run: {ended}"
    )


def cmd_key(env: Mapping[str, str]) -> int:
    """Write the key into ``$RUNNER_TEMP/l9-analyze-receipt``, the receipt's
    own directory, which the receipt writer has just created."""

    temp = _runner_temp(env)
    if temp is None:
        print(
            "::error title=Receipt reuse key::RUNNER_TEMP is not set", file=sys.stderr
        )
        return 1
    key = build_key(env)
    _report_shadow(env, key)
    try:
        (temp / RECEIPT_DIR / KEY_FILE).write_text(
            json.dumps(key, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except OSError as error:
        print(f"::error title=Receipt reuse key::{error}", file=sys.stderr)
        return 1
    return 0


#: Step 2 (AGENTS.md §80): a nightly leg skips verification when a nightly
#: run of the last :data:`NIGHTLY_MAX_AGE_DAYS` days passed the same consumer
#: revision on the same Core tree, matrix leg and runner image. Equal Core
#: trees mean the same workflow file, and with it the same SDK and shadow pins.
NIGHTLY_RULE = "nightly_same_tree"
#: The same leg on the same executed inputs (P2 L-F): recorded, not acted on.
NIGHTLY_INPUTS_RULE = "nightly_same_inputs"
NIGHTLY_WORKFLOW = "nightly-full-suite.yml"
#: What a repository that runs the nightly on itself calls (AGENTS.md §113).
NIGHTLY_CALLED = frozenset({NIGHTLY_WORKFLOW, "self-nightly.yml"})
CALLER_REF = re.compile(
    r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/\.github/workflows/([A-Za-z0-9_.-]+\.ya?ml)@"
)
NIGHTLY_EVENTS = frozenset({"schedule", "workflow_dispatch"})
NIGHTLY_MAX_AGE_DAYS = MAX_SOURCE_AGE_DAYS

# NIGHTLY-SKIP-SAFE (AGENTS.md §81, docs/receipt-reuse.md § Drift): the key above
# does not change when external data does. Three guards close that gap, and
# each fails closed, so the leg runs in full whenever one cannot be proven.
#
# 1. Only a deterministic test or build leg may reuse. A security, advisory or
#    scanner leg never does, and neither does a leg of unknown class.
NIGHTLY_REUSABLE_CLASSES = frozenset({"test", "build"})
NIGHTLY_SECURITY_CLASSES = frozenset(
    {
        "security",
        "advisory",
        "scanner",
        "dependency-audit",
        "codeql",
        "secret-scan",
        "sbom",
    }
)
#: A matrix id naming a scanner is a security leg whatever class it declares.
NIGHTLY_SECURITY_MATRIX = re.compile(
    r"(?:^|[-_.])(?:security|advisory|audit|scan|scanner|codeql|semgrep|"
    r"gitleaks|ggshield|secret|secrets|sbom|osv|trivy|grype|dependency-review)"
    r"(?:$|[-_.])"
)
#: Tools whose result depends on an advisory or rule database that a consumer
#: tree cannot pin. A consumer whose make surface runs one is, for this leg, a
#: security leg: its suite's verdict moves with that database.
NIGHTLY_SCANNER_TOOLS = re.compile(
    r"(?<![A-Za-z0-9_-])(?:pip-audit|safety (?:check|scan)|osv-scanner|gitleaks|ggshield|"
    r"trufflehog|detect-secrets|trivy|grype|syft|cyclonedx-py|cyclonedx-npm|"
    r"codeql|semgrep|snyk|cargo-audit|cargo audit|govulncheck|bundler-audit|"
    r"npm audit|yarn audit|pnpm audit|dependency-check)(?![A-Za-z0-9_-])"
)
#: The consumer files that name what its suite runs (tracked, at the tested
#: revision; nothing in them is executed here).
NIGHTLY_SURFACE_NAMES = frozenset(
    {
        "Makefile",
        "GNUmakefile",
        "makefile",
        ".pre-commit-config.yaml",
        "pyproject.toml",
        "tox.ini",
        "noxfile.py",
        "package.json",
    }
)
NIGHTLY_SURFACE_SUFFIXES = (".mk",)
NIGHTLY_SURFACE_MAX_BYTES = 1024 * 1024
# 2. Drift: the key gains every external input the leg reads, resolved. A
#    floating reference the verification action reads (run.py REGISTRY_URL and
#    REGISTRY_REF: the registry snapshot) is resolved to a commit here.
#    Workflow-declared inputs (``REUSE_DRIFT_INPUTS``) name tool or image
#    digests and advisory database versions. Unknown means no skip.
NIGHTLY_FLOATING_REFS = (("Quantum-L9/.github", "heads/main"),)
DRIFT_NAME = re.compile(r"^(tool|image|advisory-db|ref):[A-Za-z0-9._/@:+-]{1,200}$")
DRIFT_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
DRIFT_VERSION = re.compile(r"^[A-Za-z0-9._:+-]{1,100}$")
#: A consumer dependency manifest at the tree root and the lockfiles any one
#: of which pins its resolution. A manifest without one resolves afresh on
#: every run, so the leg's dependency drift is unknown.
NIGHTLY_LOCKS = {
    "pyproject.toml": ("uv.lock", "poetry.lock", "pdm.lock"),
    # A setup.py or setup.cfg root resolves install_requires afresh (F-689-1).
    "setup.py": ("uv.lock", "poetry.lock", "pdm.lock"),
    "setup.cfg": ("uv.lock", "poetry.lock", "pdm.lock"),
    "Pipfile": ("Pipfile.lock",),
    "package.json": (
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lockb",
    ),
    "Cargo.toml": ("Cargo.lock",),
    "go.mod": ("go.sum",),
    "Gemfile": ("Gemfile.lock",),
    "composer.json": ("composer.lock",),
}
NIGHTLY_REQUIREMENTS = re.compile(r"^requirements[A-Za-z0-9._-]*\.txt$")
# 3. ``force_full`` (workflow_dispatch input) disables every skip for the run.
FORCE_FULL_OFF = frozenset({"", "false"})


def _git_text(workspace: Path, *args: str) -> str | None:
    """A bounded git read in ``workspace`` as text, or None."""

    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=workspace,
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0 or len(completed.stdout) > NIGHTLY_SURFACE_MAX_BYTES:
        return None
    return completed.stdout.decode("utf-8", "replace")


def force_full(env: Mapping[str, str]) -> bool:
    """True unless ``REUSE_FORCE_FULL`` is empty or ``false``: any other value
    asks for a full run, so a malformed one never permits a skip."""

    return env.get("REUSE_FORCE_FULL", "").strip().lower() not in FORCE_FULL_OFF


def leg_class_refusal(env: Mapping[str, str]) -> str | None:
    """Why this leg's class forbids reuse, or None for a test or build leg."""

    leg_class = env.get("REUSE_LEG_CLASS", "").strip().lower()
    matrix_id = env.get("REUSE_MATRIX_ID", "").strip().lower()
    if leg_class in NIGHTLY_SECURITY_CLASSES:
        return f"a {leg_class} leg never skips"
    if matrix_id and NIGHTLY_SECURITY_MATRIX.search(matrix_id):
        return f"matrix leg {matrix_id} is a security leg; it never skips"
    if leg_class not in NIGHTLY_REUSABLE_CLASSES:
        return f"leg class {leg_class or '(none)'} is not test or build"
    return None


#: The only option line a locked requirements file may carry. Every other
#: one (``-r``, ``-c``, ``-e``, an index or find-links option) brings in
#: requirements or sources this file does not pin (F-689-1).
_REQUIREMENTS_SAFE_OPTIONS = frozenset({"--require-hashes"})


def _requirements_locked(text: str) -> bool:
    """Every requirement entry is pinned with ``==`` and carries a hash, and
    no option line reaches outside the file."""

    entries: list[str] = []
    current = ""
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].strip()
        if line.endswith("\\"):
            current += line[:-1] + " "
            continue
        current += line
        if current.strip():
            entries.append(current.strip())
        current = ""
    if current.strip():
        entries.append(current.strip())
    live = [e for e in entries if not e.startswith("#")]
    if any(e.startswith("-") and e not in _REQUIREMENTS_SAFE_OPTIONS for e in live):
        return False
    requirements = [e for e in live if not e.startswith("-")]
    return all("==" in e and "--hash=" in e for e in requirements)


def nightly_drift(
    env: Mapping[str, str], workspace: Path, api: Api | None
) -> tuple[dict[str, Any], list[str]]:
    """The leg's external inputs, resolved, and each one that is unknown.

    Never raises. An unknown input is named in the second value; the caller
    then refuses to skip."""

    unknown: list[str] = []
    inputs: dict[str, str] = {}
    declared = env.get("REUSE_DRIFT_INPUTS", "").strip()
    try:
        parsed = json.loads(declared) if declared else None
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        unknown.append("REUSE_DRIFT_INPUTS is not a JSON object")
        parsed = {}
    for name, value in sorted(parsed.items()):
        kind = DRIFT_NAME.match(name) if isinstance(name, str) else None
        if kind is None or not isinstance(value, str):
            unknown.append(f"drift input {name!r} is not a named kind with a value")
            continue
        valid = {
            "tool": DRIFT_DIGEST,
            "image": DRIFT_DIGEST,
            "ref": SHA,
        }.get(kind.group(1), DRIFT_VERSION)
        if value.strip().lower() in {"", "unknown", "latest"} or not valid.match(value):
            unknown.append(f"drift input {name} is unknown ({value!r})")
            continue
        inputs[name] = value
    for repository, ref in NIGHTLY_FLOATING_REFS:
        name = f"ref:{repository}@refs/{ref}"
        sha = None
        if api is not None:
            try:
                answer = api.json(f"repos/{repository}/git/ref/{ref}")
                obj = answer.get("object") if isinstance(answer, dict) else None
                sha = obj.get("sha") if isinstance(obj, dict) else None
            except (ReuseRefused, ValueError):
                sha = None
        if isinstance(sha, str) and SHA.match(sha):
            inputs[name] = sha
        else:
            unknown.append(f"floating reference {name} did not resolve")
    listing = _git_text(workspace, "ls-tree", "-r", "--name-only", "-z", "HEAD")
    if listing is None:
        unknown.append("the consumer tree could not be listed")
        return {"inputs": inputs}, unknown
    paths = [p for p in listing.split("\0") if p]
    root = {p for p in paths if "/" not in p}
    for manifest, locks in sorted(NIGHTLY_LOCKS.items()):
        if manifest in root and not root.intersection(locks):
            unknown.append(f"{manifest} has no lockfile; dependencies resolve afresh")
    # Every requirements file in the tree, not only the root's: a setup step
    # may install from any of them (F-689-1).
    for name in sorted(
        p for p in paths if NIGHTLY_REQUIREMENTS.match(p.rsplit("/", 1)[-1])
    ):
        text = _git_text(workspace, "show", f"HEAD:{name}")
        if text is None or not _requirements_locked(text):
            unknown.append(f"{name} is not fully pinned with hashes")
    for path in sorted(paths):
        base = path.rsplit("/", 1)[-1]
        if base not in NIGHTLY_SURFACE_NAMES and not base.endswith(
            NIGHTLY_SURFACE_SUFFIXES
        ):
            continue
        text = _git_text(workspace, "show", f"HEAD:{path}")
        if text is None:
            unknown.append(f"{path} could not be read")
            continue
        found = NIGHTLY_SCANNER_TOOLS.search(text)
        if found:
            unknown.append(
                f"{path} runs {found.group(0)}, whose advisory data is not in the key"
            )
    inputs["dependencies"] = "locked"
    return {"inputs": inputs}, unknown


def _timestamp(value: Any) -> datetime.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None


def decide_nightly(
    env: Mapping[str, str],
    workspace: Path,
    api: Api | None,
    validate_loader: Callable[[], Validator],
    now: datetime.datetime | None = None,
    core_checkout: Path | None = None,
) -> dict[str, Any]:
    """Whether this nightly leg may skip verification; never raises.

    The source is a nightly run of this workflow younger than
    :data:`NIGHTLY_MAX_AGE_DAYS` whose leg receipt for this matrix id passed
    repository verification on this exact consumer revision and tree, under a
    Core revision with the same tree, on the same runner image, and reused
    nothing itself. A skipped leg records its source, so it is never a source:
    a full run happens at least every :data:`NIGHTLY_MAX_AGE_DAYS` days."""

    decision: dict[str, Any] = {
        "schema": DECISION_SCHEMA,
        "reused": False,
        "reason": "",
        "rule": NIGHTLY_RULE,
        "key": None,
        "source_run_id": None,
        "source_receipt_sha256": None,
        "refused": [],
        "delta": None,
        # NIGHTLY-SKIP-SAFE: recorded on every nightly decision, and copied
        # into the leg's reuse key beside its receipt (build_key).
        "force_full": force_full(env),
        "leg_class": env.get("REUSE_LEG_CLASS", "").strip().lower() or None,
        "drift": None,
        "drift_unknown": [],
        # P2 L-F: what the executed-inputs rule would have decided (a record).
        "shadow": None,
    }
    # The repository this run belongs to, whose nightly runs hold the receipts:
    # Core, or the one that calls Core's workflow (AGENTS.md §113).
    host = env.get("GITHUB_REPOSITORY", "").strip()
    consumer = env.get("RECEIPT_REPOSITORY", "").strip()
    revision = env.get("RECEIPT_REVISION", "").strip()
    core_sha = env.get("CORE_SHA", "").strip()
    matrix_id = env.get("REUSE_MATRIX_ID", "").strip()
    image = runner_image(env)
    tree = tested_tree(workspace)
    head = _git(workspace, "rev-parse", "--verify", "--quiet", "HEAD")
    if env.get("GITHUB_EVENT_NAME", "").strip() not in NIGHTLY_EVENTS:
        decision["reason"] = "not a nightly run"
        return decision
    for value, why in (
        (
            REPOSITORY.match(host) and REPOSITORY.match(consumer),
            "a repository is not owner/name",
        ),
        (
            SHA.match(revision) and head == revision,
            "the consumer checkout is not the planned revision",
        ),
        (SHA.match(core_sha), "CORE_SHA is not a full lowercase revision"),
        (matrix_id, "REUSE_MATRIX_ID is empty"),
        (image, "the runner image (ImageOS/ImageVersion) is unknown"),
        (tree, "the consumer checkout has no readable tree"),
    ):
        if not value:
            decision["reason"] = why
            return decision
    decision["key"] = {
        "repository": consumer,
        "revision": revision,
        "tree": tree,
        "core_sha": core_sha,
        "matrix_id": matrix_id,
        "runner_image": image,
        "drift": None,
    }
    # Drift is resolved even when this leg cannot skip, so a full run's key
    # carries it and a later run can compare against it.
    drift, unknown = nightly_drift(env, workspace, api)
    decision["drift_unknown"] = unknown
    if not unknown:
        decision["drift"] = drift
        decision["key"]["drift"] = drift
    if decision["force_full"]:
        decision["reason"] = "force_full: every skip is disabled for this run"
        return decision
    refusal = leg_class_refusal(env)
    if refusal:
        decision["reason"] = refusal
        return decision
    if api is None:
        decision["reason"] = "no GitHub token for this step"
        return decision
    if unknown:
        decision["reason"] = "external drift is unknown: " + "; ".join(unknown)
        return decision
    now = now or datetime.datetime.now(datetime.timezone.utc)
    oldest = now - datetime.timedelta(days=NIGHTLY_MAX_AGE_DAYS)
    try:
        current = int(env.get("GITHUB_RUN_ID", "").strip())
        core_tree = _commit_tree(api, CORE_REPOSITORY, core_sha)
        workflow = run_workflow(env, host, NIGHTLY_WORKFLOW)
        described = api.json(f"repos/{host}")
        default_branch = (
            described.get("default_branch") if isinstance(described, dict) else None
        )
        if not isinstance(default_branch, str) or not default_branch:
            raise ReuseRefused("the host's default branch could not be read")
        listing = api.json(
            f"repos/{host}/actions/workflows/{workflow}/runs"
            f"?status=completed&per_page={RUNS_PAGE}"
        )
        validate = validate_loader()
    except (ReuseRefused, ValueError) as error:
        decision["reason"] = str(error)
        return decision
    runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
    candidates = []
    for run in runs or []:
        stamp = _timestamp(run.get("created_at")) if isinstance(run, dict) else None
        if (
            stamp is not None
            and stamp >= oldest
            and run.get("id") != current
            and run.get("event") in NIGHTLY_EVENTS
            and run.get("path") == f".github/workflows/{workflow}"
            # F-685-2: only a run GitHub records on the host's default branch is
            # a source. A workflow_dispatch on any other branch runs the same
            # path and could write a receipt naming main's revision.
            and run.get("head_branch") == default_branch
        ):
            candidates.append(run)
    candidates.sort(key=lambda run: str(run.get("created_at", "")), reverse=True)
    candidates = candidates[:MAX_SOURCES]
    for run in candidates:
        try:
            digest = _nightly_source(
                api, run, host, core_tree, decision["key"], validate
            )
        except (ReuseRefused, ValueError) as error:
            decision["refused"].append({"run_id": run.get("id"), "reason": str(error)})
            continue
        decision.update(
            {
                "reused": True,
                "reason": (
                    f"nightly run {run.get('id')} passed {consumer}@{revision} "
                    "on the same Core tree"
                ),
                "source_run_id": run.get("id"),
                "source_receipt_sha256": digest,
            }
        )
        return decision
    decision["reason"] = (
        f"no nightly run of the last {NIGHTLY_MAX_AGE_DAYS} days proves this leg"
    )
    if core_checkout is not None:
        decision["shadow"] = _shadow_inputs(
            api, core_checkout, host, decision["key"], candidates, validate, workspace
        )
    return decision


# --- the executed inputs (CI-SELECTIVE-REUSE P2 L-F, shadow) --------------------

#: The Core files no nightly leg reads. Everything else in Core's tree is an
#: executed input, a path nobody listed here included. This list is itself in
#: tools/receipt_reuse.py, an input, so changing it changes every digest.
#: tests/tools/test_receipt_reuse.py proves that no module a leg runs imports or
#: names one of the listed Python paths or policy files.
CORE_NOT_EXECUTED = (
    re.compile(r"^(?:docs|tests|reports)/"),
    re.compile(r"^[^/]+\.md$"),
    re.compile(r"^\.github/workflows/(?!nightly-full-suite\.yml$)"),
    re.compile(r"^tools/(?:l9_bindings|l9_release|l9_settings|audit_replay)/"),
    # Core's own operator, scheduler and self-check tools.
    re.compile(
        r"^tools/(?:advance_core_action_pins|audit_core_toolchain|"
        r"check_core_pin_ancestry|check_release_writers|check_toolchain_versions|"
        r"check_workflow_integrity|ci_execution_report|ci_runtime_invariants|"
        r"nightly_shadow|nightly_sink|"
        r"pr_class_promotion|pr_class_readers|pr_class_replay|pr_expense_guard|"
        r"project_required_repositories|promotion_canary|publish_consumer_ci_tag|"
        r"render_sdk_pins|render_tool_ownership|scope_shadow_mismatch|"
        r"shadow_mismatch|signal_law|verify_control_plane)\.(?:py|sh)$"
    ),
    re.compile(r"^\.l9/(?:bindings(?:\.schema)?|binding-defaults|release-plane)\."),
    re.compile(r"^(?:Repo\.mk|sonar-project\.properties|\.github/actionlint\.yaml)$"),
)
REGISTRY_FILE = "semantics/repository_registry.yaml"
VERIFICATION_RUN = ".github/actions/run-repository-verification/run.py"
SUITE_SEARCH_MAX_BYTES = 8 * 1024 * 1024


def executed_by_a_leg(path: str) -> bool:
    return not any(pattern.search(path) for pattern in CORE_NOT_EXECUTED)


def _inputs_digest(entries: Sequence[tuple[str, str, str]]) -> str:
    """``sha256:`` over the sorted ``(path, mode, object id)`` of every input."""

    lines = sorted(f"{p}\0{m}\0{s}\n" for p, m, s in entries if executed_by_a_leg(p))
    if not lines:
        raise ReuseRefused("Core's tree lists no executed input")
    return "sha256:" + _sha256("".join(lines).encode("utf-8"))


def core_inputs_digest(core: Path, revision: str) -> str:
    """The digest of the Core files a nightly leg executes, at ``revision``.

    Read from the git objects of the checkout ``core``, never from its files or
    from a receipt. Two revisions with equal digests run a leg identically,
    whatever else differs between them. Raises :class:`ReuseRefused`."""

    listing = _git_text(core, "ls-tree", "-r", "-z", revision)
    entries = []
    for line in (listing or "").split("\0"):
        head, tab, path = line.partition("\t")
        fields = head.split()
        if tab and len(fields) == 3:
            entries.append((path, fields[0], fields[2]))
    if not entries:
        raise ReuseRefused(f"Core's tree at {revision} could not be listed")
    return _inputs_digest(entries)


def _recorded_inputs_digest(api: Api, core: str, revision: str) -> str:
    """The same digest from GitHub's own record of ``revision`` (F-685-2)."""

    answer = api.json(f"repos/{core}/git/trees/{revision}?recursive=1")
    tree = answer.get("tree") if isinstance(answer, dict) else None
    if not isinstance(tree, list) or answer.get("truncated") is not False:
        raise ReuseRefused(f"GitHub lists no whole tree for Core {revision}")
    entries = []
    for item in tree:
        if not isinstance(item, dict) or item.get("type") == "tree":
            continue
        entries.append((str(item["path"]), str(item["mode"]), str(item["sha"])))
    return _inputs_digest(entries)


def _registry_lifecycle(api: Api, core: Path, consumer: str, revision: str) -> str:
    """What the registry at ``revision`` says of ``consumer``: its lifecycle, or
    ``absent``. It is all a leg takes from that file (run.py ``parse_registry_members``,
    the parser used here too); a registry run.py cannot parse is refused."""

    owner = NIGHTLY_FLOATING_REFS[0][0]
    answer = api.json(f"repos/{owner}/contents/{REGISTRY_FILE}?ref={revision}")
    try:
        text = base64.b64decode(answer["content"]).decode("utf-8")
    except (KeyError, TypeError, ValueError):
        raise ReuseRefused("the repository registry could not be read") from None
    spec = importlib.util.spec_from_file_location(
        "l9_reuse_verification", core / VERIFICATION_RUN
    )
    if spec is None or spec.loader is None:
        raise ReuseRefused("Core's verification action is unreadable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        members = module.parse_registry_members(text)
    except Exception as error:  # noqa: BLE001 - any failure is no reuse
        raise ReuseRefused(f"the registry was not parsed: {error}") from error
    found = [life for name, life in members if name.casefold() == consumer.casefold()]
    return str(found[0]) if found else "absent"


#: Tracked files that cannot make a suite read another repository: prose, and the
#: files under ``.github`` that only GitHub acts on. Every governed consumer names
#: ``Quantum-L9/.github`` in the last ones ("managed by").
NOT_RUN_BY_A_SUITE = re.compile(
    r"\.(?:md|mdx|rst)$|^\.github/(?:CODEOWNERS$|dependabot\.ya?ml$|"
    r"ISSUE_TEMPLATE/|workflows/[^/]+\.ya?ml$)",
    re.IGNORECASE,
)


def _mentions(repository: str) -> re.Pattern[bytes]:
    """Text that can name ``repository`` (``owner/name``), ignoring case: the name
    itself; the bare name after a computed owner (``$(ORG)/.github``,
    ``{org}/.github``, ``org + "/.github"``) unless a directory of the consumer's
    own ``.github`` follows; or the bare name as a value of its own (``REPO=.github``,
    ``".github"``), unless it is joined to a path (``ROOT / ".github"``)."""

    owner, _, name = (re.escape(part) for part in repository.partition("/"))
    end = r"(?![\w-])"
    own = r"(?!/(?:workflows|actions|ISSUE_TEMPLATE|pull_request_template)\b)"
    text = (
        rf"{owner}(?:/|%2f){name}{end}"
        rf"|(?:[)}}>\"']|\$\w+|%s)(?:/|%2f){name}{end}{own}"
        rf"|(?<!/ )(?<!/)[\"']{name}[\"']"
        rf"|[=:]\s*{name}(?![\w./-])"
    )
    return re.compile(text.encode("ascii"), re.IGNORECASE)


def _suite_may_read(workspace: Path, repository: str) -> bool:
    """Whether the consumer's suite may read ``repository``.

    False only when every tracked file that can take part in the suite was
    searched and none mentions it (F-742-3): a Makefile may reach it through any
    script. A search that fails or answers too much, and a submodule, whose files
    are not here, count as yes."""

    listing = _git_text(workspace, "ls-tree", "-r", "-z", "HEAD")
    if listing is None or any(
        line.startswith("160000 ") for line in listing.split("\0")
    ):
        return True
    name = repository.partition("/")[2]
    try:
        found = subprocess.run(
            ["git", "grep", "-a", "-i", "-z", "-F", "-e", name, "HEAD"],
            cwd=workspace,
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    if found.returncode == 1 and not found.stderr:
        return False
    if found.returncode != 0 or len(found.stdout) > SUITE_SEARCH_MAX_BYTES:
        return True
    mention = _mentions(repository)
    for line in found.stdout.split(b"\n"):
        path, _, text = line.partition(b"\0")
        tracked = path.decode("utf-8", "replace").removeprefix("HEAD:")
        if mention.search(text) and not NOT_RUN_BY_A_SUITE.search(tracked):
            return True
    return False


def _narrow_drift(
    api: Api, core: Path, key: Mapping[str, Any], workspace: Path
) -> dict[str, Any]:
    """The leg's drift with the ``.github`` commit replaced by what the leg
    reads there. The commit stays too unless the consumer's suite is shown not to
    read that repository."""

    inputs = dict(key["drift"]["inputs"])
    for repository, ref in NIGHTLY_FLOATING_REFS:
        name = f"ref:{repository}@refs/{ref}"
        lifecycle = _registry_lifecycle(api, core, key["repository"], inputs[name])
        if not _suite_may_read(workspace, repository):
            del inputs[name]
        inputs[f"registry:{key['repository']}"] = lifecycle
    return {"inputs": inputs}


def _reason(error: Exception) -> str:
    """What to record for ``error``: a refusal says why, anything else says what
    kind of failure it was."""

    if isinstance(error, ReuseRefused):
        return str(error)
    return f"{type(error).__name__}: {error}"


def _shadow_inputs(
    api: Api,
    core_checkout: Path,
    host: str,
    key: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    validate: Validator,
    workspace: Path,
) -> dict[str, Any]:
    """What the rule on executed inputs would have decided for a leg the tree
    rule runs in full. A record only: it never skips anything, and whatever goes
    wrong in it (a cut-off GitHub answer raises ``http.client.IncompleteRead``) is
    recorded, so the tree rule's decision is written as it was (F-742-2)."""

    shadow: dict[str, Any] = {
        "rule": NIGHTLY_INPUTS_RULE,
        "would_reuse": False,
        "core_inputs": None,
        "drift_inputs": None,
        "source_run_id": None,
        "source_receipt_sha256": None,
        "refused": [],
    }
    try:
        shadow["core_inputs"] = core_inputs_digest(core_checkout, key["core_sha"])
        shadow["drift_inputs"] = _narrow_drift(api, core_checkout, key, workspace)
    except Exception as error:  # noqa: BLE001 - the decision is already made
        shadow["reason"] = _reason(error)
        return shadow
    for run in candidates:
        try:
            digest = _nightly_source(api, run, host, "", key, validate, shadow)
        except Exception as error:  # noqa: BLE001 - one bad source, not the leg
            shadow["refused"].append(
                {"run_id": run.get("id"), "reason": _reason(error)}
            )
            continue
        shadow.update(
            would_reuse=True,
            source_run_id=run.get("id"),
            source_receipt_sha256=digest,
        )
        break
    return shadow


def run_workflow(env: Mapping[str, str], host: str, core_file: str) -> str:
    """The file of the workflow this run is of: Core's own, or the caller's."""

    if host.lower() == CORE_REPOSITORY.lower():
        return core_file
    ref = env.get("GITHUB_WORKFLOW_REF", "").strip()
    found = CALLER_REF.match(ref)
    if found is None or found.group(1).lower() != host.lower():
        raise ReuseRefused(f"the run's own workflow is unknown ({ref!r})")
    return found.group(2)


def recorded_core(run: Mapping[str, Any], host: str) -> str | None:
    """The Core revision GitHub recorded for one nightly full suite run.

    In Core the workflow ran at the run's own head. Another repository calls it
    (AGENTS.md §113), and GitHub records each called workflow, the nested ones too,
    with its commit (``referenced_workflows``). A run that called no Core nightly, or
    Core at two commits, has none.
    """
    if host.lower() == CORE_REPOSITORY.lower():
        head = run.get("head_sha")
        return head if isinstance(head, str) else None
    prefix = f"{CORE_REPOSITORY}/.github/workflows/".lower()
    called = {
        (path[len(prefix) :].partition("@")[0], str(entry.get("sha")))
        for entry in run.get("referenced_workflows") or []
        if isinstance(entry, dict)
        and (path := str(entry.get("path", "")).lower()).startswith(prefix)
    }
    revisions = {sha for _file, sha in called}
    if len(revisions) != 1 or not {file for file, _sha in called} & NIGHTLY_CALLED:
        return None
    return revisions.pop()


def _nightly_source(
    api: Api,
    run: Mapping[str, Any],
    host: str,
    core_tree: str,
    key: Mapping[str, Any],
    validate: Validator,
    inputs: Mapping[str, Any] | None = None,
) -> str:
    """The leg receipt's sha256 when ``run`` proves this exact leg, else raise.

    ``inputs`` (the shadow rule) compares the executed Core inputs and the
    narrowed drift instead of Core's whole tree and the ``.github`` commit."""

    if not isinstance(key.get("drift"), dict):
        raise ReuseRefused("this leg's external drift is unknown")
    archive, receipt_bytes, receipt = _receipt_archive(
        api, host, run, str(key["matrix_id"])
    )
    expected = {
        "repository": key["repository"],
        "run_id": run.get("id"),
        "run_attempt": run.get("run_attempt"),
        "matrix_id": key["matrix_id"],
        "tested_revision": key["revision"],
    }
    check_pass(receipt, expected, archive, validate)
    source = _json_object(_member(archive, KEY_FILE), KEY_FILE)
    if source.get("schema") != KEY_SCHEMA:
        raise ReuseRefused(f"the reuse key schema is not {KEY_SCHEMA}")
    if source.get("reused_from") is not None:
        raise ReuseRefused(
            "the source leg reused evidence itself; it is never a source"
        )
    _require_fields(
        source,
        {
            "repository": key["repository"],
            "tested_revision": key["revision"],
            "tree": key["tree"],
            "matrix_id": key["matrix_id"],
            "runner_image": key["runner_image"],
            # NIGHTLY-SKIP-SAFE: every external input, resolved, is equal; a
            # source key with no drift (older, or unknown) never matches.
            **(
                {"drift": key["drift"]}
                if inputs is None
                else {"drift_inputs": inputs["drift_inputs"]}
            ),
        },
        "reuse key",
    )
    if _scope_rule(archive, receipt) != "full":
        # AGENTS.md §82: a nightly leg owes the whole suite.
        raise ReuseRefused(
            "the source leg ran a scoped test phase, not the whole suite"
        )
    source_core = receipt.get("core_sha")
    if not isinstance(source_core, str) or not SHA.match(source_core):
        raise ReuseRefused("the source receipt names no full Core revision")
    if source_core != recorded_core(run, host):
        # F-685-2: the Core revision whose tree is compared is the one GitHub
        # recorded for the run, never only the receipt's own word.
        raise ReuseRefused(
            "the source receipt's Core revision is not the run's recorded head"
        )
    if source_core != key["core_sha"]:
        if inputs is not None:
            recorded = _recorded_inputs_digest(api, CORE_REPOSITORY, source_core)
            if recorded != inputs["core_inputs"]:
                raise ReuseRefused(f"Core {source_core} has other executed inputs")
        elif _commit_tree(api, CORE_REPOSITORY, source_core) != core_tree:
            raise ReuseRefused(f"Core {source_core} has another tree")
    return _sha256(receipt_bytes)


def cmd_nightly(env: Mapping[str, str]) -> int:
    """Decide for the nightly leg checked out in ``RECEIPT_WORKSPACE``, with
    Core's validator from ``GITHUB_WORKSPACE`` (this run's own Core)."""

    token = env.get("GH_TOKEN", "").strip()
    api_base = env.get("GITHUB_API_URL", "").strip() or "https://api.github.com"
    api = Api(api_base, token) if token else None
    core = _workspace(env, "GITHUB_WORKSPACE")
    workspace = _workspace(env, "RECEIPT_WORKSPACE")
    decision = decide_nightly(
        env, workspace, api, lambda: load_validator(core), core_checkout=core
    )
    temp = _runner_temp(env)
    if temp is not None:
        (temp / DECISION_FILE).write_text(
            json.dumps(decision, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    _write_outputs(env, decision)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("locate", "key", "nightly"))
    args = parser.parse_args(argv)
    env = dict(os.environ)
    if args.command == "locate":
        return cmd_locate(env)
    if args.command == "nightly":
        return cmd_nightly(env)
    return cmd_key(env)


if __name__ == "__main__":
    raise SystemExit(main())

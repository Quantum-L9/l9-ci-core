#!/usr/bin/env python3
"""Run a consumer repository's canonical execution contract with pinned Core code.

This action is the organization admission point for repository execution and
reads two contract generations from ``.l9/repo-workflow.json``:

``schema_version == 1``
    The existing V1 contract. Parsing, validation, and command execution are
    delegated unchanged to this Core checkout's ``RepositoryWorkflow``. V1 is
    admitted only in ``migration`` enforcement mode.

``schema == "l9.repo-execution/v2"``
    The exact V2 contract (``schema``, ``facade``, ``required_phases``, and
    optionally ``pr_test_budget_seconds``). This Core checkout's
    ``l9_repo.contract`` validates
    the contract, verifies the consumer's generated ``Makefile`` byte-for-byte
    against the Core-owned facade, and checks the ``Repo.mk`` ABI before any
    phase runs. Execution then runs ``make setup -> validate -> check -> test``
    sequentially from the supplied workspace, argv-only, and stops at the first
    failing phase; on a judged event ``validate`` has a 120 s ceiling, and past it
    is stopped and left to the nightly (docs/test-phase-nightly.md). A declared ``pr_test_budget_seconds`` bounds the required
    test phase (``test``; ``test-fast`` on a judged event under make-v2): it
    runs with the budget as its timeout, fails naming the phase, the budget
    and the measured seconds when it overruns, and its measured duration is
    recorded in the step summary either way. Without a budget every phase
    runs exactly as before.

Any document carrying a ``schema`` key is judged as V2 and never falls through
into the V1 parser; anything else that is not ``schema_version == 1`` is an
invalid contract. An unknown generation is never guessed.

Whether a contract must be present is a Core enforcement decision, never a
repository one: the mode is resolved from ``contract-policy.json`` shipped with
this pinned action, keyed by the runner-supplied repository identity, and then
from the live L9 member list (``semantics/repository_registry.yaml`` in
Quantum-L9/.github): a repository the static projection does not list is still
``required`` when the registry's Foundation active scope
(``active_l9_scope.members``, v3.69.0) names it and its lifecycle is
``current``. The
registry can only raise a repository to ``required``, never lower it; a
registry that cannot be read or parsed fails the run as infrastructure (fail
closed). ``migration`` (the default) tolerates an absent contract and admits
V1; ``required`` admits only V2 and fails an absent contract.

A V2 consumer that carries a Core stamp record (``.l9/core-stamp.json``) has
every Core-owned file compared byte-for-byte with this Core checkout. Drift or
a malformed record is a contract failure in both modes, before any phase runs:
the record is the repository's own claim that those files are Core's, so the
claim is held to. A repository without a record is not stamp-checked at all,
so an unstamped fleet repository is unaffected (``AGENTS.md`` §25).

A repository without a contract that holds only compiled website output is
verified as what it is (``docs/generated-site.md``). Its generator's manifest is
the claim and ``tools/generated_site.py`` proves it on the committed tree, in
both modes. A proven one runs ``npm ci --ignore-scripts``, ``npm run check`` and
``npm run build`` and records the status ``generated_site``, never ``pass``: no
test ran, because it holds none. A claim the tree does not support is a
``contract`` failure. One that holds tests is an ordinary repository without a
contract. The claim selects no mode and never stands in for a contract a change
deletes.

Before any contract decision, every tracked text file is checked for an
unresolved merge conflict: git's complete marker block (``<<<<<<<``, an
optional diff3 ``|||||||`` base, ``=======``, ``>>>>>>>``, each at column 0).
One fails the run as a ``contract`` failure in both modes, whether or not the
repository declares a contract. A lone ``=======`` or an indented sample is
not a conflict. The SDK runtime (``.l9/runtime``) is never scanned, and
neither is documentation under the root ``docs/`` (``AGENTS.md`` §67).

On a ``pull_request`` only, the final test phase of a V2 contract can be
scoped (PR-TEST-SCOPE, ``docs/pr-test-scope.md``): for a repository Core's
``.l9/pr-test-scope.json`` has ``on``, ``tools/pr_test_scope.py`` selects the
test files the change can affect and the phase runs with ``PYTEST_ADDOPTS``
naming an argsfile that deselects the rest and turns coverage off, or is
skipped when no test file is affected (``scope: no affected tests``).
``shadow`` only reports what ``on`` would do. An unlisted repository takes the
policy's ``default_mode``. A merge group is never scoped: in an ``on``
repository it runs the facade's whole suite (CI-TEST-SCOPE). Every other event
and any error run the phase exactly as before. Every consumer phase runs with
``PYTHONDONTWRITEBYTECODE=1``.

Every run records typed outputs: ``present``, ``status`` (``pass``,
``generated_site``, ``not_applicable``, or ``fail``), ``contract-mode``, ``contract-version``
(``absent``, ``v1``, ``v2``, or ``invalid``), and ``failure-kind`` (``none``,
``contract``, ``command``, or ``infrastructure``). Contract classification and
every execution decision are made by this immutable Core checkout, never by
consumer-vendored code.
"""

from __future__ import annotations

import base64
import collections
import contextlib
import functools
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, MutableMapping, Sequence
from pathlib import Path
from typing import Any

CORE_ROOT = Path(__file__).resolve().parents[3]
CORE_TOOLS = CORE_ROOT / "tools"
if str(CORE_TOOLS) not in sys.path:
    sys.path.insert(0, str(CORE_TOOLS))

import generated_site  # noqa: E402
from l9_repo.__main__ import RepositoryWorkflow, WorkflowError  # noqa: E402
from l9_repo.contract import (  # noqa: E402
    CONTRACT_PATH,
    FAST_TEST_PHASE,
    PHASES,
    PR_TEST_BUDGET_CEILING_SECONDS,
    ContractError,
    TEST_BUDGET_KEY,
    RepositoryExecution,
    declared_test_budget,
    load_contract,
    validate_v2_contract_data,
)
from l9_repo.inherited_config import materialize, resolve  # noqa: E402
from l9_repo.stamp import classify_stamp  # noqa: E402

POLICY_PATH = Path(__file__).resolve().parent / "contract-policy.json"
POLICY_SCHEMA = "l9.repository-contract-enforcement/v1"
POLICY_KEYS = frozenset({"schema", "default_mode", "required_repositories"})

MIGRATION_MODE = "migration"
REQUIRED_MODE = "required"
MODES = frozenset({MIGRATION_MODE, REQUIRED_MODE})

V1_SCHEMA_VERSION = 1
V2_REQUIRED_PHASES = PHASES
#: Events whose required check judges pull-request test expense (org-ci.yml
#: "Judge pull-request test expense"). On these a make-v2 consumer runs
#: test-fast, the selection that judge proved bounded; every other event runs
#: the whole test phase.
FAST_TEST_EVENTS = frozenset(
    {"pull_request", "pull_request_target", "merge_group", "push"}
)
#: The facade phases that run tests. TEST-NIGHTLY (founder decision
#: 2026-12-21, docs/test-phase-nightly.md): when Core's scope policy says
#: ``test_phase: nightly``, a judged event (FAST_TEST_EVENTS) runs neither of
#: them, for every repository and facade; the nightly full suite runs ``test``.
TEST_PHASES = frozenset({FAST_TEST_PHASE, "test"})
#: Where the test phase of a judged event runs (TEST-NIGHTLY). ``pull_request``,
#: the meaning of a policy without the field, keeps the phases above.
TEST_PHASE_SETTINGS = frozenset({"pull_request", "nightly"})

CONTRACT_ABSENT = "absent"
CONTRACT_V1 = "v1"
CONTRACT_V2 = "v2"
CONTRACT_INVALID = "invalid"

FAILURE_NONE = "none"
FAILURE_CONTRACT = "contract"
FAILURE_COMMAND = "command"
FAILURE_INFRASTRUCTURE = "infrastructure"

_REPOSITORY_NAME = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

# The canonical L9 member list (AGENTS.md §17). Read live, at the registry
# owner's default branch, only for a repository the static projection does
# not already require.
REGISTRY_URL = "https://github.com/Quantum-L9/.github.git"
REGISTRY_REF = "refs/heads/main"
REGISTRY_PATH = "semantics/repository_registry.yaml"
REGISTRY_SCHEMA = "l9.repository-registry/v1"
REGISTRY_ARTIFACT = "l9.repository-registry/global@1"
REGISTRY_LIFECYCLES = frozenset({"current", "superseded", "retired"})
REGISTRY_REQUIRED_LIFECYCLE = "current"
REGISTRY_TIMEOUT_SECONDS = 60
#: Set by this action's snapshot step, never by a consumer: a registry read
#: made BEFORE any consumer code runs, by a step that holds the read token. The
#: verify step (which runs the consumer's make targets) never holds the token.
REGISTRY_SNAPSHOT_ENV = "L9_REGISTRY_SNAPSHOT"
READ_TOKEN_ENV = "L9_GITHUB_READ_TOKEN"
_REGISTRY_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_YAML_SCALAR = re.compile(r"^(\s*)(- )?([A-Za-z_][A-Za-z0-9_]*):(?:\s+(.*?))?\s*$")

# Event context for the consumer's make (row 27). Empty: the consumer runs
# under this run's own GitHub context. ``push``: the consumer runs as a push of
# the commit checked out in the workspace to EVENT_REF_ENV. The promotion
# canary checks out a consumer's main SHA inside a Core pull_request run; the
# runner's GITHUB_* describe the Core PR, and a workflow ``env:`` cannot
# overwrite GITHUB_* (GitHub "Variables" reference). So the context is set
# here, in the process that starts the consumer's commands, before any of them.
EVENT_NAME_ENV = "L9_VERIFICATION_EVENT"
EVENT_REF_ENV = "L9_VERIFICATION_REF"
EVENT_REPOSITORY_ENV = "L9_VERIFICATION_REPOSITORY"
EVENT_PUSH = "push"
# ``schedule``: the nightly full suite (docs/nightly-full-suite.md). The same checked-out
# commit and branch as ``push``, but not a judged event, so a make-v2 consumer
# runs its whole ``test`` phase, never ``test-fast``.
EVENT_SCHEDULE = "schedule"
VERIFICATION_EVENTS = (EVENT_PUSH, EVENT_SCHEDULE)
_BRANCH_REF = re.compile(r"^refs/heads/[A-Za-z0-9._/-]+$")
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
ZERO_SHA = "0" * 40


class PolicyError(RuntimeError):
    """Raised when Core's bundled enforcement policy is not admissible."""


class RegistryError(RuntimeError):
    """Raised when the L9 repository registry cannot be read or parsed."""


def _write_output(name: str, value: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT", "").strip()
    if not output:
        return
    with Path(output).open("a", encoding="utf-8") as stream:
        stream.write(f"{name}={value}\n")


def _record(
    *, present: bool, status: str, mode: str, version: str, failure: str
) -> None:
    _write_output("present", str(present).lower())
    _write_output("status", status)
    _write_output("contract-mode", mode)
    _write_output("contract-version", version)
    _write_output("failure-kind", failure)


def load_policy(path: Path | None = None) -> dict[str, object]:
    """Read and strictly validate Core's bundled enforcement policy."""

    path = POLICY_PATH if path is None else path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PolicyError(f"unreadable enforcement policy {path}: {error}") from error
    if not isinstance(data, dict) or set(data) != POLICY_KEYS:
        raise PolicyError(
            "enforcement policy must be an object with exactly: "
            + ", ".join(sorted(POLICY_KEYS))
        )
    if data["schema"] != POLICY_SCHEMA:
        raise PolicyError(f"enforcement policy schema must be {POLICY_SCHEMA!r}")
    if data["default_mode"] not in MODES:
        raise PolicyError("enforcement policy default_mode is unsupported")
    repositories = data["required_repositories"]
    if not isinstance(repositories, list) or not all(
        isinstance(item, str) and _REPOSITORY_NAME.match(item) for item in repositories
    ):
        raise PolicyError(
            "enforcement policy required_repositories must be owner/name strings"
        )
    folded = [item.casefold() for item in repositories]
    if len(set(folded)) != len(folded):
        raise PolicyError("enforcement policy required_repositories has duplicates")
    return data


def resolve_mode(policy: dict[str, object], repository: str) -> str:
    """Return the enforcement mode Core assigns to ``repository``.

    The identity is the runner-supplied ``github.repository``; nothing the
    repository declares can select or weaken the mode.
    """

    required = policy["required_repositories"]
    assert isinstance(required, list)
    if repository and repository.casefold() in {item.casefold() for item in required}:
        return REQUIRED_MODE
    mode = policy["default_mode"]
    assert isinstance(mode, str)
    return mode


def _scalar(raw: str | None) -> str:
    value = (raw or "").split(" #", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def _parse_registry(
    text: str, *, require_active_scope: bool
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Return ``((owner/name, lifecycle, id), active member ids)``.

    The active member ids are the registry's ``active_l9_scope.members``
    (v3.69.0). When ``require_active_scope`` is set they are validated
    fail-closed against the entries; the enforcement readers set it, the
    plain enumeration readers do not — enumerating lifecycles (the
    dispatch runner, receipt reuse's drift key) is organization-current semantics,
    not active-scope enforcement, and must keep working on any registry
    this reader can parse.

    Standard library only: a strict reader for the registry's block-mapping
    shape, not a YAML parser. It validates the registry identity, then every
    entry under ``repositories:`` must carry an ``id``, a ``class_ref``, a
    known ``lifecycle`` and a GitHub ``coordinate``. Additional entry keys are
    skipped (the registry may grow fields); anything this reader cannot prove
    raises ``RegistryError`` so the caller fails closed.
    """

    top: dict[str, str] = {}
    entries: list[dict[str, str]] = []
    active_members: list[str] = []
    section = ""
    nested = ""
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            match = _YAML_SCALAR.match(line)
            if not match or match.group(2):
                section = "?"
                continue
            section = match.group(3)
            top[section] = _scalar(match.group(4))
            continue
        if section == "active_l9_scope":
            stripped = line.strip()
            if stripped.startswith("- "):
                active_members.append(_scalar(stripped[2:].strip()))
            continue
        if section != "repositories":
            continue
        match = _YAML_SCALAR.match(line)
        if not match:
            if line.startswith("    ") and nested not in {"", "coordinate"}:
                continue  # a value of a skipped additional key
            raise RegistryError(f"registry line {number}: unreadable entry line")
        indent, item, key, value = match.groups()
        width = len(indent)
        if item is not None:
            if width >= 4 and nested not in {"", "coordinate"}:
                continue  # a list inside a skipped additional key
            if width != 2:
                raise RegistryError(f"registry line {number}: misplaced entry")
            entries.append({key: _scalar(value)})
            nested = ""
            continue
        if not entries:
            raise RegistryError(f"registry line {number}: field outside an entry")
        if width == 4:
            nested = key
            entries[-1][key] = _scalar(value)
        elif width == 6 and nested == "coordinate":
            entries[-1][f"coordinate.{key}"] = _scalar(value)
        elif width >= 6:
            continue  # nested content of a skipped additional key
        else:
            raise RegistryError(f"registry line {number}: unexpected indentation")
    if top.get("schema") != REGISTRY_SCHEMA:
        raise RegistryError(f"registry schema must be {REGISTRY_SCHEMA!r}")
    if top.get("artifact_id") != REGISTRY_ARTIFACT or top.get("canonical") != "true":
        raise RegistryError(f"registry must be the canonical {REGISTRY_ARTIFACT}")
    if not entries:
        raise RegistryError("registry lists no repositories")
    members: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in entries:
        entry_id = entry.get("id", "")
        if not entry_id or entry_id in seen:
            raise RegistryError(f"registry entry id {entry_id!r} missing or duplicated")
        seen.add(entry_id)
        if entry.get("coordinate.provider") != "github":
            raise RegistryError(f"{entry_id}: coordinate must name provider github")
        owner = entry.get("coordinate.organization", "")
        name = entry.get("coordinate.repository", "")
        if not (_REGISTRY_NAME.match(owner) and _REGISTRY_NAME.match(name)):
            raise RegistryError(f"{entry_id}: invalid coordinate {owner}/{name}")
        if not entry.get("class_ref"):
            raise RegistryError(f"{entry_id}: every member needs a class_ref")
        lifecycle = entry.get("lifecycle", "")
        if lifecycle not in REGISTRY_LIFECYCLES:
            raise RegistryError(f"{entry_id}: unknown lifecycle {lifecycle!r}")
        members.append((f"{owner}/{name}", lifecycle))
    if require_active_scope:
        if not active_members:
            raise RegistryError(
                "registry names no active_l9_scope.members; the Foundation active "
                "scope (v3.69.0) is required"
            )
        if len(active_members) != len(set(active_members)):
            raise RegistryError("active_l9_scope.members lists an id more than once")
        lifecycle_by_id = {entry["id"]: entry.get("lifecycle", "") for entry in entries}
        for member_id in active_members:
            if member_id not in lifecycle_by_id:
                raise RegistryError(
                    f"active_l9_scope member {member_id!r} is not a registered id"
                )
            if lifecycle_by_id[member_id] != REGISTRY_REQUIRED_LIFECYCLE:
                raise RegistryError(
                    f"active_l9_scope member {member_id!r} is not lifecycle current"
                )
    members_with_ids = [
        (coordinate, lifecycle, entry_id)
        for (coordinate, lifecycle), entry_id in zip(
            members, (e["id"] for e in entries)
        )
    ]
    return members_with_ids, active_members


def parse_registry_members(text: str) -> list[tuple[str, str]]:
    """Return ``(owner/name, lifecycle)`` for every registry entry."""
    members, _active = _parse_registry(text, require_active_scope=False)
    return [(coordinate, lifecycle) for coordinate, lifecycle, _id in members]


def parse_registry_entries(text: str) -> list[tuple[str, str, str]]:
    """Return ``(owner/name, lifecycle, id)`` for every registry entry."""
    members, _active = _parse_registry(text, require_active_scope=False)
    return members


def parse_active_scope_members(text: str) -> list[str]:
    """Return the validated ``active_l9_scope.members`` registry ids."""
    _members, active = _parse_registry(text, require_active_scope=True)
    return active


def github_auth_env(token: str) -> dict[str, str]:
    """Environment that authenticates git to https://github.com/ with ``token``.

    git's GIT_CONFIG_COUNT/KEY/VALUE interface keeps the header off every
    command line. An empty token leaves git anonymous.
    """

    env = {key: value for key, value in os.environ.items() if key != READ_TOKEN_ENV}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not token:
        return env
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    index = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    env[f"GIT_CONFIG_KEY_{index}"] = "http.https://github.com/.extraheader"
    env[f"GIT_CONFIG_VALUE_{index}"] = f"AUTHORIZATION: basic {basic}"
    env["GIT_CONFIG_COUNT"] = str(index + 1)
    return env


def fetch_registry() -> str:
    """Read the registry: the pre-consumer snapshot if one was taken, else live.

    ``Quantum-L9/.github`` is private (2026-11-16), so the live read needs the
    read token, and the step that runs consumer code must not hold it. The
    action's snapshot step therefore reads the registry first and this step
    reads that file. Without a snapshot the live read runs as before.
    """

    snapshot = os.environ.get(REGISTRY_SNAPSHOT_ENV, "").strip()
    if snapshot and Path(snapshot).is_file():
        return Path(snapshot).read_text(encoding="utf-8")
    return fetch_live_registry(os.environ.get(READ_TOKEN_ENV, "").strip())


def fetch_live_registry(token: str = "") -> str:
    """Read the registry from its owner's default branch over Git.

    Runs in a throwaway repository under the runner's temporary directory; no
    consumer file and no consumer-supplied value selects the source.
    """

    auth_env = github_auth_env(token)
    with tempfile.TemporaryDirectory(prefix="l9-registry-") as scratch:

        def git(*args: str) -> subprocess.CompletedProcess[str]:
            try:
                return subprocess.run(
                    ["git", "-C", scratch, *args],
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=REGISTRY_TIMEOUT_SECONDS,
                    env=auth_env,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise RegistryError(f"cannot run git: {error}") from error

        for args in (
            ("init", "-q"),
            ("fetch", "-q", "--depth=1", "--no-tags", REGISTRY_URL, REGISTRY_REF),
        ):
            result = git(*args)
            if result.returncode != 0:
                raise RegistryError(
                    f"cannot read {REGISTRY_URL} {REGISTRY_REF}: "
                    + (result.stderr.strip() or f"git {args[0]} failed")
                )
        shown = git("show", f"FETCH_HEAD:{REGISTRY_PATH}")
        if shown.returncode != 0:
            raise RegistryError(
                f"cannot read {REGISTRY_PATH}: "
                + (shown.stderr.strip() or "git show failed")
            )
        return shown.stdout


def registry_requires(repository: str, text: str) -> bool:
    """True when the active scope names ``repository`` as lifecycle current.

    Registry coordinates are case-sensitive; the verifier's static list is
    matched case-insensitively, and so is this, so a case variant can never
    escape ``required``.
    """

    wanted = repository.casefold()
    active_ids = frozenset(parse_active_scope_members(text))
    return any(
        coordinate.casefold() == wanted and lifecycle == REGISTRY_REQUIRED_LIFECYCLE
        for coordinate, lifecycle, entry_id in parse_registry_entries(text)
        if entry_id in active_ids
    )


def resolve_enforcement(policy: dict[str, object], repository: str) -> str:
    """Static projection first; then the live registry; never lower a mode."""

    mode = resolve_mode(policy, repository)
    if mode == REQUIRED_MODE or not repository:
        return mode
    if registry_requires(repository, fetch_registry()):
        return REQUIRED_MODE
    return mode


def check_stamp(workspace: Path, mode: str) -> None:
    """Fail on a locally modified Core-owned file; warn on one merely behind.

    Integrity blocks in every mode: a stamped file the repository edited or
    removed. Drift is housekeeping and only warns (operator policy 2026-11-20):
    a file still carrying the bytes it was stamped with while Core moved on.
    ``mode`` is reported in the failure only. An unstamped repository is
    skipped.
    """

    record, findings, behind = classify_stamp(workspace)
    if record is None:
        return
    revision = record["core"]["revision"]
    for finding in behind:
        print(f"::warning::Core stamp behind Core (advisory): {finding}")
    if not findings:
        state = "aligned" if not behind else f"{len(behind)} file(s) behind Core"
        print(f"Core stamp: {state} ({record['profile']}; stamped from {revision})")
        report_inherited(workspace)
        return
    for finding in findings:
        print(f"::error::Core stamp modified locally: {finding}")
    raise ContractError(
        f"Core-owned files were modified locally ({mode} mode); re-stamp "
        "with `python3 -m tools.l9_repo --workspace . stamp --profile "
        f"{record['profile']}` from the Core revision org-ci.yml pins: "
        + "; ".join(findings)
    )


def report_inherited(workspace: Path) -> None:
    """State which centrally resolved configuration this run uses.

    Read-only. The digest is computed from this Core checkout's bytes, never
    from a consumer value, so it names the configuration actually resolved.
    """

    resolution = resolve(workspace)
    if resolution is None:
        return
    print(
        f"Core inherited configuration: {len(resolution.files)} file(s) resolved "
        f"from this Core revision; configuration digest "
        f"{resolution.configuration_digest}"
    )
    for relative, digest in resolution.digests.items():
        print(f"  {relative} {digest}")


def materialize_inherited(workspace: Path) -> None:
    """Write the inherited configuration before the repository's phases run.

    The repository does not carry these files; its tools read them from disk.
    ``verify_v2`` has already refused a local copy that differs, so this only
    adds absent files.
    """

    resolution = resolve(workspace)
    if resolution is None:
        return
    written = materialize(workspace, resolution)
    print(
        f"Core inherited configuration: materialized {len(written)} of "
        f"{len(resolution.files)} file(s)"
    )


def classify_contract(data: dict[str, object]) -> str:
    """Return ``"v1"`` or ``"v2"``; any other generation is rejected.

    A document carrying ``schema`` is a V2 claim and is validated as V2 only:
    the V1 contract has no ``schema`` key, so a malformed V2 document can never
    be reinterpreted as V1.
    """

    if "schema" in data:
        validate_v2_contract_data(data)
        return CONTRACT_V2
    version = data.get("schema_version")
    if isinstance(version, int) and not isinstance(version, bool):
        if version == V1_SCHEMA_VERSION:
            return CONTRACT_V1
    raise ContractError(
        "unrecognized repository contract generation: expected "
        f"schema_version == {V1_SCHEMA_VERSION} or an exact "
        "l9.repo-execution/v2 contract"
    )


class EventContextError(RuntimeError):
    """The requested event context cannot be established for the workspace."""


def _rev(workspace: Path, revision: str) -> str:
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(workspace),
            "rev-parse",
            "--verify",
            "--quiet",
            f"{revision}^{{commit}}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    value = completed.stdout.strip()
    return value if completed.returncode == 0 and _FULL_SHA.fullmatch(value) else ""


def apply_event_context(
    workspace: Path, repository: str, environ: MutableMapping[str, str]
) -> str:
    """Set the GitHub context the consumer's commands inherit; return the event.

    Nothing changes when EVENT_NAME_ENV is empty. ``push`` and ``schedule``
    are the events that can be stated honestly for a checked-out commit:
    GITHUB_SHA is the workspace HEAD, GITHUB_REF the declared branch, the
    pull_request-only GITHUB_BASE_REF / GITHUB_HEAD_REF are cleared, and
    GITHUB_EVENT_PATH names a payload written for that commit, not the
    caller's event file. ``schedule`` is the nightly full suite: the payload
    also carries ``"schedule": "nightly"``, and the event is not judged, so a
    make-v2 consumer runs its whole ``test`` phase.
    """

    event = environ.get(EVENT_NAME_ENV, "").strip()
    environ.pop(EVENT_NAME_ENV, None)
    ref = environ.pop(EVENT_REF_ENV, "").strip()
    # The repository the consumer's commands are told they run in. It never
    # reaches enforcement, which callers resolve from the runner's repository.
    stated = environ.pop(EVENT_REPOSITORY_ENV, "").strip()
    if not event:
        if ref or stated:
            raise EventContextError(
                f"{EVENT_REF_ENV} or {EVENT_REPOSITORY_ENV} is set without an event"
            )
        return ""
    if event not in VERIFICATION_EVENTS:
        raise EventContextError(
            f"unsupported verification event {event!r}; only "
            + " or ".join(repr(name) for name in VERIFICATION_EVENTS)
        )
    if not _BRANCH_REF.match(ref) or ".." in ref:
        raise EventContextError(f"{EVENT_REF_ENV} must be refs/heads/<branch>: {ref!r}")
    repository = stated or repository
    if not _REPOSITORY_NAME.match(repository):
        raise EventContextError(
            f"repository identity is not owner/name: {repository!r}"
        )
    head = _rev(workspace, "HEAD")
    if not head:
        raise EventContextError("the workspace HEAD is not a resolvable commit")
    before = _rev(workspace, "HEAD^1") or ZERO_SHA
    payload = {
        "ref": ref,
        "before": before,
        "after": head,
        "repository": {"full_name": repository},
    }
    if event == EVENT_SCHEDULE:
        payload["schedule"] = "nightly"
    handle, path = tempfile.mkstemp(
        prefix=f"l9-{event}-event-",
        suffix=".json",
        dir=environ.get("RUNNER_TEMP") or None,
    )
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, sort_keys=True)
    branch = ref.removeprefix("refs/heads/")
    environ.update(
        {
            "GITHUB_EVENT_NAME": event,
            "GITHUB_EVENT_PATH": path,
            "GITHUB_SHA": head,
            "GITHUB_REF": ref,
            "GITHUB_REF_NAME": branch,
            "GITHUB_REF_TYPE": "branch",
            "GITHUB_BASE_REF": "",
            "GITHUB_HEAD_REF": "",
            "GITHUB_REPOSITORY": repository,
        }
    )
    print(f"repository verification: event context {event} {branch}@{head[:12]}")
    return event


#: CI-TEST-SCOPE (docs/pr-test-scope.md, amendment 2026-12-18): every consumer
#: phase runs with Python's bytecode cache off. A test run that imports a module
#: must not write ``__pycache__`` into the workspace: a parallel pytest worker
#: (``-n auto``) can then find a cache another worker is still writing
#: (Cursor-Governance #2208, ``tests/skills/l9_pr_audit/test_self_test.py``
#: against ``skills/l9-pr-audit/scripts/__pycache__``). Core owns the value:
#: it replaces whatever the caller set, for every phase of every facade.
BYTECODE_ENV = "PYTHONDONTWRITEBYTECODE"
BYTECODE_OFF = "1"


def apply_consumer_environment(environ: MutableMapping[str, str]) -> None:
    """The environment every consumer phase inherits, set before the first one."""

    environ[BYTECODE_ENV] = BYTECODE_OFF


def run_v1(workspace: Path) -> None:
    """Delegate a V1 contract to the unchanged Core repository runtime."""

    apply_consumer_environment(os.environ)
    workflow = RepositoryWorkflow(workspace)

    # Setup is preparatory. The three authoritative verification phases remain
    # validate -> check -> test. Contract parsing and command execution are
    # performed by this immutable Core checkout, never consumer-vendored
    # tools/l9_repo code.
    workflow.setup()
    workflow.validate()
    workflow.check()
    workflow.test()


def verify_v2(workspace: Path, mode: str = MIGRATION_MODE) -> None:
    """Contract, byte-exact generated facade, Repo.mk ABI, and any Core stamp,
    without mutation."""

    RepositoryExecution(workspace).validate()
    check_stamp(workspace, mode)


TAIL_LINES = 40
TEE_JOIN_SECONDS = 10
FAILURE_SIDECAR = "l9-repository-verification-failure.json"
FAILURE_TAIL = "l9-repository-verification-tail.txt"


#: The exit a phase stopped at its budget reports (GNU ``timeout``'s).
BUDGET_EXCEEDED_EXIT = 124
#: How long a pull request's tests stopped at Core's ceiling have to write their
#: session report. A consumer's declared budget has no such grace.
BUDGET_STOP_GRACE_SECONDS = 15
#: How long ``make validate`` may run on a judged event (FAST_TEST_EVENTS) before
#: it is stopped and left to the nightly. One value for every repository: 60 s from
#: 2026-12-29, then 120 s by the owner's decision the same day, for Quantum-L9/.github's
#: phase, which 60 s stopped in 22 of 22 runs (docs/test-phase-nightly.md). It stands
#: beside the tests' own ceiling, ``PR_TEST_BUDGET_CEILING_SECONDS``, a separate limit
#: of the same length; every other event runs the phase in full.
VALIDATE_CEILING_SECONDS = 120
VALIDATE_PHASE = "validate"
VALIDATE_CEILING_KEY = "validate_ceiling_seconds"
#: pytest's exit statuses that report no failure: all passed, interrupted, no tests.
STOPPED_CLEANLY = frozenset({0, 2, 5})


class PhaseError(subprocess.CalledProcessError):
    """A make phase that exited non-zero, with the tail of its output."""

    def __init__(self, phase: str, argv: list[str], code: int, tail: list[str]):
        super().__init__(code, argv, output="".join(tail))
        self.phase = phase
        self.tail = tail


class PhaseBudgetExceeded(PhaseError):
    """A phase ran past its budget: the test phase's ``pr_test_budget_seconds``
    or Core's ceiling, or ``make validate``'s ceiling on a judged event.

    The whole process group was stopped. The error names the phase, the
    budget and the measured seconds (signal law, L9-SIGNAL-001), and the same
    sentence is the last line of the tail, so the workflow's enforcement step
    shows it without knowing about budgets.
    """

    def __init__(
        self,
        phase: str,
        argv: list[str],
        budget: int,
        elapsed: float,
        tail: list[str],
    ):
        super().__init__(phase, argv, BUDGET_EXCEEDED_EXIT, tail)
        self.budget = budget
        self.elapsed = elapsed

    @property
    def reason(self) -> str:
        return (
            f"exceeded {budget_key(self.phase)}={self.budget} "
            f"(measured {self.elapsed:.1f} s)"
        )

    def __str__(self) -> str:
        return f"phase {self.phase} {self.reason}"


def budget_key(phase: str) -> str:
    """The name of the limit that bounds ``phase``, as the log states it."""

    return VALIDATE_CEILING_KEY if phase == VALIDATE_PHASE else TEST_BUDGET_KEY


@contextlib.contextmanager
def _tee_output(tail: collections.deque[str]) -> Iterator[None]:
    """Copy everything written to fds 1 and 2 through, keeping the last lines.

    The phase's own process inherits the redirected descriptors, so its
    output still streams to the log as it arrives; nothing about how it is
    started changes. The reader is joined with a timeout: a background
    process a phase leaves running keeps the pipe open and must not hang the
    step (the reader then keeps forwarding until that process exits).
    """
    sys.stdout.flush()
    sys.stderr.flush()
    read_fd, write_fd = os.pipe()
    saved_out, saved_err = os.dup(1), os.dup(2)

    def pump() -> None:
        pending = b""
        with os.fdopen(read_fd, "rb", buffering=0) as reader:
            while chunk := reader.read(65536):
                os.write(saved_out, chunk)
                pending += chunk
                *done, pending = pending.split(b"\n")
                tail.extend(line.decode("utf-8", "replace") + "\n" for line in done)
        if pending:
            tail.append(pending.decode("utf-8", "replace") + "\n")

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    os.dup2(write_fd, 1)
    os.dup2(write_fd, 2)
    os.close(write_fd)
    try:
        yield
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(saved_out, 1)
        os.dup2(saved_err, 2)
        reader.join(timeout=TEE_JOIN_SECONDS)
        os.close(saved_err)
        if not reader.is_alive():
            os.close(saved_out)


def run_phase(
    phase: str,
    argv: list[str],
    workspace: Path,
    budget: int | None = None,
    grace: int = 0,
) -> None:
    """Run one phase, keeping the last lines of its output.

    Without a budget the phase runs exactly as before, as
    ``subprocess.run(argv, cwd=workspace, check=True)``; a non-zero exit is
    re-raised as :class:`PhaseError`, which names the phase and carries the
    output tail so the failure is actionable without a re-run (signal law,
    L9-SIGNAL-001).

    With a ``budget`` (the contract's ``pr_test_budget_seconds``) the phase
    runs with that timeout in its own process group, and its measured
    duration is recorded either way (:func:`record_phase_duration`). Past the
    budget the whole group is stopped and :class:`PhaseBudgetExceeded` names
    the phase, the budget and the measured seconds. ``grace`` is how long it
    has to finish its report first; none by default.
    """
    tail: collections.deque[str] = collections.deque(maxlen=TAIL_LINES)
    failure: subprocess.CalledProcessError | None = None
    started = time.monotonic()
    if budget is None:
        with _tee_output(tail):
            try:
                subprocess.run(argv, cwd=workspace, check=True)
            except subprocess.CalledProcessError as exc:
                failure = exc
        record_invoked_phase_duration(phase, argv, time.monotonic() - started)
        if failure is not None:
            raise PhaseError(phase, argv, failure.returncode, list(tail)) from failure
        return
    with _tee_output(tail):
        exceeded, code = _run_within(argv, workspace, budget, grace)
    elapsed = time.monotonic() - started
    record_phase_duration(phase, argv, budget, elapsed, exceeded=exceeded)
    record_invoked_phase_duration(phase, argv, elapsed)
    if exceeded:
        error = PhaseBudgetExceeded(phase, argv, budget, elapsed, [])
        tail.append(f"{error}\n")
        error.tail = list(tail)
        error.output = "".join(error.tail)
        raise error
    if code:
        raise PhaseError(phase, argv, code, list(tail))


def _run_within(
    argv: list[str], workspace: Path, budget: int, grace: int = 0
) -> tuple[bool, int]:
    """Run ``argv`` with ``budget`` seconds as its timeout.

    Returns ``(exceeded, exit code)``. The phase leads its own process group,
    so stopping it at the budget stops everything it started, not only
    ``make``: a suite that overran must not keep running behind the failure.
    With ``grace`` it is interrupted first, so pytest can still write what its
    tests had done (:func:`stopped_without_failure`), and killed that many
    seconds later.
    """

    process = subprocess.Popen(argv, cwd=workspace, start_new_session=True)
    try:
        return False, process.wait(timeout=budget)
    except subprocess.TimeoutExpired:
        if grace:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGINT)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=grace)
        # The leader's exit says nothing about its children: stop the group.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return True, BUDGET_EXCEEDED_EXIT


def record_phase_duration(
    phase: str, argv: list[str], budget: int, elapsed: float, *, exceeded: bool
) -> None:
    """Print a budgeted phase's measured duration and add it to the summary."""

    PHASE_DURATIONS.budget(phase, budget, exceeded=exceeded)
    command = " ".join(argv)
    outcome = " (exceeded)" if exceeded else ""
    print(
        f"phase {phase} took {elapsed:.1f} s of {budget_key(phase)}={budget}{outcome}",
        flush=True,
    )
    summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary:
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(
                f"- phase {phase}: `{command}` took {elapsed:.1f} s of "
                f"{budget_key(phase)}={budget}{outcome}\n"
            )


def record_invoked_phase_duration(phase: str, argv: list[str], elapsed: float) -> None:
    """Print an invoked phase's measured duration and add it to the summary.

    This records timing visibility for setup, validate, check, and the
    required test phase, including failed and timed-out phases. It does not
    change ``pr_test_budget_seconds`` and it is not a latency saving.
    """

    PHASE_DURATIONS.add(phase, argv, elapsed)
    command = " ".join(argv)
    print(f"phase {phase} took {elapsed:.1f} s", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    # Append to the summary when that file is already the step's log path.
    # Creating it here would change an unbudgeted run that previously left
    # the path untouched.
    if summary and Path(summary).exists():
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(f"- phase {phase}: `{command}` took {elapsed:.1f} s\n")


# CICV-M62 A-1: the per-phase durations above, kept as their own JSON file
# beside the Analyze receipt (org-ci.yml uploads it as a sibling artifact),
# never inside the receipt: the receipt's schema and attachments are unchanged.
# One entry per invoked phase, in the order the phases ran, written as each
# finishes, so a failed or timed-out phase keeps its duration. Seconds are
# monotonic wall time, as the log line prints them.
PHASE_DURATIONS_DIR = "l9-phase-durations"
PHASE_DURATIONS_FILE = "phase-durations.json"
PHASE_DURATIONS_SCHEMA = "l9.core-phase-durations/v1"


class PhaseDurations:
    """The invoked phases' measured durations, in RUNNER_TEMP."""

    def __init__(self) -> None:
        self.phases: list[dict[str, object]] = []
        self._pending: dict[str, dict[str, object]] = {}

    @staticmethod
    def path() -> Path | None:
        temp = os.environ.get("RUNNER_TEMP", "").strip()
        return Path(temp, PHASE_DURATIONS_DIR, PHASE_DURATIONS_FILE) if temp else None

    def reset(self) -> None:
        """Start each verification with no durations."""
        self.phases = []
        self._pending = {}
        path = self.path()
        if path is not None:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def add(self, phase: str, argv: list[str], elapsed: float) -> None:
        entry: dict[str, object] = {
            "phase": phase,
            "command": " ".join(argv),
            "seconds": round(elapsed, 1),
        }
        entry.update(self._pending.pop(phase, {}))
        self.phases.append(entry)
        self.write()

    def budget(self, phase: str, budget: int, *, exceeded: bool) -> None:
        """The budget of the phase the next :meth:`add` records."""
        self._pending[phase] = {"budget_seconds": budget, "exceeded": exceeded}

    def write(self) -> None:
        path = self.path()
        if path is None:
            return
        document = {"schema": PHASE_DURATIONS_SCHEMA, "phases": self.phases}
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(document, sort_keys=True) + "\n", encoding="utf-8"
            )


PHASE_DURATIONS = PhaseDurations()


def clear_failure_sidecar() -> None:
    """Remove a sidecar a previous run (or a test inside this one) left."""
    temp = os.environ.get("RUNNER_TEMP", "").strip()
    if temp:
        for name in (FAILURE_SIDECAR, FAILURE_TAIL):
            Path(temp, name).unlink(missing_ok=True)


def report_phase_failure(error: subprocess.CalledProcessError, workspace: Path) -> None:
    """Name the failed command, its phase, exit code and output tail.

    The sidecar records the workspace it describes; the enforcement step
    trusts it only for its own GITHUB_WORKSPACE, so a sidecar written by a
    test that runs this script on a temporary workspace (Core's own suite
    runs inside its verification) can never name the wrong command.
    """
    command = (
        " ".join(str(part) for part in error.cmd)
        if isinstance(error.cmd, list)
        else str(error.cmd)
    )
    phase = getattr(error, "phase", "")
    tail = list(getattr(error, "tail", []))
    where = f"phase {phase}: " if phase else ""
    happened = (
        error.reason
        if isinstance(error, PhaseBudgetExceeded)
        else f"exited {error.returncode}"
    )
    print(
        f"::error title=Repository verification::{where}`{command}` {happened}; "
        f"the last {len(tail)} line(s) of its output follow"
    )
    if tail:
        print(f"::group::last {len(tail)} line(s) of `{command}`")
        sys.stdout.write("".join(tail))
        print("::endgroup::")
    # A sidecar, not an action output (the typed outputs are frozen): the
    # enforcement step reads it to name the cause in its own error.
    temp = os.environ.get("RUNNER_TEMP", "").strip()
    if temp:
        Path(temp, FAILURE_TAIL).write_text("".join(tail), encoding="utf-8")
        Path(temp, FAILURE_SIDECAR).write_text(
            json.dumps(
                {
                    "phase": phase,
                    "command": command,
                    "exit": error.returncode,
                    "workspace": str(workspace.resolve()),
                }
            )
            + "\n",
            encoding="utf-8",
        )


def v2_run_phases(
    facade: str, event_name: str, *, nightly: bool = False
) -> tuple[str, ...]:
    """The facade phases one verification run executes, in order.

    Every event but a judged one runs ``setup validate check test``. A judged
    event (FAST_TEST_EVENTS) runs ``setup validate check`` and the test phase:
    ``test-fast`` under make-v2, ``test`` under make-v1. Its ``validate`` runs
    under :data:`VALIDATE_CEILING_SECONDS` (:func:`validate_ceiling`; operator
    decision 2026-12-29, docs/test-phase-nightly.md, which amends the one of
    2026-12-26): past it the phase is stopped and left to the nightly full
    suite, which runs it whole on a ``schedule`` event.

    ``nightly`` (TEST-NIGHTLY, :func:`test_phase_nightly`): a judged event
    leaves its test phase to the nightly as well, under either facade.
    """

    if event_name not in FAST_TEST_EVENTS:
        return V2_REQUIRED_PHASES
    judged = ("setup", VALIDATE_PHASE, "check")
    if nightly:
        return judged
    return (*judged, FAST_TEST_PHASE if facade == "make-v2" else "test")


def validate_ceiling(event_name: str) -> int | None:
    """Seconds ``make validate`` may run on this event; ``None`` is no ceiling.

    A judged event has :data:`VALIDATE_CEILING_SECONDS`, in every repository and
    under either facade. The nightly, a dispatch and every other event run the
    phase in full.
    """

    return VALIDATE_CEILING_SECONDS if event_name in FAST_TEST_EVENTS else None


def budgeted_phase(facade: str, event_name: str, repository: str = "") -> str | None:
    """The phase a declared ``pr_test_budget_seconds`` bounds, if any.

    The required test phase of a judged event: ``test`` under make-v1, ``test-fast``
    under make-v2. Off the judged events either facade runs the whole suite, which is
    the only run that proves what a pull request left out, so no pull-request budget
    bounds it.
    """

    if event_name not in FAST_TEST_EVENTS:
        return None
    phase = v2_run_phases(
        facade, event_name, nightly=defers_test_phase(repository, event_name)
    )[-1]
    return phase if phase in TEST_PHASES else None


# PR-TEST-SCOPE (docs/pr-test-scope.md): on a pull_request the final test phase
# runs the consumer's pytest on the test files the change can affect, without
# coverage, through PYTEST_ADDOPTS. A merge group is never scoped (CI-TEST-SCOPE,
# 2026-12-18): it runs the whole suite, so every test runs before merge. Core
# decides per repository in .l9/pr-test-scope.json (off | shadow | on; an
# unlisted repository takes the policy's default_mode, "off" when absent). Every
# error is the whole phase, unchanged.
TEST_SCOPE_POLICY = CORE_ROOT / ".l9" / "pr-test-scope.json"
TEST_SCOPE_TOOL = CORE_TOOLS / "pr_test_scope.py"
TEST_SCOPE_SCHEMA = "l9.pr-test-scope/v1"
TEST_SCOPE_MODES = frozenset({"off", "shadow", "on"})
#: The events whose final test phase Core considers for a scope decision. A
#: merge group is one of them only so that its decision is recorded (always
#: ``full``, :data:`FULL_SUITE_EVENTS`) and the whole-suite fail-safe applies.
TEST_SCOPE_EVENTS = frozenset({"pull_request", "merge_group"})
#: Events whose scope decision is always ``full``, whatever the change: the
#: merge queue proves completeness (CI-TEST-SCOPE). In a repository Core has
#: ``on`` the phase is then the facade's whole suite (:func:`full_suite_argv`).
FULL_SUITE_EVENTS = frozenset({"merge_group"})
TEST_SCOPE_TIMEOUT_SECONDS = 180
TEST_SCOPE_ENV = "PYTEST_ADDOPTS"
#: Test files a pull request under Core's ceiling runs (docs/pr-test-scope.md, the
#: 2026-12-27 amendment). A wider or unresolvable selection keeps the nearest and leaves
#: the rest to the nightly before pytest starts; the ceiling is only the last resort.
#: At this size the two pull requests that ran into the ceiling took 29 and 58 s.
PR_TEST_FILE_LIMIT = 40
#: A catalog under Core's ceiling runs without coverage, as a scoped run does:
#: measuring slows its start-up, and a stopped run's coverage is discarded.
NO_COVERAGE_OPTION = "--no-cov"
#: Core's test-scope signal (docs/core-test-scope.md). Set to
#: ``CORE_TEST_SCOPE_FULL`` in the environment of the one run Core makes the
#: facade's whole suite by its own decision (the CCVC L3 fail-safe: the scope
#: could not be resolved, or a scoped run misfired), so a consumer whose ``make
#: test`` narrows itself on a pull request can run the whole suite Core asked
#: for. Core owns the name: it is removed from every other phase's environment,
#: so it is never inherited from the caller. A consumer that does not read it
#: behaves exactly as before.
CORE_TEST_SCOPE_ENV = "L9_CORE_TEST_SCOPE"
CORE_TEST_SCOPE_FULL = "full"
#: The scope record's ``selection`` when the scope tool's decision is the test
#: set itself (CCVC L3). The Analyze receipt fails an ``omitted`` run only for
#: such a record (docs/analyze-receipt.md).
SELECTION_AUTHORITATIVE = "authoritative"
#: A scoped phase that failed with one of these in its tail failed because of
#: the scope (every collected test deselected in one pytest call, an argsfile
#: or option that pytest does not know), so the phase runs again unscoped and
#: that run decides.
_SCOPE_MISFIRES = (
    re.compile(r"no tests ran"),
    re.compile(r"\b\d+ deselected in [0-9.]+s"),
    re.compile(r"unrecognized arguments"),
    re.compile(r"file or directory not found: @"),
)
# The tool runs through its own handle so phase execution, which tests observe
# by replacing ``subprocess.run``, stays distinct.
_run_scope_tool = subprocess.run


class ScopeUnavailable(RuntimeError):
    """The scope cannot be applied; the whole test phase runs."""


def _summary(line: str) -> None:
    print(line, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary:
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(f"- {line}\n")


# CORE-RECEIPT (l9-ci-core#447): the structured report the Analyze receipt
# reads (tools/analyze_receipt.py). Every phase of a V2 contract runs with a
# pytest plugin (PYTEST_PLUGINS) that appends one JSON line per pytest session
# to that phase's own file (phase_report_file); PHASES_RECORD_FILE lists every
# planned phase with its status, so a phase that ran no pytest, or never ran,
# is recorded rather than left out; and the final test phase's scope decision
# is written to SCOPE_RECORD_FILE. None of it changes what runs or how it is
# judged: a phase whose pytest cannot load the plugin runs again without it,
# and that run decides.
ANALYZE_REPORT_DIR = "l9-analyze-report"
PHASES_RECORD_FILE = "phases.json"
SCOPE_RECORD_FILE = "test-scope.json"
#: Written only when the declared external checkout was withheld (AGENTS.md section
#: 111, checkout-external/checkout.py). tools/analyze_receipt.py reads it, and such a
#: receipt never reads ``pass``.
EXTERNAL_RECORD_FILE = "external-checkout.json"
EXTERNAL_STATE_ENV = "L9_EXTERNAL_CHECKOUT_STATE"
EXTERNAL_WITHHELD = "withheld"
EXTERNAL_GAP = (
    "the declared external checkout was withheld (this run is public and the "
    "repository in .l9/external-checkout.json is not proven public): nothing that "
    "needs it was verified, and tests that look for it ran without it or skipped"
)
#: RECEIPT-REUSE R2 (docs/receipt-reuse.md): Core's tools/receipt_reuse.py
#: writes its decision to RUNNER_TEMP before verification. A decision with a
#: ``delta`` names an earlier proven pass of this pull request on another
#: tree; the change since that tree is a second sound test selection.
REUSE_DECISION_FILE = "l9-receipt-reuse.json"
REUSE_DECISION_SCHEMA = "l9.core-receipt-reuse/v1"
#: Written when the delta selection ran, so the reuse key names its source and
#: this job is never a source itself (receipt_reuse.py ``DELTA_USED_FILE``).
REUSE_DELTA_USED_FILE = "l9-receipt-reuse-delta-used.json"
_RECEIPT_SHA256 = re.compile(r"[0-9a-f]{64}")
REPORT_PLUGIN = "l9_analyze_report"
REPORT_PLUGIN_DIR = Path(__file__).resolve().parent / "pytest_report"
REPORT_PLUGIN_PTH = "l9-analyze-report.pth"
REPORT_ENV = "L9_ANALYZE_REPORT"
#: Per-file test seconds, beside the session lines. On no judged event: record only,
#: for the test-order shadow (docs/pr-test-scope.md, 2026-12-29). On a pull request
#: that changes tests: how long a cut one needs (:func:`_unproven_changed_tests`).
FILE_SECONDS_ENV = "L9_ANALYZE_FILE_SECONDS"
#: The test files whose tests run before every other, for the report plugin.
TESTS_FIRST_ENV = "L9_ANALYZE_TESTS_FIRST"
PLUGINS_ENV = "PYTEST_PLUGINS"
# CORE-COV (docs/campaigns/cg-drain-12-16/lanes/CORE-COV.md): the final test
# phase of a repository that uses pytest-cov writes Cobertura XML from that same
# run into this RUNNER_TEMP directory, through the report plugin above. org-ci.yml
# uploads it as `l9-core-coverage-<run_id>-<run_attempt>-<matrix_id>`, and the
# consumer's Sonar step (.github/actions/run-sonar, input `coverage-artifact`)
# imports it. There is no second test run, and no option or threshold changes.
COVERAGE_DIR = "l9-analyze-coverage"
COVERAGE_ENV = "L9_ANALYZE_COVERAGE"
_REPORT_PLUGIN_UNLOADABLE = re.compile(
    rf"Error importing plugin \"{REPORT_PLUGIN}\"|No module named '{REPORT_PLUGIN}'"
)
_PHASE_NAME = re.compile(r"^[a-z][a-z0-9-]*$")


def file_seconds_file(phase: str) -> str:
    """The phase's per-file seconds. Not ``pytest-sessions-*``: no receipt reads it."""

    return f"pytest-file-seconds-{phase}.jsonl"


def phase_report_file(phase: str) -> str:
    """The session file of one phase (a make target name)."""

    if not _PHASE_NAME.match(phase):
        raise ValueError(f"not a phase name: {phase!r}")
    return f"pytest-sessions-{phase}.jsonl"


def analyze_report_dir() -> Path | None:
    """The report directory in ``RUNNER_TEMP``, or ``None`` outside a runner."""

    temp = os.environ.get("RUNNER_TEMP", "").strip()
    return Path(temp, ANALYZE_REPORT_DIR) if temp else None


def analyze_coverage_dir() -> Path | None:
    """The coverage export directory in ``RUNNER_TEMP``, or ``None`` outside a runner."""

    temp = os.environ.get("RUNNER_TEMP", "").strip()
    return Path(temp, COVERAGE_DIR) if temp else None


def exports_coverage(workspace: Path) -> bool:
    """True when the repository uses pytest-cov, read statically as the
    pull-request scope reads it (``tools/pr_test_scope.py`` ``uses_pytest_cov``).
    The repository already installs coverage.py, so the export adds no tool."""

    try:
        from pr_test_scope import uses_pytest_cov
    except ImportError:
        return False
    return uses_pytest_cov(workspace)


@contextlib.contextmanager
def _coverage_environment(workspace: Path) -> Iterator[bool]:
    """The final test phase's environment with the coverage export, when it applies."""

    directory = analyze_coverage_dir()
    if directory is None or not exports_coverage(workspace):
        # Silent: a repository without pytest-cov runs and reports exactly as before.
        yield False
        return
    _summary(
        f"analyze coverage: Cobertura XML from the test phase into {COVERAGE_DIR}/"
    )
    with _phase_environment(COVERAGE_ENV, str(directory)):
        yield True


def reset_analyze_report() -> None:
    """Start each verification with an empty report directory."""

    coverage = analyze_coverage_dir()
    if coverage is not None:
        with contextlib.suppress(OSError):
            for entry in coverage.glob("coverage-*.xml"):
                entry.unlink()
    directory = analyze_report_dir()
    if directory is None:
        return
    with contextlib.suppress(OSError):
        directory.mkdir(parents=True, exist_ok=True)
        for entry in directory.iterdir():
            if entry.is_file() and (
                entry.name
                in (PHASES_RECORD_FILE, SCOPE_RECORD_FILE, EXTERNAL_RECORD_FILE)
                or (
                    entry.name.startswith(("pytest-sessions-", "pytest-file-seconds-"))
                    and entry.name.endswith((".jsonl", ".open", ".ending"))
                )
            ):
                entry.unlink()


def _write_record(name: str, data: object) -> None:
    directory = analyze_report_dir()
    if directory is None:
        return
    with contextlib.suppress(OSError):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text(
            json.dumps(data, sort_keys=True) + "\n", encoding="utf-8"
        )


def write_scope_record(record: dict[str, object]) -> None:
    _write_record(SCOPE_RECORD_FILE, record)


def report_external_checkout() -> bool:
    """Say, and record for the receipt, that the declared checkout was withheld."""

    if os.environ.get(EXTERNAL_STATE_ENV, "").strip() != EXTERNAL_WITHHELD:
        return False
    _write_record(EXTERNAL_RECORD_FILE, {"state": EXTERNAL_WITHHELD})
    _summary(f"Not a full verification: {EXTERNAL_GAP}")
    print(f"::warning title=Repository verification::{EXTERNAL_GAP}")
    return True


class PhaseLedger:
    """Every planned phase and what became of it, kept in PHASES_RECORD_FILE."""

    def __init__(self, phases: Sequence[str]) -> None:
        self.records: list[dict[str, object]] = [
            {"phase": phase, "phase_status": "not_run", "report": None}
            for phase in phases
        ]
        self.write()

    def record(self, phase: str) -> dict[str, object]:
        return next(r for r in self.records if r["phase"] == phase)

    def write(self) -> None:
        _write_record(PHASES_RECORD_FILE, self.records)


def _workspace_site_packages(workspace: Path) -> list[Path]:
    """The site-packages directories of the workspace's own ``.venv``.

    A symlinked ``.venv`` is left alone: it may be shared beyond this job.
    """

    venv = workspace / ".venv"
    if venv.is_symlink() or not (venv / "pyvenv.cfg").is_file():
        return []
    candidates = [
        *venv.glob("lib/python*/site-packages"),
        venv / "Lib" / "site-packages",
    ]
    return sorted(
        path for path in candidates if path.is_dir() and not path.is_symlink()
    )


@contextlib.contextmanager
def _report_plugin_path(workspace: Path | None) -> Iterator[None]:
    """Put the plugin's directory on the workspace interpreter's ``sys.path``.

    A consumer whose test runner gives each suite its own ``PYTHONPATH``
    (replacing, not extending, the one this action exports) still inherits
    ``PYTEST_PLUGINS``, so its pytest failed at start-up on ``Error importing
    plugin`` and every run paid a second attempt with no counts. A ``.pth``
    file in the workspace ``.venv``, present only while the phase runs, is the
    one path entry such a runner keeps. Every error is swallowed: without it
    the ``PYTHONPATH`` entry and the rerun without the plugin still apply.
    """

    written: list[Path] = []
    entry = str(REPORT_PLUGIN_DIR)
    if workspace is not None and "\n" not in entry and "\r" not in entry:
        for site_packages in _workspace_site_packages(workspace):
            path = site_packages / REPORT_PLUGIN_PTH
            if path.exists():
                continue
            with contextlib.suppress(OSError):
                path.write_text(f"{entry}\n", encoding="utf-8")
                written.append(path)
    try:
        yield
    finally:
        for path in written:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)


# CI-RECEIPT-INTEGRITY: node:test reports through its own reporter, attached
# through NODE_OPTIONS (Node accepts both reporter flags there), only for a
# repository whose Core declaration says it runs node:test (``test_runner`` in
# Core's .l9/pr-classes.json). Naming a reporter replaces Node's default one,
# which depends on the Node version and the TTY, so the reporter itself passes
# every event to the default the running Node would have used and writes its
# output to stdout: the log is unchanged.
NODE_TEST_REPORTER = REPORT_PLUGIN_DIR / "l9_analyze_node_test.mjs"
NODE_OPTIONS_ENV = "NODE_OPTIONS"
# vitest takes a reporter only from its own config or command line, so a vitest
# repository opts in with one config line that reads this variable
# (l9_analyze_vitest.mjs). It is set only for a repository declared ``vitest``.
VITEST_REPORTER = REPORT_PLUGIN_DIR / "l9_analyze_vitest.mjs"
VITEST_REPORTER_ENV = "L9_ANALYZE_VITEST_REPORTER"
CORE_PR_CLASSES = Path(__file__).resolve().parents[3] / ".l9" / "pr-classes.json"


def declared_test_runner(repository: str, classes: Path = CORE_PR_CLASSES) -> str:
    """The repository's ``test_runner`` in this Core checkout's declaration;
    ``pytest`` when undeclared or unreadable."""

    try:
        data = json.loads(classes.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "pytest"
    entries = data.get("repositories") if isinstance(data, dict) else None
    entry = entries.get(repository) if isinstance(entries, dict) else None
    runner = entry.get("test_runner") if isinstance(entry, dict) else None
    return runner if isinstance(runner, str) and runner else "pytest"


def node_test_options(existing: str) -> str | None:
    """``NODE_OPTIONS`` with the node:test report attached, or ``None`` when the
    run already chooses its own reporters (adding ours would change them)."""

    if "--test-reporter" in existing or not NODE_TEST_REPORTER.is_file():
        return None
    added = f"--test-reporter={NODE_TEST_REPORTER} --test-reporter-destination=stdout"
    return f"{existing} {added}".strip()


@contextlib.contextmanager
def _node_test_environment() -> Iterator[None]:
    """The declared JavaScript runner's report: node:test through
    ``NODE_OPTIONS``, vitest through the variable its config reads."""

    # The verified repository. A nightly or canary leg runs in Core, whose own
    # name is L9_REPOSITORY_IDENTITY; apply_event_context has by now consumed
    # EVENT_REPOSITORY_ENV and stated the consumer in GITHUB_REPOSITORY.
    repository = (
        os.environ.get("GITHUB_REPOSITORY", "").strip()
        or os.environ.get("L9_REPOSITORY_IDENTITY", "").strip()
    )
    declared = declared_test_runner(repository) if repository else "pytest"
    if declared == "vitest" and VITEST_REPORTER.is_file():
        with _phase_environment(VITEST_REPORTER_ENV, str(VITEST_REPORTER)):
            yield
        return
    options = None
    if declared == "node-test":
        options = node_test_options(os.environ.get(NODE_OPTIONS_ENV, ""))
    if options is None:
        yield
        return
    with _phase_environment(NODE_OPTIONS_ENV, options):
        yield


@contextlib.contextmanager
def _report_environment(phase: str, workspace: Path | None = None) -> Iterator[bool]:
    """The phase's environment with the report plugin, when a runner has one."""

    directory = analyze_report_dir()
    if directory is None or not (REPORT_PLUGIN_DIR / f"{REPORT_PLUGIN}.py").is_file():
        yield False
        return
    pythonpath = os.environ.get("PYTHONPATH", "")
    plugins = os.environ.get(PLUGINS_ENV, "").strip()
    # PYTEST_PLUGINS, not PYTEST_ADDOPTS: the scope owns PYTEST_ADDOPTS, and
    # the report must not change a single option the phase runs with.
    judged = os.environ.get("GITHUB_EVENT_NAME", "").strip() in FAST_TEST_EVENTS
    with (
        _phase_environment(REPORT_ENV, str(directory / phase_report_file(phase))),
        contextlib.nullcontext()
        if judged
        else _phase_environment(
            FILE_SECONDS_ENV, str(directory / file_seconds_file(phase))
        ),
        _phase_environment(
            "PYTHONPATH",
            os.pathsep.join(p for p in (str(REPORT_PLUGIN_DIR), pythonpath) if p),
        ),
        _phase_environment(
            PLUGINS_ENV, ",".join(p for p in (plugins, REPORT_PLUGIN) if p)
        ),
        _report_plugin_path(workspace),
        _node_test_environment(),
    ):
        yield True


def report_plugin_unloadable(error: PhaseError) -> bool:
    """True when the phase failed because its pytest could not load the plugin."""

    if isinstance(error, PhaseBudgetExceeded):
        return False
    return bool(_REPORT_PLUGIN_UNLOADABLE.search("".join(error.tail)))


def run_reported_phase(
    phase: str,
    run: Callable[[], None],
    record: dict[str, object],
    workspace: Path | None = None,
) -> None:
    """Run one phase (``run``) with the receipt's report, never changing it.

    The phase runs with the report plugin, importable through ``PYTHONPATH``
    and the workspace ``.venv`` (:func:`_report_plugin_path`). When the
    consumer's pytest still cannot import it, the phase runs again
    exactly as it would without this report, that run decides, and the record
    says the report is unavailable.
    """

    record.update({"phase": phase, "report": "plugin", "phase_status": "running"})
    try:
        with _report_environment(phase, workspace) as enabled:
            if not enabled:
                record["report"] = "unavailable: no runner report directory"
            run()
    except PhaseError as error:
        if not report_plugin_unloadable(error):
            record["phase_status"] = "fail"
            raise
        record["report"] = (
            "unavailable: the phase's pytest could not load the report plugin"
        )
        directory = analyze_report_dir()
        if directory is not None:
            (directory / phase_report_file(phase)).unlink(missing_ok=True)
        _summary(
            f"analyze receipt: {phase} could not load the report plugin; "
            "running it again without it (no counts are recorded)"
        )
        try:
            run()
        except PhaseError:
            record["phase_status"] = "fail"
            raise
    record["phase_status"] = "pass"


def _stopped_sessions(phase: str) -> list[dict[str, object]] | None:
    """What the stopped phase's own pytest sessions say, or ``None`` for unknown.

    One entry per session, from the report plugin's lines and never from log text. A
    session that never wrote its line (its ``.open`` file is left) makes the whole
    answer unknown: whatever its tests did, pytest had not said how it ends.
    """

    directory = analyze_report_dir()
    if directory is None:
        return None
    name = phase_report_file(phase)
    try:
        if any(directory.glob(f"{name}.*.open")):
            return None
        text = (directory / name).read_text(encoding="utf-8")
        lines = [json.loads(line) for line in text.splitlines() if line.strip()]
        return [line for line in lines if line["role"] == "session"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _not_run(session: dict[str, object]) -> int | None:
    """The selected tests of one session that no report named, or ``None``.

    Known only when the session recorded its selection: one stopped before or during
    collection, or written by an older plugin, did not. Tests are told apart by node
    id, so a selection that names one twice is unknown too.
    """

    outcomes, items = session.get("outcomes"), session.get("items")
    unreported = outcomes.get("unreported") if isinstance(outcomes, dict) else None
    if not isinstance(unreported, list) or not isinstance(items, list):
        return None
    if type(session.get("selected")) is not int or session["selected"] != len(items):
        return None
    return len(unreported)


def stopped_without_failure(phase: str) -> bool:
    """Whether the stopped phase's own pytest sessions say no test had failed.

    Read from :func:`_stopped_sessions`. No session, an unknown one, one that ended
    in anything but success, an interrupt or no tests, one that its own stop condition
    or ``pytest.exit`` ended, or any failure or error is ``False``: a stop proves
    nothing, so only positive evidence may turn it into a deferral.
    """

    sessions = _stopped_sessions(phase)
    try:
        return bool(sessions) and all(
            line["exitstatus"] in STOPPED_CLEANLY
            and line.get("stopped") in (None, "interrupt")
            and line["failed"] == line["errored"] == line["collection_errors"] == 0
            for line in sessions or []
        )
    except (KeyError, TypeError):
        return False


def stopped_counts(phase: str) -> tuple[int | None, int | None]:
    """How many tests of a stopped phase had passed, and how many selected ones had
    not run; each is ``None`` when any session leaves it unknown, never a guess.

    A test that was running when the phase was stopped has no result and counts as
    not run. A pytest the phase had not started yet had selected nothing.
    """

    sessions = _stopped_sessions(phase)

    def total(counts: list[object]) -> int | None:
        known = [count for count in counts if type(count) is int and count >= 0]
        return sum(known) if counts and len(known) == len(counts) else None

    return (
        total([line.get("passed") for line in sessions or []]),
        total([_not_run(line) for line in sessions or []]),
    )


def stopped_sentence(ceiling: object, passed: object, not_run: object) -> str:
    """What a pull request's stopped test phase is reported as, in plain words."""

    limit = f"{ceiling} s" if type(ceiling) is int else "their ceiling"
    if type(passed) is not int:
        return (
            f"tests stopped at {limit}; how many had run is unknown; "
            "the rest run in the nightly"
        )
    if not_run == 0 and type(not_run) is int:
        left = "no test pytest had selected was left; the nightly runs the full suite"
    elif type(not_run) is int:
        left = (
            f"{not_run} that pytest had selected did not run; "
            "the rest run in the nightly"
        )
    else:
        left = "how many did not run is unknown; the rest run in the nightly"
    return f"tests stopped at {limit} after {passed} passed; {left}"


def _scope_record() -> dict[str, object] | None:
    directory = analyze_report_dir()
    if directory is None:
        return None
    try:
        text = (directory / SCOPE_RECORD_FILE).read_text(encoding="utf-8")
        record = json.loads(text)
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def stopped_for_nightly() -> bool:
    """Whether this run's scope record says its test phase was stopped and deferred."""

    record = _scope_record()
    return (
        record is not None
        and record.get("phase_status") == "not_run"
        and (record.get("action") == "nightly")
    )


def stopped_report() -> str:
    """The sentence for this run's stopped test phase, from its scope record.

    A record written before the ``stopped`` entry existed names no ceiling and no
    count, one written before ``not_run`` lacks that one; the sentence then says the
    count is unknown.
    """

    record = _scope_record() or {}
    stopped = record.get("stopped")
    detail = stopped if isinstance(stopped, dict) else {}
    return stopped_sentence(
        detail.get("ceiling_seconds"), detail.get("passed"), detail.get("not_run")
    )


def _leave_to_nightly(record: dict[str, object], error: PhaseBudgetExceeded) -> None:
    """Record a stopped phase as deferred: never a pass, never a selection."""

    passed, not_run = stopped_counts(error.phase)
    sentence = stopped_sentence(error.budget, passed, not_run)
    record.pop("selection", None)
    record.update(
        {
            "action": "nightly",
            "whole_suite": "nightly",
            # The phase ran and was stopped: the receipt reads this entry, so it
            # never reports the phase as one that did not run.
            "stopped": {
                "ceiling_seconds": error.budget,
                "elapsed_seconds": round(error.elapsed, 1),
                "passed": passed,
                "not_run": not_run,
            },
            "reason": (
                f"{sentence} (stopped after {error.elapsed:.0f} s with no failure; "
                "the tests it did not finish run in the nightly full suite)"
            ),
        }
    )
    _summary(f"pr-test-scope: deferred to the nightly ({record['reason']})")
    print(f"::notice title=Repository verification::{sentence}", flush=True)


#: How many unfinished always-run tests a failure names; the rest are counted.
UNFINISHED_NAMED = 10


def _unproven_always_run(
    record: dict[str, object], phase: str, workspace: Path, what: str
) -> str:
    """The sentence that fails ``phase`` for its always-run tests, ``""`` when each ran.

    They are the repository's safety tests: one that did not run to its end is not a
    passed one, whether a stop cut it or the phase ended green without it.
    """

    always_run = record.get("always_run")
    if not isinstance(always_run, list):
        return ""
    unfinished = always_run_unfinished(phase, always_run, workspace)
    record["always_run_unfinished"] = unfinished
    if not unfinished:
        return ""
    named = ", ".join(unfinished[:UNFINISHED_NAMED])
    more = len(unfinished) - UNFINISHED_NAMED
    sentence = f"always-run test(s) did not {what}: {named}" + (
        f" and {more} more" if more > 0 else ""
    )
    _summary(f"pr-test-scope: {sentence}")
    print(f"::error title=Repository verification::{sentence}", flush=True)
    return sentence


def _cut_always_run(
    record: dict[str, object], error: PhaseBudgetExceeded, workspace: Path
) -> PhaseBudgetExceeded | None:
    """``error`` with the always-run tests the stop cut named in it, ``None`` for none.

    A stop that cut only selected tests is left to the nightly.
    """

    what = f"finish before the {error.budget} s limit"
    sentence = _unproven_always_run(record, error.phase, workspace, what)
    if not sentence:
        return None
    error.tail.append(f"{sentence}\n")
    return error


def _require_always_run(
    record: dict[str, object], phase: str, argv: list[str], workspace: Path
) -> None:
    """Fail a phase that ended green although an always-run file ran no test in it.

    The repository's own options or the pull request can deselect or empty one, and the
    other tests then hide it. No declared exclusion excuses it.
    """

    what = "run although the test phase passed"
    if sentence := _unproven_always_run(record, phase, workspace, what):
        raise PhaseError(phase, argv, 1, [f"{sentence}\n"])


def _seconds(phase: str) -> tuple[dict[str, float], dict[str, list[float]]]:
    """By test file: the seconds of its finished tests, and what each test that had not
    ended had already run. Both are empty when unknown."""

    spent: dict[str, float] = {}
    running: dict[str, list[float]] = {}
    directory = analyze_report_dir()
    if directory is None:
        return spent, running
    try:
        text = (directory / file_seconds_file(phase)).read_text(encoding="utf-8")
        for line in map(json.loads, text.splitlines()):
            for name, seconds in line["files"].items():
                spent[name] = spent.get(name, 0.0) + float(seconds)
            for name, each in line.get("running", {}).items():
                running.setdefault(name, []).extend(map(float, each))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, {}
    return spent, running


def _time_needed(path: str, left: int, phase: str, error: PhaseBudgetExceeded) -> str:
    """What a changed test file that was cut needs, and who acts on it.

    Never less than one of its tests had already run when the stop came.
    """

    spent, running = _seconds(phase)
    own, cut = spent.get(path, 0.0), running.get(path, [])
    longest = max(cut, default=0.0)
    if longest * 2 >= error.budget:
        return (
            f"one test alone had run {math.ceil(longest)} s, so it needs at least that; "
            "its owner makes that test faster, a split does not help"
        )
    items: set[str] = set()
    for session in _stopped_sessions(phase) or []:
        listed = session.get("items")
        items.update(map(str, listed if isinstance(listed, list) else []))
    total = sum(item.startswith(f"{path}::") for item in items)
    # Workers run side by side: the run did this many test seconds a second.
    done = sum(spent.values()) + sum(map(sum, running.values()))
    speed = max(1.0, done / max(error.elapsed, 1.0))
    least = max(longest, (own + sum(cut)) / speed)
    guess = own * total / (total - left) / speed if total > left > 0 else 0.0
    needed = math.ceil(least) if least >= guess else round(guess)
    if max(least, guess) < 1:
        if total and total == left:
            return "none of its tests finished, so how long it needs is unknown"
        return "how long it needs is unknown"
    what = f"{'at least' if least >= guess else 'about'} {needed} s"
    if needed > error.budget:
        return f"this file alone needs {what}; its owner splits it"
    return f"it needs {what} and did not get them before the limit"


def _holds_a_test(workspace: Path, path: str) -> bool:
    """Whether the file may hold a test; only one that names none is said not to."""

    try:
        text = (workspace / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return True
    return re.search(r"def test|Test", text) is not None


def _unproven_changed_tests(
    record: dict[str, object],
    phase: str,
    workspace: Path,
    error: PhaseBudgetExceeded | None = None,
) -> str:
    """The sentence that fails ``phase`` for the test files the change itself touches,
    ``""`` when each ran to its end.

    One a stop cut (``error``) is not a passed one, and the nightly's answer comes after
    the merge. A file that ran no test in a phase that ended green holds none its own
    options run: it is named, and fails nothing.
    """

    changed = record.get("changed_tests")
    if not isinstance(changed, list):
        return ""
    cut: list[str] = []
    empty: list[str] = []
    unfinished: list[str] = []
    directory = analyze_report_dir()
    silent = directory is not None and any(
        directory.glob(f"{phase_report_file(phase)}.*.open")
    )
    for path in changed:
        left = always_run_unfinished(phase, [path], workspace)
        if not left:
            continue
        if left == [path] and error is None and silent:
            unfinished += left
            cut.append(f"{path} (a pytest ended without saying what it ran)")
            continue
        if left == [path] and (error is None or not _holds_a_test(workspace, path)):
            empty.append(path)
            continue
        unfinished += left
        detail = "" if left == [path] else f"{len(left)} of its tests did not finish; "
        if error is None:
            cut.append(f"{path} ({detail.removesuffix('; ')})")
        else:
            count = 0 if left == [path] else len(left)
            cut.append(f"{path} ({detail}{_time_needed(path, count, phase, error)})")
    record["changed_tests_unfinished"] = unfinished
    if empty:
        _name_changed_tests("ran no test", empty)
    if not cut:
        return ""
    when = f" before the {error.budget} s limit" if error is not None else ""
    more = len(cut) - UNFINISHED_NAMED
    sentence = (
        f"changed test file(s) did not finish{when}, so they are not passed: "
        + ", ".join(cut[:UNFINISHED_NAMED])
        + (f" and {more} more" if more > 0 else "")
    )
    _summary(f"pr-test-scope: {sentence}")
    print(f"::error title=Repository verification::{sentence}", flush=True)
    return sentence


#: The runners whose tests the selector cannot select, so a changed file of theirs runs only
#: where the repository's own command names it.
SCRIPT_TEST_RUNNERS = frozenset({"vitest", "node-test"})
_SCRIPT_TEST = re.compile(r"[._-](?:test|spec)\.[cm]?[jt]sx?$")


def _plan_script_tests(
    workspace: Path, repository: str, base: str, record: dict[str, object]
) -> None:
    """Note the changed vitest or node:test files of a pull request, and what one that
    does not run does to the check; nothing for a repository of another runner."""

    if declared_test_runner(repository) not in SCRIPT_TEST_RUNNERS:
        return
    from analyze_receipt import exclusions_in

    path = TEST_SCOPE_POLICY
    entries = _scope_policy_entries(
        path.name, _read_scope_policy(path)["repositories"]
    ).items()
    record[UNRUN_TESTS_KEY] = next(
        (
            entry[UNRUN_TESTS_KEY]
            for name, entry in entries
            if name.casefold() == repository.casefold()
        ),
        "named",
    )
    record["changed_script_tests"] = None
    if not base:
        return
    try:
        # A name that is not UTF-8, or a git that does not run, leaves the change unreadable.
        printed = _run_contract_probe(
            ["git", "-C", str(workspace), "diff", "--name-only", "-z", "--no-renames",
             "--diff-filter=d", f"{base}...HEAD"],
            capture_output=True,
            check=True,
            timeout=TEST_SCOPE_TIMEOUT_SECONDS,
        ).stdout.decode("utf-8")  # fmt: skip
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return
    changed = [path for path in printed.split("\0") if _SCRIPT_TEST.search(path)]
    declared = exclusions_in(CORE_PR_CLASSES.read_text(encoding="utf-8"), repository)[0]
    folders = tuple(
        glob.removesuffix("**")
        for exclusion in declared
        for glob in exclusion.paths
        if glob.endswith("/**")
    )
    record["changed_script_tests"] = [
        path for path in changed if not path.startswith(folders)
    ]
    record["changed_script_tests_excluded"] = [
        path for path in changed if path.startswith(folders)
    ]


def _unrun_script_tests(record: dict[str, object], phase: str, workspace: Path) -> str:
    """Name the changed vitest or node:test files that no session of ``phase`` proves.

    The sentence that fails the phase, ``""`` unless the repository's entry says ``red``.
    Core's reporter writes what ran; without a report nothing is proven.
    """

    if UNRUN_TESTS_KEY not in record:
        return ""
    changed = record["changed_script_tests"]
    if isinstance(excluded := record.get("changed_script_tests_excluded"), list):
        if excluded:
            _name_changed_tests("the suite leaves out, as declared,", excluded)
    if isinstance(changed, list):
        unrun = [p for p in changed if always_run_unfinished(phase, [p], workspace)]
        record["changed_script_tests_unrun"] = unrun
        if not unrun:
            return ""
        if record[UNRUN_TESTS_KEY] != "red":
            _name_changed_tests("did not run", unrun)
            return ""
        more = len(unrun) - UNFINISHED_NAMED
        sentence = (
            "changed test file(s) did not run here, so they are not passed: "
            + ", ".join(unrun[:UNFINISHED_NAMED])
            + (f" and {more} more" if more > 0 else "")
        )
    else:
        sentence = "Core could not read which test files this change touches"
        if record[UNRUN_TESTS_KEY] != "red":
            _summary(f"pr-test-scope: {sentence}")
            print(f"::notice title=Repository verification::{sentence}", flush=True)
            return ""
    _summary(f"pr-test-scope: {sentence}")
    print(f"::error title=Repository verification::{sentence}", flush=True)
    return sentence


def _name_changed_tests(what: str, paths: Sequence[str]) -> None:
    """Say which changed test files this check proves nothing about."""

    named = ", ".join(paths[:UNFINISHED_NAMED])
    more = len(paths) - UNFINISHED_NAMED
    sentence = f"changed test file(s) that {what} here: {named}" + (
        f" and {more} more" if more > 0 else ""
    )
    _summary(f"pr-test-scope: {sentence}")
    print(f"::notice title=Repository verification::{sentence}", flush=True)


def run_ceilinged_phase(
    phase: str,
    argv: list[str],
    workspace: Path,
    ceiling: int,
    record: dict[str, object],
) -> None:
    """Run ``phase`` under ``ceiling`` seconds; past it, leave it to the nightly.

    The one budget mechanism (:func:`run_phase`, :class:`PhaseBudgetExceeded`)
    stops the phase's whole process group. A phase that finishes in time passes
    or fails as any phase does. A stopped one is recorded ``not_run`` with a
    ``stopped`` entry and a notice that names the phase and the ceiling: it is
    never a failure and never a pass, and the phases after it still run.
    """

    stops: list[PhaseBudgetExceeded] = []

    def run() -> None:
        try:
            run_phase(phase, argv, workspace, budget=ceiling)
        except PhaseBudgetExceeded as error:
            stops.append(error)

    run_reported_phase(phase, run, record, workspace)
    if not stops:
        return
    error = stops[-1]
    record.update(
        {
            "phase_status": "not_run",
            "stopped": {
                "ceiling_seconds": error.budget,
                "elapsed_seconds": round(error.elapsed, 1),
                "deferred": "nightly",
            },
        }
    )
    sentence = ceiling_sentence(phase, error.budget)
    _summary(f"repository verification: {sentence} (measured {error.elapsed:.1f} s)")
    print(f"::notice title=Repository verification::{sentence}", flush=True)


def ceiling_sentence(phase: str, ceiling: object) -> str:
    """What a phase stopped at its ceiling is reported as, in plain words."""

    limit = f"its {ceiling} s ceiling" if type(ceiling) is int else "its ceiling"
    return (
        f"make {phase} stopped at {limit}; the nightly full suite runs it "
        "(not a failure, and not a pass)"
    )


def stopped_phases() -> list[str]:
    """One sentence per phase this run stopped at a ceiling, the test phase aside.

    Read from the phase record, as the receipt reads it.
    """

    directory = analyze_report_dir()
    if directory is None:
        return []
    try:
        text = (directory / PHASES_RECORD_FILE).read_text(encoding="utf-8")
        records = json.loads(text)
    except (OSError, ValueError):
        return []
    return [
        ceiling_sentence(str(record["phase"]), record["stopped"].get("ceiling_seconds"))
        for record in (records if isinstance(records, list) else [])
        if isinstance(record, dict)
        and isinstance(record.get("stopped"), dict)
        and record.get("phase_status") == "not_run"
        and isinstance(record.get("phase"), str)
        and record["phase"] not in TEST_PHASES
    ]


def run_reported_test_phase(
    phase: str,
    argv: list[str],
    workspace: Path,
    budget: int | None,
    scope: tuple[str, str],
    record: dict[str, object],
    *,
    budget_scoped_only: bool = False,
    full_argv: list[str] | None = None,
    nightly_past_budget: bool = False,
    first: str = "",
) -> None:
    """:func:`run_test_phase` under :func:`run_reported_phase`; ``record`` (the
    scope decision and the phase's outcome) is written as the scope record.

    ``nightly_past_budget`` (rule A, :func:`pull_request_test_budget`): a phase
    stopped at ``budget`` with no failure so far is left to the nightly.
    """

    # The default call is unchanged; only a repository with always-run tests adds to it.
    guards: dict[str, Any] = (
        {"always_run": True, "first": first} if record.get("always_run") else {}
    )

    def run() -> None:
        try:
            misfired = run_test_phase(
                phase,
                argv,
                workspace,
                budget,
                scope,
                budget_scoped_only=budget_scoped_only,
                full_argv=full_argv,
                grace=BUDGET_STOP_GRACE_SECONDS if nightly_past_budget else 0,
                **guards,
            )
        except PhaseBudgetExceeded as error:
            if not nightly_past_budget or not stopped_without_failure(phase):
                raise
            cut = _cut_always_run(record, error, workspace)
            if sentence := _unproven_changed_tests(
                record, phase, workspace, error
            ) or _unrun_script_tests(record, phase, workspace):
                error.tail.append(f"{sentence}\n")
                cut = error
            if cut:
                raise cut from None
            _leave_to_nightly(record, error)
            return
        if misfired and nightly_past_budget:
            # The selection was not what ran: an unclear change, not a scoped one.
            record.pop("selection", None)
            record.update({"action": "full", "whole_suite": "nightly"})
        _require_always_run(record, phase, argv, workspace)
        if sentence := _unproven_changed_tests(
            record, phase, workspace
        ) or _unrun_script_tests(record, phase, workspace):
            raise PhaseError(phase, argv, 1, [f"{sentence}\n"])

    directory = analyze_report_dir()
    timed = (
        _phase_environment(FILE_SECONDS_ENV, str(directory / file_seconds_file(phase)))
        if record.get("changed_tests") and directory is not None
        else contextlib.nullcontext()
    )
    ahead = [
        str((workspace / path).resolve())
        for key in ("always_run", "changed_tests")
        if isinstance(paths := record.get(key), list)
        for path in paths
    ]
    ordered = (
        _phase_environment(TESTS_FIRST_ENV, json.dumps(ahead))
        if ahead or scope[0] == "scoped"
        else contextlib.nullcontext()
    )
    try:
        with timed, ordered, _coverage_environment(workspace):
            run_reported_phase(phase, run, record, workspace)
        if (scope[0] == "none" or record.get("action") == "nightly") and record.get(
            "phase_status"
        ) == "pass":
            # A skipped or deferred phase did not run. It is never pass.
            record["phase_status"] = "not_run"
    finally:
        write_scope_record(record)


def test_scope_mode(repository: str, path: Path | None = None) -> str:
    """``off``, ``shadow`` or ``on`` for ``repository`` from Core's policy.

    A listed repository takes its own ``mode``. Any other takes the policy's
    ``default_mode`` (CI-TEST-SCOPE), ``off`` when the field is absent. The
    kill switch makes every repository ``off``. An unreadable or malformed
    policy raises :class:`ScopeUnavailable`; the caller treats that as the
    whole phase.
    """

    path = TEST_SCOPE_POLICY if path is None else path
    data = _read_scope_policy(path)
    modes = _scope_policy_modes(path.name, data["repositories"])
    mode = str(data.get("default_mode", "off")) if repository else "off"
    for name, listed in modes.items():
        if repository and name.casefold() == repository.casefold():
            mode = listed
    return "off" if data["kill_switch"] else mode


_SCOPE_POLICY_REQUIRED = frozenset({"schema", "kill_switch", "repositories"})
_SCOPE_POLICY_FIELDS = _SCOPE_POLICY_REQUIRED | {"default_mode", "test_phase"}


def _read_scope_policy(path: Path) -> dict[str, object]:
    """The policy document with its top-level fields validated."""

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ScopeUnavailable(f"unreadable {path.name}: {error}") from error
    if not isinstance(data, dict) or not (
        _SCOPE_POLICY_REQUIRED <= set(data) <= _SCOPE_POLICY_FIELDS
    ):
        raise ScopeUnavailable(f"{path.name} has an unexpected shape")
    if data["schema"] != TEST_SCOPE_SCHEMA:
        raise ScopeUnavailable(f"{path.name} schema must be {TEST_SCOPE_SCHEMA!r}")
    if not isinstance(data["kill_switch"], bool):
        raise ScopeUnavailable(f"{path.name} kill_switch must be a boolean")
    default = data.get("default_mode", "off")
    # The type is checked first: a list or an object is unhashable, and a bare
    # membership test raises TypeError instead of ScopeUnavailable (F-690-6).
    if not isinstance(default, str) or default not in TEST_SCOPE_MODES:
        raise ScopeUnavailable(f"{path.name} default_mode must be off, shadow or on")
    setting = data.get("test_phase", "pull_request")
    if not isinstance(setting, str) or setting not in TEST_PHASE_SETTINGS:
        raise ScopeUnavailable(
            f"{path.name} test_phase must be pull_request or nightly"
        )
    return data


def test_phase_nightly(path: Path | None = None) -> bool:
    """Whether a judged event leaves the test phase to the nightly full suite.

    TEST-NIGHTLY (founder decision 2026-12-21): one rule for every repository,
    read from the top-level ``test_phase`` of Core's scope policy. The kill
    switch, which turns scoping off, does not touch it. A policy that cannot
    be read keeps the test phase: an unreadable rule never removes testing.
    """

    path = TEST_SCOPE_POLICY if path is None else path
    try:
        data = _read_scope_policy(path)
    except ScopeUnavailable:
        return False
    return data.get("test_phase") == "nightly"


def defers_test_phase(
    repository: str, event_name: str, path: Path | None = None
) -> bool:
    """Whether this event leaves ``repository``'s test phase to the nightly.

    :func:`test_phase_nightly`, except on a ``pull_request`` of a repository
    whose entry has ``mode: on`` and ``test_phase: pull_request``
    (CI-SELECTIVE-ACTIVATION-01). A push and a merge group keep the rule. The
    kill switch ends the exception with the scoping it depends on, so it never
    puts a whole suite on a pull request.
    """

    path = TEST_SCOPE_POLICY if path is None else path
    if not test_phase_nightly(path):
        return False
    if event_name != "pull_request" or not repository:
        return True
    try:
        data = _read_scope_policy(path)
        entries = _scope_policy_entries(path.name, data["repositories"])
    except ScopeUnavailable:
        # An unreadable rule never removes testing.
        return False
    if data["kill_switch"]:
        return True
    return not any(
        entry["mode"] == "on" and entry["test_phase"] == TEST_PHASE_ON_PULL_REQUEST
        for name, entry in entries.items()
        if name.casefold() == repository.casefold()
    )


#: The optional ``relaxed`` setting of a repository in the scope policy
#: (CI-SELECTIVE-REUSE L1, docs/pr-test-scope-docs-data.md). ``shadow``, the
#: meaning of an entry without it, records what the relaxed selection would
#: run; ``on`` runs it, and only for a repository whose ``mode`` is ``on``.
TEST_SCOPE_RELAXED = frozenset({"shadow", "on"})
#: The optional ``full_suite`` setting of an entry (founder decision D6,
#: 2026-12-20, docs/pr-test-scope.md amendment): where the repository's whole
#: suite runs. ``merge_group``, the meaning of an entry without it, keeps the
#: CI-TEST-SCOPE rule that the merge queue runs everything. ``nightly`` scopes
#: the merge group like a pull request; the nightly full suite is then where
#: every test runs.
TEST_SCOPE_FULL_SUITE = frozenset({"merge_group", "nightly"})


#: The optional ``test_phase`` setting of an entry (CI-SELECTIVE-ACTIVATION-01,
#: 2026-12-24, docs/test-phase-nightly.md amendment): its one value brings the
#: test phase back on the repository's own pull requests, scoped to the change.
TEST_PHASE_ON_PULL_REQUEST = "pull_request"


#: Two optional numbers of an entry (docs/pr-test-scope.md, 2027-01-01), each a lower limit
#: than Core's for that repository's pull-request tests: seconds, and selected test files.
TEST_CEILING_KEY = "test_ceiling_seconds"
TEST_FILES_KEY = "test_file_limit"
TEST_LIMITS = {
    TEST_CEILING_KEY: PR_TEST_BUDGET_CEILING_SECONDS,
    TEST_FILES_KEY: PR_TEST_FILE_LIMIT,
}


#: What a changed vitest or node:test file that did not run does to the check
#: (docs/pr-test-scope.md, 2027-01-01): ``named`` in a notice (the default), or ``red``.
UNRUN_TESTS_KEY = "unrun_changed_tests"
UNRUN_TESTS = frozenset({"named", "red"})


def test_limit(repository: str, key: str, path: Path | None = None) -> tuple[int, str]:
    """``repository``'s own limit ``key``, and what is wrong with the entry's value (``""``
    when nothing is).

    A whole number from 1 to Core's own limit, which also holds without one. Any other
    value is refused by the judge (``tools/pr_expense_guard.py`` ``scope_mode``) and by
    Core's own tests. Here it is Core's limit: it removes no test, and no run gets longer
    than without an entry.
    """

    most = TEST_LIMITS[key]
    path = TEST_SCOPE_POLICY if path is None else path
    repositories = _read_scope_policy(path)["repositories"]
    assert isinstance(repositories, dict)
    for name, entry in repositories.items():
        if name.casefold() != repository.casefold() or key not in entry:
            continue
        value = entry[key]
        if type(value) is int and 1 <= value <= most:
            return value, ""
        return most, (
            f"{path.name}: {name} {key} must be a whole number from 1 to {most}, "
            f"so {most} holds"
        )
    return most, ""


def _scope_policy_entries(name: str, repositories: object) -> dict[str, dict[str, str]]:
    """Each listed repository's entry; any malformed entry raises."""

    if not isinstance(repositories, dict):
        raise ScopeUnavailable(f"{name} repositories must be an object")
    entries: dict[str, dict[str, str]] = {}
    for repository, entry in repositories.items():
        if (
            not isinstance(entry, dict)
            or not {"mode"}
            <= set(entry)
            <= {
                "mode",
                "relaxed",
                "full_suite",
                "test_phase",
                UNRUN_TESTS_KEY,
                *TEST_LIMITS,
            }
            or not isinstance(entry["mode"], str)
            or entry["mode"] not in TEST_SCOPE_MODES
        ):
            raise ScopeUnavailable(f"{name}: {repository} needs exactly a valid mode")
        relaxed = entry.get("relaxed", "shadow")
        if not isinstance(relaxed, str) or relaxed not in TEST_SCOPE_RELAXED:
            raise ScopeUnavailable(f"{name}: {repository} relaxed must be shadow or on")
        full_suite = entry.get("full_suite", "merge_group")
        if not isinstance(full_suite, str) or full_suite not in TEST_SCOPE_FULL_SUITE:
            raise ScopeUnavailable(
                f"{name}: {repository} full_suite must be merge_group or nightly"
            )
        test_phase = entry.get("test_phase", "")
        if test_phase not in ("", TEST_PHASE_ON_PULL_REQUEST):
            raise ScopeUnavailable(
                f"{name}: {repository} test_phase must be {TEST_PHASE_ON_PULL_REQUEST}"
            )
        unrun = entry.get(UNRUN_TESTS_KEY, "named")
        if not isinstance(unrun, str) or unrun not in UNRUN_TESTS:
            raise ScopeUnavailable(
                f"{name}: {repository} {UNRUN_TESTS_KEY} must be named or red"
            )
        entries[str(repository)] = {
            UNRUN_TESTS_KEY: unrun,
            "mode": str(entry["mode"]),
            "relaxed": relaxed,
            "full_suite": full_suite,
            "test_phase": str(test_phase),
        }
    return entries


def _scope_policy_modes(name: str, repositories: object) -> dict[str, str]:
    """Each listed repository's mode; any malformed entry raises."""

    return {
        repository: entry["mode"]
        for repository, entry in _scope_policy_entries(name, repositories).items()
    }


def merge_group_scoped(repository: str, path: Path | None = None) -> bool:
    """Whether a merge group of ``repository`` is scoped like a pull request.

    Only a listed repository with ``mode: on`` and ``full_suite: nightly``
    (founder decision D6); the kill switch turns it off. An unreadable policy
    raises :class:`ScopeUnavailable`, and the caller runs the whole suite.
    """

    path = TEST_SCOPE_POLICY if path is None else path
    data = _read_scope_policy(path)
    if data["kill_switch"] or not repository:
        return False
    for name, entry in _scope_policy_entries(path.name, data["repositories"]).items():
        if name.casefold() == repository.casefold():
            return entry["mode"] == "on" and entry["full_suite"] == "nightly"
    return False


def test_scope_relaxed(repository: str, path: Path | None = None) -> bool:
    """Whether the relaxed selection is activated for ``repository``.

    Only a listed repository with ``mode: on`` and ``relaxed: on``; the
    policy's default never activates it, and the kill switch turns it off with
    everything else. An unreadable policy raises :class:`ScopeUnavailable`.
    """

    path = TEST_SCOPE_POLICY if path is None else path
    data = _read_scope_policy(path)
    if data["kill_switch"] or not repository:
        return False
    for name, entry in _scope_policy_entries(path.name, data["repositories"]).items():
        if name.casefold() == repository.casefold():
            return entry["mode"] == "on" and entry["relaxed"] == "on"
    return False


def pull_request_base(environ: MutableMapping[str, str]) -> str:
    """The pull request's base revision from the runner's event payload."""

    try:
        payload = json.loads(
            Path(environ.get("GITHUB_EVENT_PATH", "")).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ScopeUnavailable(f"the event payload is unreadable: {error}") from error
    request = payload.get("pull_request") if isinstance(payload, dict) else None
    base = (request or {}).get("base") if isinstance(request, dict) else None
    sha = base.get("sha") if isinstance(base, dict) else None
    if not isinstance(sha, str) or not _FULL_SHA.fullmatch(sha):
        raise ScopeUnavailable("the event payload carries no pull request base")
    return sha


def merge_group_base(environ: MutableMapping[str, str]) -> str:
    """The merge group's base revision from the runner's event payload.

    ``merge_group.base_sha`` is the target branch tip the group was built on,
    so ``base..HEAD`` is every queued pull request's change together.
    """

    try:
        payload = json.loads(
            Path(environ.get("GITHUB_EVENT_PATH", "")).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ScopeUnavailable(f"the event payload is unreadable: {error}") from error
    group = payload.get("merge_group") if isinstance(payload, dict) else None
    sha = group.get("base_sha") if isinstance(group, dict) else None
    if not isinstance(sha, str) or not _FULL_SHA.fullmatch(sha):
        raise ScopeUnavailable("the event payload carries no merge group base")
    return sha


def pull_request_head(environ: MutableMapping[str, str]) -> str:
    """The pull request's head revision from the event payload, or ``""``."""

    try:
        payload = json.loads(
            Path(environ.get("GITHUB_EVENT_PATH", "")).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return ""
    request = payload.get("pull_request") if isinstance(payload, dict) else None
    head = (request or {}).get("head") if isinstance(request, dict) else None
    sha = head.get("sha") if isinstance(head, dict) else None
    return sha if isinstance(sha, str) and _FULL_SHA.fullmatch(sha) else ""


def merge_commit_base(workspace: Path, head: str) -> str:
    """The first parent of the checked-out merge commit, or ``""``.

    On a ``pull_request`` the workspace HEAD is GitHub's merge commit of the
    pull request's head into the base branch tip as it stood when the merge
    was built. That tip is HEAD's first parent, and it can be ahead of the
    payload's ``pull_request.base.sha`` (L26-TEST-SELECT D1: Cursor-Governance
    #1926 diffed from a base 22 commits behind and ran the whole suite for two
    documentation files). The first parent is returned only when HEAD has
    exactly two parents and the second is ``head``; anything else is ``""``
    and the caller keeps the payload base, whose diff is a superset.
    """

    if not _FULL_SHA.fullmatch(head):
        return ""
    try:
        completed = subprocess.run(
            ["git", "-C", str(workspace), "rev-list", "--parents", "-n", "1", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=TEST_SCOPE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    shas = completed.stdout.split()
    if len(shas) != 3 or not all(_FULL_SHA.fullmatch(sha) for sha in shas):
        return ""
    _commit, first, second = shas
    return first if second == head else ""


def scope_base(
    event: str, environ: MutableMapping[str, str], workspace: Path | None = None
) -> str:
    """The base revision the scope diffs against, for a scoped event.

    A pull request diffs from its merge commit's first parent when the
    checkout is that merge commit (:func:`merge_commit_base`), otherwise from
    the payload's base. The payload base is read first either way, so a
    payload without one is still the full phase.
    """

    if event == "merge_group":
        return merge_group_base(environ)
    base = pull_request_base(environ)
    if workspace is not None:
        merged = merge_commit_base(workspace, pull_request_head(environ))
        if merged:
            return merged
    return base


class ContractBaseUnknown(RuntimeError):
    """Whether the base declared a contract cannot be established."""


#: A git probe of its own, so tests that replace ``subprocess.run`` to observe
#: phase execution stay distinct from this read (as ``_run_scope_tool``).
_run_contract_probe = subprocess.run


def contract_removed(workspace: Path, environ: MutableMapping[str, str]) -> bool:
    """Whether this change removes a contract the base declared (P0 C.1 G1).

    Judged only for a native ``pull_request`` or ``merge_group`` evaluation:
    there a change under review is what the workspace holds, and its base is
    the trusted revision the scope already diffs from (:func:`scope_base`). A
    stated event (``L9_VERIFICATION_EVENT``: the nightly, the canary) verifies
    a branch head, not a change, so nothing is removed there. A base that
    cannot be read raises :class:`ContractBaseUnknown`; the caller fails, since
    an absent contract is admitted only where the base is known not to have
    one.
    """

    if environ.get(EVENT_NAME_ENV, "").strip():
        return False
    event = environ.get("GITHUB_EVENT_NAME", "").strip()
    if event not in TEST_SCOPE_EVENTS:
        return False
    try:
        base = scope_base(event, environ, workspace)
    except ScopeUnavailable as error:
        raise ContractBaseUnknown(str(error)) from error

    def probe(spec: str) -> int:
        try:
            return _run_contract_probe(
                ["git", "-C", str(workspace), "cat-file", "-e", spec],
                capture_output=True,
                check=False,
                timeout=TEST_SCOPE_TIMEOUT_SECONDS,
            ).returncode
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ContractBaseUnknown(f"git cannot read the base: {error}") from error

    if probe(f"{base}^{{commit}}") != 0:
        raise ContractBaseUnknown(f"the base revision {base[:12]} is not available")
    return probe(f"{base}:{CONTRACT_PATH.as_posix()}") == 0


#: Where org-ci's "Judge pull-request test expense" step, earlier in the same
#: job, checks Core out at ``workflow_sha``. The judge reads the scope policy
#: from this checkout, not from this pinned action (CI-LAT-2, R-CL-007).
JUDGE_CORE_DIRECTORY = "l9-ci-core-expense-guard"


def budget_scope_mode(repository: str) -> str:
    """The scope mode a declared budget is keyed on (CI-LAT-2, A-CL-004).

    ``on``: the budget bounds only a scoped run. Anything else, an unreadable
    policy included, keeps L1's meaning: the budget bounds the required phase
    on every judged event. An unreadable policy therefore keeps the time bound
    rather than dropping it.
    """

    try:
        return test_scope_mode(repository)
    except ScopeUnavailable:
        return "off"


def judge_scope_on(environ: MutableMapping[str, str]) -> bool:
    """Whether the expense judge's own policy reading is positively ``on``.

    The judge reads ``.l9/pr-test-scope.json`` from its Core checkout at
    ``workflow_sha`` for ``GITHUB_REPOSITORY``; this action reads its pinned
    copy, which can disagree. Only when the judge's file is present and says
    ``on`` (with no kill switch) for the identity the judge used did the judge
    grant no ``BUDGETED_FULL`` waiver, so only then may a full run drop the
    budget. Anything that cannot be established keeps the budget: a
    disagreement can time a full run out loudly, never pass it unbounded
    (R-CL-007).
    """

    temp = environ.get("RUNNER_TEMP", "").strip()
    identity = environ.get("GITHUB_REPOSITORY", "").strip()
    if not temp or not identity:
        return False
    policy = Path(temp) / JUDGE_CORE_DIRECTORY / ".l9" / "pr-test-scope.json"
    if not policy.is_file():
        return False
    try:
        return test_scope_mode(identity, policy) == "on"
    except ScopeUnavailable:
        return False


def compute_test_scope(
    workspace: Path,
    base: str,
    *,
    tree_diff: bool = False,
    relaxed: bool = False,
    max_files: int | None = None,
    folders: Sequence[str] = (),
    always_run: Sequence[str] = (),
    changed_first: bool = False,
) -> dict[str, object]:
    """Run ``tools/pr_test_scope.py`` against the checked-out revision.

    The head is the workspace HEAD: on a pull request that is GitHub's merge
    commit, whose first parent is the base, so ``base...HEAD`` is exactly the
    change even in the two-commit checkout org-ci makes. On a merge group it is
    the group's commit; org-ci fetches ``merge_group.base_sha`` beside it, and
    the tool's tree diff ``base..HEAD`` is the group's whole change. A base
    that is not local is the full phase.

    ``tree_diff`` (R2) diffs the two trees ``base..HEAD`` even where a merge
    base exists: from an earlier proven tree, the change is what differs from
    that tree, never what HEAD added since a common ancestor.

    ``max_files`` bounds the selection. It is never passed with ``tree_diff``: a delta
    that cannot be resolved must not look smaller than today's selection.
    """

    try:
        # Kept for the phase that reads the argsfile; the runner clears it.
        scratch = tempfile.mkdtemp(
            prefix="l9-pr-test-scope-", dir=os.environ.get("RUNNER_TEMP") or None
        )
        completed = _run_scope_tool(
            [
                sys.executable,
                "-I",
                str(TEST_SCOPE_TOOL),
                "--workspace",
                str(workspace),
                "--base",
                base,
                "--head",
                "HEAD",
                "--output-dir",
                scratch,
                *(["--tree-diff"] if tree_diff else []),
                *(["--relaxed"] if relaxed and not tree_diff else []),
                *(["--max-files", str(max_files)] if max_files else []),
                *(f"--excluded-folder={folder}" for folder in folders),
                *(f"--always-run={path}" for path in always_run),
                *(["--changed-first"] if changed_first else []),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=TEST_SCOPE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ScopeUnavailable(f"the scope tool did not finish: {error}") from error
    if completed.returncode != 0:
        raise ScopeUnavailable(
            f"the scope tool exited {completed.returncode}: "
            + (completed.stderr.strip().splitlines() or ["no output"])[-1]
        )
    try:
        decision = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise ScopeUnavailable(
            f"the scope tool printed no decision: {error}"
        ) from error
    if not isinstance(decision, dict) or decision.get("mode") not in {
        "full",
        "scoped",
        "none",
    }:
        raise ScopeUnavailable("the scope tool printed an unknown decision")
    return decision


def _record_shadow(decision: dict[str, object], record: dict[str, object]) -> None:
    """Copy the scope tool's shadow record into the scope record (record only).

    CI-SELECTIVE-REUSE L1 (docs/pr-test-scope-docs-data.md): a ``full``
    decision caused by a Make file that only lists test paths, a path added
    in a test directory, or documentation data no test names says what the
    scope would have been. Nothing here changes what runs.
    """

    shadow = decision.get("shadow")
    if not isinstance(shadow, dict):
        return
    record["shadow"] = shadow
    applied = decision.get("relaxed")
    if isinstance(applied, list):
        # The relaxed selection is this run's decision, not only a record.
        record["relaxed"] = applied
    causes = shadow.get("causes")
    named = ", ".join(str(cause) for cause in causes) if causes else "none"
    _summary(
        "pr-test-scope (shadow record, nothing changed): re-judged "
        f"{named}; would be {shadow.get('would')}"
    )


#: The fields of a reuse decision's ``base_proof`` the scope record keeps.
_BASE_PROOF_FIELDS = (
    "proven",
    "revision",
    "tree",
    "run_id",
    "receipt_sha256",
    "rule",
    "reason",
)


def base_proof(environ: MutableMapping[str, str]) -> dict[str, object] | None:
    """Whether this job's scope base was proven passed (receipt_reuse.py
    ``prove_base``), copied into the scope record. Record only: nothing here
    changes what runs. None when the decision holds no proof."""

    temp = environ.get("RUNNER_TEMP", "").strip()
    path = Path(temp) / REUSE_DECISION_FILE if temp else None
    if path is None or not path.is_file():
        return None
    try:
        decision = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(decision, dict)
        or decision.get("schema") != REUSE_DECISION_SCHEMA
    ):
        return None
    proof = decision.get("base_proof")
    if not isinstance(proof, dict):
        return None
    return {field: proof.get(field) for field in _BASE_PROOF_FIELDS}


def _summarise_base_proof(proof: object) -> None:
    """One summary line on whether the scope base was proven passed."""

    if not isinstance(proof, dict):
        return
    revision = proof.get("revision")
    short = revision[:12] if isinstance(revision, str) else "unknown"
    if proof.get("proven") is True:
        _summary(
            f"pr-test-scope: base {short} proven by merge_group run "
            f"{proof.get('run_id')} ({proof.get('rule')}); record only"
        )
    else:
        _summary(
            f"pr-test-scope: base {short} unproven ({proof.get('reason')}); record only"
        )


def reuse_delta(
    workspace: Path, environ: MutableMapping[str, str]
) -> tuple[dict[str, object] | None, str]:
    """The R2 delta base of this job's reuse decision, or ``(None, reason)``.

    Accepted only when the decision is Core's schema, did not reuse, and names
    a full source run, receipt digest, revision and tree; the revision must be
    in the workspace and have exactly that tree (receipt_reuse.py proved the
    tree from GitHub's git database and the source passed on it).
    """

    temp = environ.get("RUNNER_TEMP", "").strip()
    if not temp:
        return None, "no runner temp"
    path = Path(temp) / REUSE_DECISION_FILE
    if not path.is_file():
        return None, "no reuse decision"
    try:
        decision = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return None, f"the reuse decision is unreadable: {error}"
    if (
        not isinstance(decision, dict)
        or decision.get("schema") != REUSE_DECISION_SCHEMA
    ):
        return None, "the reuse decision is not " + REUSE_DECISION_SCHEMA
    delta = decision.get("delta")
    if decision.get("reused") is not False or delta is None:
        return None, "no delta base"
    if not isinstance(delta, dict):
        return None, "the delta is not an object"
    run_id = delta.get("source_run_id")
    digest = delta.get("source_receipt_sha256")
    revision = delta.get("prev_revision")
    tree = delta.get("prev_tree")
    if (
        not isinstance(run_id, int)
        or isinstance(run_id, bool)
        or not isinstance(digest, str)
        or not _RECEIPT_SHA256.fullmatch(digest)
        or not isinstance(revision, str)
        or not _FULL_SHA.fullmatch(revision)
        or not isinstance(tree, str)
        or not _FULL_SHA.fullmatch(tree)
    ):
        return None, "the delta does not name a full source"
    try:
        completed = subprocess.run(
            ["git", "-C", str(workspace), "rev-parse", "--verify", "--quiet",
             f"{revision}^{{tree}}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=TEST_SCOPE_TIMEOUT_SECONDS,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"the delta revision could not be read: {error}"
    if completed.returncode != 0:
        return None, f"the delta revision {revision} is not in the workspace"
    if completed.stdout.strip() != tree:
        return None, f"the delta revision {revision} does not have the proven tree"
    return {
        "source_run_id": run_id,
        "source_receipt_sha256": digest,
        "prev_revision": revision,
        "prev_tree": tree,
    }, ""


def _selected_count(decision: dict[str, object]) -> int:
    selected = decision.get("selected")
    return len(selected) if isinstance(selected, list) else 0


def delta_is_smaller(current: dict[str, object], delta: dict[str, object]) -> bool:
    """R2's choice between two sound selections: ``none`` wins, then
    ``scoped`` beats ``full``, then fewer selected files. A tie keeps today's."""

    rank = {"none": 0, "scoped": 1, "full": 2}
    mine, theirs = rank[str(delta["mode"])], rank[str(current["mode"])]
    if mine != theirs:
        return mine < theirs
    if mine == 1:
        return _selected_count(delta) < _selected_count(current)
    return False


def _write_delta_used(
    environ: MutableMapping[str, str], delta: dict[str, object]
) -> None:
    temp = environ.get("RUNNER_TEMP", "").strip()
    if not temp:
        return
    with contextlib.suppress(OSError):
        (Path(temp) / REUSE_DELTA_USED_FILE).write_text(
            json.dumps(
                {
                    "source_run_id": delta["source_run_id"],
                    "source_receipt_sha256": delta["source_receipt_sha256"],
                    "prev_revision": delta["prev_revision"],
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )


def _seal_delta_used(
    environ: MutableMapping[str, str], delta: dict[str, object] | None
) -> None:
    """Make the delta-used marker say what this process decided (F-682-14).

    ``_apply_delta`` writes the marker before the final phase, and that phase
    runs the repository's own recipes, which can delete or rewrite a file in
    ``RUNNER_TEMP``. The key step reads the marker after verification, so it
    is written again here, from memory, once every phase has ended: present
    with the source when the delta selection ran, absent otherwise.
    """

    temp = environ.get("RUNNER_TEMP", "").strip()
    if not temp:
        return
    if delta is not None:
        _write_delta_used(environ, delta)
        return
    with contextlib.suppress(OSError):
        (Path(temp) / REUSE_DELTA_USED_FILE).unlink(missing_ok=True)


def read_reuse_delta(
    workspace: Path, repository: str, environ: MutableMapping[str, str]
) -> tuple[dict[str, object] | None, str]:
    """:func:`reuse_delta`, read only where the delta can be used.

    The delta is a second selection for a scoped event. A merge group and
    every other full-suite event runs the whole suite (CI-TEST-SCOPE), and
    scope ``off``, the kill switch and an unreadable policy run the phase as
    before, so none of them opens the decision file (F-682-13). ``on`` and
    ``shadow`` read it; ``shadow`` only reports.
    """

    event = environ.get("GITHUB_EVENT_NAME", "").strip()
    if event not in TEST_SCOPE_EVENTS or event in FULL_SUITE_EVENTS:
        return None, f"event {event or 'unknown'} takes no delta"
    try:
        mode = test_scope_mode(repository)
    except ScopeUnavailable as error:
        return None, f"scope unavailable: {error}"
    if mode == "off":
        return None, "scope off for this repository"
    return reuse_delta(workspace, environ)


def pull_request_test_budget(repository: str, event_name: str) -> int | None:
    """Seconds a pull request's tests may take before the rest is the nightly's.

    Rule A, for a repository whose tests are back on its pull requests
    (:func:`defers_test_phase`) and whose whole suite is nightly: Core's own
    ceiling, or the lower one of its entry (:func:`test_limit`), whatever the consumer
    declares. ``None`` everywhere else, an unreadable policy included.
    """

    try:
        if (
            event_name == "pull_request"
            and test_phase_nightly()
            and not defers_test_phase(repository, event_name)
            and merge_group_scoped(repository)
        ):
            return test_limit(repository, TEST_CEILING_KEY)[0]
    except ScopeUnavailable:
        pass
    return None


def excluded_folders(
    repository: str, event_name: str, classes: Path | None = None
) -> list[str]:
    """The folders whose tests ``repository``'s suite leaves out on purpose, for a pull
    request that tests under Core's ceiling; ``[]`` for every other run.

    They are the ``test_exclusions`` paths of Core's ``.l9/pr-classes.json`` that name a
    whole folder. A path that names one file declares that some of its tests do not run:
    the file stays selectable. An unreadable declaration excludes nothing.
    """

    if pull_request_test_budget(repository, event_name) is None:
        return []
    from analyze_receipt import exclusions_in

    path = CORE_PR_CLASSES if classes is None else classes
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    return [
        glob
        for exclusion in exclusions_in(text, repository)[0]
        for glob in exclusion.paths
        if glob.endswith("/**")
    ]


def always_run_tests(
    workspace: Path, repository: str, environ: MutableMapping[str, str]
) -> list[str]:
    """The repository's own always-run files (``tools/pr_always_run.py``), read before any
    phase runs, for a pull request that tests under Core's ceiling; ``[]`` otherwise.

    A list that cannot be used is a :class:`ContractError`: the check fails.
    """

    event = environ.get("GITHUB_EVENT_NAME", "").strip()
    if pull_request_test_budget(repository, event) is None:
        return []
    from pr_always_run import AlwaysRunError, load

    try:
        base = scope_base(event, environ, workspace)
    except ScopeUnavailable:
        base = ""
    try:
        return load(workspace, base, excluded_folders(repository, event))
    except AlwaysRunError as error:
        raise ContractError(str(error)) from error


def always_run_option(
    workspace: Path, always_run: Sequence[str], environ: MutableMapping[str, str]
) -> str:
    """``PYTEST_ADDOPTS`` for a run of the always-run files alone."""

    from pr_always_run import write_argsfile

    scratch = tempfile.mkdtemp(
        prefix="l9-pr-always-run-", dir=environ.get("RUNNER_TEMP") or None
    )
    argsfile = write_argsfile(workspace, always_run, Path(scratch))
    return f"{environ.get(TEST_SCOPE_ENV, '').strip()} @{argsfile}".strip()


def always_run_unfinished(
    phase: str, always_run: Sequence[str], workspace: Path
) -> list[str]:
    """What a phase did not prove of the always-run files: the tests no session reported,
    or the file where no session says which tests it holds.

    A file is proven when its sessions reported every test of it that any of them selected,
    and no stop cut the end of one: a later session that was cut is not excused by an
    earlier one that selected less. A
    session names its tests from its own rootdir, so a pytest that a test starts
    elsewhere never proves a file of the same name.
    """

    def of(path: str, ids: object, rootdir: object) -> list[str] | None:
        if not isinstance(ids, list):
            return None
        name = path
        if isinstance(rootdir, str) and rootdir:
            name = os.path.relpath(
                os.path.realpath(workspace / path), os.path.realpath(rootdir)
            )
        return [
            f"{path}{str(ident)[len(name) :]}"
            for ident in ids
            if str(ident).startswith(f"{name}::")
        ]

    unfinished: list[str] = []
    for path in always_run:
        held: dict[str, None] = {}
        proven: set[str] = set()
        for session in _stopped_sessions(phase) or []:
            outcomes = session.get("outcomes")
            left = outcomes.get("unreported") if isinstance(outcomes, dict) else None
            root = session.get("rootdir")
            selected = of(path, session.get("items"), root)
            unreported = of(path, left, root)
            unended = of(path, session.get("unended", []), root)
            held.update(dict.fromkeys(selected or []))
            if selected and unreported is not None and unended is not None:
                proven.update(set(selected) - {*unreported, *unended})
        unfinished += [ident for ident in held if ident not in proven] or (
            [] if held else [path]
        )
    return unfinished


def _defer_unclear(event: str, repository: str, record: dict[str, object]) -> bool:
    """Record that an unclear pull request leaves its whole suite to the nightly.

    Rule A (founder decision 2026-12-23): :func:`full_suite_argv` then keeps the
    bounded phase. An unreadable policy defers nothing.
    """

    if pull_request_test_budget(repository, event) is None:
        return False
    record["whole_suite"] = "nightly"
    return True


def plan_test_scope(
    workspace: Path,
    repository: str,
    environ: MutableMapping[str, str],
    record: dict[str, object] | None = None,
    delta_base: tuple[dict[str, object] | None, str] | None = None,
    proven_base: tuple[dict[str, object] | None] | None = None,
    always_run: Sequence[str] = (),
) -> tuple[str, str]:
    """``(action, addopts)`` for the final test phase.

    ``always_run`` is :func:`always_run_tests` as read before any phase ran. The scope
    tool puts those files in front of a selection; a ``full`` decision cannot name them,
    and :func:`run_test_phase` then runs them on their own first.

    ``proven_base`` is ``(base_proof(environ),)`` as read before any phase ran
    (``run_v2``, F-685-5); without it the decision file is read now.

    ``delta_base`` is :func:`read_reuse_delta` as read before any phase ran
    (``run_v2``); without it the decision file is read now. It is never
    applied on a merge group, which returns ``full`` before the delta.

    ``action`` is ``full`` (run the phase as before), ``scoped`` (run it with
    ``addopts`` as PYTEST_ADDOPTS) or ``none`` (skip it: no affected test).
    A ``full`` with ``addopts`` is the bounded catalog under Core's ceiling,
    run with coverage off (docs/pr-test-scope.md).
    Only a ``pull_request`` in a repository Core has ``on`` can return
    anything but ``full``; ``shadow`` reports what ``on`` would do. A merge
    group is always ``full`` and never runs the scope tool (CI-TEST-SCOPE); its
    record still carries the repository's mode, so an ``on`` repository runs
    the facade's whole suite (:func:`full_suite_argv`).
    """

    if record is None:
        record = {}
    record.update(
        {
            "scope_mode": "off",
            "action": "full",
            "reason": "",
            "selected_files": None,
            "selected_paths": None,
            "total_files": None,
            "rule": "current_base",
            "base_proof": (
                proven_base[0] if proven_base is not None else base_proof(environ)
            ),
        }
    )
    event = environ.get("GITHUB_EVENT_NAME", "").strip()
    if event not in TEST_SCOPE_EVENTS:
        record["reason"] = f"event {event or 'unknown'} is never scoped"
        return "full", ""
    _summarise_base_proof(record.get("base_proof"))
    try:
        mode = test_scope_mode(repository)
        record["scope_mode"] = mode
        if mode == "off":
            record["reason"] = "scope off for this repository"
            return "full", ""
        if event in FULL_SUITE_EVENTS and not merge_group_scoped(repository):
            record["reason"] = f"a {event} always runs the whole suite"
            _summary(f"pr-test-scope: full test phase ({record['reason']})")
            return "full", ""
        if event in FULL_SUITE_EVENTS:
            # D6: the whole suite runs nightly. The merge group is scoped to
            # its own change on its merge commit; receipt reuse stays off.
            record["whole_suite"] = "nightly"
        base = ""
        try:
            base = scope_base(event, environ, workspace)
        finally:
            if mode == "on" and event not in FULL_SUITE_EVENTS:
                _plan_script_tests(workspace, repository, base, record)
        # The default call is unchanged; only a repository whose relaxed
        # selection is activated, or whose pull requests test under Core's
        # ceiling, passes an option.
        options: dict[str, Any] = {}
        if mode == "on" and test_scope_relaxed(repository):
            options["relaxed"] = True
        every: dict[str, Any] = {}
        if mode == "on" and pull_request_test_budget(repository, event) is not None:
            options["max_files"] = test_limit(repository, TEST_FILES_KEY)[0]
            for key in TEST_LIMITS:
                if problem := test_limit(repository, key)[1]:
                    _summary(f"pr-test-scope: {problem}")
            if folders := excluded_folders(repository, event):
                every["folders"] = folders
            if always_run:
                every["always_run"] = record["always_run"] = list(always_run)
            every["changed_first"] = True
            options.update(every)
        decision = compute_test_scope(workspace, base, **options)
    except ScopeUnavailable as error:
        _summary(f"pr-test-scope: full test phase ({error})")
        record["reason"] = f"scope unavailable: {error}"
        _defer_unclear(event, repository, record)
        return "full", ""
    if isinstance(decision.get("bounded"), dict):
        # Kept when a delta replaces this selection too: what it left out still ran nowhere.
        record["bounded"] = decision["bounded"]
        record["whole_suite"] = "nightly"
    decision = _apply_delta(
        workspace, environ, mode, decision, record, delta_base, every
    )
    action = str(decision["mode"])
    catalog_no_cov = False
    reason = str(decision.get("reason", ""))
    selected = decision.get("selected") or []
    total = decision.get("total") or 0
    count = len(selected) if isinstance(selected, list) else 0
    record.update({"reason": reason, "selected_files": count, "total_files": total})
    _record_shadow(decision, record)
    if changed_tests := decision.get("changed_tests"):
        record["changed_tests"] = changed_tests
    if isinstance(left := decision.get("changed_tests_left"), list) and left:
        record["changed_tests_left"] = left
        _name_changed_tests("the selection left to the nightly", left)
    if isinstance(selected, list) and all(isinstance(path, str) for path in selected):
        # The receipt restricts the expected test set to exactly these files.
        record["selected_paths"] = sorted(selected)
    if action == "scoped":
        argsfile = str(decision.get("argsfile") or "")
        if not argsfile or not Path(argsfile).is_file():
            _summary("pr-test-scope: full test phase (the scope wrote no argsfile)")
            return "full", ""
        coverage = "; coverage off" if decision.get("no_cov") else ""
        effect = f"run {count} of {total} test file(s) ({reason}){coverage}"
    elif action == "none":
        effect = f"skip the test phase (scope: no affected tests; {reason})"
    elif _defer_unclear(event, repository, record):
        catalog_no_cov = action == "full" and decision.get("no_cov") is True
        coverage = "; coverage off" if catalog_no_cov else ""
        effect = (
            f"run the bounded catalog; the whole suite is nightly ({reason}){coverage}"
        )
    else:
        effect = f"run the full test phase ({reason})"
    if mode == "shadow":
        _summary(f"pr-test-scope (shadow, nothing changed): would {effect}")
        record["shadow_action"] = action
        return "full", ""
    _summary(f"pr-test-scope: {effect}")
    record["action"] = action
    if action in ("scoped", "none"):
        # CCVC L3: the scope tool's selection is the test set (positional in the
        # argsfile), so the receipt may hold the run to it.
        record["selection"] = SELECTION_AUTHORITATIVE
    if action == "scoped":
        existing = environ.get(TEST_SCOPE_ENV, "").strip()
        option = f"@{decision['argsfile']}"
        return "scoped", f"{existing} {option}".strip()
    if catalog_no_cov:
        existing = environ.get(TEST_SCOPE_ENV, "").strip()
        return action, f"{existing} {NO_COVERAGE_OPTION}".strip()
    return action, ""


def _apply_delta(
    workspace: Path,
    environ: MutableMapping[str, str],
    mode: str,
    current: dict[str, object],
    record: dict[str, object],
    delta_base: tuple[dict[str, object] | None, str] | None = None,
    every: dict[str, Any] | None = None,
) -> dict[str, object]:
    """R2: the smaller of today's selection and the change since this pull
    request's proven tree. ``shadow`` reports the delta and keeps today's."""

    delta, why = delta_base or reuse_delta(workspace, environ)
    if delta is None:
        record["delta_reason"] = why
        return current
    record["delta_source_run_id"] = delta["source_run_id"]
    try:
        other = compute_test_scope(
            workspace, str(delta["prev_revision"]), tree_diff=True, **(every or {})
        )
    except ScopeUnavailable as error:
        record["delta_reason"] = f"delta scope unavailable: {error}"
        return current
    record["delta_action"] = other["mode"]
    record["delta_selected_files"] = _selected_count(other)
    if not delta_is_smaller(current, other):
        record["delta_reason"] = "today's selection is no larger"
        return current
    if mode != "on":
        record["delta_reason"] = f"scope {mode}: reported only"
        return current
    record["rule"] = "delta_scope"
    record["delta_reason"] = (
        f"run {delta['source_run_id']} passed {delta['prev_revision']}; "
        "only the change since that tree is tested"
    )
    _summary(
        f"pr-test-scope: R2 delta from run {delta['source_run_id']} "
        f"({delta['prev_revision'][:12] if isinstance(delta['prev_revision'], str) else ''})"
    )
    _write_delta_used(environ, delta)
    return other


@contextlib.contextmanager
def _phase_environment(name: str, value: str) -> Iterator[None]:
    """Set one variable for the phase's subprocess only, then restore it."""

    saved = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = saved


def scope_misfired(error: PhaseError) -> bool:
    """True when a scoped phase failed because of the scope itself."""

    if isinstance(error, PhaseBudgetExceeded):
        return False
    text = "".join(error.tail)
    return any(pattern.search(text) for pattern in _SCOPE_MISFIRES)


def run_test_phase(
    phase: str,
    argv: list[str],
    workspace: Path,
    budget: int | None,
    scope: tuple[str, str],
    *,
    budget_scoped_only: bool = False,
    full_argv: list[str] | None = None,
    grace: int = 0,
    always_run: bool = False,
    first: str = "",
) -> bool:
    """The final test phase, scoped when ``scope`` says so.

    A scoped run that fails because of the scope (:func:`scope_misfired`) runs
    again unscoped, and that run's result is the phase's. Any other failure of
    the scoped run is the phase's failure: those tests are affected by the
    change and failed.

    With ``budget_scoped_only`` (a repository Core has ``on``, CI-LAT-2) the
    budget bounds the scoped run alone; a full phase, and the unscoped rerun
    after a misfire, run without it, so a fallback never times out.

    ``full_argv`` is what a full phase runs (CCVC L3 fail-safe): on a scoped
    event in a repository Core has ``on``, :func:`full_suite_argv` makes it the
    facade's whole suite, never the consumer's bounded catalog. It defaults to
    ``argv``.

    With ``grace`` the ``budget`` covers both runs of a misfire together. Returns
    whether the scoped run misfired.

    ``first`` are the pytest options of the repository's always-run files, for a phase that
    is not scoped: they run before it, inside the same budget. Where ``always_run`` files
    are part of a selection, that run is never replaced by an unscoped one, which may not
    hold them: its failure is the phase's.
    """

    started = time.monotonic()
    full_budget = None if budget_scoped_only else budget
    stop = {"grace": grace} if grace else {}
    full = argv if full_argv is None else full_argv
    action, addopts = scope
    if action == "none":
        print(f"phase {phase} skipped: scope: no affected tests", flush=True)
        return False
    if first and action != "scoped":
        print(f"+ {' '.join(argv)} (the always-run tests first)", flush=True)
        with _phase_environment(TEST_SCOPE_ENV, first):
            run_phase(phase, argv, workspace, budget=budget, **stop)
        if budget is not None:
            budget = max(1, budget - int(time.monotonic() - started))
            full_budget = None if budget_scoped_only else budget
            started = time.monotonic()
    if action != "scoped":
        if full != argv:
            print(
                "+ " + " ".join(full) + " (scope fail-safe: the whole suite)",
                flush=True,
            )
        if not addopts:
            _run_full_phase(phase, full, argv, workspace, full_budget, **stop)
            return False
    try:
        with _phase_environment(TEST_SCOPE_ENV, addopts):
            run_phase(phase, argv, workspace, budget=budget, **stop)
    except PhaseError as error:
        if not scope_misfired(error):
            raise
        if always_run and action == "scoped":
            _summary(
                f"pr-test-scope: the scoped {phase} failed; it holds the always-run "
                "tests, so no unscoped run replaces it"
            )
            raise
        _summary(
            f"pr-test-scope: the scoped {phase} failed because of the scope; "
            "running the full test phase"
        )
        if grace and full_budget is not None:
            full_budget = max(1, full_budget - int(time.monotonic() - started))
        _run_full_phase(phase, full, argv, workspace, full_budget, **stop)
        return True
    return False


def _run_full_phase(
    phase: str,
    full: list[str],
    argv: list[str],
    workspace: Path,
    budget: int | None,
    **stop: int,
) -> None:
    """Run the full phase; signal the whole suite when Core escalated to it.

    ``full != argv`` only when :func:`full_suite_argv` chose the facade's whole
    suite in place of the bounded phase. Only that run carries
    ``L9_CORE_TEST_SCOPE=full``; a full phase that is the phase itself runs
    without it, exactly as before.
    """
    if full == argv:
        run_phase(phase, full, workspace, budget=budget, **stop)
        return
    with _phase_environment(CORE_TEST_SCOPE_ENV, CORE_TEST_SCOPE_FULL):
        run_phase(phase, full, workspace, budget=budget, **stop)


def full_suite_argv(facade: str, phase: str, record: dict[str, object]) -> list[str]:
    """What the final phase runs when it is not scoped (CCVC L3 fail-safe).

    On a ``pull_request`` or ``merge_group`` in a repository Core has ``on``,
    a make-v2 consumer's ``test-fast`` is its bounded catalog. When the scope
    cannot be resolved (``full``), or a scoped run misfires, the phase runs the
    facade's ``test``: the whole suite, never the catalog alone. Every other
    case runs the phase itself, exactly as before.

    One exception (founder decision 2026-12-23, rule A): a repository whose pull
    requests test under Core's ceiling (:func:`pull_request_test_budget`) runs its
    bounded catalog, and the record's ``whole_suite: nightly`` says the rest did not.
    """

    event = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    repository = os.environ.get("L9_REPOSITORY_IDENTITY", "").strip()
    if pull_request_test_budget(repository, event) is not None:
        return ["make", phase]
    if (
        facade == "make-v2"
        and phase == FAST_TEST_PHASE
        and event in TEST_SCOPE_EVENTS
        and record.get("scope_mode") == "on"
    ):
        return ["make", "test"]
    return ["make", phase]


def run_v2(workspace: Path, facade: str = "make-v1", budget: int | None = None) -> None:
    """Execute the declared facade's phases in order, argv-only.

    The facade was verified byte-for-byte against this Core checkout before
    this runs, so each phase reaches exactly the repository's ``repo-<phase>``
    leaf. The first non-zero phase raises :class:`PhaseError` (its command,
    exit code and output tail), so later phases never run. No consumer
    Python is imported. The event is read after ``apply_event_context``, so
    a canary leg run as a push takes the push phases. ``facade`` and
    ``budget`` are the ones ``verify_v2`` already validated; the budget binds
    :func:`budgeted_phase` alone.
    """

    materialize_inherited(workspace)
    apply_consumer_environment(os.environ)
    # Core owns L9_CORE_TEST_SCOPE: no phase inherits it from the caller's
    # environment; only _run_full_phase sets it, for one run.
    os.environ.pop(CORE_TEST_SCOPE_ENV, None)
    # Core owns L9_ANALYZE_COVERAGE too: only the final test phase sets it.
    os.environ.pop(COVERAGE_ENV, None)
    # And L9_ANALYZE_FILE_SECONDS: only _report_environment sets it.
    os.environ.pop(FILE_SECONDS_ENV, None)
    # And L9_ANALYZE_TESTS_FIRST: only the final test phase sets it.
    os.environ.pop(TESTS_FIRST_ENV, None)
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    repository = os.environ.get("L9_REPOSITORY_IDENTITY", "").strip()
    bounded = None if budget is None else budgeted_phase(facade, event_name, repository)
    # CI-LAT-2 (A-CL-004, R-CL-007): a budget bounds only a scoped run when both
    # this action's policy and the judge's own reading are `on`; otherwise every
    # run keeps it (L1), so no judge waiver ever meets an unbudgeted full run.
    scoped_only = (
        budget is not None
        and budget_scope_mode(repository) == "on"
        and judge_scope_on(os.environ)
    )
    phases = v2_run_phases(
        facade, event_name, nightly=defers_test_phase(repository, event_name)
    )
    ceiling = validate_ceiling(event_name)
    if phases[-1] not in TEST_PHASES:
        # TEST-NIGHTLY: the record names where the test phase went, so the
        # receipt says it was moved, never that it is missing.
        write_scope_record(
            {
                "action": "nightly",
                "phase": FAST_TEST_PHASE if facade == "make-v2" else "test",
                "reason": (
                    f"the test phase does not run on {event_name or 'this event'}: "
                    "the nightly full suite runs it (TEST-NIGHTLY, "
                    "docs/test-phase-nightly.md)"
                ),
            }
        )
        print(
            f"TEST-NIGHTLY: no test phase on {event_name}; the nightly full suite runs it",
            flush=True,
        )
    # The reuse decision is read here, before any phase: the phases run the
    # repository's own make recipes, which can write RUNNER_TEMP and create
    # local commits, so a decision read after them proves nothing (F-681-3).
    delta_base = read_reuse_delta(workspace, repository, os.environ)
    # The base proof is record only, and it is read here for the same reason:
    # a recipe could otherwise write a "proven" proof into the record (F-685-5).
    proven_base = (base_proof(os.environ),)
    always_run = always_run_tests(workspace, repository, os.environ)
    final: dict[str, object] = {}
    ledger = PhaseLedger(phases)
    try:
        for phase in phases:
            argv = ["make", phase]
            phase_budget = budget if phase == bounded else None
            record = ledger.record(phase)
            if phase == phases[-1] and phase in TEST_PHASES:
                final = record
                scope = plan_test_scope(
                    workspace, repository, os.environ, record, delta_base, proven_base,
                    always_run=always_run,
                )  # fmt: skip
                first = ""
                if always_run and scope[0] == "full":
                    record["always_run"] = always_run
                    first = always_run_option(workspace, always_run, os.environ)
                nightly_after = pull_request_test_budget(repository, event_name)
                full_argv = full_suite_argv(facade, phase, record)
                if full_argv != argv:
                    record["full_suite"] = " ".join(full_argv)
                print("+", " ".join(argv), flush=True)
                run_reported_test_phase(
                    phase,
                    argv,
                    workspace,
                    nightly_after or phase_budget,
                    scope,
                    record,
                    budget_scoped_only=scoped_only and nightly_after is None,
                    full_argv=full_argv,
                    nightly_past_budget=nightly_after is not None,
                    first=first,
                )
                continue
            print("+", " ".join(argv), flush=True)
            if phase == VALIDATE_PHASE and ceiling is not None:
                run_ceilinged_phase(phase, argv, workspace, ceiling, record)
                ledger.write()
                continue
            run_reported_phase(
                phase,
                functools.partial(
                    run_phase, phase, argv, workspace, budget=phase_budget
                ),
                record,
                workspace,
            )
            ledger.write()
    finally:
        ledger.write()
        # After every phase: the marker is what this process decided, whatever
        # a recipe did to the file in between (F-682-14).
        _seal_delta_used(
            os.environ,
            delta_base[0] if final.get("rule") == "delta_scope" else None,
        )


#: The status of a verified generated site (``docs/generated-site.md``).
STATUS_GENERATED_SITE = "generated_site"
#: astro reports usage unless this is set; a check sends nothing.
ASTRO_TELEMETRY_ENV = "ASTRO_TELEMETRY_DISABLED"


def run_generated_site(workspace: Path) -> tuple[str, str]:
    """Judge a claimed generated site and run its phases.

    Returns the ``status`` and, for a failure, why. A repository that holds
    tests is ``not_applicable`` here: the class says nothing about it and the
    caller treats it as any repository without a contract. A phase that fails
    raises :class:`PhaseError`, as any repository's phase does.
    """

    outcome = generated_site.inspect(workspace)
    if outcome.state in (generated_site.HAS_TESTS, generated_site.NOT_CLAIMED):
        return "not_applicable", "; ".join(outcome.reasons)
    apply_consumer_environment(os.environ)
    ledger = PhaseLedger(generated_site.PHASES)
    integrity = ledger.record(generated_site.INTEGRITY_PHASE)
    refused = outcome.state == generated_site.REFUSED
    integrity["phase_status"] = "fail" if refused else "pass"
    ledger.write()
    scope: dict[str, object] = {"action": STATUS_GENERATED_SITE, "phase": None}
    ran = [generated_site.INTEGRITY_PHASE]
    note = "not built"
    try:
        if refused:
            return "fail", "; ".join(outcome.reasons)
        print(
            f"generated site: {outcome.files} files as published (sourceDigest "
            f"{outcome.source_digest[:12]}); no test suite exists",
            flush=True,
        )
        with _phase_environment(ASTRO_TELEMETRY_ENV, "1"):
            for phase, command in generated_site.COMMANDS.items():
                argv = list(command)
                print("+", " ".join(argv), flush=True)
                ran.append(phase)
                run_reported_phase(
                    phase,
                    functools.partial(run_phase, phase, argv, workspace),
                    ledger.record(phase),
                    workspace,
                )
                ledger.write()
        note, warn = generated_site.qualification(workspace, outcome.source_digest)
        if warn:
            print(f"::warning title=Generated site::{note}")
    finally:
        ledger.write()
        scope["reason"] = (
            "a generated site holds no test suite (docs/generated-site.md); "
            f"validations run: {', '.join(ran)}; {note}"
        )
        write_scope_record(scope)
        _summary(str(scope["reason"]))
    return STATUS_GENERATED_SITE, ""


COMPOSER_WORKFLOW = Path(".github/workflows/governance-pr.yml")
COMPOSER_REPOSITORY = "https://github.com/Quantum-L9/Cursor-Governance.git"
COMPOSER_FILES = (
    "ops/scripts/compose_pr_body.py",
    "ops/scripts/org_dotgithub.py",
)
COMPOSER_PIN = re.compile(
    r"^ *COMPOSER: Quantum-L9/Cursor-Governance@([0-9a-f]{40}) *$",
    re.MULTILINE,
)
COMPOSER_TIMEOUT_SECONDS = 60


class ComposerError(RuntimeError):
    """Raised when a declared composer pin cannot be fetched."""


def composer_pin(workflow_text: str) -> str | None:
    """Return the single composer pin, ``None`` when the line is absent.

    More than one pin is an error: the consumer's own fetch treats that file
    the same way, and a guessed pin would fetch the wrong files.
    """

    pins = COMPOSER_PIN.findall(workflow_text)
    if not pins:
        return None
    if len(pins) != 1:
        raise ComposerError(
            f"governance-pr.yml: expected exactly one COMPOSER pin, found {len(pins)}"
        )
    return pins[0]


def _redact(text: str, token: str) -> str:
    if token and token in text:
        return text.replace(token, "[redacted]")
    return text


def fetch_composer(pin: str, destination: Path, token: str) -> None:
    """Fetch only the two composer files at ``pin`` into ``destination``.

    The git child receives the token as a header via ``github_auth_env`` and
    never as an argument. ``destination`` matches the layout
    ``SEED_COMPOSER_ROOT`` consumers already read.
    """

    auth_env = github_auth_env(token)
    with tempfile.TemporaryDirectory(prefix="l9-composer-git-") as scratch:

        def git(*args: str, binary: bool = False) -> subprocess.CompletedProcess[bytes]:
            try:
                completed = subprocess.run(
                    ["git", "-C", scratch, *args],
                    capture_output=True,
                    check=False,
                    timeout=COMPOSER_TIMEOUT_SECONDS,
                    env=auth_env,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise ComposerError(f"cannot run git: {error}") from error
            if not binary and completed.returncode != 0:
                detail = _redact(
                    completed.stderr.decode("utf-8", "replace").strip(), token
                )
                raise ComposerError(detail or f"git {args[0]} failed")
            return completed

        git("init", "-q")
        git(
            "fetch",
            "-q",
            "--depth=1",
            "--no-tags",
            COMPOSER_REPOSITORY,
            pin,
        )
        for relative in COMPOSER_FILES:
            shown = git("show", f"FETCH_HEAD:{relative}", binary=True)
            if shown.returncode != 0:
                detail = _redact(shown.stderr.decode("utf-8", "replace").strip(), token)
                raise ComposerError(
                    f"cannot read {relative}: {detail or 'git show failed'}"
                )
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(shown.stdout)
    (destination / ".pin").write_text(f"{pin}\n", encoding="utf-8")


def prefetch_composer(workspace: Path, destination: Path) -> int:
    """Fetch the pinned composer when the workspace declares exactly one pin.

    Pops the read token before returning, including on failure. A workspace
    with no ``governance-pr.yml``, or one with no COMPOSER line, writes an
    empty ``seed-root`` and does not fetch. A present pin that cannot be
    fetched fails this step so the verify step never runs consumer code with
    the token, and never runs it against a missing composer.
    """

    token = os.environ.pop(READ_TOKEN_ENV, "").strip()
    workflow = workspace / COMPOSER_WORKFLOW
    if not workflow.is_file():
        _write_output("seed-root", "")
        return 0
    try:
        pin = composer_pin(workflow.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ComposerError) as exc:
        print(f"::error::composer prefetch: {exc}", file=sys.stderr)
        return 1
    if pin is None:
        _write_output("seed-root", "")
        return 0
    try:
        fetch_composer(pin, destination, token)
    except ComposerError as exc:
        print(f"::error::composer prefetch: {exc}", file=sys.stderr)
        return 1
    _write_output("seed-root", str(destination))
    print(f"composer prefetch: {pin} -> {destination}")
    return 0


def snapshot_registry(destination: Path) -> int:
    """Write the live registry to ``destination``; never fails the job.

    On any read failure the destination is removed so the verify step falls
    back to its own live read and fails closed there exactly as before.
    """

    token = os.environ.pop(READ_TOKEN_ENV, "").strip()
    try:
        text = fetch_live_registry(token)
        parse_registry_members(text)
    except RegistryError as exc:
        destination.unlink(missing_ok=True)
        print(f"::warning::registry snapshot unavailable ({exc})", file=sys.stderr)
        return 0
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text, encoding="utf-8")
    print(f"registry snapshot: {REGISTRY_URL} {REGISTRY_REF} -> {destination}")
    return 0


# Unresolved merge conflicts: git writes `<<<<<<< <label>`, optionally a
# diff3 base section opened by `||||||| <label>`, then `=======` alone, then
# `>>>>>>> <label>`, each at column 0. Only a complete block is reported, so
# a lone `=======` (a text rule) or a quoted marker never is.
_MARKER_OPEN = re.compile(r"^<{7}(?: |$)")
_MARKER_BASE = re.compile(r"^\|{7}(?: |$)")
_MARKER_SPLIT = re.compile(r"^={7}$")
_MARKER_CLOSE = re.compile(r"^>{7}(?: |$)")


def conflict_marker_blocks(text: str) -> list[int]:
    """1-based line numbers of each complete conflict block's opening marker."""
    found: list[int] = []
    opened: int | None = None
    split = False
    for number, line in enumerate(text.splitlines(), start=1):
        if _MARKER_OPEN.match(line):
            opened, split = number, False
        elif opened is not None and _MARKER_BASE.match(line):
            continue
        elif opened is not None and _MARKER_SPLIT.match(line):
            split = True
        elif opened is not None and split and _MARKER_CLOSE.match(line):
            found.append(opened)
            opened, split = None, False
    return found


# The marker scan reads the tree through its own handle on subprocess.run, so
# it stays distinct from phase execution (the `make` calls that tests observe
# by replacing `subprocess.run`). It runs git read-only and never consumer code.
_run_git = subprocess.run

# Never part of the repository under analysis: git metadata and the SDK
# runtime Core provisions into the workspace (`.l9/runtime`).
_UNSCANNED = (".git", ".l9/runtime")

# Documentation is never generic code-quality scope (Quantum-L9/.github
# ADR-0021; AGENTS.md §67): a conflict block quoted in a guide, or an example
# merge, is prose. Root-anchored, so a nested `docs/` holding code is scanned.
_DOCUMENTATION = "docs"


def _is_documentation(relative: str) -> bool:
    return relative == _DOCUMENTATION or relative.startswith(_DOCUMENTATION + "/")


def _candidate_files(workspace: Path) -> list[str]:
    """Tracked files of a git work tree; every file of a plain directory.

    A git work tree is read with ``git ls-files`` so untracked and ignored
    files are left out. A directory that is not a work tree has no tracked
    set, so every file in it is a candidate.
    """
    inside = _run_git(
        ["git", "-C", str(workspace), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        check=False,
    )
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return sorted(
            path.relative_to(workspace).as_posix()
            for path in workspace.rglob("*")
            if path.is_file()
            and not any(
                path.relative_to(workspace).as_posix() == prefix
                or path.relative_to(workspace).as_posix().startswith(prefix + "/")
                for prefix in _UNSCANNED
            )
        )
    listing = _run_git(
        ["git", "-C", str(workspace), "ls-files", "-z", "--cached"],
        capture_output=True,
        check=False,
    )
    if listing.returncode != 0:
        raise RuntimeError(
            "cannot list tracked files: "
            + listing.stderr.decode("utf-8", "replace").strip()
        )
    return [
        raw.decode("utf-8", "surrogateescape")
        for raw in listing.stdout.split(b"\0")
        if raw
    ]


def conflict_markers(workspace: Path) -> list[tuple[str, int]]:
    """(path, line) of every unresolved conflict block in a text file.

    Raises ``RuntimeError`` when a work tree's file list cannot be read: an
    unreadable tree is never reported clean.
    """
    found: list[tuple[str, int]] = []
    for relative in _candidate_files(workspace):
        if _is_documentation(relative):
            continue
        path = workspace / relative
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192] or b"<<<<<<<" not in data:
            continue
        text = data.decode("utf-8", "replace")
        found.extend((relative, line) for line in conflict_marker_blocks(text))
    return found


def _temporary_roots() -> tuple[str, ...]:
    """The only directories a command-line destination may live under.

    action.yml always passes a path under ``$RUNNER_TEMP``; outside Actions the
    system temporary directory plays that role.
    """

    roots = [os.environ.get("RUNNER_TEMP", ""), tempfile.gettempdir()]
    return tuple(os.path.realpath(root) for root in roots if root)


def contained_destination(raw: str) -> Path | None:
    """``raw`` resolved, when it lies inside a temporary root; else ``None``.

    The destination comes from the command line, so it is normalised (symlinks
    and ``..`` resolved) and must stay inside ``$RUNNER_TEMP`` or the system
    temporary directory before anything is written or removed there.
    """

    resolved = os.path.realpath(raw)
    for root in _temporary_roots():
        if os.path.commonpath([root, resolved]) == root and resolved != root:
            return Path(resolved)
    return None


def verify_generated_site(workspace: Path, repository: str, mode: str) -> bool:
    """Verify a claimed generated site and record the typed outcome. ``False``
    when it holds tests: the caller then treats it as any other repository."""

    clear_failure_sidecar()
    detail: object
    try:
        apply_event_context(workspace, repository, os.environ)
        status, detail = run_generated_site(workspace)
        failure = FAILURE_CONTRACT if status == "fail" else FAILURE_NONE
    except subprocess.CalledProcessError as exc:
        status, failure, detail = "fail", FAILURE_COMMAND, exc
        report_phase_failure(exc, workspace)
    except (EventContextError, OSError) as exc:
        status, failure, detail = "fail", FAILURE_INFRASTRUCTURE, exc
    if status == "not_applicable":
        print(f"generated site: not applied, the repository holds tests ({detail})")
        return False
    _record(
        present=False,
        status=status,
        mode=mode,
        version=CONTRACT_ABSENT,
        failure=failure,
    )
    if status == "fail":
        print(
            f"repository verification: FAIL ({failure}; {mode}; generated site; "
            f"{detail})",
            file=sys.stderr,
        )
        if failure == FAILURE_CONTRACT:
            print(f"::error title=Generated site refused::{detail}")
        return True
    print(
        f"repository verification: GENERATED_SITE ({mode}; "
        f"{' + '.join(generated_site.PHASES)}; no test suite exists)"
    )
    return True


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--snapshot-registry":
        snapshot = contained_destination(sys.argv[2])
        if snapshot is None:
            os.environ.pop(READ_TOKEN_ENV, None)
            print(
                "::warning::registry snapshot unavailable (destination outside "
                f"the runner temporary directory: {sys.argv[2]!r})",
                file=sys.stderr,
            )
            return 0
        return snapshot_registry(snapshot)
    if len(sys.argv) == 3 and sys.argv[1] == "--prefetch-composer":
        workspace = Path(os.environ.get("L9_REPOSITORY_WORKSPACE", ".")).resolve()
        composer = contained_destination(sys.argv[2])
        if composer is None:
            os.environ.pop(READ_TOKEN_ENV, None)
            print(
                "::error::composer prefetch: destination outside the runner "
                f"temporary directory: {sys.argv[2]!r}",
                file=sys.stderr,
            )
            return 1
        return prefetch_composer(workspace, composer)
    os.environ.pop(READ_TOKEN_ENV, None)
    reset_analyze_report()
    PHASE_DURATIONS.reset()
    withheld = report_external_checkout()
    workspace = Path(os.environ.get("L9_REPOSITORY_WORKSPACE", ".")).resolve()
    contract = workspace / CONTRACT_PATH
    repository = os.environ.get("L9_REPOSITORY_IDENTITY", "").strip()

    try:
        mode = resolve_enforcement(load_policy(), repository)
    except (PolicyError, RegistryError) as exc:
        _record(
            present=contract.is_file(),
            status="fail",
            mode="unresolved",
            version="unknown",
            failure=FAILURE_INFRASTRUCTURE,
        )
        print(f"repository verification: FAIL (infrastructure; {exc})", file=sys.stderr)
        return 0

    # Before any contract decision: a tracked file with an unresolved merge
    # conflict fails every governed repository, contract or not.
    try:
        markers = conflict_markers(workspace)
    except (OSError, RuntimeError) as exc:
        _record(
            present=contract.is_file(),
            status="fail",
            mode=mode,
            version="unknown",
            failure=FAILURE_INFRASTRUCTURE,
        )
        print(f"repository verification: FAIL (infrastructure; {exc})", file=sys.stderr)
        return 0
    if markers:
        for relative, line in markers:
            print(
                f"::error file={relative},line={line}::unresolved merge conflict "
                "(<<<<<<< / ======= / >>>>>>>)"
            )
        _record(
            present=contract.is_file(),
            status="fail",
            mode=mode,
            version="unknown",
            failure=FAILURE_CONTRACT,
        )
        print(
            "repository verification: FAIL (contract; "
            f"{len(markers)} unresolved merge conflict block(s) in tracked files)",
            file=sys.stderr,
        )
        return 0

    if not contract.is_file():
        # P0 C.1 G1: migration mode admits a repository that has no contract,
        # never a change that deletes the one its base declared.
        # A generated site has none in either mode, so the same holds for it.
        failure, reason = FAILURE_NONE, ""
        site = generated_site.claims(workspace)
        try:
            if (mode == MIGRATION_MODE or site) and contract_removed(
                workspace, os.environ
            ):
                failure = FAILURE_CONTRACT
                reason = (
                    "contract removed; the base declares .l9/repo-workflow.json "
                    "and this change deletes it"
                )
        except ContractBaseUnknown as exc:
            failure = FAILURE_INFRASTRUCTURE
            reason = f"infrastructure; contract presence at the base is unknown: {exc}"
        if failure != FAILURE_NONE:
            _record(
                present=False,
                status="fail",
                mode=mode,
                version=CONTRACT_ABSENT,
                failure=failure,
            )
            print(f"repository verification: FAIL ({reason})", file=sys.stderr)
            return 0
        if site and verify_generated_site(workspace, repository, mode):
            return 0
        if mode == MIGRATION_MODE:
            _record(
                present=False,
                status="not_applicable",
                mode=mode,
                version=CONTRACT_ABSENT,
                failure=FAILURE_NONE,
            )
            print(
                "repository verification: NOT_APPLICABLE "
                "(migration mode; .l9/repo-workflow.json absent)"
            )
        else:
            _record(
                present=False,
                status="fail",
                mode=mode,
                version=CONTRACT_ABSENT,
                failure=FAILURE_CONTRACT,
            )
            print(
                "repository verification: FAIL (contract; required mode and "
                ".l9/repo-workflow.json absent)",
                file=sys.stderr,
            )
        return 0

    try:
        apply_event_context(workspace, repository, os.environ)
    except (EventContextError, OSError) as exc:
        _record(
            present=True,
            status="fail",
            mode=mode,
            version="unknown",
            failure=FAILURE_INFRASTRUCTURE,
        )
        print(f"repository verification: FAIL (infrastructure; {exc})", file=sys.stderr)
        return 0

    version = CONTRACT_INVALID
    ran = "setup + validate + check + test"
    clear_failure_sidecar()
    try:
        document = load_contract(contract)
        version = classify_contract(document)
        if version == CONTRACT_V2:
            verify_v2(workspace, mode)
            facade = str(document.get("facade", "make-v1"))
            run_v2(workspace, facade, declared_test_budget(document))
            event = os.environ.get("GITHUB_EVENT_NAME", "").strip()
            identity = os.environ.get("L9_REPOSITORY_IDENTITY", "").strip()
            ran = " + ".join(
                v2_run_phases(facade, event, nightly=defers_test_phase(identity, event))
            )
            for sentence in stopped_phases():
                ran += f"; {sentence}"
            if stopped_for_nightly():
                ran += f"; {stopped_report()}"
        elif mode == REQUIRED_MODE:
            raise ContractError(
                "a V1 contract is not admitted in required mode; declare the "
                "l9.repo-execution/v2 contract"
            )
        else:
            run_v1(workspace)
    except subprocess.CalledProcessError as exc:
        failure = FAILURE_COMMAND
        detail: object = exc
        report_phase_failure(exc, workspace)
    except (ContractError, WorkflowError) as exc:
        failure = FAILURE_CONTRACT
        detail = exc
    except Exception as exc:
        failure = FAILURE_INFRASTRUCTURE
        detail = exc
    else:
        _record(
            present=True,
            status="pass",
            mode=mode,
            version=version,
            failure=FAILURE_NONE,
        )
        if withheld:
            print(
                f"repository verification: INCOMPLETE ({mode}; {version}; {ran} "
                f"passed; {EXTERNAL_GAP})"
            )
        else:
            print(f"repository verification: PASS ({mode}; {version}; {ran})")
        return 0

    # Expected repository-verification failures become typed evidence so the
    # existing SDK/Semgrep analysis can still finish. The workflow's final
    # enforcement step fails blocking profiles on any non-pass typed result.
    _record(present=True, status="fail", mode=mode, version=version, failure=failure)
    print(
        f"repository verification: FAIL ({failure}; {mode}; {version}; {detail})",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

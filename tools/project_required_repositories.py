#!/usr/bin/env python3
"""Project the repositories Core requires a V2 contract from into the verifier policy.

Which repositories are L9 members is not Core's to decide. The canonical
answer is ``semantics/repository_registry.yaml`` in Quantum-L9/.github
(``l9.repository-registry/global@1``): "a repository is a member because it is
listed here with a class_ref", and an unlisted repository has no implied
membership. This tool makes ``required_repositories`` in the
run-repository-verification policy a projection of that registry instead of a
hand-maintained list:

* every entry listed in the registry's ``active_l9_scope.members`` with
  ``lifecycle`` ``current`` is required (Founder decision 2027-01-01:
  Foundation active-scope authority, v3.69.0); registered-but-inactive
  repositories and ``superseded``/``retired`` entries are not required.
  The active scope is recorded only in the Foundation registry: this
  tool derives it and never relists membership;
* the policy keeps its own ``schema`` and ``default_mode``; only
  ``required_repositories`` is projected;
* a receipt beside the policy records the exact source commit, path and
  sha256, the rule applied and the projected members, so the list is
  attributable and its drift is checkable.

The projection is non-canonical: the registry stays the authority. The policy
ships inside the pinned action (AGENTS.md §8), so a regenerated list reaches
the fleet only when org-ci.yml's Core action pins advance to a revision that
carries it (tools/advance_core_action_pins.py).

Usage:

    python3 tools/project_required_repositories.py --ref main           # fetch, write
    python3 tools/project_required_repositories.py --ref <sha> --check  # fetch, compare
    python3 tools/project_required_repositories.py --source FILE --commit <sha> [--check]
    python3 tools/project_required_repositories.py --verify             # offline consistency

Exit codes: ``0`` written or consistent, ``1`` drift or inconsistency, ``2``
invalid invocation or an unreadable/invalid source (fail closed).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github" / "actions" / "run-repository-verification"
POLICY = ACTION / "contract-policy.json"
RECEIPT = ACTION / "required-repositories.receipt.json"

SOURCE_REPOSITORY = "Quantum-L9/.github"
SOURCE_URL = "https://github.com/Quantum-L9/.github.git"
SOURCE_PATH = "semantics/repository_registry.yaml"
REGISTRY_SCHEMA = "l9.repository-registry/v1"
REGISTRY_ARTIFACT = "l9.repository-registry/global@1"
RECEIPT_SCHEMA = "l9.required-repositories-projection/v1"
LIFECYCLES = frozenset({"current", "superseded", "retired"})
REQUIRED_LIFECYCLE = "current"
# Quantum-L9/.github is private: the fetch authenticates with the ambient
# credential, first one set wins (GH_TOKEN, as gh uses it, then GITHUB_TOKEN).
TOKEN_ENVS = ("GH_TOKEN", "GITHUB_TOKEN")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
# A ref the fetch accepts: a commit SHA or a plain branch/tag name. It must not
# start with "-" (git would parse it as an option) and must not contain "..".
REF = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,254}$")


class ProjectionError(RuntimeError):
    """The source cannot be projected; the message names why (fail closed)."""


def project(registry: Any) -> list[str]:
    """Return the sorted ``owner/name`` coordinates the registry requires."""

    if not isinstance(registry, dict):
        raise ProjectionError("registry must be a mapping")
    if registry.get("schema") != REGISTRY_SCHEMA:
        raise ProjectionError(f"registry schema must be {REGISTRY_SCHEMA!r}")
    if (
        registry.get("artifact_id") != REGISTRY_ARTIFACT
        or registry.get("canonical") is not True
    ):
        raise ProjectionError(f"registry must be the canonical {REGISTRY_ARTIFACT}")
    entries = registry.get("repositories")
    if not isinstance(entries, list) or not entries:
        raise ProjectionError("registry lists no repositories")
    scope = registry.get("active_l9_scope")
    if not isinstance(scope, dict):
        raise ProjectionError(
            "registry names no active_l9_scope; the Foundation active scope "
            "(v3.69.0) is the only membership source and is missing"
        )
    scope_members = scope.get("members")
    if (
        not isinstance(scope_members, list)
        or not scope_members
        or not all(isinstance(member, str) and member for member in scope_members)
    ):
        raise ProjectionError("active_l9_scope.members must be a non-empty id list")
    if len(scope_members) != len(set(scope_members)):
        raise ProjectionError("active_l9_scope.members lists an id more than once")
    active_ids = frozenset(scope_members)
    ids: set[str] = set()
    coordinates: set[str] = set()
    required: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ProjectionError("every registry entry must be a mapping")
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not entry_id or entry_id in ids:
            raise ProjectionError(
                f"registry entry id {entry_id!r} is missing or duplicated"
            )
        ids.add(entry_id)
        coordinate = entry.get("coordinate")
        if not isinstance(coordinate, dict) or coordinate.get("provider") != "github":
            raise ProjectionError(f"{entry_id}: coordinate must name provider github")
        owner, name = coordinate.get("organization"), coordinate.get("repository")
        if not (isinstance(owner, str) and NAME.fullmatch(owner)):
            raise ProjectionError(f"{entry_id}: invalid organization {owner!r}")
        if not (isinstance(name, str) and NAME.fullmatch(name)):
            raise ProjectionError(f"{entry_id}: invalid repository {name!r}")
        full_name = f"{owner}/{name}"
        # The verifier matches case-insensitively, so two coordinates that
        # differ only in case would be one repository there: refuse them.
        if full_name.casefold() in coordinates:
            raise ProjectionError(f"{entry_id}: coordinate {full_name} is duplicated")
        coordinates.add(full_name.casefold())
        class_ref = entry.get("class_ref")
        if not isinstance(class_ref, str) or not class_ref:
            raise ProjectionError(f"{entry_id}: every member needs a class_ref")
        lifecycle = entry.get("lifecycle")
        if lifecycle not in LIFECYCLES:
            raise ProjectionError(f"{entry_id}: unknown lifecycle {lifecycle!r}")
        if entry_id in active_ids and lifecycle == REQUIRED_LIFECYCLE:
            required.append(full_name)
    unknown = active_ids - ids
    if unknown:
        raise ProjectionError(
            "active_l9_scope names unregistered repositories: "
            + ", ".join(sorted(unknown))
        )
    inactive = active_ids - {
        entry_id
        for entry_id in active_ids
        if any(
            isinstance(entry, dict)
            and entry.get("id") == entry_id
            and entry.get("lifecycle") == REQUIRED_LIFECYCLE
            for entry in entries
        )
    }
    if inactive:
        raise ProjectionError(
            "active_l9_scope members without lifecycle current: "
            + ", ".join(sorted(inactive))
        )
    if not required:
        raise ProjectionError("registry has no active repositories to require")
    return sorted(required, key=str.casefold)


def members_digest(members: list[str]) -> str:
    return hashlib.sha256(("\n".join(members) + "\n").encode()).hexdigest()


def render(
    members: list[str], policy: dict[str, Any], source: bytes, commit: str
) -> tuple[str, str]:
    """Return the projected policy text and its receipt text."""

    if not HEX40.fullmatch(commit):
        raise ProjectionError(
            f"source commit must be 40 lowercase hex characters, got {commit!r}"
        )
    projected = {**policy, "required_repositories": members}
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "non_canonical": True,
        "source": {
            "repository": SOURCE_REPOSITORY,
            "path": SOURCE_PATH,
            "commit": commit,
            "sha256": hashlib.sha256(source).hexdigest(),
            "artifact_id": REGISTRY_ARTIFACT,
        },
        "rule": (
            f"id in active_l9_scope.members and lifecycle == {REQUIRED_LIFECYCLE}"
        ),
        "generated_by": "tools/project_required_repositories.py",
        "members": members,
        "members_sha256": members_digest(members),
    }
    return (
        json.dumps(projected, indent=2) + "\n",
        json.dumps(receipt, indent=2) + "\n",
    )


def fetch(ref: str) -> tuple[bytes, str]:
    """Read the registry at ``ref`` over git; return its bytes and exact commit.

    Every git failure, a timeout included, is a ProjectionError, so an
    unreadable source exits 2 and is never mistaken for drift.
    """

    try:
        return _fetch(ref)
    except subprocess.SubprocessError as exc:
        raise ProjectionError(f"cannot read {SOURCE_REPOSITORY}@{ref}: {exc}") from exc


def ambient_token() -> str:
    """The first non-empty ambient GitHub credential, or ``""``."""

    for name in TOKEN_ENVS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def git_env(token: str) -> dict[str, str]:
    """Environment that authenticates git to https://github.com/ with ``token``.

    The header travels through GIT_CONFIG_COUNT/KEY/VALUE, so it is on no
    command line, in no URL and in no stored config. Without a token git keeps
    the caller's own credential helpers and never prompts.
    """

    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not token:
        return env
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    inherited = env.get("GIT_CONFIG_COUNT", "0") or "0"
    if not inherited.isdigit():
        raise ProjectionError(
            f"GIT_CONFIG_COUNT must be a non-negative integer, got {inherited!r}"
        )
    index = int(inherited)
    env[f"GIT_CONFIG_KEY_{index}"] = "http.https://github.com/.extraheader"
    env[f"GIT_CONFIG_VALUE_{index}"] = f"AUTHORIZATION: basic {basic}"
    env["GIT_CONFIG_COUNT"] = str(index + 1)
    return env


def checked_ref(ref: str) -> str:
    """``ref`` when it is a plain branch, tag or commit name; else ProjectionError."""

    if not REF.fullmatch(ref) or ".." in ref or ref.endswith((".lock", "/", ".")):
        raise ProjectionError(
            f"--ref must be a branch, tag or commit name, got {ref!r}"
        )
    return ref


def _fetch(ref: str) -> tuple[bytes, str]:
    ref = checked_ref(ref)
    token = ambient_token()
    env = git_env(token)
    with tempfile.TemporaryDirectory(prefix="l9-registry-") as tmp:
        store = Path(tmp) / "store.git"
        steps = (
            ["git", "init", "--quiet", "--bare", str(store)],
            [
                "git",
                "--git-dir",
                str(store),
                "fetch",
                "--quiet",
                "--depth",
                "1",
                "--",
                SOURCE_URL,
                ref,
            ],
        )
        for argv in steps:
            proc = subprocess.run(
                argv, capture_output=True, text=True, timeout=120, env=env
            )
            if proc.returncode:
                hint = (
                    ""
                    if token
                    else f" ({SOURCE_REPOSITORY} is private: set GH_TOKEN or GITHUB_TOKEN"
                    " to a token that can read it)"
                )
                raise ProjectionError(
                    f"cannot fetch {SOURCE_REPOSITORY}@{ref}{hint}: "
                    f"{proc.stderr.strip()[-300:]}"
                )
        commit = subprocess.run(
            ["git", "--git-dir", str(store), "rev-parse", "FETCH_HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()
        blob = subprocess.run(
            ["git", "--git-dir", str(store), "show", f"{commit}:{SOURCE_PATH}"],
            capture_output=True,
            timeout=30,
        )
        if blob.returncode:
            raise ProjectionError(
                f"{SOURCE_REPOSITORY}@{commit[:12]} has no {SOURCE_PATH}"
            )
        return blob.stdout, commit


def verify() -> list[str]:
    """Offline consistency: the policy list is exactly the receipt's members."""

    problems = []
    policy = json.loads(POLICY.read_text(encoding="utf-8"))
    receipt = json.loads(RECEIPT.read_text(encoding="utf-8"))
    members = receipt.get("members")
    if receipt.get("schema") != RECEIPT_SCHEMA:
        problems.append(f"receipt schema must be {RECEIPT_SCHEMA!r}")
    if not isinstance(members, list) or not members:
        problems.append("receipt lists no members")
        return problems
    if receipt.get("members_sha256") != members_digest(members):
        problems.append("receipt members_sha256 does not match its members")
    if members != sorted(members, key=str.casefold):
        problems.append("receipt members are not in canonical order")
    source = receipt.get("source", {})
    if (
        source.get("repository") != SOURCE_REPOSITORY
        or source.get("path") != SOURCE_PATH
    ):
        problems.append("receipt does not name the canonical registry")
    if not HEX40.fullmatch(str(source.get("commit", ""))):
        problems.append("receipt source commit is not a full SHA")
    if policy.get("required_repositories") != members:
        problems.append(
            "policy required_repositories differs from the receipt's projected members"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Project required repositories from the L9 registry."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--ref", help="Quantum-L9/.github ref to read the registry at")
    source.add_argument(
        "--source", type=Path, help="a local copy of repository_registry.yaml"
    )
    source.add_argument(
        "--verify", action="store_true", help="offline policy/receipt consistency"
    )
    parser.add_argument(
        "--commit",
        help="the .github commit --source was read at (required with --source)",
    )
    parser.add_argument(
        "--check", action="store_true", help="compare instead of writing"
    )
    args = parser.parse_args(argv)

    if args.verify:
        problems = verify()
        for problem in problems:
            print(f"FAIL: {problem}", file=sys.stderr)
        if not problems:
            print("PASS: required_repositories matches its registry projection receipt")
        return 1 if problems else 0
    try:
        if args.source is not None:
            if not args.commit:
                parser.error("--source needs --commit")
            raw, commit = args.source.read_bytes(), args.commit
        else:
            raw, commit = fetch(args.ref)
        members = project(yaml.safe_load(raw))
        policy_text, receipt_text = render(
            members, json.loads(POLICY.read_text(encoding="utf-8")), raw, commit
        )
    except (ProjectionError, OSError, yaml.YAMLError, json.JSONDecodeError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    if args.check:
        drift = [
            path.relative_to(ROOT).as_posix()
            for path, text in ((POLICY, policy_text), (RECEIPT, receipt_text))
            if not path.exists() or path.read_text(encoding="utf-8") != text
        ]
        for path in drift:
            print(
                f"FAIL: {path} drifts from {SOURCE_REPOSITORY}@{commit[:12]}",
                file=sys.stderr,
            )
        if not drift:
            print(
                f"PASS: {len(members)} required repositories match {SOURCE_REPOSITORY}@{commit[:12]}"
            )
        return 1 if drift else 0
    POLICY.write_text(policy_text, encoding="utf-8")
    RECEIPT.write_text(receipt_text, encoding="utf-8")
    print(
        f"WROTE: {len(members)} required repositories from {SOURCE_REPOSITORY}@{commit[:12]}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

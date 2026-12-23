"""Release runner discovery: which repositories does today's run release?

The org-CI required workflow runs only on ``pull_request`` in consumer
repositories (operator evidence 2026-11-15: topology PR #66 merged with no
``push`` run), so releasing on push inside it is impossible. Releases are run
instead by ``.github/workflows/release-runner.yml``, Core's reusable workflow,
which the factory repository (``Quantum-L9/l9-repo-template``, holder of the
repo-birth App credential) calls on a dispatch or on its release-prep event.
This module decides its targets:

``all``       every ``lifecycle: current`` member of the canonical L9 repository
              registry (``Quantum-L9/.github`` ``semantics/repository_registry.yaml``,
              read by Core's one registry reader) that is not archived or
              disabled, is not Core itself, and carries ``.l9/release.json`` on
              its default branch.
``one``       exactly the one named repository, which must be a current member
              and carry the declaration; anything else is refused.

That is the ``registry`` discovery mode, the default. The ``organization``
mode is registry-free enrollment (REL-REGISTRY-FREE, after l9-deploy ADR-0008:
the candidate's own committed contract enrolls it, and the platform holds no
list of candidates). Its candidates are the owner's repositories the existing
repo-birth App installation can already read (``GET /installation/repositories``),
less every repository that is archived or disabled, refused
(``REFUSED_REPOSITORIES``), or classified ``superseded`` or ``retired`` by the
canonical registry. The registry is read there only to exclude: it remains the
lifecycle authority and never enrolls, and an unlisted repository is eligible
(ADR-040's completeness check owns that violation). An unreadable registry
fails the run closed, because lifecycle cannot then be proven.

In ``registry`` mode the workflow mints its discovery token for exactly the
member list. In ``organization`` mode it mints the same read-only token
(``contents:read``, ``metadata:read``) across the installation, and safety
comes instead from the refusal list, the lifecycle exclusion and validating
each declaration against ``l9.release/v1`` at discovery, in both modes.

Discovery never fails as a whole because one repository's probe failed: that
repository is reported in ``errors`` and the rest are released. The workflow's
final job fails when ``errors`` is non-empty, so nothing is silently skipped.
Each target then gets its own job, its own one-repository installation token,
and its own concurrency group.

    python3 -m tools.l9_release.runner members --owner ORG [--repository NAME]
    python3 -m tools.l9_release.runner organization --owner ORG [--repository NAME]
    python3 -m tools.l9_release.runner discover --owner ORG --members a,b [--strict]
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import pathlib
import re
import sys
import tempfile
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass, field
from types import ModuleType

from .config import (
    ADAPTER_VERSION_AUTHORITY,
    CONFIG_PATH,
    REFUSED_REPOSITORIES,
    parse_config,
)
from .errors import ReleaseInfrastructureError, ReleaseRefused
from .github import Transport, default_transport

CORE_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
PAGE_SIZE = 100
MAX_PAGES = 50
# Registry lifecycles that exclude a repository from organization discovery.
EXCLUDED_LIFECYCLES = frozenset({"superseded", "retired"})
# The one organization whose installation listing may enrol repositories.
ORGANIZATION_OWNER = "Quantum-L9"


@dataclass(frozen=True)
class Target:
    repository: str
    default_branch: str


@dataclass
class Discovery:
    targets: list[Target] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def outputs(self) -> dict[str, str]:
        matrix = [
            {
                "repository": t.repository,
                "name": t.repository.split("/", 1)[1],
                "default_branch": t.default_branch,
            }
            for t in self.targets
        ]
        return {
            "matrix": json.dumps({"include": matrix}, separators=(",", ":")),
            "count": str(len(matrix)),
            "errors": json.dumps(self.errors, separators=(",", ":")),
        }


class OrgClient:
    def __init__(self, transport: Transport, api_url: str | None = None) -> None:
        self.transport = transport
        self.api = (
            api_url or os.environ.get("GITHUB_API_URL") or "https://api.github.com"
        ).rstrip("/")

    def _get(self, path: str) -> tuple[int, object]:
        response = self.transport.request("GET", f"{self.api}{path}")
        if response.status == 404:
            return 404, None
        if response.status != 200:
            raise ReleaseInfrastructureError(f"GET {path}: HTTP {response.status}")
        return 200, response.json()

    def repository(self, full_name: str) -> dict[str, object] | None:
        status, document = self._get(f"/repos/{full_name}")
        if status == 404:
            return None
        if not isinstance(document, dict):
            raise ReleaseInfrastructureError(f"{full_name}: malformed repository")
        return document

    def declaration(self, full_name: str, ref: str) -> bool:
        """Whether ``.l9/release.json`` exists at ``ref``, validated as ``l9.release/v1``.

        ``False`` when the file is absent. A file that is present but is not a
        valid declaration raises ``ReleaseRefused``, so it is reported, never
        silently treated as undeclared.
        """

        query = urllib.parse.urlencode({"ref": ref})
        status, document = self._get(
            f"/repos/{full_name}/contents/{CONFIG_PATH}?{query}"
        )
        if status == 404:
            return False
        if (
            not isinstance(document, dict)
            or document.get("type") != "file"
            or document.get("encoding") != "base64"
            or not isinstance(document.get("content"), str)
        ):
            raise ReleaseRefused(f"{full_name}: {CONFIG_PATH} is not a regular file")
        try:
            raw = base64.b64decode(document["content"], validate=False)
            parsed = json.loads(raw.decode("utf-8"))
        except ValueError as error:  # JSON, base64 and UTF-8 errors are all ValueError
            raise ReleaseRefused(
                f"{full_name}: {CONFIG_PATH} is not readable JSON: {error}"
            ) from error
        adapter = parsed.get("adapter") if isinstance(parsed, dict) else None
        if adapter is not None and not isinstance(adapter, str):
            # parse_config tests `adapter in <dict>`; an unhashable value (a
            # list or object) would raise TypeError there and escape
            # discover()'s per-repository isolation (Codex review on #544).
            raise ReleaseRefused(
                f"{full_name}: {CONFIG_PATH}: adapter must be one of "
                f"{sorted(ADAPTER_VERSION_AUTHORITY)}, got {adapter!r}"
            )
        try:
            parse_config(parsed)
        except ReleaseRefused as error:
            raise ReleaseRefused(f"{full_name}: {error}") from error
        return True

    def installation_repositories(self) -> list[dict[str, object]]:
        """Every repository the discovery token's App installation can read."""

        found: list[dict[str, object]] = []
        for page in range(1, MAX_PAGES + 1):
            items, total = self._installation_page(page)
            found.extend(items)
            if len(items) < PAGE_SIZE or len(found) >= total:
                if len(found) != total:
                    raise ReleaseInfrastructureError(
                        f"installation listing returned {len(found)} of {total}"
                    )
                return found
        raise ReleaseInfrastructureError(
            f"installation listing exceeds {MAX_PAGES * PAGE_SIZE} repositories"
        )

    def _installation_page(self, page: int) -> tuple[list[dict[str, object]], int]:
        """One validated page of ``GET /installation/repositories``."""

        query = urllib.parse.urlencode({"per_page": PAGE_SIZE, "page": page})
        status, document = self._get(f"/installation/repositories?{query}")
        if status != 200 or not isinstance(document, dict):
            raise ReleaseInfrastructureError(
                "installation repository listing is unavailable"
            )
        items = document.get("repositories")
        total = document.get("total_count")
        if not isinstance(items, list) or not isinstance(total, int):
            raise ReleaseInfrastructureError(
                "installation repository listing is malformed"
            )
        for item in items:
            if not isinstance(item, dict):
                raise ReleaseInfrastructureError(
                    f"installation repository entry is malformed: {item!r}"
                )
        return items, total


def _probe(item: dict[str, object], owner: str) -> Target | None:
    full_name = item.get("full_name")
    branch = item.get("default_branch")
    if not isinstance(full_name, str) or not isinstance(branch, str) or not branch:
        raise ReleaseInfrastructureError(f"repository entry is malformed: {item!r}")
    if full_name.split("/", 1)[0].lower() != owner.lower():
        return None
    if item.get("archived") or item.get("disabled"):
        return None
    if full_name.lower() in REFUSED_REPOSITORIES:
        return None
    return Target(repository=full_name, default_branch=branch)


def registry_module() -> ModuleType:
    """Core's one registry reader (run-repository-verification, AGENTS.md §24)."""

    path = CORE_ROOT / ".github/actions/run-repository-verification/run.py"
    spec = importlib.util.spec_from_file_location("l9_registry_reader", path)
    if spec is None or spec.loader is None:
        raise ReleaseInfrastructureError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def current_members(registry_text: str, owner: str, reader: ModuleType) -> list[str]:
    """Names of the owner's ``lifecycle: current`` registry members, Core excluded."""

    try:
        members = reader.parse_registry_members(registry_text)
    except reader.RegistryError as error:
        raise ReleaseInfrastructureError(f"registry unreadable: {error}") from error
    names = sorted(
        {
            coordinate.split("/", 1)[1]
            for coordinate, lifecycle in members
            if lifecycle == "current"
            and coordinate.split("/", 1)[0].lower() == owner.lower()
            and coordinate.lower() not in REFUSED_REPOSITORIES
        },
        key=str.lower,
    )
    if not names:
        raise ReleaseInfrastructureError(f"registry lists no current {owner} member")
    return names


def candidates(members: list[str], owner: str, dispatched: str | None) -> list[str]:
    """The repositories a run may touch: every member, or the one dispatched."""

    if not NAME.fullmatch(owner):
        raise ReleaseRefused(f"invalid owner {owner!r}")
    if not dispatched:
        return members
    name = dispatched.strip()
    if "/" in name:
        given_owner, _, name = name.partition("/")
        if given_owner.lower() != owner.lower():
            raise ReleaseRefused(f"{dispatched!r} is not a repository of {owner}")
    if not NAME.fullmatch(name):
        raise ReleaseRefused(f"invalid repository name {dispatched!r}")
    if f"{owner}/{name}".lower() in REFUSED_REPOSITORIES:
        raise ReleaseRefused(
            f"{owner}/{name} releases only through docs/release/tag-and-release.sh"
        )
    match = [member for member in members if member.lower() == name.lower()]
    if not match:
        raise ReleaseRefused(
            f"{owner}/{name} is not a current member of the L9 repository registry"
        )
    return match


def lifecycle_exclusions(registry_text: str, reader: ModuleType) -> dict[str, str]:
    """``owner/name`` (lowercased) to lifecycle, for every registry entry that
    the registry classifies ``superseded`` or ``retired``.

    The registry is read only to exclude, never to enrol. An unreadable
    registry raises: lifecycle cannot then be proven (L9-UNKNOWN-001).
    """

    try:
        members = reader.parse_registry_members(registry_text)
    except reader.RegistryError as error:
        raise ReleaseInfrastructureError(f"registry unreadable: {error}") from error
    return {
        coordinate.lower(): lifecycle
        for coordinate, lifecycle in members
        if lifecycle in EXCLUDED_LIFECYCLES
    }


REFUSED_REASON = "releases only through docs/release/tag-and-release.sh"


def _exclusion_reason(
    item: dict[str, object], key: str, excluded: dict[str, str]
) -> str | None:
    """Why an installation repository may not release, or ``None``."""

    if key in REFUSED_REPOSITORIES:
        return REFUSED_REASON
    if item.get("archived"):
        return "is archived"
    if item.get("disabled"):
        return "is disabled"
    if key in excluded:
        return f"is {excluded[key]} in the L9 repository registry"
    return None


def _installation_names(
    items: list[dict[str, object]], owner: str, excluded: dict[str, str]
) -> tuple[dict[str, str], dict[str, str]]:
    """The owner's installation repositories (lowercased name to name) and the
    exclusion reason of each one that may not release."""

    names: dict[str, str] = {}
    reasons: dict[str, str] = {}
    for item in items:
        full_name = item.get("full_name")
        if not isinstance(full_name, str) or "/" not in full_name:
            raise ReleaseInfrastructureError(f"repository entry is malformed: {item!r}")
        item_owner, _, name = full_name.partition("/")
        if item_owner.lower() != owner.lower():
            continue
        if not NAME.fullmatch(name):
            raise ReleaseInfrastructureError(f"invalid repository name {full_name!r}")
        names[name.lower()] = name
        reason = _exclusion_reason(item, full_name.lower(), excluded)
        if reason is not None:
            reasons[name.lower()] = reason
    return names, reasons


def _dispatched_name(dispatched: str, owner: str) -> str:
    """The bare repository name a dispatch names; refused if not ``owner``'s,
    malformed, or refused outright."""

    name = dispatched.strip()
    if "/" in name:
        given_owner, _, name = name.partition("/")
        if given_owner.lower() != owner.lower():
            raise ReleaseRefused(f"{dispatched!r} is not a repository of {owner}")
    if not NAME.fullmatch(name):
        raise ReleaseRefused(f"invalid repository name {dispatched!r}")
    if f"{owner}/{name}".lower() in REFUSED_REPOSITORIES:
        raise ReleaseRefused(f"{owner}/{name} {REFUSED_REASON}")
    return name


def organization_candidates(
    items: list[dict[str, object]],
    owner: str,
    excluded: dict[str, str],
    dispatched: str | None,
) -> list[str]:
    """Registry-free candidates: the owner's installation repositories that are
    not archived, disabled, refused, superseded or retired.

    A dispatched repository that fails any of those is refused with the reason;
    the declaration itself is checked by ``discover``.
    """

    if owner != ORGANIZATION_OWNER:
        raise ReleaseRefused(
            f"organization discovery is constrained to {ORGANIZATION_OWNER}, "
            f"not {owner!r}"
        )
    names, reasons = _installation_names(items, owner, excluded)
    if dispatched:
        name = _dispatched_name(dispatched, owner)
        if name.lower() not in names:
            raise ReleaseRefused(
                f"{owner}/{name} is not readable by the release App installation"
            )
        if name.lower() in reasons:
            raise ReleaseRefused(f"{owner}/{name} {reasons[name.lower()]}")
        return [names[name.lower()]]
    chosen = sorted((names[key] for key in names if key not in reasons), key=str.lower)
    if not chosen:
        raise ReleaseInfrastructureError(
            f"the release App installation reads no eligible {owner} repository"
        )
    return chosen


def discover(
    client: OrgClient, owner: str, names: list[str], strict: bool
) -> Discovery:
    """Probe each candidate for a valid ``.l9/release.json`` on its default branch.

    ``strict`` (a dispatched release) refuses a candidate that is missing,
    archived, undeclared or invalidly declared and lets a probe error fail the
    run. Otherwise a probe error or an invalid declaration is recorded against
    that repository and the rest continue; an absent declaration is skipped.
    """

    result = Discovery()
    for name in names:
        full_name = f"{owner}/{name}"
        try:
            document = client.repository(full_name)
            target = _probe(document, owner) if document is not None else None
            if target is None:
                if strict:
                    raise ReleaseRefused(
                        f"{full_name} is not visible, or is archived or disabled"
                    )
                continue
            if client.declaration(full_name, target.default_branch):
                result.targets.append(target)
            elif strict:
                raise ReleaseRefused(
                    f"{full_name} has no {CONFIG_PATH} on {target.default_branch}"
                )
        except ReleaseInfrastructureError as error:
            if strict:
                raise
            result.errors.append(f"{full_name}: {error}")
        except ReleaseRefused as error:
            if strict:
                raise
            result.errors.append(f"invalid declaration: {error}")
    return result


def _write_outputs(fields: dict[str, str]) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if not target:
        return
    with open(target, "a", encoding="utf-8") as stream:
        for key, value in fields.items():
            stream.write(f"{key}={value}\n")


def run(argv: Sequence[str] | None = None, transport: Transport | None = None) -> int:
    parser = argparse.ArgumentParser(prog="l9-release-runner")
    commands = parser.add_subparsers(dest="command", required=True)
    members = commands.add_parser("members")
    members.add_argument("--owner", required=True)
    members.add_argument("--repository", default="")
    members.add_argument("--registry-file", type=pathlib.Path)
    organization = commands.add_parser("organization")
    organization.add_argument("--owner", required=True)
    organization.add_argument("--repository", default="")
    organization.add_argument("--registry-file", type=pathlib.Path)
    find = commands.add_parser("discover")
    find.add_argument("--owner", required=True)
    find.add_argument("--members", required=True)
    find.add_argument("--strict", action="store_true")
    arguments = parser.parse_args(argv)

    if arguments.command in ("members", "organization"):
        chosen = _choose_candidates(arguments, transport)
        print("candidates: " + ", ".join(chosen))
        _write_outputs({"repositories": ",".join(chosen), "count": str(len(chosen))})
        return 0
    return _discover_command(arguments, transport)


def _confined(path: pathlib.Path) -> pathlib.Path:
    """``path`` resolved, refused unless it lies under an allowed directory.

    ``--registry-file`` is a CLI-named file (a test and operator override; the
    workflow never passes it). It must resolve inside the working directory,
    the runner's temp directory or the system temp directory; a path that
    escapes them is refused, never read (the same rule as
    ``tools/audit_core_toolchain.py`` ``confined``).
    """

    resolved = pathlib.Path(os.path.realpath(path))
    roots = [pathlib.Path.cwd(), pathlib.Path(tempfile.gettempdir())]
    runner_temp = os.environ.get("RUNNER_TEMP", "")
    if runner_temp:
        roots.append(pathlib.Path(runner_temp))
    for root in roots:
        base = pathlib.Path(os.path.realpath(root))
        if resolved == base or resolved.is_relative_to(base):
            return resolved
    raise ReleaseRefused(f"{path} is outside the working and temp directories")


def _read_registry(registry_file: pathlib.Path | None, reader: ModuleType) -> str:
    """The registry text: a given file, else Core's one registry reader."""

    if registry_file is not None:
        return _confined(registry_file).read_text(encoding="utf-8")
    try:
        return reader.fetch_registry()
    except reader.RegistryError as error:
        raise ReleaseInfrastructureError(str(error)) from error


def _choose_candidates(
    arguments: argparse.Namespace, transport: Transport | None
) -> list[str]:
    """Candidates for the ``members`` (registry) or ``organization`` command."""

    reader = registry_module()
    text = _read_registry(arguments.registry_file, reader)
    dispatched = arguments.repository or None
    if arguments.command == "members":
        return candidates(
            current_members(text, arguments.owner, reader), arguments.owner, dispatched
        )
    excluded = lifecycle_exclusions(text, reader)
    client = OrgClient(transport or default_transport())
    return organization_candidates(
        client.installation_repositories(), arguments.owner, excluded, dispatched
    )


def _discover_command(
    arguments: argparse.Namespace, transport: Transport | None
) -> int:
    names = [name for name in arguments.members.split(",") if name]
    for name in names:
        if not NAME.fullmatch(name):
            raise ReleaseRefused(f"invalid member name {name!r}")
    client = OrgClient(transport or default_transport())
    found = discover(client, arguments.owner, names, arguments.strict)
    for target in found.targets:
        print(f"release target: {target.repository} ({target.default_branch})")
    for problem in found.errors:
        print(f"::error::release discovery: {problem}")
    _write_outputs(found.outputs())
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return run(argv)
    except ReleaseRefused as error:
        print(f"l9-release-runner: refused: {error}", file=sys.stderr)
        return 1
    except ReleaseInfrastructureError as error:
        print(f"l9-release-runner: error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

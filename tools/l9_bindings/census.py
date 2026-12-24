"""``census``: every Quantum-L9 ``uses:`` reference in the organization, classified.

The engine converges the bindings it knows. This stage answers the other
question: which references exist that it does not know? It reads every
workflow of every organization repository at its default branch (the
contents API, with the same organization read token ``discover`` uses) and
classifies each reference to a Quantum-L9 producer:

``managed``
    A binding moves it. A Core reference in Core is a core-self pin; elsewhere
    it is a core-ref pin when Core's release plane admits that (repository,
    workflow) and permits that surface, or when the whole file is the
    organization's standard release workflow (``standard_release.py``);
    ``@v2`` follows the qualified revision
    through the tag the core-self path moves (AGENTS.md section 86). A
    non-Core reference is managed when ``.l9/binding-defaults.yaml``
    ``workflow_refs`` admits that exact edge.
``excepted``
    ``.l9/binding-defaults.yaml`` ``exceptions`` names it, with a kind, a
    reason and a date.
``obsolete``
    The repository is archived, or the reference is not one (a placeholder
    such as ``...@...``).
``broken``
    A Core surface absent at the reference's own ref and at the qualified
    revision: no move can repair it, so it is the consumer's defect to fix,
    and it is reported, never moved.
``unexplained``
    Anything else. For Core references this is the "no unexplained pins"
    gate the convergence report fails on; a reference to another producer
    that no binding admits is ``untracked``, reported and not gated (the
    founder's scope is Core's references).

Nothing is written anywhere: the census reads GitHub and Core's own history
and prints ``l9.binding-census/v1``.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime
import pathlib
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

import yaml

from . import core_ref, defaults, model, remote, standard_release

SCHEMA = "l9.binding-census/v1"
ORG = "Quantum-L9"
MANAGED = "managed"
EXCEPTED = "excepted"
OBSOLETE = "obsolete"
BROKEN = "broken"
UNEXPLAINED = "unexplained"
UNTRACKED = "untracked"
CLASSES = (MANAGED, EXCEPTED, OBSOLETE, BROKEN, UNEXPLAINED, UNTRACKED)
TAG = "v2"
RELEASE_PLANE = core_ref.RELEASE_PLANE

#: A ``uses:`` reference to any Quantum-L9 producer. The surface is captured
#: loosely (anything up to ``@``), so a malformed reference is seen and
#: classified rather than skipped.
USES = re.compile(
    r"^\s*(?:-\s*)?uses:\s*['\"]?(?P<producer>Quantum-L9/[A-Za-z0-9_.-]+)/"
    r"(?P<surface>[^@\s'\"]+)@(?P<ref>[^\s#'\"]+)",
    re.IGNORECASE,
)
SURFACE = re.compile(
    r"^\.github/(?:actions/[A-Za-z0-9._-]+|workflows/[A-Za-z0-9._-]+\.ya?ml)$"
)
WORKFLOW_SUFFIXES = (".yml", ".yaml")

#: (url, token) -> (status, body); converge._optional in production.
Reader = Callable[[str, str], tuple[int, Any]]


@dataclasses.dataclass(frozen=True)
class Reference:
    repository: str
    file: str
    line: int
    producer: str
    surface: str
    ref: str
    klass: str = UNEXPLAINED
    reason: str = ""

    @property
    def core(self) -> bool:
        return self.producer.lower() == model.CORE_REPOSITORY.lower()

    def as_dict(self) -> dict[str, object]:
        return {
            "repository": self.repository,
            "file": self.file,
            "line": self.line,
            "producer": self.producer,
            "surface": self.surface,
            "ref": self.ref,
            "class": self.klass,
            "reason": self.reason,
        }


def references(repository: str, file: str, text: str) -> list[Reference]:
    """Every Quantum-L9 ``uses:`` reference in one workflow's text."""
    found = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = USES.match(line)
        if match is None:
            continue
        producer = match.group("producer")
        # Normalise the owner's case; a repository name keeps its own.
        producer = f"{ORG}/{producer.split('/', 1)[1]}"
        found.append(
            Reference(
                repository=repository,
                file=file,
                line=number,
                producer=producer,
                surface=match.group("surface"),
                ref=match.group("ref"),
            )
        )
    return found


@dataclasses.dataclass(frozen=True)
class Admissions:
    """What Core's own policy says it manages, read from the engine's checkout."""

    core_ref: dict[tuple[str, str], frozenset[str]]
    workflow_refs: frozenset[tuple[str, str, str, str]]
    exceptions: tuple[defaults.Exception_, ...]
    standard: standard_release.StandardRelease | None = None

    @classmethod
    def load(
        cls,
        plane: pathlib.Path | None = None,
        policy: pathlib.Path | None = None,
    ) -> Admissions:
        # The field `core_ref` shadows the module inside this class body, so
        # the defaults are resolved here rather than in the signature.
        plane = plane or RELEASE_PLANE
        policy = policy or defaults.POLICY
        document: Any = yaml.safe_load(plane.read_text(encoding="utf-8"))
        entries = [
            *document["core_release"]["optional_integration_channel"]["consumers"],
            *document["consumer_release_engine"].get("engine_callers", []),
        ]
        admitted: dict[tuple[str, str], frozenset[str]] = {}
        for entry in entries:
            key = (str(entry["repository"]).lower(), str(entry["workflow"]))
            admitted[key] = admitted.get(key, frozenset()) | frozenset(
                entry.get("permitted_surfaces") or ()
            )
        raw: Any = yaml.safe_load(policy.read_text(encoding="utf-8"))
        edges = frozenset(
            (
                str(edge["consumer"]).lower(),
                str(edge["file"]),
                str(edge["producer"]).lower(),
                str(edge["workflow"]),
            )
            for edge in (raw.get("workflow_refs") or [])
        )
        return cls(
            admitted,
            edges,
            defaults.exceptions(policy),
            standard_release.parse(document, plane),
        )

    def standard_file(self, repository: str, file: str, text: str) -> bool:
        """Whether this whole file is an unlisted standard release workflow."""
        return (
            self.standard is not None
            and (repository.lower(), file) not in self.core_ref
            and self.standard.covers(repository, file, self.exceptions)
            and self.standard.fits(text)
        )


class CoreHistory:
    """Whether a Core surface exists at a ref, read from a Core clone."""

    def __init__(self, clone: pathlib.Path, qualified: str) -> None:
        self.clone = clone
        self.qualified = qualified
        self._cache: dict[tuple[str, str], bool] = {}

    def resolve(self, ref: str) -> str | None:
        if core_ref._full(ref):
            return ref
        listing = remote._git(
            ["ls-remote", core_ref.CORE_URL, f"refs/tags/{ref}", f"refs/heads/{ref}"],
            None,
        )
        for line in listing.stdout.splitlines():
            sha, _, _ = line.partition("\t")
            if core_ref._full(sha):
                return sha
        return None

    def has(self, surface: str, ref: str) -> bool | None:
        """True or False when known; None when the ref cannot be read."""
        key = (surface, ref)
        if key in self._cache:
            return self._cache[key]
        sha = self.resolve(ref)
        if sha is None:
            return None
        try:
            core_ref.fetch_revision(self.clone, sha)
        except core_ref.CoreRefError:
            # A full SHA origin will not serve is a commit Core does not have
            # (a squash-orphaned branch commit, or a typo): nothing exists at
            # it. A ref that resolved through ls-remote but cannot be fetched
            # stays unknown.
            if core_ref._full(ref):
                self._cache[key] = False
                return False
            return None
        target = (
            surface if surface.endswith(WORKFLOW_SUFFIXES) else f"{surface}/action.yml"
        )
        shown = remote._git(
            ["cat-file", "-e", f"{sha}:{target}"], None, cwd=str(self.clone)
        )
        if shown.returncode != 0 and not surface.endswith(WORKFLOW_SUFFIXES):
            target = f"{surface}/action.yaml"
            shown = remote._git(
                ["cat-file", "-e", f"{sha}:{target}"], None, cwd=str(self.clone)
            )
        self._cache[key] = shown.returncode == 0
        return self._cache[key]


def classify(
    reference: Reference,
    admissions: Admissions,
    history: CoreHistory | None,
    archived: bool,
    standard: bool = False,
) -> Reference:
    """``reference`` with its class and the reason for it.

    ``standard`` says its whole file is the standard release workflow
    (``Admissions.standard_file``), which one reference cannot show.
    """

    def as_(klass: str, reason: str) -> Reference:
        return dataclasses.replace(reference, klass=klass, reason=reason)

    if archived:
        return as_(OBSOLETE, "the repository is archived")
    if not SURFACE.match(reference.surface):
        return as_(OBSOLETE, "not a reference (placeholder or malformed surface)")
    repository = reference.repository.lower()
    if reference.core and history is not None:
        here = history.has(reference.surface, reference.ref)
        there = history.has(reference.surface, history.qualified)
        not_core = repository != model.CORE_REPOSITORY.lower()
        if not_core and there is False and reference.ref != TAG:
            # No forward move exists: the qualified revision lacks the surface.
            # (An @v2 reference is judged by v2_blockers before the tag moves.)
            where = (
                f"Core has no {reference.surface} at {reference.ref} either"
                if here is False
                else f"it resolves only at {reference.ref[:12]}"
            )
            return as_(
                BROKEN,
                f"Core's qualified {history.qualified[:12]} has no "
                f"{reference.surface}; {where}. The consumer must change it",
            )
        if not_core and here is False and there is False:
            return as_(
                BROKEN,
                f"Core has no {reference.surface} at {reference.ref} nor at the "
                f"qualified {history.qualified[:12]}; the consumer must change it",
            )
    if reference.core and repository == model.CORE_REPOSITORY.lower():
        return as_(MANAGED, "core-self (AGENTS.md section 84)")
    if reference.core and reference.ref == TAG:
        return as_(MANAGED, f"@{TAG} follows the qualified revision (core-self tag)")
    if reference.core:
        surfaces = admissions.core_ref.get((repository, reference.file))
        if surfaces is not None and reference.surface in surfaces:
            return as_(MANAGED, "core-ref (release-plane admission)")
    else:
        edge = (
            repository,
            reference.file,
            reference.producer.lower(),
            reference.surface,
        )
        if edge in admissions.workflow_refs:
            return as_(MANAGED, "workflow-ref (binding-defaults workflow_refs)")
    for exception in admissions.exceptions:
        if exception.covers(reference.repository, reference.file):
            return as_(
                EXCEPTED,
                f"{exception.kind}: {exception.reason} ({exception.decided})",
            )
    if not reference.core:
        return as_(UNTRACKED, "no workflow_refs edge admits it")
    if standard:
        return as_(MANAGED, "core-ref (standard release workflow)")
    if (repository, reference.file) in admissions.core_ref:
        return as_(
            UNEXPLAINED, "the release plane admits this file but not this surface"
        )
    return as_(UNEXPLAINED, "no binding, admission or exception covers it")


def _repositories(org: str, token: str, read: Reader) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    page = 1
    while True:
        url = (
            f"https://api.github.com/orgs/{org}/repos?per_page=100&page={page}&type=all"
        )
        status, batch = read(url, token)
        if status != 200 or not isinstance(batch, list):
            raise core_ref.CoreRefError(
                f"GET {url} answered {status} without a repository list; the "
                "census is incomplete"
            )
        found += [entry for entry in batch if isinstance(entry, dict)]
        if len(batch) < 100:
            return found
        page += 1


def _workflows(repository: str, token: str, read: Reader) -> list[tuple[str, str]]:
    url = f"https://api.github.com/repos/{repository}/contents/.github/workflows"
    status, listing = read(url, token)
    if status == 404:
        return []
    if status != 200 or not isinstance(listing, list):
        raise core_ref.CoreRefError(f"GET {url} answered {status}")
    files = []
    for entry in listing:
        name = str(entry.get("name", "")) if isinstance(entry, dict) else ""
        if entry.get("type") != "file" or not name.endswith(WORKFLOW_SUFFIXES):
            continue
        path = f".github/workflows/{name}"
        status, body = read(
            f"https://api.github.com/repos/{repository}/contents/{path}", token
        )
        if status != 200 or not isinstance(body, dict) or "content" not in body:
            raise core_ref.CoreRefError(f"{repository} {path} answered {status}")
        text = base64.b64decode(str(body["content"])).decode("utf-8", "replace")
        files.append((path, text))
    return files


def run(
    org: str,
    token: str,
    read: Reader,
    admissions: Admissions,
    history: CoreHistory | None,
) -> dict[str, object]:
    """The census document for ``org``. A repository it cannot read is listed."""
    found: list[Reference] = []
    unreadable: list[str] = []
    for entry in _repositories(org, token, read):
        repository = str(entry.get("full_name"))
        try:
            files = _workflows(repository, token, read)
        except core_ref.CoreRefError as error:
            unreadable.append(f"{repository}: {error}")
            continue
        for path, text in files:
            standard = admissions.standard_file(repository, path, text)
            for reference in references(repository, path, text):
                found.append(
                    classify(
                        reference,
                        admissions,
                        history,
                        bool(entry.get("archived")),
                        standard,
                    )
                )
    return document(found, unreadable, history)


def document(
    found: Sequence[Reference],
    unreadable: Sequence[str],
    history: CoreHistory | None,
) -> dict[str, object]:
    counts = {klass: 0 for klass in CLASSES}
    for reference in found:
        counts[reference.klass] += 1
    core = [r for r in found if r.core]
    eligible = [r for r in core if r.klass in (MANAGED, UNEXPLAINED)]
    managed = sum(1 for r in eligible if r.klass == MANAGED)
    return {
        "schema": SCHEMA,
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(
            timespec="seconds"
        ),
        "qualified": history.qualified if history else None,
        "summary": {
            **counts,
            "core_references": len(core),
            "core_unexplained": sum(1 for r in core if r.klass == UNEXPLAINED),
            "core_coverage": (managed / len(eligible)) if eligible else 1.0,
            "unreadable": len(unreadable),
        },
        "unreadable": list(unreadable),
        "references": [r.as_dict() for r in found],
    }


def v2_blockers(
    census: dict[str, Any], history: CoreHistory, current: str, target: str
) -> list[str]:
    """``@v2`` references a move of the tag from ``current`` to ``target`` would break.

    One whose surface does not exist at ``target``, unless it is known to be
    missing at ``current`` as well: a reference already broken is not made worse,
    so it never blocks the move. Both are commits, not the tag's name, which only
    origin can resolve: an answer that is lost there must not let the tag move.
    The caller has both in ``history``'s clone already, because ``CoreHistory.has``
    takes a commit it cannot fetch for one that Core does not have.

    An archived repository runs no workflow, so nothing there can break.
    """
    blockers = []
    for entry in census.get("references", []):
        if entry.get("producer", "").lower() != model.CORE_REPOSITORY.lower():
            continue
        if entry.get("ref") != TAG or not SURFACE.match(str(entry.get("surface"))):
            continue
        if entry.get("class") == OBSOLETE:
            continue
        surface = str(entry["surface"])
        if history.has(surface, target) is False and (
            history.has(surface, current) is not False
        ):
            blockers.append(
                f"{entry['repository']} {entry['file']}:{entry['line']} {surface}"
            )
    return blockers


def table(census: dict[str, Any]) -> Iterable[str]:
    summary = census["summary"]
    yield f"census {census['schema']}: qualified {census.get('qualified') or '-'}"
    yield (
        f"core references {summary['core_references']}, coverage "
        f"{summary['core_coverage']:.0%}, unexplained {summary['core_unexplained']}, "
        f"unreadable repositories {summary['unreadable']}"
    )
    yield "  ".join(f"{klass} {summary[klass]}" for klass in CLASSES)
    for entry in census["references"]:
        if entry["class"] in (MANAGED, OBSOLETE):
            continue
        yield (
            f"{entry['class']:<11} {entry['repository']} {entry['file']}:{entry['line']} "
            f"{entry['producer']}/{entry['surface']}@{entry['ref']} - {entry['reason']}"
        )

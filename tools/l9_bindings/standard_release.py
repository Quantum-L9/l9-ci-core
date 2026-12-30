"""The standing admission: the organization's standard release workflow.

Core's release plane lists, one by one, the consumer workflows whose Core pins
the engine moves. Every new service needed its own entry for the same file and
the same two surfaces (Cursor-Governance, Command Center, Feedback Gateway),
and until someone wrote it each binding run ended red. The release plane's
``core_release.optional_integration_channel.standard_release_workflow`` admits
that one shape for every organization repository (Founder order 2026-12-24).

It admits a workflow only when all of these hold:

* the repository is Core's organization's, and is not Core;
* the file is the one the rule names;
* every Core pin in it is a full SHA of a surface the rule permits, and there
  is at least one: a file with any other Core pin is not the standard shape, so
  no pin in it is admitted here and the census reports them;
* no exception (``.l9/binding-defaults.yaml``) covers the repository or file.

A listed entry for the same (repository, workflow) pair always wins: the list
stays the place for anything narrower or wider. The rule chooses no revision;
the engine still moves pins forward only, to the revision Core qualified.

``nightly_host_workflows`` in the same channel states the same kind of rule for the
files through which another repository runs Core's nightlies (AGENTS.md section
113): one entry per file, each with the one Core workflow it may call. It names no
repository, because the ones that need it are private and Core is public.

One definition, read by everything that must agree: discovery and ``derive``
(is there a binding), ``core_ref.narrowing`` (what may it move) and the census
(is the pin explained). A pin reported as managed but never moved would hide.
"""

from __future__ import annotations

import pathlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import yaml

from . import core_ref, defaults
from .model import CORE_REPOSITORY

KEY = "standard_release_workflow"
HOST_KEY = "nightly_host_workflows"
_KEYS = {"workflow", "permitted_surfaces"}


@dataclass(frozen=True)
class StandardRelease:
    """The admitted shape: one workflow path and the Core surfaces it may pin."""

    workflow: str
    surfaces: tuple[str, ...]

    def covers(
        self,
        repository: str,
        file: str | None,
        exceptions: Sequence[defaults.Exception_],
    ) -> bool:
        """Whether the rule reaches this file, before its content is read."""
        owner = CORE_REPOSITORY.split("/", 1)[0].lower()
        name = repository.lower()
        return (
            file == self.workflow
            and name.split("/", 1)[0] == owner
            and name != CORE_REPOSITORY.lower()
            and not any(entry.covers(repository, self.workflow) for entry in exceptions)
        )

    def fits(self, text: str) -> bool:
        """Whether every Core pin in ``text`` is one the rule admits (and any is)."""
        found = core_ref.PINS.edges(text)
        return bool(found) and all(
            core_ref._full(reference) and surface in self.surfaces
            for _, surface, reference in found
        )


def parse(document: Any, where: object) -> StandardRelease | None:
    """The release rule in a loaded release plane; ``None`` when it states none."""
    raw = _stated(document, where, KEY)
    return None if raw is None else _rule(raw, where, KEY)


def parse_all(document: Any, where: object) -> tuple[StandardRelease, ...]:
    """Every standing rule of a loaded release plane: the release's, the hosts'."""
    release = parse(document, where)
    raw = _stated(document, where, HOST_KEY)
    if raw is not None and (not isinstance(raw, list) or not raw):
        raise core_ref.CoreRefError(f"{where} {HOST_KEY} must be a list of rules")
    rules = [_rule(entry, where, HOST_KEY) for entry in raw or ()]
    if release is not None:
        rules.insert(0, release)
    files = [rule.workflow for rule in rules]
    if len(set(files)) != len(files):
        raise core_ref.CoreRefError(f"{where} states two standing rules for one file")
    return tuple(rules)


def _stated(document: Any, where: object, key: str) -> Any:
    """What the channel states under ``key``; ``None`` when nothing, or when off."""
    try:
        channel = document["core_release"]["optional_integration_channel"]
        raw = channel.get(key)
        enabled = channel["enabled"]
    except (KeyError, TypeError, AttributeError) as error:
        raise core_ref.CoreRefError(
            f"{where} names no readable optional_integration_channel: {error}"
        ) from error
    return raw if enabled is True else None


def _rule(raw: Any, where: object, key: str) -> StandardRelease:
    surfaces = raw.get("permitted_surfaces") if isinstance(raw, dict) else None
    if (
        not isinstance(raw, dict)
        or set(raw) != _KEYS
        or not isinstance(raw["workflow"], str)
        or not raw["workflow"]
        or not isinstance(surfaces, list)
        or not surfaces
        or not all(isinstance(surface, str) and surface for surface in surfaces)
    ):
        raise core_ref.CoreRefError(
            f"{where} {key} must name exactly a workflow and its permitted_surfaces"
        )
    return StandardRelease(raw["workflow"], tuple(surfaces))


def load(plane: pathlib.Path | None = None) -> StandardRelease | None:
    """The release rule of Core's release plane; ``CoreRefError`` if unreadable."""
    path = plane or core_ref.RELEASE_PLANE
    return parse(_document(path), path)


def load_all(plane: pathlib.Path | None = None) -> tuple[StandardRelease, ...]:
    """Every standing rule of Core's release plane, as :func:`load`."""
    path = plane or core_ref.RELEASE_PLANE
    return parse_all(_document(path), path)


def _document(path: pathlib.Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise core_ref.CoreRefError(f"{path} is not readable: {error}") from error

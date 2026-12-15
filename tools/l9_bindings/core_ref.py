"""``core-ref``: a consumer workflow's Core pins, moved to Core's qualified revision.

A few consumer release workflows call Core directly — a reusable workflow
(``.github/workflows/analyze-semgrep.yml``) and an action
(``.github/actions/container-release``) — pinned by full SHA. Those pins went
stale by hand: Constellation.Gate sat on 89c9bc4e, whose SDK fallback failed its
release gate, until someone opened Gate #133. This class lets the existing
converge engine propose that change instead, under three narrowings:

* **Only listed consumers, only permitted surfaces.** Core's release plane
  (``.l9/release-plane.yaml`` ``core_release.optional_integration_channel``)
  names each consumer, the one workflow of it that may carry Core pins, and the
  Core surfaces that workflow may reference. A binding outside that list, a
  file other than the listed workflow, or a pin to any other Core surface
  blocks: nothing is proposed. Read from this engine's own checkout, so the
  list a run obeys is the one reviewed into the engine revision it runs.
* **Core selects the revision.** The target is the *qualified* revision: the
  one full SHA every Core pin in Core main's ``org-ci.yml`` names — the revision
  Core main already runs its whole fleet on — proven an ancestor of main. Pins
  that disagree, a floating pin, a missing workflow or an unreachable Core all
  block; the engine never falls back to a channel head or to main itself. The
  consumer never chooses (release plane ``core_revision_selection_allowed:
  false`` stays false), and the proposal is never auto-merged (model.py).
* **One coherent SHA per file.** Every Core pin in the workflow moves to the
  same revision in one commit, and only that file may change.
"""

from __future__ import annotations

import importlib.util
import pathlib
import shutil
import tempfile
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import yaml

from . import remote
from .model import CORE_REPOSITORY, Binding

ROOT = pathlib.Path(__file__).resolve().parents[2]
RELEASE_PLANE = ROOT / ".l9" / "release-plane.yaml"
QUALIFIED_WORKFLOW = ".github/workflows/org-ci.yml"
CORE_URL = f"https://github.com/{CORE_REPOSITORY}.git"
QUALIFIED_BRANCH = "main"


class CoreRefError(Exception):
    """A core-ref binding cannot be evaluated or moved, so nothing is proposed."""


def _load_pins() -> ModuleType:
    """``tools/advance_core_action_pins.py``, the one parser of Core pins."""
    path = pathlib.Path(__file__).resolve().parents[1] / "advance_core_action_pins.py"
    spec = importlib.util.spec_from_file_location("advance_core_action_pins", path)
    if spec is None or spec.loader is None:
        raise CoreRefError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PINS = _load_pins()


@dataclass(frozen=True)
class Qualified:
    """The revision Core main qualified, and the main commit that proved it."""

    revision: str
    main: str


def narrowing(
    consumer: str, binding: Binding, plane: pathlib.Path = RELEASE_PLANE
) -> tuple[str, ...]:
    """The Core surfaces ``consumer``'s workflow may pin; raises when none may."""
    try:
        document: Any = yaml.safe_load(plane.read_text(encoding="utf-8"))
        channel = document["core_release"]["optional_integration_channel"]
        enabled = channel["enabled"]
        tag = channel["tag"]
        consumers = channel["consumers"]
    except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError) as error:
        raise CoreRefError(
            f"{plane} names no readable optional_integration_channel: {error}"
        ) from error
    if enabled is not True or not isinstance(consumers, list):
        raise CoreRefError(f"{plane} enables no optional integration channel")
    if binding.channel != tag:
        raise CoreRefError(
            f"binding {binding.id} names channel {binding.channel}; Core pins move "
            f"only on the {tag} integration channel"
        )
    for entry in consumers:
        if not isinstance(entry, dict) or entry.get("repository") != consumer:
            continue
        if entry.get("workflow") != binding.file:
            raise CoreRefError(
                f"{consumer} may carry Core pins only in {entry.get('workflow')}, "
                f"not {binding.file}"
            )
        surfaces = entry.get("permitted_surfaces")
        if (
            not isinstance(surfaces, list)
            or not surfaces
            or not all(isinstance(surface, str) and surface for surface in surfaces)
        ):
            raise CoreRefError(f"{plane} lists no permitted surface for {consumer}")
        return tuple(surfaces)
    raise CoreRefError(
        f"{consumer} is not a listed consumer of the {tag} integration channel "
        f"({plane}); Core proposes no pin change for it"
    )


def _git(arguments: list[str], cwd: str | None = None) -> str:
    result = remote._git(arguments, None, cwd=cwd)
    if result.returncode != 0:
        raise CoreRefError(
            f"git {' '.join(arguments[:2])} failed with {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()[:400] or 'no output'}"
        )
    return result.stdout


def qualified_revision(core_url: str = CORE_URL) -> Qualified:
    """The single full SHA every Core pin in Core main's org-ci.yml names.

    Core is public, so it is read anonymously: a treeless bare clone of main,
    the workflow read at that exact main commit, and ancestry decided by git
    itself. Any failure, disagreement or floating pin raises.
    """
    scratch = tempfile.mkdtemp(prefix="l9-core-qualified-")
    try:
        clone = str(pathlib.Path(scratch) / "core.git")
        _git(
            [
                "clone",
                "--quiet",
                "--bare",
                "--filter=tree:0",
                "--single-branch",
                "--no-tags",
                "--branch",
                QUALIFIED_BRANCH,
                core_url,
                clone,
            ]
        )
        main = _git(["rev-parse", "--verify", f"refs/heads/{QUALIFIED_BRANCH}"], clone)
        main = main.strip()
        text = _git(["show", f"{main}:{QUALIFIED_WORKFLOW}"], clone)
        edges = PINS.edges(text)
        if not edges:
            raise CoreRefError(
                f"{CORE_REPOSITORY} {QUALIFIED_WORKFLOW} at {main[:12]} carries no "
                "Core pin, so no revision is qualified"
            )
        floating = [reference for _, _, reference in edges if not _full(reference)]
        if floating:
            raise CoreRefError(
                f"{QUALIFIED_WORKFLOW} at {main[:12]} carries a floating Core "
                f"reference {floating[0]!r}; no revision is qualified"
            )
        revisions = sorted({reference for _, _, reference in edges})
        if len(revisions) != 1:
            raise CoreRefError(
                f"{QUALIFIED_WORKFLOW} at {main[:12]} pins Core at "
                f"{len(revisions)} revisions ({', '.join(r[:12] for r in revisions)}); "
                "only one coherent revision is qualified"
            )
        revision = revisions[0]
        ancestry = remote._git(
            ["merge-base", "--is-ancestor", revision, main], None, cwd=clone
        )
        if ancestry.returncode == 1:
            raise CoreRefError(
                f"{revision[:12]} is not an ancestor of {CORE_REPOSITORY} "
                f"{QUALIFIED_BRANCH} {main[:12]}; it is not qualified"
            )
        if ancestry.returncode != 0:
            raise CoreRefError(
                f"git merge-base --is-ancestor {revision[:12]} {main[:12]} failed "
                f"with {ancestry.returncode}: {ancestry.stderr.strip()[:400]}"
            )
        return Qualified(revision=revision, main=main)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _full(reference: str) -> bool:
    return bool(PINS.FULL_SHA.fullmatch(reference))


def _workflow(workspace: pathlib.Path, binding: Binding) -> pathlib.Path:
    assert binding.file is not None
    path = workspace / binding.file
    if path.is_symlink() or not path.is_file():
        raise CoreRefError(f"{binding.file} is not a file in {workspace}")
    return path


def _read(path: pathlib.Path) -> str:
    # newline="": every byte other than the pin survives, line endings included.
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def edges(
    workspace: pathlib.Path, binding: Binding, surfaces: tuple[str, ...]
) -> list[tuple[int, str, str]]:
    """Every Core pin in the binding's workflow; raises on any it may not move."""
    path = _workflow(workspace, binding)
    found = PINS.edges(_read(path))
    if not found:
        raise CoreRefError(f"{binding.file} carries no Core pin")
    for number, surface, reference in found:
        if not _full(reference):
            raise CoreRefError(
                f"{binding.file}:{number} pins Core {surface} at floating "
                f"{reference!r}; only a full SHA is moved"
            )
        if surface not in surfaces:
            raise CoreRefError(
                f"{binding.file}:{number} pins Core {surface}, which is not a "
                f"permitted surface ({', '.join(surfaces)}); nothing is proposed"
            )
    return found


def rewrite(workspace: pathlib.Path, binding: Binding, revision: str) -> int:
    """Move every Core pin in the workflow to ``revision``; the count moved."""
    path = _workflow(workspace, binding)
    text, changed = PINS.rewrite(_read(path), revision)
    if changed:
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write(text)
    return len(changed)

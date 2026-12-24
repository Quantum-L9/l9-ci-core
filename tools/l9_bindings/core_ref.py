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
  Core surfaces that workflow may reference; ``consumer_release_engine``
  ``engine_callers`` does the same for the factory workflows that call Core's
  engines (each listed per (repository, workflow) pair). A binding outside that list, a
  file other than the listed workflow, or a pin to any other Core surface
  blocks: nothing is proposed. Read from this engine's own checkout, so the
  list a run obeys is the one reviewed into the engine revision it runs.
* **Core selects the revision.** The target is the *qualified* revision: the
  one full SHA every Core pin in Core main's ``org-ci.yml`` names — the revision
  Core main already runs its whole fleet on — proven an ancestor of main. Pins
  that disagree, a floating pin, a missing workflow or an unreachable Core all
  block; the engine never falls back to a channel head or to main itself. The
  consumer never chooses (release plane ``core_revision_selection_allowed:
  false`` stays false), and the proposal auto-merges by default through the
  MC-A545 gate (model.py ``AUTO_MERGE_DEFAULT_CLASSES``).
* **One coherent SHA per file.** Every Core pin in the workflow moves to the
  same revision in one commit, and only that file may change. A ``core-ref:``
  literal (the Core commit an engine checks out) moves with the ``uses:`` pin
  of its job, and only when it equals that pin: a pair that does not hold
  blocks rather than being split.
"""

from __future__ import annotations

import importlib.util
import pathlib
import re
import shutil
import tempfile
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import yaml

from . import remote
from .model import CORE_REPOSITORY, Binding

ROOT = pathlib.Path(__file__).resolve().parents[2]
#: The release plane's path inside Core: this checkout's, and the one read at a
#: candidate revision to prove that revision can drive an engine caller.
RELEASE_PLANE_PATH = ".l9/release-plane.yaml"
RELEASE_PLANE = ROOT / RELEASE_PLANE_PATH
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
    """The Core surfaces ``consumer``'s workflow may pin; raises when none may.

    An entry is a (repository, workflow) pair with its permitted surfaces, from
    either list the release plane keeps: the integration channel's consumers
    (``core_release.optional_integration_channel.consumers``) and the engines'
    own callers (``consumer_release_engine.engine_callers``). A repository may
    appear once per workflow. A pair neither list names may still be the
    organization's standard release workflow (``standard_release.py``).
    """
    try:
        document: Any = yaml.safe_load(plane.read_text(encoding="utf-8"))
        channel = document["core_release"]["optional_integration_channel"]
        enabled = channel["enabled"]
        tag = channel["tag"]
        consumers = channel["consumers"]
        callers = document["consumer_release_engine"].get("engine_callers", [])
    except (
        OSError,
        UnicodeDecodeError,
        yaml.YAMLError,
        KeyError,
        TypeError,
        AttributeError,
    ) as error:
        raise CoreRefError(
            f"{plane} names no readable optional_integration_channel: {error}"
        ) from error
    if enabled is not True or not isinstance(consumers, list):
        raise CoreRefError(f"{plane} enables no optional integration channel")
    if not isinstance(callers, list):
        raise CoreRefError(
            f"{plane} consumer_release_engine.engine_callers is not a list"
        )
    if binding.channel != tag:
        raise CoreRefError(
            f"binding {binding.id} names channel {binding.channel}; Core pins move "
            f"only on the {tag} integration channel"
        )
    entries = [
        entry
        for entry in [*consumers, *callers]
        if isinstance(entry, dict) and entry.get("repository") == consumer
    ]
    for entry in entries:
        if entry.get("workflow") != binding.file:
            continue
        surfaces = entry.get("permitted_surfaces")
        if (
            not isinstance(surfaces, list)
            or not surfaces
            or not all(isinstance(surface, str) and surface for surface in surfaces)
        ):
            raise CoreRefError(f"{plane} lists no permitted surface for {consumer}")
        return tuple(surfaces)
    standard = _standard_release(consumer, binding, document, plane)
    if standard is not None:
        return standard
    if entries:
        listed = ", ".join(sorted(str(entry.get("workflow")) for entry in entries))
        raise CoreRefError(
            f"{consumer} may carry Core pins only in {listed}, not {binding.file}"
        )
    raise CoreRefError(
        f"{consumer} is not a listed consumer of the {tag} integration channel "
        f"({plane}); Core proposes no pin change for it"
    )


def _standard_release(
    consumer: str, binding: Binding, document: Any, plane: pathlib.Path
) -> tuple[str, ...] | None:
    """The surfaces the standing admission permits this binding, if it reaches it."""
    from . import defaults, standard_release

    rule = standard_release.parse(document, plane)
    if rule is None:
        return None
    try:
        exceptions = defaults.exceptions()
    except defaults.DefaultsInvalid as error:
        raise CoreRefError(str(error)) from error
    if not rule.covers(consumer, binding.file, exceptions):
        return None
    return rule.surfaces


def _engine_callers(document: Any) -> list[Any]:
    callers = document["consumer_release_engine"].get("engine_callers", [])
    if not isinstance(callers, list):
        raise TypeError("consumer_release_engine.engine_callers is not a list")
    return callers


def _lists_caller(callers: list[Any], consumer: str, workflow: str | None) -> bool:
    return any(
        isinstance(entry, dict)
        and entry.get("repository") == consumer
        and entry.get("workflow") == workflow
        for entry in callers
    )


def engine_caller(
    consumer: str, binding: Binding, plane: pathlib.Path = RELEASE_PLANE
) -> bool:
    """Whether ``binding`` is one of Core's own engine callers (not a consumer).

    Called after ``narrowing`` admitted the binding, so the plane is readable.
    """
    try:
        document: Any = yaml.safe_load(plane.read_text(encoding="utf-8"))
        callers = _engine_callers(document)
    except (
        OSError,
        UnicodeDecodeError,
        yaml.YAMLError,
        KeyError,
        TypeError,
        AttributeError,
    ) as error:
        raise CoreRefError(
            f"{plane} names no readable engine_callers: {error}"
        ) from error
    return _lists_caller(callers, consumer, binding.file)


def _require_caller_capability(
    clone: str, revision: str, caller: tuple[str, str]
) -> None:
    """Refuse a revision that cannot drive the engine caller it would be pinned to.

    The capability marker is the revision's own release plane: an engine caller
    moves only to a Core revision whose ``.l9/release-plane.yaml`` already lists
    it in ``consumer_release_engine.engine_callers``. A revision older than that
    enrollment (2a461f9a predates it) would pin the factory to an engine that
    does not know its caller, a downgrade, so it is refused by name. Nothing is
    hard-coded: the marker is read at the candidate revision every run.
    """
    consumer, workflow = caller
    reason = (
        f"engine-caller capability missing: Core {revision[:12]} "
        f"{RELEASE_PLANE_PATH} does not list {consumer} {workflow} in "
        "consumer_release_engine.engine_callers, so pinning the caller there "
        "would downgrade it below the engine that enrolled it; nothing is "
        "proposed until Core qualifies a revision that carries the enrollment"
    )
    shown = remote._git(["show", f"{revision}:{RELEASE_PLANE_PATH}"], None, cwd=clone)
    if shown.returncode != 0:
        raise CoreRefError(f"{reason} (the file is absent there)")
    try:
        callers = _engine_callers(yaml.safe_load(shown.stdout))
    except (yaml.YAMLError, KeyError, TypeError, AttributeError) as error:
        raise CoreRefError(f"{reason} (unreadable there: {error})") from error
    if not _lists_caller(callers, consumer, workflow):
        raise CoreRefError(reason)


def _git(arguments: list[str], cwd: str | None = None) -> str:
    result = remote._git(arguments, None, cwd=cwd)
    if result.returncode != 0:
        raise CoreRefError(
            f"git {' '.join(arguments[:2])} failed with {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()[:400] or 'no output'}"
        )
    return result.stdout


def qualified_revision(
    core_url: str = CORE_URL,
    current: tuple[str, ...] = (),
    caller: tuple[str, str] | None = None,
) -> Qualified:
    """The single full SHA every Core pin in Core main's org-ci.yml names.

    Core is public, so it is read anonymously: a treeless bare clone of main,
    the workflow read at that exact main commit, and ancestry decided by git
    itself. Any failure, disagreement or floating pin raises.

    ``current`` are the consumer's pins today. Each must be the qualified
    revision or an ancestor of it: the engine only moves a pin forward. A
    caller can sit ahead of the qualified revision (l9-repo-template pinned
    binding-converge.yml at d9f453bc while Core qualified 56575065, which
    lacks the `event` input the caller passes), and moving it back would break
    the interface it already uses, so that blocks.

    ``caller`` is (repository, workflow) when the binding is one of Core's own
    engine callers. The revision must then also carry the engine-caller
    capability (``_require_caller_capability``): being a descendant of the
    caller's pin is necessary but not enough, because the qualified revision
    can trail the engine change that enrolled the caller.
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
        for pin in sorted(set(current) - {revision}):
            forward = remote._git(
                ["merge-base", "--is-ancestor", pin, revision], None, cwd=clone
            )
            if forward.returncode != 0:
                raise CoreRefError(
                    f"the consumer pins Core at {pin[:12]}, which is not an "
                    f"ancestor of the qualified {revision[:12]}; moving it there "
                    "would go backward (or the pin is unknown), so nothing is "
                    "proposed until Core qualifies a revision at or past it"
                )
        if caller is not None:
            _require_caller_capability(clone, revision, caller)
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


#: A ``core-ref:`` input: the Core commit a reusable Core engine checks out.
#: binding-converge.yml and release-runner.yml refuse a checkout that differs
#: from it, so it must equal the ``uses:`` pin of the job that passes it.
#: Any value is matched (an expression, a quoted string), so no ``core-ref:``
#: line escapes the pairing check; only a full SHA equal to its pin passes it.
CORE_REF_KEY = re.compile(r"^\s*core-ref:")


def _core_ref_input(line: str) -> tuple[str, str, str] | None:
    """Split a ``core-ref:`` line into (prefix, value, suffix); None otherwise.

    The value runs to the first ``#`` (or the line's end), less the whitespace
    around it; the suffix keeps that whitespace, the comment and any ``\\r``.
    Split by hand rather than by one regex, whose lazy value and greedy suffix
    backtrack (Sonar S8786).
    """
    key = CORE_REF_KEY.match(line)
    if key is None:
        return None
    rest = line[key.end() :]
    body = rest.lstrip()
    prefix = line[: key.end()] + rest[: len(rest) - len(body)]
    head, hash_, comment = body.partition("#")
    value = head.rstrip()
    return prefix, value, head[len(value) :] + hash_ + comment


def _paired_core_refs(text: str, file: str) -> list[tuple[int, str]]:
    """Every ``core-ref:`` literal with the Core pin it pairs with; else raise.

    A literal pairs with the nearest Core ``uses:`` pin above it (the job that
    passes it). It must be a full SHA equal to that pin: anything else (no pin
    above, a floating value, an expression, a different SHA) fails closed,
    because moving the pin alone would break the pair the engine verifies.
    """
    pins = {number: reference for number, _, reference in PINS.edges(text)}
    paired: int | None = None
    found: list[tuple[int, str]] = []
    for number, line in enumerate(text.split("\n"), start=1):
        if number in pins:
            paired = number
            continue
        split = _core_ref_input(line)
        if split is None:
            continue
        value = split[1]
        if paired is None:
            raise CoreRefError(
                f"{file}:{number} core-ref {value!r} follows no Core uses: pin"
            )
        if not _full(value) or value != pins[paired]:
            raise CoreRefError(
                f"{file}:{number} core-ref {value!r} differs from its uses: pin "
                f"at line {paired} ({pins[paired][:12]}); the pair cannot move"
            )
        found.append((number, value))
    return found


def edges(
    workspace: pathlib.Path, binding: Binding, surfaces: tuple[str, ...]
) -> list[tuple[int, str, str]]:
    """Every Core pin in the binding's workflow; raises on any it may not move."""
    path = _workflow(workspace, binding)
    text = _read(path)
    found = PINS.edges(text)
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
    _paired_core_refs(text, str(binding.file))
    return found


def pins(workspace: pathlib.Path, binding: Binding) -> list[tuple[int, str, str]]:
    """Every Core pin and paired ``core-ref:`` literal in the binding's workflow.

    ``(line, surface, revision)``; a paired literal's surface is ``core-ref``.
    Read from the tree as it stands, so after a rewrite it is the evidence of
    what a proposal pins (the consistency proof, converge.py).
    """
    text = _read(_workflow(workspace, binding))
    found = [(number, surface, ref) for number, surface, ref in PINS.edges(text)]
    found += [
        (number, "core-ref", value)
        for number, value in _paired_core_refs(text, str(binding.file))
    ]
    return sorted(found)


def rewrite(workspace: pathlib.Path, binding: Binding, revision: str) -> int:
    """Move every Core pin, and each paired ``core-ref:`` literal, to ``revision``.

    Returns the number of lines moved. A pair is checked on the text as read;
    one that does not hold raises before anything is written.
    """
    path = _workflow(workspace, binding)
    original = _read(path)
    literals = {number for number, _ in _paired_core_refs(original, str(binding.file))}
    text, changed = PINS.rewrite(original, revision)
    lines = text.split("\n")
    moved = len(changed)
    for number in sorted(literals):
        split = _core_ref_input(lines[number - 1])
        assert split is not None
        prefix, value, suffix = split
        if value != revision:
            lines[number - 1] = f"{prefix}{revision}{suffix}"
            moved += 1
    if moved:
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write("\n".join(lines))
    return moved


# --- core-self: Core's own pins (AGENTS.md §84) ------------------------------
#
# Core's workflows pin Core's actions and reusable workflows by full SHA, and
# that SHA (org-ci.yml's) *is* the qualified revision every consumer follows
# (``qualified_revision``). So a core-self binding cannot take its target from
# the qualified revision: it would always be converged. Its target is the
# *candidate*: the checked-out Core main commit, drifted only when what the
# fleet would run at it differs from what it runs at the qualified revision.

#: Generated workflows that carry Core self-pins. They are re-rendered by their
#: own tools after the rewrite, never pin-rewritten: the canary's base leg must
#: hold the base pins, which a blanket rewrite would move too.
SELF_GENERATED = (
    ".github/workflows/nightly-sink.yml",
    ".github/workflows/promotion-canary.yml",
)
#: The renderer of each generated workflow, run from the Core checkout itself.
SELF_RENDERERS = (
    ("tools/nightly_sink.py", "render"),
    ("tools/promotion_canary.py", "render"),
)
#: Paths whose change never reaches the fleet through a pin: documentation,
#: tests, and workflows no Core pin references (they run from main, or are
#: Core's own). Everything else counts as runtime, because a pinned action
#: reads Core files outside its own directory (provision-sdk reads
#: .l9/sdk-compatibility.yaml, run-repository-verification imports tools/ and
#: reads .l9/pr-test-scope.json, container-release reads requirements-ci.txt):
#: the closure fails toward advancing, never toward a stale fleet.
_NON_RUNTIME_PREFIXES = ("docs/", "tests/")
_WORKFLOWS = ".github/workflows/"
#: The placeholder a self-pin SHA is masked with when two revisions' runtime is
#: compared, so a commit that only moves self-pins (the advance itself) is not
#: a runtime change and never triggers another advance.
_MASK = "0" * 40


@dataclass(frozen=True)
class Candidate:
    """Core's self-pin state: what its pins name, and what main would run."""

    current: str
    candidate: str
    changed: tuple[str, ...]
    stale: tuple[str, ...]


def self_files(workspace: pathlib.Path) -> tuple[str, ...]:
    """Every Core workflow carrying a Core self-pin, generated ones excluded."""
    root = workspace / _WORKFLOWS
    found: list[str] = []
    for path in sorted(root.glob("*.y*ml")):
        relative = path.relative_to(workspace).as_posix()
        if relative in SELF_GENERATED or path.is_symlink() or not path.is_file():
            continue
        if PINS.edges(_read(path)):
            found.append(relative)
    if ".github/workflows/org-ci.yml" not in found:
        raise CoreRefError(
            f"{QUALIFIED_WORKFLOW} carries no Core self-pin; nothing is qualified"
        )
    return tuple(found)


def _masked(text: str) -> str:
    rewritten, _ = PINS.rewrite(text, _MASK)
    return rewritten


def _referenced(workspace: pathlib.Path, files: tuple[str, ...]) -> set[str]:
    """The Core reusable workflows a self-pin references (masked, runtime)."""
    return {
        surface
        for file in files
        for _, surface, _ in PINS.edges(_read(workspace / file))
        if surface.startswith(_WORKFLOWS)
    }


def _runtime(path: str, referenced: set[str]) -> bool:
    if path.startswith(_NON_RUNTIME_PREFIXES) or path.endswith(".md"):
        return False
    if path.startswith(_WORKFLOWS):
        return path in referenced
    return True


def _reusable(text: str | None) -> bool:
    """True when a workflow declares ``on: workflow_call``.

    Another repository calls such a workflow at Core's qualified revision
    (release-runner.yml through a consumer's core-ref binding), so it is fleet
    runtime even when no Core self-pin references it. Unreadable YAML counts
    as reusable: an unknown answer drifts rather than hiding a change.
    """
    if text is None:
        return False
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError:
        return True
    if not isinstance(document, dict):
        return False
    # PyYAML reads the bare `on` key as boolean True.
    triggers = document.get("on", document.get(True))
    if isinstance(triggers, str):
        return triggers == "workflow_call"
    if isinstance(triggers, (list, dict)):
        return "workflow_call" in triggers
    return False


def _show(workspace: pathlib.Path, revision: str, path: str) -> str | None:
    shown = remote._git(["show", f"{revision}:{path}"], None, cwd=str(workspace))
    return shown.stdout if shown.returncode == 0 else None


def fetch_revision(workspace: pathlib.Path, revision: str) -> None:
    """Make ``revision``'s objects present in a (possibly shallow) checkout."""
    present = remote._git(
        ["cat-file", "-e", f"{revision}^{{commit}}"], None, cwd=str(workspace)
    )
    if present.returncode == 0:
        return
    _git(["fetch", "--quiet", "--no-tags", "origin", revision], str(workspace))


def complete_history(workspace: pathlib.Path) -> None:
    """Give a shallow checkout its whole history (CI-RECEIPT-INTEGRITY).

    binding-converge.yml checks the consumer out at depth 1. Fetching a pinned
    revision brings that revision's ancestry, but HEAD's own parents stay cut
    at the shallow boundary, so ``merge-base --is-ancestor pin HEAD`` answers
    "no" for every pin below HEAD and a forward move reads as a backward one.
    A complete checkout is left alone. A checkout that stays shallow after the
    fetch refuses (fails closed): its ancestry answers would be unknowable, and
    an unknown "no" must never read as "backward" or as "forward".
    """
    shallow = _git(["rev-parse", "--is-shallow-repository"], str(workspace)).strip()
    if shallow == "true":
        _git(["fetch", "--quiet", "--no-tags", "--unshallow", "origin"], str(workspace))
        still = _git(["rev-parse", "--is-shallow-repository"], str(workspace)).strip()
        if still != "false":
            raise CoreRefError(
                "the Core checkout is still shallow after fetching its whole "
                "history; core-self ancestry is unknown"
            )


def self_candidate(workspace: pathlib.Path) -> Candidate:
    """Compare Core's self-pins with the Core commit checked out in ``workspace``.

    ``current`` is the one SHA every Core pin in ``org-ci.yml`` names (the
    qualified revision); ``candidate`` is the checkout's HEAD, which must
    descend from it (forward only). ``changed`` lists the runtime paths whose
    content differs between them once self-pin SHAs are masked; ``stale``
    lists the self-pinned workflows that do not pin ``current`` (a partial
    earlier move), which must be descendants of the candidate's history too.
    Either one non-empty means the pins drift.
    """
    candidate = _git(["rev-parse", "--verify", "HEAD^{commit}"], str(workspace)).strip()
    files = self_files(workspace)
    org_ci = PINS.edges(_read(workspace / QUALIFIED_WORKFLOW))
    floating = [ref for _, _, ref in org_ci if not _full(ref)]
    if floating:
        raise CoreRefError(
            f"{QUALIFIED_WORKFLOW} carries a floating Core reference {floating[0]!r}"
        )
    revisions = sorted({ref for _, _, ref in org_ci})
    if len(revisions) != 1:
        raise CoreRefError(
            f"{QUALIFIED_WORKFLOW} pins Core at {len(revisions)} revisions "
            f"({', '.join(r[:12] for r in revisions)}); only one coherent "
            "revision is qualified"
        )
    current = revisions[0]
    stale: list[str] = []
    pinned: set[str] = {current}
    for file in files:
        for number, _, reference in PINS.edges(_read(workspace / file)):
            if not _full(reference):
                raise CoreRefError(
                    f"{file}:{number} pins Core at floating {reference!r}"
                )
            pinned.add(reference)
            if reference != current and file not in stale:
                stale.append(file)
    complete_history(workspace)
    for revision in sorted(pinned):
        fetch_revision(workspace, revision)
        forward = remote._git(
            ["merge-base", "--is-ancestor", revision, candidate],
            None,
            cwd=str(workspace),
        )
        if forward.returncode not in (0, 1):
            # 1 is git's "not an ancestor"; anything else (a missing object, a
            # corrupt history) is an unknown answer, never a backward move.
            raise CoreRefError(
                f"ancestry of Core pin {revision[:12]} against the checked-out "
                f"main {candidate[:12]} is unknown: git merge-base exited "
                f"{forward.returncode}: "
                f"{(forward.stderr or forward.stdout or '').strip()[:300] or 'no output'}"
            )
        if forward.returncode != 0:
            raise CoreRefError(
                f"Core pins {revision[:12]}, which is not an ancestor of the "
                f"checked-out main {candidate[:12]}; a core-self move only goes "
                "forward"
            )
    referenced = _referenced(workspace, files)
    listing = _git(
        ["diff", "--no-renames", "--name-only", current, candidate, "--"],
        str(workspace),
    )
    changed: list[str] = []
    for path in sorted({line for line in listing.splitlines() if line}):
        unreferenced_workflow = False
        if not _runtime(path, referenced):
            # An unreferenced workflow is still fleet runtime when another
            # repository calls it (on: workflow_call) at the qualified revision.
            # SELF_GENERATED workflows are re-rendered by the advance itself;
            # counting them would make every advance trigger another.
            if (
                not path.startswith(_WORKFLOWS)
                or path.endswith(".md")
                or path in SELF_GENERATED
            ):
                continue
            unreferenced_workflow = True
        before = _show(workspace, current, path)
        after = _show(workspace, candidate, path)
        if unreferenced_workflow and not (_reusable(before) or _reusable(after)):
            continue
        if path.startswith(_WORKFLOWS) and before is not None and after is not None:
            if _masked(before) == _masked(after):
                continue
        changed.append(path)
    return Candidate(
        current=current,
        candidate=candidate,
        changed=tuple(changed),
        stale=tuple(stale),
    )

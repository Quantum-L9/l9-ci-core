"""``workflow-ref``: a consumer job's reusable-workflow pin on a non-Core producer.

Founder ruling 2026-12-16: no more hand pinning. Meta's ``release.yml`` job
``topology-acceptance`` calls Topology's ``accept-fed-packets.yml`` at a full
SHA and passes the same SHA as ``topology_revision``; both were moved by hand.
``core-ref`` cannot own that pin (it moves Quantum-L9/l9-ci-core pins only), so
this sibling class does, under these narrowings:

* **Core admits the edge.** Only a (consumer, file, job, producer, workflow)
  entry listed in Core's ``.l9/binding-defaults.yaml`` ``workflow_refs`` may
  move, read from the engine's own checkout. Anything else blocks before a
  producer is read. No organization default derives this class.
* **One declared call, one declared pair.** The job's ``uses:`` must be exactly
  ``<producer>/<workflow>@<40-hex>`` and its ``with:`` input, when the binding
  names one, must hold the same SHA. A missing job, call or input, a floating
  ref, a pair that disagrees, a key set twice, a value shared through an anchor,
  a second copy of the SHA the binding does not name, or another job calling the
  same producer workflow blocks: the engine never guesses which pin is meant.
* **The revision is observed, and recorded.** ``producer-head`` is the full
  SHA the producer's declared branch names at converge time (``git ls-remote``)
  and is reported as such; the current pin must be an ancestor of it, so a pin
  never moves backward. A qualified-release source can be added as another
  ``version_source`` kind without changing the rewrite.
* **Or only when the called file changed.** ``callee-last-change`` targets the
  newest first-parent commit of that branch that changed the called workflow
  file (``last_change``). A pin at any commit of the branch where the file is
  the same git object is converged. Core's entry names this source, so a
  consumer can declare neither source in place of the other.
* **All values move together, byte-exactly.** Only the declared 40-hex values
  change, in one write; every other byte of the file survives.
"""

from __future__ import annotations

import pathlib
import re
import shutil
import tempfile
from dataclasses import dataclass
from typing import Any

import yaml

from . import private_producer, remote, vendored, workflow_env
from .model import (
    CORE_REPOSITORY,
    PRODUCER_HEAD,
    WORKFLOW_REF,
    WORKFLOW_REF_SOURCES,
    Binding,
    Bindings,
)

ROOT = pathlib.Path(__file__).resolve().parents[2]
POLICY = ROOT / ".l9" / "binding-defaults.yaml"
POLICY_KEY = "workflow_refs"
ADMISSION_KEYS = ("consumer", "file", "job", "producer", "workflow")
#: Optional in an entry: the source the edge is admitted with, ``producer-head``
#: when absent. The binding must declare exactly that one.
SOURCE_KEY = "version_source"
COMMIT = re.compile(r"^[0-9a-f]{40}$")
_STRING = "tag:yaml.org,2002:str"


class WorkflowRefError(Exception):
    """A workflow-ref binding cannot be evaluated or moved; nothing is proposed."""


@dataclass(frozen=True)
class Pin:
    """The call's current revision and the spans of its one or two copies."""

    revision: str
    uses: tuple[int, int]
    #: ``None`` when the binding names no input.
    paired: tuple[int, int] | None
    line: int


@dataclass(frozen=True)
class Callee:
    """The called workflow file on the producer's branch, against the pin."""

    #: The newest first-parent commit of the branch that changed the file.
    target: str
    #: Whether the pinned commit holds the file exactly as ``target`` does.
    held: bool


def admitted(consumer: str, binding: Binding, policy: pathlib.Path = POLICY) -> None:
    """Raise unless Core's policy lists exactly this edge."""
    assert binding.call is not None
    try:
        document: Any = yaml.safe_load(policy.read_text(encoding="utf-8"))
        entries = document.get(POLICY_KEY, [])
    except (OSError, UnicodeDecodeError, yaml.YAMLError, AttributeError) as error:
        raise WorkflowRefError(f"{policy} is not readable: {error}") from error
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict)
        and set(entry) - {SOURCE_KEY} == set(ADMISSION_KEYS)
        and all(isinstance(value, str) and value for value in entry.values())
        and entry.get(SOURCE_KEY, PRODUCER_HEAD) in WORKFLOW_REF_SOURCES
        for entry in entries
    ):
        raise WorkflowRefError(
            f"{policy} {POLICY_KEY} must be a list of {list(ADMISSION_KEYS)}, "
            f"each with an optional {SOURCE_KEY} of {list(WORKFLOW_REF_SOURCES)}"
        )
    want = {
        "consumer": consumer,
        "file": binding.file,
        "job": binding.call.job,
        "producer": binding.producer,
        "workflow": binding.call.workflow,
    }
    sources = [
        entry.get(SOURCE_KEY, PRODUCER_HEAD)
        for entry in entries
        if {key: entry[key] for key in ADMISSION_KEYS} == want
    ]
    edge = (
        f"{consumer} {binding.file} jobs.{binding.call.job} -> "
        f"{binding.producer} {binding.call.workflow}"
    )
    if binding.producer == CORE_REPOSITORY or not sources:
        raise WorkflowRefError(
            f"{edge} is not admitted by "
            f"Core ({policy.name} {POLICY_KEY}); nothing is proposed"
        )
    declared = binding.version_source.kind if binding.version_source else None
    if declared not in sources:
        raise WorkflowRefError(
            f"{edge} is admitted by Core with {SOURCE_KEY} {sources[0]}, not "
            f"{declared}; nothing is proposed"
        )


def _scalar(text: str, node: yaml.Node | None, label: str) -> tuple[str, int, int]:
    if not isinstance(node, yaml.ScalarNode) or node.tag != _STRING:
        raise WorkflowRefError(f"{label} is not a plain string")
    try:
        start, end = workflow_env._span(text, node, label)
    except workflow_env.WorkflowEnvError as error:
        raise WorkflowRefError(str(error)) from error
    return node.value, start, end


def _only(node: yaml.Node | None, key: str, label: str) -> yaml.Node:
    found = workflow_env._entries(node, key)
    if len(found) != 1:
        raise WorkflowRefError(
            f"{label} is {'missing' if not found else 'set twice'}; the binding "
            "declares it once"
        )
    return found[0]


def locate(workspace: pathlib.Path, binding: Binding) -> Pin:
    """The declared call and its paired input, if any; raises on ambiguity."""
    assert binding.file is not None and binding.call is not None
    call = binding.call
    try:
        text = workflow_env._read(workspace, binding.file)
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except (workflow_env.WorkflowEnvError, yaml.YAMLError) as error:
        raise WorkflowRefError(f"{binding.file} is not readable: {error}") from error
    where = f"{binding.file} jobs.{call.job}"
    jobs = _only(root, "jobs", f"{binding.file} jobs")
    job = _only(jobs, call.job, where)
    prefix = f"{binding.producer}/{call.workflow}@"
    value, start, end = _scalar(text, _only(job, "uses", f"{where}.uses"), where)
    if not value.startswith(prefix):
        raise WorkflowRefError(
            f"{where}.uses is {value!r}, not a call of {prefix[:-1]}; nothing "
            "is proposed"
        )
    revision = value[len(prefix) :]
    if not COMMIT.match(revision):
        raise WorkflowRefError(
            f"{where}.uses pins {revision!r}; only a full 40-hex SHA moves"
        )
    assert isinstance(jobs, yaml.MappingNode)
    for name, other in jobs.value:
        if other is job or not isinstance(name, yaml.ScalarNode):
            continue
        for uses in workflow_env._entries(other, "uses"):
            if isinstance(uses, yaml.ScalarNode) and uses.value.startswith(prefix):
                raise WorkflowRefError(
                    f"{binding.file} jobs.{name.value} also calls {prefix[:-1]}; "
                    "moving the declared call alone would split them"
                )
    line = text.count("\n", 0, start) + 1
    moved = (end - len(revision), end)
    if call.input is None:
        _unpaired(job, revision, where)
        return Pin(revision, moved, None, line)
    label = f"{where}.with.{call.input}"
    paired, low, high = _scalar(
        text, _only(_only(job, "with", f"{where}.with"), call.input, label), label
    )
    if paired != revision:
        raise WorkflowRefError(
            f"{label} is {paired!r} but {where}.uses pins {revision}; the pair "
            "must agree before it moves"
        )
    return Pin(revision, moved, (low, high), line)


def _unpaired(job: yaml.Node, revision: str, where: str) -> None:
    """Raise when the job passes its pin as an input the binding does not name."""
    for inputs in workflow_env._entries(job, "with"):
        if not isinstance(inputs, yaml.MappingNode):
            continue
        for name, value in inputs.value:
            if isinstance(value, yaml.ScalarNode) and value.value == revision:
                raise WorkflowRefError(
                    f"{where}.with.{name.value} also holds {revision}, but the "
                    "binding names no input; moving uses: alone would split them"
                )


def producers(bindings: Bindings) -> list[str]:
    """The producers this consumer reads with the producer token, sorted: those of
    its admitted workflow-ref bindings, and the private ones Core admits for it.

    This is the whole scope of the producer read token binding-converge.yml
    mints (contents: read). A binding Core does not admit blocks before any
    producer is read, so its producer is not listed and no token covers it.
    """
    found: set[str] = set()
    for binding in bindings.bindings:
        if binding.klass != WORKFLOW_REF:
            if private_producer.admitted(bindings.consumer, binding.producer):
                found.add(binding.producer)
            continue
        try:
            admitted(bindings.consumer, binding)
        except WorkflowRefError:
            continue
        found.add(binding.producer)
    return sorted(found)


def observe(binding: Binding, token: str | None) -> str:
    """The full SHA the producer's declared branch names now (producer-head).

    ``token`` is the producer read token (or None: an anonymous read). It
    reaches git only through the credential helper's environment variable
    (``remote._git``), never the URL or argv, so it is in no output.
    """
    source = binding.version_source
    assert source is not None
    ref = f"refs/heads/{source.branch}"
    result = remote._git(["ls-remote", binding.producer_url, ref], token)
    if result.returncode != 0:
        raise WorkflowRefError(
            f"git ls-remote {binding.producer} {ref} failed with "
            f"{result.returncode}: {result.stderr.strip()[:400] or 'no output'}"
        )
    found = [
        sha
        for sha, _, name in (line.partition("\t") for line in result.stdout.split("\n"))
        if name == ref
    ]
    if len(found) != 1 or not COMMIT.match(found[0]):
        raise WorkflowRefError(
            f"{binding.producer} names no single commit at {ref}; nothing is proposed"
        )
    return found[0]


def forward(binding: Binding, current: str, observed: str, token: str | None) -> None:
    """Raise unless ``current`` is an ancestor of ``observed`` on the branch."""
    source = binding.version_source
    assert source is not None
    scratch = tempfile.mkdtemp(prefix="l9-workflow-ref-")
    try:
        clone = str(pathlib.Path(scratch) / "producer.git")
        cloned = remote._git(
            ["clone", "--quiet", "--bare", "--filter=tree:0", "--single-branch"]
            + ["--no-tags", "--branch", source.branch, binding.producer_url, clone],
            token,
        )
        if cloned.returncode != 0:
            raise WorkflowRefError(
                f"cannot read {binding.producer} {source.branch}: "
                f"{cloned.stderr.strip()[:400] or 'no output'}"
            )
        ancestry = remote._git(
            ["merge-base", "--is-ancestor", current, observed], token, cwd=clone
        )
        if ancestry.returncode != 0:
            raise _backward(binding, current, observed)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _backward(binding: Binding, current: str, observed: str) -> WorkflowRefError:
    source = binding.version_source
    assert source is not None
    return WorkflowRefError(
        f"binding {binding.id} pins {current[:12]}, which is not an "
        f"ancestor of {binding.producer} {source.branch} {observed[:12]}; "
        "the engine never moves a pin backward or off its branch"
    )


def last_change(binding: Binding, current: str, token: str | None) -> Callee:
    """The producer commit that last changed the called file (callee-last-change).

    Read from the branch's own history (``--first-parent``, one state per merge),
    as ``vendored`` reads it: the commits REST endpoint also lists commits that
    were only ever on a merged branch. ``current`` must be on the branch, and an
    ancestor of the target unless it already holds the same file; a file the
    branch does not have now raises, so a deleted callee never becomes a move.
    """
    assert binding.call is not None and binding.version_source is not None
    path = binding.call.workflow
    try:
        with vendored.producer(binding, token) as clone:
            states = vendored._states(clone, path)
            wanted = vendored.object_id(clone, states[0], path) if states else None
            if wanted is None:
                raise WorkflowRefError(
                    f"{binding.producer} {binding.version_source.branch} has no "
                    f"{path}; nothing is proposed"
                )
            target = states[0]

            def reaches(commit: str) -> bool:
                return (
                    vendored._run(
                        clone,
                        "merge-base",
                        "--is-ancestor",
                        current,
                        commit,
                        token=token,
                    ).returncode
                    == 0
                )

            if not reaches("HEAD"):
                raise _backward(binding, current, target)
            held = vendored.object_id(clone, current, path) == wanted
            if not held and not reaches(target):
                raise _backward(binding, current, target)
            return Callee(target, held)
    except vendored.VendoredError as error:
        raise WorkflowRefError(str(error)) from error


def rewrite(workspace: pathlib.Path, binding: Binding, revision: str) -> int:
    """Move the call and its paired input, if any; return the values moved."""
    if not COMMIT.match(revision):
        raise WorkflowRefError(f"{revision!r} is not a full 40-hex SHA")
    assert binding.file is not None
    pin = locate(workspace, binding)
    if pin.revision == revision:
        return 0
    text = workflow_env._read(workspace, binding.file)
    spans = [pin.uses] if pin.paired is None else [pin.uses, pin.paired]
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + revision + text[end:]
    path = workflow_env._path(workspace, binding.file)
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    return len(spans)

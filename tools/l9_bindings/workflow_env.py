"""``workflow-env``: a pin written as a workflow ``env:`` value.

Some consumer workflows check a producer out at a pinned commit or tag held in
an ``env:`` key rather than in a ``uses:`` reference or a lock — Core's
``nightly-sink.yml`` and ``nightly-full-suite.yml`` (``L9_ASSURANCE_RELEASE``,
``L9_HARNESS_PIN``, moved by hand in #635) and l9-state's
``state-conformance.yml`` (``L9_SCE_RELEASE``). No binding class could name
such a pin, so it went stale by hand. This class names it:

* **Declared targets only.** A binding lists every ``env:`` key it moves —
  (file, key, job), the job absent for the workflow-level ``env:`` — and all
  of them move together, in one commit and one pull request.
* **Located structurally, written byte-exactly.** Each file is composed as
  YAML and the key is found at the declared scope by its node marks; only the
  value's characters change, so comments, quoting, ordering and line endings
  survive.
* **Fail closed.** A declared key that is missing, a value not in the declared
  form (a full 40-hex commit, or a ``vMAJOR.MINOR.PATCH`` tag in the channel),
  the same key set at an undeclared scope of a target file, a key twice in one
  mapping, or targets that disagree with each other all block, and nothing is
  written. A current value that is not a release of the producer's channel, or
  that is newer than a channel-head target, blocks too: the engine never moves
  a pin it cannot place, and never moves one backward.
"""

from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass

import yaml

from . import remote
from .model import FORM_COMMIT, FORM_TAG, Binding, EnvTarget

COMMIT = re.compile(r"^[0-9a-f]{40}$")
TAG = re.compile(r"^v(?P<version>\d+\.\d+\.\d+)$", re.ASCII)
_STRING = "tag:yaml.org,2002:str"


class WorkflowEnvError(Exception):
    """A workflow-env binding cannot be evaluated or moved; nothing is proposed."""


@dataclass(frozen=True)
class Occurrence:
    """One declared target as found: its value and where the value's text is."""

    target: EnvTarget
    value: str
    line: int
    start: int
    end: int


def _path(workspace: pathlib.Path, file: str) -> pathlib.Path:
    """``file`` inside the workspace's workflow directory; raises otherwise.

    The model already confines ``file`` to ``.github/workflows/<name>.yml``;
    this checks the resolved path as well, so no binding can read or write
    outside the workflow directory, and a symlink is never followed.
    """
    root = (workspace / ".github" / "workflows").resolve()
    path = (workspace / file).resolve()
    if path.parent != root or (workspace / file).is_symlink() or not path.is_file():
        raise WorkflowEnvError(f"{file} is not a workflow file in {workspace}")
    return path


def _read(workspace: pathlib.Path, file: str) -> str:
    path = _path(workspace, file)
    try:
        # newline="": every byte other than the pin survives, line endings too.
        with path.open(encoding="utf-8", newline="") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError) as error:
        raise WorkflowEnvError(f"{file} is not readable: {error}") from error


def _entries(node: yaml.Node | None, key: str) -> list[yaml.Node]:
    """Every value node for ``key`` in a mapping node (duplicates included)."""
    if not isinstance(node, yaml.MappingNode):
        return []
    return [
        value
        for name, value in node.value
        if isinstance(name, yaml.ScalarNode) and name.value == key
    ]


def _one(node: yaml.Node | None, key: str) -> yaml.Node | None:
    found = _entries(node, key)
    return found[-1] if found else None


Scope = tuple[str | None, str | None, yaml.Node]


def _env_values(
    holder: yaml.Node | None, key: str, job: str | None, step: str | None
) -> list[Scope]:
    """``key`` in every ``env:`` mapping of ``holder`` (a workflow, job or step)."""
    return [
        (job, step, value)
        for env in _entries(holder, "env")
        for value in _entries(env, key)
    ]


def _job_scopes(name: str, job: yaml.Node, key: str) -> list[Scope]:
    found = _env_values(job, key, name, None)
    steps = _one(job, "steps")
    if isinstance(steps, yaml.SequenceNode):
        for index, step in enumerate(steps.value):
            found += _env_values(step, key, name, f"steps[{index}]")
    return found


def _scopes(root: yaml.Node, key: str) -> list[Scope]:
    """Every ``env:`` occurrence of ``key``: (job, step label, value node).

    ``job`` None is the workflow level; a step label marks a step-level env,
    which is never a declarable target and so always an undeclared occurrence.
    """
    found = _env_values(root, key, None, None)
    jobs = _one(root, "jobs")
    if isinstance(jobs, yaml.MappingNode):
        for name, job in jobs.value:
            if isinstance(name, yaml.ScalarNode):
                found += _job_scopes(name.value, job, key)
    return found


def _span(text: str, node: yaml.ScalarNode, where: str) -> tuple[int, int]:
    """The characters of the scalar's value, quotes excluded."""
    start, end = node.start_mark.index, node.end_mark.index
    if node.style in ("'", '"'):
        start, end = start + 1, end - 1
    elif node.style not in (None, ""):
        raise WorkflowEnvError(f"{where} is a block scalar; only a plain value moves")
    if text[start:end] != node.value:
        raise WorkflowEnvError(
            f"{where} is written with escapes or folding; only a literal value moves"
        )
    return start, end


def _in_form(binding: Binding, value: str) -> bool:
    if binding.form == FORM_COMMIT:
        return bool(COMMIT.match(value))
    match = TAG.match(value)
    return match is not None and value.startswith(f"{binding.channel}.")


def _value(binding: Binding, node: yaml.Node, label: str) -> str:
    """The node's string value; raises unless it is in the declared form."""
    if not isinstance(node, yaml.ScalarNode) or node.tag != _STRING:
        raise WorkflowEnvError(
            f"{label} is not a string, so it is not a {binding.form}"
        )
    if not _in_form(binding, node.value):
        expected = (
            "a full 40-hex commit"
            if binding.form == FORM_COMMIT
            else f"a release tag {binding.channel}.MINOR.PATCH"
        )
        raise WorkflowEnvError(
            f"{label} is {node.value!r}, not {expected} "
            f"(form {binding.form}); only a value in the declared form moves"
        )
    return node.value


def _key_occurrences(
    binding: Binding,
    file: str,
    text: str,
    root: yaml.Node,
    declared: dict[str | None, EnvTarget],
    taken: set[int],
) -> list[Occurrence]:
    """Every declared scope of one key in one file, found exactly once."""
    key = next(iter(declared.values())).key
    found: list[Occurrence] = []
    seen: set[str | None] = set()
    for job, step, node in _scopes(root, key):
        target = declared.get(job)
        label = (
            f"{file} {f'jobs.{job}.' if job else ''}"
            f"{f'{step}.' if step else ''}env.{key}"
        )
        if step is not None or target is None:
            raise WorkflowEnvError(
                f"{label} is set at a scope binding {binding.id} does not "
                "declare; moving the declared keys alone would leave it "
                "conflicting, so nothing is proposed"
            )
        if job in seen:
            raise WorkflowEnvError(f"{label} is set twice in one mapping")
        seen.add(job)
        value = _value(binding, node, label)
        assert isinstance(node, yaml.ScalarNode)
        start, end = _span(text, node, label)
        if start in taken:
            # An anchored env mapping (`env: &pins` / `env: *pins`) gives two
            # declared targets one node and one span; splicing it once per
            # target would corrupt the value, so a shared value never moves.
            raise WorkflowEnvError(
                f"{label} shares its value with another target through a "
                "YAML anchor or alias; only a literal value per key moves"
            )
        taken.add(start)
        found.append(Occurrence(target, value, node.start_mark.line + 1, start, end))
    missing = [target.label for job, target in declared.items() if job not in seen]
    if missing:
        raise WorkflowEnvError(
            f"{missing[0]} is missing; binding {binding.id} declares it"
        )
    return found


def _file_occurrences(binding: Binding, file: str, text: str) -> list[Occurrence]:
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        raise WorkflowEnvError(f"{file} is not readable YAML: {error}") from error
    if not isinstance(root, yaml.MappingNode):
        raise WorkflowEnvError(f"{file} is not a workflow mapping")
    targets = [target for target in binding.env if target.file == file]
    found: list[Occurrence] = []
    taken: set[int] = set()
    for key in dict.fromkeys(target.key for target in targets):
        declared = {target.job: target for target in targets if target.key == key}
        found += _key_occurrences(binding, file, text, root, declared, taken)
    return found


def occurrences(workspace: pathlib.Path, binding: Binding) -> list[Occurrence]:
    """Every declared target, located; raises unless all agree on one value."""
    found: list[Occurrence] = []
    for file in dict.fromkeys(target.file for target in binding.env):
        found += _file_occurrences(binding, file, _read(workspace, file))
    values = sorted({occurrence.value for occurrence in found})
    if len(values) != 1:
        listing = "; ".join(
            f"{occurrence.target.label}={occurrence.value}" for occurrence in found
        )
        raise WorkflowEnvError(
            f"binding {binding.id} declares keys that must move together, but "
            f"they disagree ({listing}); nothing is proposed until they agree"
        )
    return found


def releases(
    producer: str, channel: str, token: str | None
) -> dict[str, tuple[int, int, int]]:
    """Each release of the channel by tag and by peeled commit -> its version."""
    try:
        refs = remote._refs(producer, f"refs/tags/{channel}.*", token)
    except remote.RemoteError as error:
        raise WorkflowEnvError(str(error)) from error
    placed: dict[str, tuple[int, int, int]] = {}
    for name, sha in refs.items():
        if name.endswith("^{}"):
            continue
        match = TAG.match(name)
        if match is None:
            continue
        major, minor, patch = (int(part) for part in match.group("version").split("."))
        version = (major, minor, patch)
        placed[name] = version
        placed[refs.get(f"{name}^{{}}") or sha] = version
    return placed


def place(
    binding: Binding,
    current: str,
    target: tuple[int, int, int],
    token: str | None,
    *,
    forward_only: bool,
) -> None:
    """Raise unless ``current`` is a release of the channel (and not ahead).

    ``forward_only`` holds for a channel-head target: a pin newer than the
    channel head would be moved backward, so it blocks. A deployed-readiness
    target follows what is deployed and may move either way.
    """
    known = releases(binding.producer, binding.channel, token)
    version = known.get(current)
    if version is None:
        raise WorkflowEnvError(
            f"binding {binding.id} pins {current}, which names no release of "
            f"{binding.producer} channel {binding.channel}; a pin the engine "
            "cannot place is never moved"
        )
    if forward_only and version > target:
        raise WorkflowEnvError(
            f"binding {binding.id} pins {current} "
            f"(v{'.'.join(map(str, version))}), newer than the channel head "
            f"v{'.'.join(map(str, target))}; the engine never moves a pin backward"
        )


def value_for(binding: Binding, tag: str, commit: str) -> str:
    """What the binding writes for a release: its tag or its full commit."""
    return tag if binding.form == FORM_TAG else commit


def rewrite(workspace: pathlib.Path, binding: Binding, value: str) -> int:
    """Write ``value`` into every declared target; return how many moved.

    The targets are located again on the tree as it is now and must hold
    every check ``occurrences`` makes; nothing is written to any file unless
    every file can be.
    """
    if not _in_form(binding, value):
        raise WorkflowEnvError(f"{value!r} is not a {binding.form} for {binding.id}")
    found = occurrences(workspace, binding)
    planned: dict[str, str] = {}
    moved = 0
    for file in dict.fromkeys(occurrence.target.file for occurrence in found):
        text = original = _read(workspace, file)
        mine = [occurrence for occurrence in found if occurrence.target.file == file]
        for occurrence in sorted(mine, key=lambda o: o.start, reverse=True):
            if occurrence.value != value:
                text = text[: occurrence.start] + value + text[occurrence.end :]
                moved += 1
        if text != original:
            planned[file] = text
    for file, text in planned.items():
        with _path(workspace, file).open("w", encoding="utf-8", newline="") as handle:
            handle.write(text)
    return moved

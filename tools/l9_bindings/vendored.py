"""``vendored``: source a consumer carries as a copy of another repository's.

Some packages are not installed from a release: the consumer commits the
producer's files themselves (Website-Bot and SEO-Bot both carry
``packages/bot-interop``, installed with ``file:``). There is no pin to move, so
no other class sees them drift. This class compares the files:

* **Core admits the edge, and only Core declares it.** Every edge is an entry of
  ``vendored`` in Core's ``.l9/binding-defaults.yaml``. No consumer file can
  name this class; a consumer may only decline an edge by id
  (``defaults.opt_out``), like any organization default.
* **The producer's ``main`` is the one history.** A path is compared by its git
  object id (a tree or a blob: names, bytes and modes) with what the producer's
  branch held after each merge. Equal to the head: nothing to do. Equal to an
  earlier state: behind, so the head's files are copied. Equal to none: the copy
  was edited, or is ahead of the producer. That is somebody's work, so it blocks
  and is named, never overwritten.
* **Every path moves together**, in one pull request the consumer's CI runs on:
  this changes source code, so it is never delivered as a direct commit.
"""

from __future__ import annotations

import pathlib
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from . import remote
from .model import Binding

COMMIT = re.compile(r"^[0-9a-f]{40}$")


class VendoredError(Exception):
    """A vendored edge cannot be compared or copied; nothing is proposed."""


@dataclass(frozen=True)
class Comparison:
    """The consumer's paths against the producer's branch."""

    #: The producer commit that last changed any of the paths.
    target: str
    #: The newest producer commit whose paths the consumer holds, or None when
    #: its paths come from different ones.
    current: str | None
    #: Paths that hold an earlier state of the producer.
    behind: tuple[str, ...]


def _run(
    cwd: pathlib.Path, *arguments: str, token: str | None = None
) -> subprocess.CompletedProcess[str]:
    return remote._git(list(arguments), token, cwd=str(cwd))


def _output(cwd: pathlib.Path, *arguments: str, token: str | None = None) -> str:
    result = _run(cwd, *arguments, token=token)
    if result.returncode != 0:
        raise VendoredError(
            f"git {arguments[0]} failed with {result.returncode}: "
            f"{result.stderr.strip()[:400] or 'no output'}"
        )
    return result.stdout.strip()


def object_id(repository: pathlib.Path, commit: str, path: str) -> str | None:
    """The git object ``path`` is at ``commit``, or None where it has none."""
    result = _run(repository, "rev-parse", "--verify", "--quiet", f"{commit}:{path}")
    return result.stdout.strip() if result.returncode == 0 else None


@contextmanager
def producer(binding: Binding, token: str | None) -> Iterator[pathlib.Path]:
    """The producer's branch in a scratch clone: all its history, files on demand."""
    source = binding.version_source
    assert source is not None
    scratch = pathlib.Path(tempfile.mkdtemp(prefix="l9-vendored-"))
    try:
        clone = scratch / "producer"
        result = remote._git(
            ["clone", "--quiet", "--filter=blob:none", "--no-checkout", "--no-tags"]
            + ["--single-branch", "--branch", source.branch]
            + [binding.producer_url, str(clone)],
            token,
        )
        if result.returncode != 0:
            raise VendoredError(
                f"cannot read {binding.producer} {source.branch}: "
                f"{result.stderr.strip()[:400] or 'no output'}"
            )
        yield clone
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _states(clone: pathlib.Path, *paths: str) -> list[str]:
    """The commits of the branch that changed ``paths``, newest first.

    ``--first-parent``: what the branch itself held, one state per merge. A
    commit that was only ever on a merged branch was never the producer's main.
    """
    listed = _output(
        clone, "log", "--first-parent", "--format=%H", "HEAD", "--", *paths
    )
    return listed.splitlines()


def compare(
    workspace: pathlib.Path, binding: Binding, clone: pathlib.Path
) -> Comparison:
    """Where the consumer's copy stands; raises on an edited or newer one."""
    states = _states(clone, *binding.paths)
    if not states or not COMMIT.match(states[0]):
        raise VendoredError(
            f"{binding.producer} has none of {', '.join(binding.paths)}"
        )
    target = states[0]
    held = {path: object_id(workspace, "HEAD", path) for path in binding.paths}
    behind: list[str] = []
    foreign: list[str] = []
    for path in binding.paths:
        wanted = object_id(clone, target, path)
        if wanted is None:
            raise VendoredError(
                f"{binding.producer} no longer has {path}; Core's vendored entry "
                f"{binding.id} must be changed first"
            )
        if held[path] == wanted:
            continue
        if held[path] is None or any(
            object_id(clone, commit, path) == held[path]
            for commit in _states(clone, path)
        ):
            behind.append(path)
        else:
            foreign.append(path)
    if foreign:
        raise VendoredError(
            f"{', '.join(foreign)} match no state of {binding.producer} "
            f"{binding.channel}: edited here, or newer than the producer. "
            f"Change them in {binding.producer} first; nothing is overwritten"
        )
    current = next(
        (
            commit
            for commit in states
            if all(object_id(clone, commit, path) == held[path] for path in held)
        ),
        None,
    )
    return Comparison(target, current, tuple(behind))


def copy(
    workspace: pathlib.Path,
    binding: Binding,
    target: str,
    token: str | None,
) -> str | None:
    """Put the producer's files at ``target`` in the consumer's tree.

    Every declared path is replaced whole, so a file the producer deleted goes
    too. Then the declared refresh runs, because the consumer's own lock file
    records the version and the dependencies of each package. The copy is read
    back as git will commit it, ignore rules included. Returns the refresh.
    """
    with producer(binding, token) as clone:
        _output(clone, "checkout", "--quiet", target, "--", *binding.paths, token=token)
        for path in binding.paths:
            source, destination = clone / path, workspace / path
            if destination.is_symlink() or destination.is_file():
                destination.unlink()
            elif destination.is_dir():
                shutil.rmtree(destination)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, destination, symlinks=True)
            else:
                shutil.copy2(source, destination, follow_symlinks=False)
        if binding.refresh is not None:
            result = subprocess.run(
                shlex.split(binding.refresh),
                cwd=workspace,
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                raise VendoredError(
                    f"binding {binding.id}: {binding.refresh!r} failed with "
                    f"{result.returncode}: "
                    f"{(result.stderr or result.stdout).strip()[:800]}"
                )
        _output(workspace, "add", "--all")
        written = _output(workspace, "write-tree")
        for path in binding.paths:
            if object_id(workspace, written, path) != object_id(clone, target, path):
                raise VendoredError(
                    f"{path} would not be committed as {binding.producer} has it "
                    "at " + target[:12] + "; an ignore or attributes rule of the "
                    "consumer changes it"
                )
    outside = [
        name
        for name in _output(
            workspace, "diff", "--cached", "--name-only", "HEAD"
        ).splitlines()
        if name != binding.lock
        and not any(
            name == path or name.startswith(f"{path}/") for path in binding.paths
        )
    ]
    if outside:
        raise VendoredError(f"the copy changed {outside}, which it does not own")
    return binding.refresh

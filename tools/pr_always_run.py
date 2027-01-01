"""The tests a repository runs on every pull request (docs/pr-test-scope.md, 2027-01-01).

A repository whose pull requests test under Core's ceiling may name a few test files that
run whatever the change, first, beside the selected ones. It says so itself, in
``.l9/pr-always-run.json``, because Core's policy is public and its paths may not be::

    {"schema": "l9.pr-always-run/v1", "tests": ["tests/unit/test_example.py"]}

The list is read from the base commit, so a pull request cannot drop its own guard. A file
it names that the pull request no longer has is an error, never a skip: take it off the
list in one pull request, and delete it in the next. A pull request that changes the list
runs the base's, and its own must be valid before it can be merged. Only a list that is
already broken at the base is replaced by the pull request's valid one; otherwise no pull
request could repair it.

Standard library only, beside its sibling ``pr_test_scope``, whose candidates decide what
counts as a test file here.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

import pr_test_scope

LIST_FILE = ".l9/pr-always-run.json"
LIST_SCHEMA = "l9.pr-always-run/v1"
MAX_TESTS = 15

_REGULAR_MODES = frozenset({"100644", "100755"})
_TWO_STEPS = (
    f"take it off {LIST_FILE} in one pull request and delete or move it in the next"
)


class AlwaysRunError(RuntimeError):
    """The list, or a file it names, cannot be used; the check fails and says why."""


def _tree_mode(workspace: Path, revision: str, path: str) -> str:
    """The mode of ``path`` at ``revision``, or ``""`` when it is not there."""

    literal = f":(literal){path}"
    entry = pr_test_scope._git(workspace, "ls-tree", "-z", revision, "--", literal)
    return entry.split(" ", 1)[0] if entry else ""


def _text(workspace: Path, revision: str) -> str | None:
    """The list's text at ``revision``, ``None`` when it has none."""

    mode = _tree_mode(workspace, revision, LIST_FILE)
    if not mode:
        return None
    if mode not in _REGULAR_MODES:
        raise AlwaysRunError(f"{LIST_FILE} is not a regular file at {revision[:12]}")
    return pr_test_scope._git(workspace, "show", f"{revision}:{LIST_FILE}")


def parse(text: str) -> list[str]:
    """The paths a list names, in its order; anything malformed raises."""

    try:
        data = json.loads(text)
    except ValueError as error:
        raise AlwaysRunError(f"{LIST_FILE} is not JSON: {error}") from None
    if not isinstance(data, dict) or set(data) != {"schema", "tests"}:
        raise AlwaysRunError(f"{LIST_FILE} needs exactly the keys schema and tests")
    if data["schema"] != LIST_SCHEMA:
        raise AlwaysRunError(f"{LIST_FILE} schema must be {LIST_SCHEMA!r}")
    tests = data["tests"]
    if not isinstance(tests, list) or not 1 <= len(tests) <= MAX_TESTS:
        raise AlwaysRunError(
            f"{LIST_FILE} tests must name 1 to {MAX_TESTS} files, not "
            + (str(len(tests)) if isinstance(tests, list) else "another value")
        )
    for path in tests:
        if (
            not isinstance(path, str)
            or PurePosixPath(path).as_posix() != path
            or PurePosixPath(path).is_absolute()
            or ".." in PurePosixPath(path).parts
            or not path.endswith(".py")
            or any(character in path for character in "*?[]:\\\n\r")
        ):
            raise AlwaysRunError(
                f"{LIST_FILE}: {path!r} is not the repository path of one test file"
            )
    if len(set(tests)) != len(tests):
        raise AlwaysRunError(f"{LIST_FILE} names a file twice")
    return list(tests)


def _usable(workspace: Path, paths: Sequence[str], folders: Sequence[str]) -> None:
    """Raise unless every path is a test file the repository's pytest runs here."""

    for path in paths:
        if _tree_mode(workspace, "HEAD", path) not in _REGULAR_MODES:
            raise AlwaysRunError(
                f"{LIST_FILE} names {path}, which this pull request does not have; "
                + _TWO_STEPS
            )
        if pr_test_scope.in_folders(path, folders):
            raise AlwaysRunError(
                f"{LIST_FILE} names {path}, which lies in a folder Core's "
                ".l9/pr-classes.json declares as excluded from the suite"
            )
    tracked = pr_test_scope.tracked_files(workspace)
    candidates = set(pr_test_scope._candidates(workspace, tracked, "HEAD")[0])
    for path in paths:
        if path not in candidates:
            raise AlwaysRunError(
                f"{LIST_FILE} names {path}, which the repository's pytest "
                "configuration does not collect"
            )


def _load(workspace: Path, base: str, folders: Sequence[str]) -> list[str]:
    try:
        pr_test_scope._resolve_commit(workspace, "HEAD")
    except pr_test_scope.ScopeError:
        # No revision to read at all: the scope itself is unknown and says so. Only a
        # list that is plainly there makes this an error.
        if not (workspace / LIST_FILE).exists():
            return []
        raise
    try:
        resolved = pr_test_scope._resolve_commit(workspace, base)
    except pr_test_scope.ScopeError:
        # Only the event or the checkout can hide the base, never the pull request.
        resolved = "HEAD"
    bound, proposed = _text(workspace, resolved), _text(workspace, "HEAD")
    changed = proposed is not None and proposed != bound
    if changed:
        assert proposed is not None
        own = parse(proposed)
        _usable(workspace, own, folders)
    if bound is None:
        return []
    try:
        paths = parse(bound)
        absent = [p for p in paths if not _tree_mode(workspace, resolved, p)]
        if absent:
            raise AlwaysRunError(f"{LIST_FILE} names {absent[0]}, which does not exist")
    except AlwaysRunError:
        if not changed:
            raise
        return own
    _usable(workspace, paths, folders)
    return paths


def load(workspace: Path, base: str, folders: Sequence[str] = ()) -> list[str]:
    """The files that run first on this pull request, ``[]`` when none is declared."""

    try:
        return _load(workspace.resolve(), base, folders)
    except pr_test_scope.ScopeError as error:
        raise AlwaysRunError(f"{LIST_FILE} cannot be applied: {error}") from None


def write_argsfile(workspace: Path, paths: Sequence[str], output_dir: Path) -> Path:
    """pytest arguments that run ``paths`` and no other candidate, for a phase whose own
    command is unscoped: the named files cannot be added to that one, since a bare
    ``pytest`` would then run nothing else."""

    root = workspace.resolve()
    tracked = pr_test_scope.tracked_files(root)
    tests = pr_test_scope._candidates(root, tracked, "HEAD")[0]
    decision: dict[str, object] = {
        "selected": list(paths),
        "ignored": sorted(set(tests) - set(paths)),
        "no_cov": pr_test_scope.uses_pytest_cov(root),
    }
    return pr_test_scope.write_argsfile(root, decision, output_dir)

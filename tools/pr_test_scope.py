#!/usr/bin/env python3
"""Which of a consumer's pytest files a pull request can affect (PR-TEST-SCOPE).

Core's repository verification (``run-repository-verification/run.py``) runs
this module on a ``pull_request`` event before the consumer's final test phase,
when Core's ``.l9/pr-test-scope.json`` has the repository in ``shadow`` or
``on``. It reads the consumer's git work tree and the change, and decides:

``full``
    Do not scope. Any doubt lands here: an unreadable base or diff, a change to
    a configuration, lock or Make file that can change how every test runs, a
    conftest change, a CI workflow change, an added test file or any added
    path inside a ``tests``/``test`` directory (it can change what CI
    collects, which a repository's coverage guards check and no import
    reaches), more than ``MAX_CHANGED`` changed paths, a non-Python change no
    test names, no tracked test file at all, or any error.
``scoped``
    Run exactly the selected test files: this decision is the authoritative
    selection (CCVC L3). The argsfile names every selected file by its
    absolute path as a positional argument, so pytest collects it even when
    the consumer's test target does not name it (pytest unions positional
    arguments from ``PYTEST_ADDOPTS`` with the command line's and collects a
    file once). It also carries ``--ignore`` and ``--deselect`` for every
    other candidate (``--ignore`` skips a directory-collected file;
    ``--deselect`` also removes a file the Makefile names explicitly, which
    ``--ignore`` does not), plus ``--no-cov`` when the repository statically
    uses pytest-cov.
``none``
    No test file is affected. pytest would exit 5 ("no tests ran") with every
    file deselected, so the caller skips the test phase instead.

A test file is selected when it is changed itself, when it transitively
imports a changed Python module, when a ``conftest.py`` in one of its
directories does, or when one of its string literals names a changed file
(its repository path, or its basename as a path component). A changed file that
is not Python also selects every test that imports, or names, a Python file
whose string literals may read it (:func:`_data_readers`): product code can
load a data file that only one test names. A test that names a script by its path
is selected when that script transitively imports a changed module. Imports are read statically with ``ast``; an
import that resolves to no module of the repository is matched by its dotted
suffix (``l9_repo.contract`` reaches ``tools/l9_repo/contract.py``), and a file
``ast`` cannot parse is assumed to import every changed module. Each of these
approximations selects more, never less; what is not followed at all is listed in
docs/pr-test-scope.md.

The candidates are the consumer's executable tests (CCVC F-006): the tracked
files pytest's own recursion from the rootdir would collect under the
consumer's configuration at ``head``. A candidate matches ``python_files``,
lies in no directory ``norecursedirs`` names, and is not removed by
``addopts`` ``--ignore`` or ``--ignore-glob``. The configuration is read through
``tools/expected_tests.py`` ``pytest_options``, Core's one reader of it. A
test-shaped file outside that scope, such as one under ``docs/`` or an archive
the consumer excludes, is never selected, ignored or counted; the decision
lists it under ``excluded``.

``--follow-workflows`` (off by default; Core's own test jobs only). A changed
workflow selects the tests that reach a file that may read it
(:func:`workflow_readers`) instead of the whole suite. It is for a repository
whose tests read workflow files as data and whose test jobs live in the
:data:`WHOLE_SUITE_WORKFLOWS`, which keep selecting the whole suite. No
consumer's selection passes it.

The shadow record (CI-SELECTIVE-REUSE L1). Three reasons for ``full`` are
re-judged, and the decision then also carries ``shadow``: what the scope would
have been. Nothing that runs changes; the record is the evidence a later
activation is judged on (docs/pr-test-scope-docs-data.md).

* ``make_paths``: every Make file the change touches only adds or removes
  test paths in a list (``REPO_TEST_FAST_PATHS += tests/x``). The listed tests
  would be selected (:func:`make_path_list_change`).
* ``added_paths``: a path added inside a test directory. The tests that reach
  a Python module whose literals name the path, its directory or a glob over
  it would be selected: a coverage guard that globs the test tree is such a
  reader.
* ``unnamed_files``: a changed non-Python file that no test names, below a
  top-level directory, outside every test directory and not itself a runner
  file. Followed to its readers the same way.

A workflow, Make, shell or tool configuration file that names such a path
cannot be followed to a test, and a reader no test reaches is untested by this
evidence: either keeps the record at ``full`` (:func:`docs_data_readers`).

``--max-files N`` (Core's repositories under its pull-request ceiling) bounds the result
before anything runs (:func:`bound`). A selection of more than N files keeps the N one
step from the change; a change that is ``full`` keeps half as many, or its own changed
tests when they are more. The decision says under ``bounded`` how many affected files it
left to the nightly. ``full`` then remains only for a change with no such test.

``--excluded-folder GLOB`` (the folders Core's ``.l9/pr-classes.json`` declares as
``test_exclusions``): a test file there is never selected and takes none of those places.
``--always-run PATH`` (the repository's own list, ``tools/pr_always_run.py``) names a file
that runs whatever the change, before the others and beside that limit. Both are repeated,
and neither changes anything when it is absent. ``--changed-first`` runs the test files the
change touches next, and names them in the decision.

``testpaths`` is deliberately not applied. pytest uses it only for an
invocation that names no path, and the consumer's test target names its own
paths, so narrowing on ``testpaths`` could drop tests the phase runs. pytest
collects a path its command names even when ``collect_ignore`` covers it, so a
test under such a path is a candidate when a Make file lists the path
(:func:`_listed_despite_ignore`); left out, it would run on every pull request
whatever was selected. An unreadable configuration is the full suite.

Standard library only. It imports nothing from Core except its sibling
``tools/expected_tests.py`` (loaded by path), and runs as

    python3 -I tools/pr_test_scope.py --workspace <dir> --base <sha> \\
        --head <sha> [--output-dir <dir>]

It always exits 0 and prints one JSON object: ``mode``, ``reason``,
``selected``, ``ignored``, ``total``, ``changed``, ``no_cov``, ``excluded``,
``discovery``, ``shadow`` (the shadow record, or null) and ``argsfile`` (the
written argsfile, or empty).
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import functools
import glob
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

MODE_FULL = "full"
MODE_SCOPED = "scoped"
MODE_NONE = "none"

#: More changed paths than this is not scoped: the import graph would select
#: most of the suite anyway, and a change that wide deserves the whole suite.
MAX_CHANGED = 300
GIT_TIMEOUT_SECONDS = 60

#: A change to any of these can change how every test runs.
FULL_BASENAMES = frozenset(
    {
        "conftest.py",
        "pyproject.toml",
        "setup.cfg",
        "setup.py",
        "pytest.ini",
        "tox.ini",
        "uv.lock",
        "poetry.lock",
        "Makefile",
        "Repo.mk",
        ".python-version",
    }
)
FULL_PATTERNS = ("requirements*.txt", "*.mk")

#: Changed Python files Core declares not test-relevant (P0 C.1 G3): fnmatch
#: patterns over repository-relative paths. A changed ``.py`` file that reaches
#: no test escalates an empty selection to the whole suite unless it matches
#: one of these. Empty by declaration; each addition is its own reviewed pull
#: request (tests/tools/test_pr_test_scope.py holds it empty until then).
NON_TEST_RELEVANT: tuple[str, ...] = ()

#: Adding a path inside one of these directories can change what CI collects.
TEST_DIRECTORIES = frozenset({"tests", "test"})
#: A change here can change which tests a required check runs.
WORKFLOW_PREFIX = ".github/workflows/"
#: With ``--follow-workflows``, the workflows that still select the whole suite:
#: they start Core's own test jobs (CI-SELECTIVE-REUSE P2 L-C).
WHOLE_SUITE_WORKFLOWS = frozenset(
    {".github/workflows/org-ci.yml", ".github/workflows/self-ci.yml"}
)

#: Where a repository's pytest-cov use is visible without running anything.
COVERAGE_FILES = (
    "Makefile",
    "Repo.mk",
    "pyproject.toml",
    "pytest.ini",
    "setup.cfg",
    "tox.ini",
)
COVERAGE_MK_DIRS = (".", "ops/make")
COVERAGE_FLAG = "--cov"

ARGSFILE_NAME = "l9-pr-test-scope.args"

#: The only revisions the tool accepts: a full SHA-1 or SHA-256 object id, or HEAD.
REVISION = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}|HEAD")
#: What ``git rev-parse`` prints for a commit.
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


#: Why a strict decision was ``full`` in a way the shadow record re-judges.
CAUSE_MAKE = "make_paths"
CAUSE_ADDED = "added_paths"
CAUSE_DATA = "unnamed_files"


class ScopeError(RuntimeError):
    """The scope cannot be established; the caller runs the whole suite.

    ``cause`` names a reason the shadow record re-judges (CI-SELECTIVE-REUSE
    L1), else it is empty. ``shadow`` is that record once computed.
    """

    def __init__(self, message: str, cause: str = "") -> None:
        super().__init__(message)
        self.cause = cause
        self.shadow: dict[str, object] | None = None


def _git(workspace: Path, *args: str) -> str:
    try:
        completed = subprocess.run(
            ["git", "-C", str(workspace), *args],
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ScopeError(f"cannot run git {args[0]}: {error}") from None
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise ScopeError(f"git {args[0]} failed: {detail or completed.returncode}")
    try:
        return completed.stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise ScopeError(f"git {args[0]} printed a non-UTF-8 path") from None


def _resolve_commit(workspace: Path, revision: str) -> str:
    """The commit SHA ``revision`` names, as git prints it.

    The revision comes from the command line, so it is never handed on as it
    is (the pattern of ``tools/promotion_canary.py`` ``resolve_base``): it must
    be a full object id or ``HEAD``, it is resolved with ``rev-parse --verify``
    after ``--end-of-options``, and only the SHA git prints is used afterwards.
    """
    if not REVISION.fullmatch(revision):
        raise ScopeError(f"revision {revision[:12]!r} is not a full commit id or HEAD")
    try:
        printed = _git(
            workspace,
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{revision}^{{commit}}",
        ).strip()
    except ScopeError:
        raise ScopeError(f"revision {revision[:12]} is not in this clone") from None
    if not COMMIT.fullmatch(printed):
        raise ScopeError(f"revision {revision[:12]} does not name a commit")
    return printed


def _diff_spec(
    workspace: Path, base: str, head: str, *, tree_diff: bool = False
) -> str:
    """``base...head`` (the change since the merge base); two-dot when the
    two share no merge base in this clone.

    ``tree_diff`` always gives the two-dot ``base..head``: the exact change
    from tree ``base`` to tree ``head``. RECEIPT-REUSE R2 needs it when
    ``base`` is a pull request's earlier merge commit. A three-dot diff from
    that commit would start at the older ``main`` the two share, and so would
    count the pull request's own change again.
    """

    if not base or not head:
        raise ScopeError("the base or head revision is not known")
    base_sha = _resolve_commit(workspace, base)
    head_sha = _resolve_commit(workspace, head)
    if tree_diff:
        return f"{base_sha}..{head_sha}"
    try:
        _git(workspace, "merge-base", base_sha, head_sha)
        return f"{base_sha}...{head_sha}"
    except ScopeError:
        return f"{base_sha}..{head_sha}"


def _diff_names(workspace: Path, spec: str, *options: str) -> list[str]:
    listing = _git(
        workspace, "diff", "--name-only", "--no-renames", *options, "-z", spec, "--"
    )
    return sorted({item for item in listing.split("\0") if item})


def changed_paths(
    workspace: Path, base: str, head: str, *, tree_diff: bool = False
) -> list[str]:
    """Every path the change adds, modifies or deletes, renames as both sides.

    Renames are split (``--no-renames``) so a deleted module's importers are
    still found.
    """

    return _diff_names(
        workspace, _diff_spec(workspace, base, head, tree_diff=tree_diff)
    )


def added_paths(
    workspace: Path, base: str, head: str, *, tree_diff: bool = False
) -> list[str]:
    """Every path the change adds (a rename's new side included)."""

    return _diff_names(
        workspace,
        _diff_spec(workspace, base, head, tree_diff=tree_diff),
        "--diff-filter=A",
    )


def tracked_files(workspace: Path) -> list[str]:
    listing = _git(workspace, "ls-files", "-z", "--cached")
    return sorted({item for item in listing.split("\0") if item})


def is_test_file(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.endswith(".py") and (
        name.startswith("test_") or name.endswith("_test.py")
    )


def forces_full(path: str) -> bool:
    name = PurePosixPath(path).name
    return name in FULL_BASENAMES or any(
        fnmatch.fnmatchcase(name, pattern) for pattern in FULL_PATTERNS
    )


def adds_to_collection(path: str) -> bool:
    """True when adding ``path`` can change which tests CI collects.

    A new test-shaped file, or any new file inside a ``tests`` or ``test``
    directory (a new test package, its fixtures or data). A repository's
    coverage guards, which glob the whole test tree, are reached by no import
    and name no new file, so the import graph cannot select them
    (L26-SEL-1: Cursor-Governance #1959).
    """

    parent_parts = PurePosixPath(path).parts[:-1]
    return is_test_file(path) or any(part in TEST_DIRECTORIES for part in parent_parts)


def changes_ci_collection(path: str) -> bool:
    """True for a CI workflow: it decides which tests a required check runs."""

    return path.startswith(WORKFLOW_PREFIX)


def is_docs(path: str) -> bool:
    return path.startswith("docs/") and path.endswith(".md")


# --- Make files that only list test paths (CI-SELECTIVE-REUSE L1) --------------

MAKE_BASENAMES = frozenset({"Makefile", "Repo.mk"})
_MAKE_ASSIGNMENT = re.compile(r"^[A-Za-z0-9_.-]+\s*(?::=|\+=|\?=|=)\s*")


def is_make_file(path: str) -> bool:
    name = PurePosixPath(path).name
    return name in MAKE_BASENAMES or name.endswith(".mk")


def _diff_lines(workspace: Path, spec: str, path: str) -> list[str]:
    """The text of every line the change adds to or removes from ``path``."""

    patch = _git(workspace, "diff", "--no-renames", "-U0", spec, "--", path)
    return [
        line[1:]
        for line in patch.splitlines()
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]


def _listed_tests(
    line: str, tests: Sequence[str], test_set: set[str]
) -> list[str] | None:
    """The candidate tests one Make line lists; ``[]`` for a blank or comment
    line, ``None`` when the line is anything else than a list of test paths."""

    text = line.strip().removesuffix("\\").strip()
    if not text or text.startswith("#"):
        return []
    text = _MAKE_ASSIGNMENT.sub("", text, count=1)
    listed: list[str] = []
    for word in text.split():
        bare = word.rstrip("/")
        under = [test for test in tests if test.startswith(bare + "/")]
        if bare in test_set:
            listed.append(bare)
        elif under and "$" not in bare:
            listed.extend(under)
        else:
            return None
    return listed


def make_path_list_change(
    workspace: Path, spec: str, path: str, tests: Sequence[str]
) -> list[str] | None:
    """The test files a Make file's change lists, or ``None`` when the change
    is anything more than a list of test paths.

    A changed line counts when, after an optional ``NAME :=`` / ``NAME +=``
    and without its continuation backslash, every word is a candidate test
    file or a directory holding one. Blank and comment lines count and list
    nothing. A recipe line, a rule, a variable reference or any other word
    makes the whole change unreadable, and the caller keeps the whole suite.
    Returns the listed candidate test files (a removed line's included: they
    are selected, never dropped).
    """

    test_set = set(tests)
    listed: set[str] = set()
    for raw in _diff_lines(workspace, spec, path):
        found = _listed_tests(raw, tests, test_set)
        if found is None:
            return None
        listed.update(found)
    return sorted(listed)


# --- documentation data (CI-SELECTIVE-REUSE L1) --------------------------------

DOCS_ROOT = "docs"
#: A tracked file larger than this is not searched for a reference; a file
#: that cannot be searched is treated as a possible reader.
DOCS_DATA_SCAN_BYTES = 1_000_000
#: More unnamed documentation data files than this is not judged.
DOCS_DATA_MAX_PATHS = 50
_GLOB_CHARACTERS = frozenset("*?[")


def is_docs_data_candidate(path: str) -> bool:
    """A changed file the shadow record may follow to its readers.

    Any non-Python file below a top-level directory, outside every test
    directory, that is not itself a runner file (a changed workflow, Make,
    shell or tool configuration file starts or configures checks, and is
    never followed). Only the shape: whether anything reads it is
    :func:`docs_data_readers`. The name is from the first case this was built
    for, documentation data.
    """

    parts = PurePosixPath(path).parts
    return (
        len(parts) >= 2
        and not path.endswith(".py")
        and not any(part in TEST_DIRECTORIES for part in parts[:-1])
        and not is_runner_file(path)
    )


def _docs_ancestors(path: str) -> list[str]:
    """Every directory of ``path`` below its top-level directory
    (``docs/a``, ``docs/a/b`` for ``docs/a/b/c.json``)."""

    parts = PurePosixPath(path).parts
    return ["/".join(parts[:end]) for end in range(2, len(parts))]


def _is_glob(text: str) -> bool:
    return any(character in _GLOB_CHARACTERS for character in text)


#: The non-Python files whose text names the paths they run or configure: the
#: workflow, action and Make files of ``tools/pr_class.py`` ``REFERENCE_GLOBS``
#: (tests/tools/test_pr_test_scope.py holds the two equal), and the shell,
#: hook and tool configuration files a consumer's checks are started from. A
#: reference in one of these cannot be followed to a test, so it keeps the
#: whole suite. Any other non-Python file (a record, a manifest, prose) that
#: mentions a path does not read it.
REFERENCE_GLOBS = (
    ".github/workflows/*.yml",
    ".github/workflows/*.yaml",
    "**/action.yml",
    "**/action.yaml",
    "**/Makefile",
    "**/GNUmakefile",
    "**/makefile",
    "**/Repo.mk",
    "**/*.mk",
)
RUNNER_GLOBS = (
    "**/*.sh",
    "**/*.bash",
    "**/.pre-commit-config.yaml",
    "**/package.json",
    "**/pyproject.toml",
    "**/setup.cfg",
    "**/tox.ini",
    "**/pytest.ini",
    "**/biome.json",
    "**/biome.jsonc",
    "**/ruff.toml",
    "**/.ruff.toml",
)


def _matches_any(path: str, patterns: Sequence[str]) -> bool:
    rooted = "/" + path
    return any(
        fnmatch.fnmatchcase(path, pattern)
        or (pattern.startswith("**/") and rooted.endswith("/" + pattern[3:]))
        or (pattern.startswith("**/") and fnmatch.fnmatchcase(path, pattern[3:]))
        for pattern in patterns
    )


def is_runner_file(path: str) -> bool:
    """A non-Python file that starts or configures checks (see above)."""

    return _matches_any(path, REFERENCE_GLOBS) or _matches_any(path, RUNNER_GLOBS)


#: What may follow a directory's name where text refers to the directory
#: itself, or to a glob inside it, and not to one other file below it.
_DIRECTORY_END = r"(?=$|[\s\"'`)\]},:;]|/(?:$|[\s\"'`*?\[{$%]))"


def _names_directory(text: str, directory: str) -> bool:
    """True when ``text`` refers to ``directory`` itself or globs inside it.

    ``docs/a`` and ``docs/a/`` and ``docs/a/*.json`` do; ``docs/a/other.json``
    names one other file and does not.
    """

    pattern = r"(?<![\w.-])" + re.escape(directory) + _DIRECTORY_END
    return re.search(pattern, text) is not None


#: The git subcommand a file that walks the whole tracked tree names.
TREE_LISTING = "ls-files"


def _root(path: str) -> str:
    return PurePosixPath(path).parts[0]


def _literal_reads(literal: str, path: str, ancestors: Sequence[str]) -> bool:
    """True when a string literal can be a way to read ``path``.

    The file by its path or basename, one of its directories below its
    top-level directory, or a glob over that directory that matches it. Every
    doubt is a reader.
    """

    text = literal.replace("\\", "/").strip()
    if not text or len(text) > 4096:
        return False
    if names_file(text, path):
        return True
    trimmed = text.removeprefix("./")
    if (
        _is_glob(trimmed)
        and trimmed.startswith(_root(path) + "/")
        and fnmatch.fnmatchcase(path, trimmed.replace("**/", "*").replace("**", "*"))
    ):
        return True
    return any(_names_directory(trimmed, ancestor) for ancestor in ancestors)


def _walks_docs_for(literals: Iterable[str], path: str) -> bool:
    """True when a file both names the path's top-level directory and a glob
    for this file.

    ``Path("docs").rglob("*.json")`` reads every JSON file under ``docs``
    through two literals, neither of which names a directory below it. A file
    that lists the whole tree (``git ls-files``) and holds such a glob reads
    it the same way, whatever the directory: Cursor-Governance's coverage
    guards find every test file so, and failed on a head where the first form
    of this rule had not selected them (retro-qualification, 6b01b849). The
    glob must carry the file's own suffix: a bare ``*`` beside the word
    ``docs`` is in too many files to mean anything, and is left to the
    qualification of the shadow records (docs/pr-test-scope-docs-data.md).
    """

    name = PurePosixPath(path).name
    suffix = PurePosixPath(path).suffix
    root = _root(path)
    names_root = False
    globs_name = False
    for literal in literals:
        text = literal.replace("\\", "/").strip().removeprefix("./")
        if text.rstrip("/") == root or text == TREE_LISTING:
            names_root = True
        elif suffix and _is_glob(text):
            last = PurePosixPath(text.replace("**/", "")).name
            if last.endswith(suffix) and fnmatch.fnmatchcase(name, last):
                globs_name = True
    return names_root and globs_name


def _python_readers(
    paths: Sequence[str],
    ancestors: dict[str, list[str]],
    literals: dict[str, set[str]],
) -> dict[str, set[str]]:
    """For each path, the Python files whose literals may read it.

    A file is never its own reader. Under ``docs/`` a Python file is not a
    reader of documentation data either: it is not on any import path, and a
    test that runs it names it.
    """

    names = {path: PurePosixPath(path).name for path in paths}
    roots = {_root(path) for path in paths}
    readers: dict[str, set[str]] = {path: set() for path in paths}
    for source, found in literals.items():
        # One pass per file decides which paths it can concern at all: a
        # literal can only read a path it shares the top-level directory's
        # name or the file's own name with.
        joined = "\n".join(found)
        lists_tree = TREE_LISTING in found
        mentioned = {root for root in roots if lists_tree or root in joined}
        rooted = {
            root: [literal for literal in found if root in literal]
            for root in mentioned
        }
        for path in paths:
            root = _root(path)
            if source == path or (
                root == DOCS_ROOT and source.startswith(DOCS_ROOT + "/")
            ):
                continue
            if _source_reads(
                found,
                rooted.get(root, []),
                joined,
                root in mentioned,
                path,
                names[path],
                ancestors[path],
            ):
                readers[path].add(source)
    return readers


def _glob_reads(text: str, path: str) -> bool:
    """True when the glob ``text`` matches ``path`` from any directory."""

    pattern = text.replace("**/", "*").replace("**", "*")
    return _is_glob(text) and (
        fnmatch.fnmatchcase(path, pattern) or fnmatch.fnmatchcase(path, "*/" + pattern)
    )


def _names_place(literal: str, path: str, ancestors: Sequence[str]) -> bool:
    """True when ``literal`` says where ``path`` is, not only what it is called: its
    directory's name, ``directory/name`` at the end of any path, a directory above
    it, or a glob with a directory in it."""

    text = literal.replace("\\", "/").strip().removeprefix("./")
    place = PurePosixPath(path)
    parent = place.parent.name
    tail = r"(?<![\w.-])" + re.escape(f"{parent}/{place.name}") + r"(?![\w.-])"
    return (
        _names_directory(text, parent)
        or re.search(tail, text) is not None
        or any(_names_directory(text, ancestor) for ancestor in ancestors)
        or ("/" in text and _glob_reads(text, path))
    )


def _globs_a_folder(literals: Iterable[str], path: str) -> bool:
    """True when a file names one of the path's directories by its bare name and
    holds a glob for the path's name: ``(HERE / "resources").glob("*.yaml")``. The
    glob carries the suffix, as in :func:`_walks_docs_for`."""

    place = PurePosixPath(path)
    texts = [literal.replace("\\", "/").strip().strip("/") for literal in literals]
    return (
        bool(place.suffix)
        and any(text in place.parts[1:-1] for text in texts)
        and any(
            _is_glob(text)
            and text.endswith(place.suffix)
            and fnmatch.fnmatchcase(place.name, PurePosixPath(text).name)
            for text in texts
        )
    )


def _data_readers(
    paths: Sequence[str], tracked: Sequence[str], literals: dict[str, set[str]]
) -> dict[str, set[str]]:
    """:func:`_python_readers` for changed files that a test names.

    A basename several tracked files share (``README.md``) says which one only
    together with a place: its reader names one (:func:`_names_place`), walks a
    directory it is in, or lies below the file's directory and so can reach it from
    its own path.
    """

    ancestors = {path: _docs_ancestors(path) for path in paths}
    readers = _python_readers(paths, ancestors, literals)
    for path, found in readers.items():
        name, parent = PurePosixPath(path).name, PurePosixPath(path).parent
        if sum(PurePosixPath(other).name == name for other in tracked) > 1:
            found = {
                source
                for source in found
                if parent in PurePosixPath(source).parents
                or _walks_docs_for(literals[source], path)
                or any(
                    _names_place(text, path, ancestors[path])
                    for text in literals[source]
                )
            }
        readers[path] = found | {
            source
            for source, texts in literals.items()
            if source != path and _globs_a_folder(texts, path)
        }
    return readers


def _source_reads(
    found: set[str],
    rooted: list[str],
    joined: str,
    mentions_docs: bool,
    path: str,
    name: str,
    ancestors: Sequence[str],
) -> bool:
    if not mentions_docs and name not in joined:
        return False
    if mentions_docs and _walks_docs_for(found, path):
        return True
    relevant = rooted + [
        literal for literal in found if name in literal and literal not in rooted
    ]
    return any(_literal_reads(literal, path, ancestors) for literal in relevant)


def _runner_text(target: Path, roots: Iterable[str]) -> str | None:
    """A runner file's text; ``""`` when it names none of ``roots``, ``None``
    when it is too large or unreadable to search."""

    try:
        if target.stat().st_size > DOCS_DATA_SCAN_BYTES:
            return None
        data = target.read_bytes()
    except OSError:
        return None
    if not any((root + "/").encode() in data for root in roots):
        return ""
    return data.decode("utf-8", "replace")


def _mentions(text: str, path: str, ancestors: Sequence[str]) -> bool:
    return path in text or any(
        ancestor in text and _names_directory(text, ancestor) for ancestor in ancestors
    )


def _make_only_lists(
    text: str, path: str, ancestors: Sequence[str], tests: Sequence[str]
) -> bool:
    """True when every line of a Make file that mentions the path is a list
    of test paths: the file runs the tests there, and reads nothing else."""

    test_set = set(tests)
    return all(
        _listed_tests(line, tests, test_set) is not None
        for line in text.splitlines()
        if _mentions(line, path, ancestors)
    )


def _runner_readers(
    workspace: Path,
    paths: Sequence[str],
    ancestors: dict[str, list[str]],
    tracked: Sequence[str],
    literals: dict[str, set[str]],
    unparsed: Iterable[str],
    tests: Sequence[str],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """``(blocking, through)`` for each path.

    A runner file (:func:`is_runner_file`) whose text names the path is judged
    by how a test could come to depend on it:

    * a Make file whose mentions are all lists of test paths runs those tests
      and reads nothing: it is no reader;
    * any other Make file, a file too large or unreadable to search, and a
      Python file ``ast`` could not parse are ``blocking``: nothing can be
      followed through them;
    * any other runner file reaches a test only through a Python file that
      names it. Those Python files are ``through``; a runner file no Python
      file names is run by no test, and is no reader.
    """

    roots = {_root(path) for path in paths}
    blocking: dict[str, set[str]] = {path: set(unparsed) for path in paths}
    through: dict[str, set[str]] = {path: set() for path in paths}
    for source in tracked:
        if not is_runner_file(source):
            continue
        target = workspace / source
        if not target.is_file() or target.is_symlink():
            continue
        text = _runner_text(target, roots)
        concerned = [
            path
            for path in paths
            if source != path
            and not (_root(path) == DOCS_ROOT and source.startswith(DOCS_ROOT + "/"))
            and (text is None or (text and _mentions(text, path, ancestors[path])))
        ]
        if not concerned:
            continue
        namers: set[str] | None = None
        for path in concerned:
            if text is None:
                blocking[path].add(source)
            elif is_make_file(source):
                if not _make_only_lists(text, path, ancestors[path], tests):
                    blocking[path].add(source)
            else:
                if namers is None:
                    namers = {
                        module
                        for module, found in literals.items()
                        if any(names_file(literal, source) for literal in found)
                    }
                through[path] |= namers
    return blocking, through


def docs_data_readers(
    workspace: Path,
    paths: Sequence[str],
    tracked: Sequence[str],
    literals: dict[str, set[str]],
    unparsed: Iterable[str],
    tests: Sequence[str] = (),
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """``(python, blocking)``: for each path (a documentation data file, or a
    path a change adds inside a test directory), the tracked files that may
    read it. A file nothing may read has no entry.

    ``python`` holds Python files: those whose string literals name the path,
    its directory or a glob over it, and those that name a runner file which
    names it. The tests that reach such a module are the tests the path can
    affect, so the caller selects them. ``blocking`` holds what nothing can be
    followed through (:func:`_runner_readers`); any entry there keeps the
    whole suite. Every tracked file is read at most once.
    """

    ancestors = {path: _docs_ancestors(path) for path in paths}
    python = _python_readers(paths, ancestors, literals)
    blocking, through = _runner_readers(
        workspace, paths, ancestors, tracked, literals, unparsed, tests
    )
    for path, found in through.items():
        python[path] |= found - {path}
    return (
        {path: sorted(found) for path, found in python.items() if found},
        {path: sorted(found) for path, found in blocking.items() if found},
    )


# --- workflow files read as data (CI-SELECTIVE-REUSE P2 L-C) --------------------

#: A call that lists files, so a reader need not name the one it reads.
_LISTS_FILES = re.compile(
    r"\b(?:glob|rglob|iglob|iterdir|listdir|scandir|walk|ls-files|ls-tree)\b"
)
_LISTS_TREE = re.compile(r"\bls-(?:files|tree)\b")
_WORKFLOW_DIRECTORIES = frozenset({".github", "workflows"})
#: A path-shaped word. Its last part is the file it names.
_PATH_WORD = re.compile(r"[\w./-]+")
#: One part of a path, ``{a,b}`` and ``${x}`` included.
_PATH_PART = re.compile(r"(?:\{[^{}\s\"'`/]*\}|[^\s\"'`/,(){}|])+")
_CHOICE = re.compile(r"\{([^{}]*,[^{}]*)\}")
_VARIABLE = re.compile(r"\$?\{[^{}]*\}")
_BRACKETS = re.compile(r"\[[^\]]*\]?")
#: Text that names the workflow directory, or ``.github`` itself, and not one
#: other file below it. A name that stops short of ``.yml``, or holds a glob or
#: a variable, is not one other file. ``Quantum-L9/.github`` is a repository.
_ONE_WORKFLOW = r"/+[\w.-]+\.ya?ml(?![\w.*?\[{$%-])"
_NAMES_WORKFLOW_DIRECTORY = re.compile(
    r"(?<![\w.-])(?<!Quantum-L9/)\.github(?![\w-])"
    r"(?!/+(?!workflows(?![\w.-])|\.)[\w.-]+(?![\w.*?\[{$%-]))"
    rf"(?!/+workflows{_ONE_WORKFLOW})"
    rf"|^/*workflows(?=/|$)(?!{_ONE_WORKFLOW})",
    re.MULTILINE,
)
#: Records and prose: read as data, they run nothing they name.
_RECORD_SUFFIXES = frozenset(
    {".csv", ".json", ".log", ".md", ".toml", ".tsv", ".txt", ".yaml", ".yml"}
)


class _Mentions(NamedTuple):
    """What one tracked file's text can lead to."""

    #: The last part of every path-shaped word.
    names: frozenset[str]
    #: The last part of every string literal in a Python file.
    literals: frozenset[str]
    globs: frozenset[str]
    #: It can reach any workflow without naming one.
    any_workflow: bool


def _path_literals(tree: ast.AST) -> set[str]:
    """The string literals, with ``a / "b" / "c"`` joined into ``b/c``.

    ``ROOT / ".github" / "actions"`` names one other directory; its parts alone
    would read as ``.github`` itself. An unknown part ends a join.
    """

    found: set[str] = set()
    joined: set[int] = set()
    for node in ast.walk(tree):
        if id(node) in joined:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)):
            continue
        parts: list[ast.AST] = []
        left: ast.AST = node
        while isinstance(left, ast.BinOp) and isinstance(left.op, ast.Div):
            joined.add(id(left))
            parts.insert(0, left.right)
            left = left.left
        if isinstance(left, ast.Call) and len(left.args) == 1:
            left = left.args[0]
        run: list[str] = []
        for part in [left, *parts]:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                joined.add(id(part))
                run.append(part.value)
            elif run:
                found.add("/".join(run))
                run = []
        if run:
            found.add("/".join(run))
    return found


def _globs_in(text: str) -> set[str]:
    """Every glob in ``text``, its last part only: ``{a,b}`` as each choice, a
    variable as ``*``. A pattern with no letter outside its brackets matches any
    name, so it says nothing and is left out."""

    globs = set()
    for part in _PATH_PART.findall(text):
        if not ("{" in part or _is_glob(part)):
            continue
        choice = _CHOICE.search(part)
        options = choice[1].split(",") if choice else [""]
        for option in options:
            glob = part.replace(choice[0], option, 1) if choice else part
            glob = _VARIABLE.sub("*", glob)
            # ``[*.yml, x]`` is also a list, not only a character class.
            globs |= {
                form
                for form in (glob, glob.strip("[]"))
                if re.search(r"\w", _BRACKETS.sub("", form))
            }
    return globs


def _mentions_of(text: str) -> _Mentions:
    """``text`` is a file's own, or a Python file's literals one per line."""

    text = text.replace("\\", "/")
    return _Mentions(
        names=frozenset(
            word.rstrip("./").rsplit("/", 1)[-1] for word in _PATH_WORD.findall(text)
        ),
        literals=frozenset(),
        globs=frozenset(_globs_in(text)),
        any_workflow=_NAMES_WORKFLOW_DIRECTORY.search(text) is not None
        or _LISTS_TREE.search(text) is not None,
    )


def _python_mentions(source: str) -> _Mentions:
    literals = _path_literals(ast.parse(source))
    found = _mentions_of("\n".join(literals))
    last = frozenset(text.rsplit("/", 1)[-1] for text in literals)
    found = found._replace(names=found.names | last, literals=last)
    if not _LISTS_FILES.search(source):
        return found
    # It lists files, so any path under the directory, or a bare ``*``, will do.
    parts = {part for text in literals for part in text.split("/")}
    return found._replace(
        globs=found.globs | {text for text in last if _is_glob(text)},
        any_workflow=found.any_workflow or not _WORKFLOW_DIRECTORIES.isdisjoint(parts),
    )


def workflow_mentions(
    workspace: Path, tracked: Sequence[str], graph: "Graph"
) -> dict[str, _Mentions]:
    """What every tracked file can lead to, whatever its type or size."""

    mentions = {}
    for path in tracked:
        try:
            text = (workspace / path).read_text("utf-8", errors="replace")
        except OSError:
            mentions[path] = _Mentions(frozenset(), frozenset(), frozenset(), True)
            continue
        if path in graph.literals:
            mentions[path] = _python_mentions(text)
        else:
            # An escaped newline in a JSON string is not part of a name.
            mentions[path] = _mentions_of(re.sub(r"\\[nrt]", " ", text))
    return mentions


def workflow_readers(path: str, mentions: dict[str, _Mentions]) -> set[str]:
    """The tracked files, of any type, that can lead to the workflow at ``path``.

    A file does when it names the workflow (its basename, or its stem as a
    whole literal), names ``.github`` or ``workflows`` as a directory, holds a
    glob the workflow matches, or lists the tracked tree. Every doubt is a
    reader.
    """

    name = PurePosixPath(path).name
    stem = PurePosixPath(path).stem
    return {
        source
        for source, found in mentions.items()
        if source != path
        and (
            found.any_workflow
            or name in found.names
            or stem in found.literals
            or any(fnmatch.fnmatchcase(name, glob) for glob in found.globs)
        )
    }


def workflow_users(
    path: str, mentions: dict[str, _Mentions], graph: "Graph"
) -> set[str]:
    """The readers of ``path`` and every file that uses one, by import or name.

    A test can run a reader as a script, load it from its path or parse it as
    data; the import graph does not show that, a name does. A record or prose
    that only names a reader runs nothing, so it is not itself a user.
    """

    users = workflow_readers(path, mentions)
    while True:
        reached = users | graph.affected(users & graph.literals.keys())
        names = {PurePosixPath(user).name for user in reached} - {"__init__.py"}
        # ``python3 -m tools.scan``
        names |= {
            user.removesuffix(".py").replace("/", ".")
            for user in reached
            if user.endswith(".py") and "/" in user
        }
        reached |= {
            source
            for source, found in mentions.items()
            if PurePosixPath(source).suffix not in _RECORD_SUFFIXES
            and not names.isdisjoint(found.names)
        }
        if reached == users:
            return users
        users = reached


# --- executable scope (CCVC F-006) ---------------------------------------------


def _load_expected_tests() -> Any:
    """``tools/expected_tests.py`` beside this file, the owner of how a
    consumer's pytest configuration is read (by path: ``python3 -I`` keeps
    this directory off ``sys.path``)."""

    path = Path(__file__).resolve().with_name("expected_tests.py")
    spec = importlib.util.spec_from_file_location("l9_expected_tests_scope", path)
    if spec is None or spec.loader is None:  # pragma: no cover - a broken checkout
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_EXPECTED_TESTS = _load_expected_tests()


def _option_words(value: object, name: str) -> tuple[str, ...]:
    """An ini-style option: whitespace-separated words, or a TOML list."""

    if isinstance(value, str):
        return tuple(value.split())
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(word for item in value for word in item.split())
    raise ScopeError(f"the pytest option {name} is unreadable: {value!r}")


def _addopts_tokens(value: object) -> list[str]:
    if isinstance(value, str):
        try:
            return shlex.split(value)
        except ValueError as error:
            raise ScopeError(f"the pytest addopts are unreadable: {error}") from None
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [token for item in value for token in _addopts_tokens(item)]
    raise ScopeError(f"the pytest addopts are unreadable: {value!r}")


def _repository_path(value: str) -> str:
    """A path option as a repository path (relative to the rootdir)."""

    path = PurePosixPath(value.strip())
    return path.as_posix().removeprefix("./").rstrip("/") or "."


def _option_values(tokens: Sequence[str], option: str) -> list[str]:
    """Every value of ``option`` in ``tokens``: ``--opt=v`` and ``--opt v``."""

    values = []
    for index, token in enumerate(tokens):
        if token.startswith(f"{option}="):
            values.append(token.split("=", 1)[1])
        elif token == option and index + 1 < len(tokens):
            values.append(tokens[index + 1])
    return values


def _fnmatch_ex(pattern: str, path: str) -> bool:
    """pytest's ``fnmatch_ex``: a pattern without a separator matches the
    basename, and one with a separator matches the path's tail."""

    if "/" not in pattern:
        return fnmatch.fnmatchcase(PurePosixPath(path).name, pattern)
    return fnmatch.fnmatchcase(f"/{path}", f"*/{pattern.lstrip('/')}")


class Discovery(NamedTuple):
    """The consumer's pytest discovery scope: which tracked files pytest's
    recursion from the rootdir collects."""

    config: str | None
    python_files: tuple[str, ...]
    norecursedirs: tuple[str, ...]
    ignore: tuple[str, ...]
    ignore_glob: tuple[str, ...]
    collect_ignore: tuple[str, ...] = ()
    collect_ignore_glob: tuple[str, ...] = ()

    def exclusion(self, path: str) -> str | None:
        """Why pytest's recursion would not collect ``path``, or ``None``.

        A path that does not match ``python_files`` is not a test at all and
        gets the reason ``""``.
        """

        if not any(_fnmatch_ex(pattern, path) for pattern in self.python_files):
            return ""
        return self._ignored(path) or self._not_recursed(path)

    def collected_under(self, path: str, listed: str) -> bool:
        """Whether ``pytest <listed>`` collects ``path``, which only ``collect_ignore``
        excludes.

        pytest asks ``collect_ignore`` about what it finds below a path it was given,
        never about that path or its parents. An entry that covers ``listed`` therefore
        hides nothing under it; one further down still does.
        """

        by_config = self._replace(collect_ignore=())
        return by_config.exclusion(path) is None and all(
            _under(listed, entry)
            for entry in self.collect_ignore
            if _under(path, entry)
        )

    def _ignored(self, path: str) -> str | None:
        """The first ignore rule that removes ``path``: ``addopts`` first,
        then the root conftest's lists, each as pytest matches it."""

        rules: tuple[tuple[tuple[str, ...], Callable[[str, str], bool], str], ...] = (
            (self.ignore, _under, "--ignore={}"),
            (self.ignore_glob, fnmatch.fnmatchcase, "--ignore-glob={}"),
            (self.collect_ignore, _under, f"collect_ignore {{}} ({ROOT_CONFTEST})"),
            (
                self.collect_ignore_glob,
                fnmatch.fnmatchcase,
                f"collect_ignore_glob {{}} ({ROOT_CONFTEST})",
            ),
        )
        for entries, matches, reason in rules:
            for entry in entries:
                if matches(path, entry):
                    return reason.format(entry)
        return None

    def _not_recursed(self, path: str) -> str | None:
        """The outermost directory of ``path`` that ``norecursedirs`` skips."""

        parents = PurePosixPath(path).parents
        for directory in reversed(
            [p.as_posix() for p in parents if p.as_posix() != "."]
        ):
            for pattern in self.norecursedirs:
                if _fnmatch_ex(pattern, directory):
                    return f"norecursedirs {pattern} ({directory})"
        return None

    def as_dict(self) -> dict[str, object]:
        return {
            "config": self.config,
            "python_files": list(self.python_files),
            "norecursedirs": list(self.norecursedirs),
            "ignore": list(self.ignore),
            "ignore_glob": list(self.ignore_glob),
            "collect_ignore": list(self.collect_ignore),
            "collect_ignore_glob": list(self.collect_ignore_glob),
        }


def _under(path: str, ignored: str) -> bool:
    """pytest ignores a path equal to an ignored one or inside it."""

    return ignored == "." or path == ignored or path.startswith(f"{ignored}/")


#: The conftest whose ``collect_ignore`` lists are read: the rootdir's.
ROOT_CONFTEST = "conftest.py"
_COLLECT_IGNORE_NAMES = ("collect_ignore", "collect_ignore_glob")


def read_collect_ignore(tree: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The root ``conftest.py``'s ``collect_ignore`` and ``collect_ignore_glob``.

    pytest reads both from a conftest module and skips a path equal to, or
    (for the glob) matching, an entry joined to that conftest's directory:
    the same effect as ``--ignore`` and ``--ignore-glob``. They are read
    statically: the file is parsed with ``ast`` and never imported or run. Each
    name must be bound exactly once, at module level, to a literal list or
    tuple of strings, and used nowhere else in the file. Anything else (an
    ``append``, a comprehension, a second assignment, a ``del``) raises, so the
    scope fails closed to the full suite rather than guessing what pytest will
    collect. Only the rootdir's conftest is read; a nested conftest's lists are
    not modelled, and a file they evict would fail the phase loudly ("selected
    test(s) not collected"), never pass it silently.
    """

    if ROOT_CONFTEST not in tree.files:
        return (), ()
    module = _parse_root_conftest(tree)
    values: dict[str, tuple[str, ...]] = {}
    for statement in module.body:
        binding = _collect_ignore_binding(statement)
        if binding is None:
            continue
        name, value = binding
        if name in values:
            raise ScopeError(f"{ROOT_CONFTEST} binds {name} more than once")
        values[name] = _literal_paths(name, value)
    for name in _COLLECT_IGNORE_NAMES:
        if _name_uses(module, name) != (1 if name in values else 0):
            raise ScopeError(
                f"{ROOT_CONFTEST} uses {name} beyond one literal assignment"
            )
    return values.get("collect_ignore", ()), values.get("collect_ignore_glob", ())


def _parse_root_conftest(tree: Any) -> ast.Module:
    try:
        source = tree.read(ROOT_CONFTEST)
        return ast.parse(source, filename=ROOT_CONFTEST)
    except (_EXPECTED_TESTS.DerivationError, SyntaxError, ValueError) as error:
        raise ScopeError(f"{ROOT_CONFTEST} is unreadable: {error}") from None


def _collect_ignore_binding(statement: ast.stmt) -> tuple[str, ast.expr] | None:
    """``(name, value)`` when ``statement`` binds one of the two lists alone."""

    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target, value = statement.targets[0], statement.value
    elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
        target, value = statement.target, statement.value
    else:
        return None
    if isinstance(target, ast.Name) and target.id in _COLLECT_IGNORE_NAMES:
        return target.id, value
    return None


def _literal_paths(name: str, value: ast.expr) -> tuple[str, ...]:
    """A literal list or tuple of strings as repository paths; else raise."""

    try:
        literal = ast.literal_eval(value)
    except ValueError:
        literal = None
    if not isinstance(literal, (list, tuple)) or not all(
        isinstance(entry, str) for entry in literal
    ):
        raise ScopeError(
            f"{ROOT_CONFTEST} sets {name} to something other than a literal "
            "list of strings"
        )
    return tuple(_repository_path(entry) for entry in literal)


def _name_uses(module: ast.Module, name: str) -> int:
    return sum(
        1 for node in ast.walk(module) if isinstance(node, ast.Name) and node.id == name
    )


def read_discovery(workspace: Path, revision: str) -> Discovery:
    """The discovery scope of the consumer's pytest configuration at
    ``revision``, read through ``expected_tests.pytest_options``."""

    expected = _EXPECTED_TESTS
    try:
        tree = expected.Tree.at(workspace, revision)
        config, options = expected.pytest_options(tree)
    except expected.DerivationError as error:
        raise ScopeError(f"the pytest configuration is unreadable: {error}") from None
    python_files = expected.DEFAULT_FILES
    if "python_files" in options:
        python_files = _option_words(options["python_files"], "python_files")
    norecursedirs = expected.DEFAULT_NORECURSE
    if "norecursedirs" in options:
        norecursedirs = _option_words(options["norecursedirs"], "norecursedirs")
    tokens = _addopts_tokens(options.get("addopts", ""))
    collect_ignore, collect_ignore_glob = read_collect_ignore(tree)
    return Discovery(
        config=config,
        python_files=tuple(python_files),
        norecursedirs=tuple(norecursedirs),
        ignore=tuple(
            _repository_path(value) for value in _option_values(tokens, "--ignore")
        ),
        ignore_glob=tuple(
            _repository_path(value) for value in _option_values(tokens, "--ignore-glob")
        ),
        collect_ignore=collect_ignore,
        collect_ignore_glob=collect_ignore_glob,
    )


def module_names(path: str, src_root: bool) -> list[str]:
    """Dotted names a ``.py`` path is importable as (root, and ``src/``)."""

    parts = list(PurePosixPath(path).with_suffix("").parts)
    if not parts:
        return []
    if parts[-1] == "__init__":
        parts = parts[:-1]
    names = []
    if parts:
        names.append(".".join(parts))
    if src_root and len(parts) > 1 and parts[0] == "src":
        names.append(".".join(parts[1:]))
    return names


class ModuleIndex:
    """Dotted module names of the repository's Python files, both ways."""

    def __init__(self, paths: Iterable[str], src_root: bool) -> None:
        self.exact: dict[str, set[str]] = {}
        self.suffix: dict[str, set[str]] = {}
        self.package: dict[str, str] = {}
        for path in paths:
            for name in module_names(path, src_root):
                self.exact.setdefault(name, set()).add(path)
                pieces = name.split(".")
                for start in range(1, len(pieces)):
                    tail = ".".join(pieces[start:])
                    self.suffix.setdefault(tail, set()).add(path)
            parts = PurePosixPath(path).with_suffix("").parts
            # The package a relative import in this file is relative to.
            self.package[path] = ".".join(parts[:-1])

    def resolve(self, candidates: Sequence[str]) -> set[str]:
        """Files for the first candidate that names one; else a suffix match.

        Every parent package's ``__init__.py`` is included, since importing
        ``a.b.c`` runs ``a/__init__.py`` and ``a/b/__init__.py`` too.
        """

        found: set[str] = set()
        for name in candidates:
            if name in self.exact:
                found = set(self.exact[name])
                break
        else:
            for name in candidates:
                if name in self.suffix:
                    found = set(self.suffix[name])
                    break
        if found:
            for name in candidates:
                pieces = name.split(".")
                for end in range(1, len(pieces)):
                    found |= self.exact.get(".".join(pieces[:end]), set())
        return found


def _import_candidates(node: ast.AST, package: str) -> list[list[str]]:
    """Candidate dotted names per import statement, most specific first."""

    if isinstance(node, ast.Import):
        return [[alias.name] for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    module = node.module or ""
    if node.level:
        pieces = package.split(".") if package else []
        if node.level - 1 > len(pieces):
            return []
        base_parts = pieces[: len(pieces) - (node.level - 1)]
        base = ".".join([*base_parts, module] if module else base_parts)
    else:
        base = module
    groups = []
    for alias in node.names:
        names = []
        if alias.name != "*" and base:
            names.append(f"{base}.{alias.name}")
        elif alias.name != "*":
            names.append(alias.name)
        if base:
            names.append(base)
        groups.append(names)
    return groups


@functools.lru_cache(maxsize=None)
def _parsed(source: bytes, package: str) -> tuple[set[str], list[list[str]], set[str]]:
    """The string literals, the import candidates and the names opened from the source's
    own tree (:func:`_rooted_names`) of one Python source.

    Keyed by content: the strict and the relaxed selection of one run read the same
    files, and parsing them is most of the run. Callers never change the result.
    """

    literals: set[str] = set()
    groups: list[list[str]] = []
    assigned: list[tuple[set[str], set[str]]] = []
    joined: list[tuple[set[str], str]] = []
    pending: list[Any] = [ast.parse(source)]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Assign):
            targets = {one.id for one in node.targets if isinstance(one, ast.Name)}
            assigned.append((targets, _names_in(node.value)))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            right = node.right
            if isinstance(right, ast.Constant) and isinstance(right.value, str):
                # ``ROOT / "a" / "b"`` opens "a" from the tree, and "b" from "a".
                if not isinstance(node.left, ast.BinOp):
                    joined.append((_names_in(node.left), right.value))
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                literals.add(node.value)
            continue
        if isinstance(node, ast.Import | ast.ImportFrom):
            groups.extend(_import_candidates(node, package))
            continue
        for name in node._fields:
            value = getattr(node, name, None)
            if isinstance(value, list):
                pending.extend(item for item in value if isinstance(item, ast.AST))
            elif isinstance(value, ast.AST):
                pending.append(value)
    return literals, groups, _rooted_names(assigned, joined)


def _names_in(node: ast.AST) -> set[str]:
    return {one.id for one in ast.walk(node) if isinstance(one, ast.Name)}


def _rooted_names(
    assigned: Sequence[tuple[set[str], set[str]]],
    joined: Sequence[tuple[set[str], str]],
) -> set[str]:
    """The literals joined straight onto a path made from ``__file__``.

    ``ROOT / "pyproject.toml"`` reads the repository's file when ``ROOT`` comes from
    ``__file__``; ``tmp_path / "pyproject.toml"`` writes a file of the test's own.
    """

    known = {"__file__"}
    while True:
        more = {name for names, uses in assigned if uses & known for name in names}
        if more <= known:
            return {literal for uses, literal in joined if uses & known}
        known |= more


def names_file(literal: str, path: str) -> bool:
    """True when ``literal`` names ``path`` by its path or as a basename."""

    name = path.rpartition("/")[2]
    text = literal.replace("\\", "/")
    if path in text:
        index = text.find(path)
        before = text[index - 1] if index else "/"
        return before in "/'\" "
    return text == name or text.endswith("/" + name)


class Graph:
    """The static import graph of every tracked ``.py`` file."""

    def __init__(self, workspace: Path, python_files: Sequence[str]) -> None:
        self.workspace = workspace
        self.index = ModuleIndex(python_files, (workspace / "src").is_dir())
        self.imports: dict[str, set[str]] = {}
        self.literals: dict[str, set[str]] = {}
        self.rooted: dict[str, set[str]] = {}
        self.unparsed: set[str] = set()
        self._pending: dict[str, list[list[str]]] = {}
        self._importers: dict[str, set[str]] | None = None
        for path in python_files:
            self._read(path)

    def add_virtual(self, paths: Iterable[str]) -> None:
        """Index deleted modules too, so their importers still resolve them."""

        extra = [path for path in paths if path not in self.index.package]
        if not extra:
            return
        known = list(self.index.package) + extra
        self.index = ModuleIndex(known, (self.workspace / "src").is_dir())

    def _read(self, path: str) -> None:
        try:
            source = (self.workspace / path).read_bytes()
            literals, groups, rooted = _parsed(source, self.index.package.get(path, ""))
        except (OSError, SyntaxError, ValueError):
            self.unparsed.add(path)
            return
        self.literals[path] = literals
        self.rooted[path] = rooted
        self.imports[path] = set()
        self._pending[path] = groups

    def link(self) -> None:
        """Resolve every recorded import against the final module index."""

        self._importers = None
        for path, groups in self._pending.items():
            edges: set[str] = set()
            for group in groups:
                edges |= self.index.resolve(group)
            for literal in self.literals[path]:
                if literal in self.index.exact:
                    edges |= self.index.exact[literal]
            edges.discard(path)
            self.imports[path] = edges

    def affected(self, changed: set[str]) -> set[str]:
        """Every file that is, or transitively imports, a changed module.

        A file ``ast`` could not parse is assumed to import every changed
        module: it may, and assuming so only selects more.
        """

        importers = self._importers
        if importers is None:
            importers = {}
            for path, edges in self.imports.items():
                for target in edges:
                    importers.setdefault(target, set()).add(path)
            self._importers = importers
        seen = set(changed)
        if changed:
            seen |= self.unparsed
        frontier = list(seen)
        while frontier:
            current = frontier.pop()
            for importer in importers.get(current, ()):
                if importer not in seen:
                    seen.add(importer)
                    frontier.append(importer)
        return seen


def uses_pytest_cov(workspace: Path) -> bool:
    candidates = [workspace / name for name in COVERAGE_FILES]
    for directory in COVERAGE_MK_DIRS:
        folder = workspace / directory
        if folder.is_dir():
            candidates.extend(sorted(folder.glob("*.mk")))
    for candidate in candidates:
        try:
            if COVERAGE_FLAG in candidate.read_text(encoding="utf-8", errors="replace"):
                return True
        except OSError:
            continue
    return False


def _conftests_for(test: str, conftests: set[str]) -> list[str]:
    parents = PurePosixPath(test).parents
    found = []
    for parent in parents:
        candidate = (parent / "conftest.py").as_posix().removeprefix("./")
        if candidate in conftests:
            found.append(candidate)
    return found


class _Trace:
    """What the last selection read, kept so that :func:`bound` need not read it again.

    ``readers`` are the Python files that may read a changed data file.
    """

    def __init__(self) -> None:
        self.graph: Graph | None = None
        self.readers: set[str] = set()


class _Relaxed:
    """What a relaxed (shadow) selection assumed, for its record."""

    def __init__(self) -> None:
        self.causes: list[str] = []
        self.paths: list[str] = []
        self.readers: dict[str, list[str]] = {}
        self.listed = 0

    def cause(self, name: str) -> None:
        if name not in self.causes:
            self.causes.append(name)


def _candidates(
    workspace: Path, tracked: Sequence[str], head: str
) -> tuple[list[str], list[dict[str, str]], Any]:
    """The candidate test files, the test-shaped files outside the consumer's
    discovery scope, and the discovery they were read with."""

    discovery = read_discovery(workspace, _resolve_commit(workspace, head))
    tests: list[str] = []
    excluded: list[dict[str, str]] = []
    listed = _listed_despite_ignore(workspace, tracked, discovery)
    for path in tracked:
        if not path.endswith(".py"):
            continue
        reason = discovery.exclusion(path)
        if reason is None or path in listed:
            tests.append(path)
        elif reason or is_test_file(path):
            # Test-shaped (or python_files-shaped) but outside the consumer's
            # discovery scope: never a candidate, listed with the reason.
            excluded.append({"path": path, "reason": reason or "python_files"})
    return tests, excluded, discovery


def _listed_despite_ignore(
    workspace: Path, tracked: Sequence[str], discovery: Discovery
) -> set[str]:
    """The tests ``collect_ignore`` excludes that run anyway: a Make file lists the
    path they are under, in a line that is nothing but test paths."""

    if not discovery.collect_ignore:
        return set()
    shaped = [p for p in tracked if p.endswith(".py") and discovery.exclusion(p) != ""]
    hidden = [
        path
        for path in shaped
        if any(_under(path, entry) for entry in discovery.collect_ignore)
    ]
    found: set[str] = set()
    for make in filter(is_make_file, tracked):
        text = (workspace / make).read_text(encoding="utf-8", errors="replace")
        for word in _listed_paths(text, shaped):
            found.update(
                path
                for path in hidden
                if _under(path, word) and discovery.collected_under(path, word)
            )
    return found


def _listed_paths(text: str, tests: Sequence[str]) -> set[str]:
    """Every path in a Make file's lines that only list test paths."""

    test_set = set(tests)
    return {
        word.rstrip("/")
        for line in text.splitlines()
        if _listed_tests(line, tests, test_set)
        for word in _MAKE_ASSIGNMENT.sub(
            "", line.strip().removesuffix("\\"), count=1
        ).split()
    }


def _listed_by_make(
    workspace: Path, spec: str, files: Sequence[str], tests: Sequence[str]
) -> dict[str, list[str]]:
    """The tests each Make file's change lists; raises when one is more than
    a list of test paths."""

    listed: dict[str, list[str]] = {}
    for path in files:
        found = make_path_list_change(workspace, spec, path, tests)
        if found is None:
            raise ScopeError(f"{path} changes more than a list of test paths")
        listed[path] = found
    return listed


def _reached_tests(
    graph: Graph, sources: Iterable[str], tests: Sequence[str], conftests: set[str]
) -> set[str]:
    """Every test that is, or transitively imports, one of ``sources``, or has
    a conftest in one of its directories that does."""

    reached = graph.affected(set(sources))
    return {
        test
        for test in tests
        if test in reached
        or any(conftest in reached for conftest in _conftests_for(test, conftests))
    }


def _python_names(literal: str) -> Iterable[str]:
    """Every file name in ``literal`` up to its last ``.py``."""

    for word in re.split(r"[^\w.-]+", literal):
        end = word.rfind(".py")
        if end > 0:
            yield word[: end + 3]


def _tests_naming(
    graph: Graph, scripts: Iterable[str], tests: Sequence[str]
) -> set[str]:
    """The tests a string literal of which names one of the Python files ``scripts``,
    as a test that loads a script by its path does."""

    by_name: dict[str, list[str]] = {}
    for script in scripts:
        by_name.setdefault(PurePosixPath(script).name, []).append(script)
    return {
        test
        for test in tests
        if any(
            names_file(literal, script)
            for literal in graph.literals.get(test, ())
            if ".py" in literal
            for name in _python_names(literal)
            for script in by_name.get(name, ())
        )
    }


def _follow_readers(
    workspace: Path,
    paths: Sequence[str],
    tracked: Sequence[str],
    graph: Graph,
    tests: Sequence[str],
    conftests: set[str],
    relaxed: _Relaxed,
    trace: _Trace,
) -> set[str]:
    """The tests that reach a reader of one of ``paths`` (relaxed mode).

    A path a runner file names, or whose readers no test reaches, cannot be
    followed, and raises: the relaxed scope is then the whole suite too.
    """

    if len(paths) > DOCS_DATA_MAX_PATHS:
        raise ScopeError(f"more than {DOCS_DATA_MAX_PATHS} paths to follow")
    python, runners = docs_data_readers(
        workspace, paths, tracked, graph.literals, graph.unparsed, tests
    )
    for path, found in runners.items():
        raise ScopeError(f"{found[0]} names {path}, and cannot be followed to a test")
    selected: set[str] = set()
    for path, found in python.items():
        hits = _reached_tests(graph, found, tests, conftests)
        if not hits:
            # A reader no test reaches is untested by the selector's
            # evidence, not proven irrelevant (P0 C.1 G3).
            raise ScopeError(f"no test reaches {found[0]}, which may read {path}")
        relaxed.readers[path] = found[:5]
        trace.readers |= set(found)
        selected |= hits
    relaxed.paths.extend(paths)
    return selected


def _select(
    workspace: Path,
    base: str,
    head: str,
    tree_diff: bool,
    relaxed: _Relaxed | None,
    follow_workflows: bool = False,
    trace: _Trace | None = None,
) -> dict[str, object]:
    """One selection. ``relaxed`` is ``None`` for the decision that runs.

    With a ``relaxed`` record (the shadow), three reasons for the whole suite
    are re-judged instead: a Make file whose change only lists test paths
    selects those tests; a path added inside a test directory, and a
    documentation data file no test names, select the tests that reach their
    readers. Everything else is exactly the strict selection.
    """

    trace = trace or _Trace()
    changed = changed_paths(workspace, base, head, tree_diff=tree_diff)
    if not changed:
        raise ScopeError("the change lists no path")
    if len(changed) > MAX_CHANGED:
        raise ScopeError(f"{len(changed)} paths changed (more than {MAX_CHANGED})")
    tracked = tracked_files(workspace)
    listed: dict[str, list[str]] = {}
    forcing = [path for path in changed if forces_full(path)]
    if forcing:
        shown = ", ".join(forcing[:3]) + (" ..." if len(forcing) > 3 else "")
        message = f"a change to {shown} can change every test"
        make_only = all(is_make_file(path) for path in forcing)
        if relaxed is None or not make_only:
            raise ScopeError(message, CAUSE_MAKE if make_only else "")
        tests_now = _candidates(workspace, tracked, head)[0]
        spec = _diff_spec(workspace, base, head, tree_diff=tree_diff)
        listed = _listed_by_make(workspace, spec, forcing, tests_now)
        relaxed.cause(CAUSE_MAKE)
        relaxed.listed = sum(len(found) for found in listed.values())
    workflows = [path for path in changed if changes_ci_collection(path)]
    followed: list[str] = []
    if follow_workflows and WHOLE_SUITE_WORKFLOWS.isdisjoint(workflows):
        followed, workflows = workflows, []
    if workflows:
        raise ScopeError(
            f"a change to {workflows[0]} can change which tests CI collects"
        )
    added = [
        path
        for path in added_paths(workspace, base, head, tree_diff=tree_diff)
        if adds_to_collection(path)
    ]
    if added and relaxed is None:
        raise ScopeError(
            f"adding {added[0]} can change which tests CI collects", CAUSE_ADDED
        )
    if added and relaxed is not None:
        relaxed.cause(CAUSE_ADDED)
    tests, excluded, discovery = _candidates(workspace, tracked, head)
    if not tests:
        raise ScopeError("the repository tracks no pytest file pytest would collect")
    test_set = set(tests)
    python_files = [
        path
        for path in tracked
        if path.endswith(".py") and (workspace / path).is_file()
    ]
    graph = Graph(workspace, python_files)
    changed_python = {path for path in changed if path.endswith(".py")}
    graph.add_virtual(path for path in changed_python if path not in graph.imports)
    graph.link()
    trace.graph = graph
    unreadable_tests = sorted(
        path for path in graph.unparsed if path in test_set or path in changed
    )
    if unreadable_tests:
        raise ScopeError(f"cannot parse {unreadable_tests[0]}")
    conftests = {
        path for path in python_files if PurePosixPath(path).name == "conftest.py"
    }
    selected = _reached_tests(graph, changed_python, tests, conftests)
    mentions = workflow_mentions(workspace, tracked, graph) if followed else {}
    for path in followed:
        users = workflow_users(path, mentions, graph)
        hits = _reached_tests(graph, users, tests, conftests)
        if not hits:
            raise ScopeError(f"no test reaches a reader of {path}")
        selected |= hits

    # A test helper names a file for the tests that import it, so its literals count
    # as theirs.
    helpers = [
        path
        for path in python_files
        if path not in test_set
        and not TEST_DIRECTORIES.isdisjoint(PurePosixPath(path).parts[:-1])
    ]

    def through_helpers(found: set[str]) -> set[str]:
        """The tests in ``found``, and those that reach a helper in it."""

        named = found - test_set
        hits = found & test_set
        return hits | _reached_tests(graph, named, tests, conftests) if named else hits

    def referencing(path: str) -> set[str]:
        return through_helpers(
            {
                file
                for file in (*tests, *helpers)
                if any(
                    names_file(literal, path)
                    for literal in graph.literals.get(file, ())
                )
            }
        )

    def loading(scripts: Iterable[str]) -> set[str]:
        return through_helpers(_tests_naming(graph, scripts, (*tests, *helpers)))

    unnamed: list[str] = []
    data: list[str] = []
    for path in changed:
        if path in followed:
            continue
        if path in listed:
            # The tests it lists, and the tests that read the list itself.
            selected |= (set(listed[path]) & test_set) | referencing(path)
            continue
        if path.endswith(".py"):
            selected |= referencing(path)
            continue
        hits = referencing(path)
        if not hits and not is_docs(path):
            unnamed.append(path)
        selected |= hits
        if hits:
            data.append(path)

    # A test that names a data file is not the only one it can break: product code
    # can load the file, and that code's tests need not name it. They import the
    # code, or load it by its path as Core's tests load its actions. A file no test
    # names is the whole suite already.
    readers = {
        reader
        for found in _data_readers(data, tracked, graph.literals).values()
        for reader in found
    }
    trace.readers |= readers
    selected |= _reached_tests(graph, readers, tests, conftests)
    selected |= loading(readers)
    # A script that imports a changed module is run by the tests that load it by
    # its path, which import nothing of it.
    selected |= loading(graph.affected(changed_python) - test_set - changed_python)

    # A path the change adds in a test directory is judged by its readers
    # below, so it is not also an unnamed file.
    unnamed = [path for path in unnamed if path not in added]
    other = [path for path in unnamed if not is_docs_data_candidate(path)]
    if other:
        raise ScopeError(f"no test names the changed file {other[0]}")
    if unnamed and relaxed is None:
        raise ScopeError(f"no test names the changed file {unnamed[0]}", CAUSE_DATA)
    if relaxed is not None:
        if unnamed:
            relaxed.cause(CAUSE_DATA)
        for paths in (added, unnamed):
            if paths:
                selected |= _follow_readers(
                    workspace, paths, tracked, graph, tests, conftests, relaxed, trace
                )

    # P0 C.1 G3: a changed Python file that no test imports or names is untested by
    # the selector's evidence, not proven irrelevant, so the whole suite runs unless
    # Core declares it not test-relevant. Each file is judged on its own: what another
    # changed file selects says nothing about this one. A file the change deletes
    # carries no behaviour at the head (its importers are already selected through
    # the graph), and a test file is not untested code, so neither escalates.
    for path in sorted(changed_python):
        if (
            not (workspace / path).is_file()
            or path in test_set
            or is_test_file(path)
            or any(fnmatch.fnmatch(path, rule) for rule in NON_TEST_RELEVANT)
        ):
            continue
        if not (
            _reached_tests(graph, {path}, tests, conftests)
            or referencing(path)
            or loading(graph.affected({path}) - test_set - {path})
        ):
            raise ScopeError(f"no test reaches the changed Python file {path}")

    ignored = sorted(set(tests) - selected)
    decision: dict[str, object] = {
        "mode": MODE_SCOPED if selected else MODE_NONE,
        "selected": sorted(selected),
        "ignored": ignored,
        "total": len(tests),
        "changed": len(changed),
        "no_cov": uses_pytest_cov(workspace),
        "shadow": None,
        "relaxed": None,
        "excluded": excluded,
        "discovery": discovery.as_dict(),
    }
    decision["reason"] = (
        f"{len(changed)} changed path(s) reach {len(selected)} test file(s)"
        if selected
        else f"{len(changed)} changed path(s) reach no test file"
    )
    return decision


def _shadow(
    workspace: Path,
    base: str,
    head: str,
    tree_diff: bool,
    follow_workflows: bool = False,
    trace: _Trace | None = None,
) -> tuple[dict[str, object], dict[str, object] | None]:
    """The record of what the relaxed selection would have decided, and that
    decision itself when it is narrower than the whole suite."""

    relaxed = _Relaxed()
    record: dict[str, object] = {"would": MODE_FULL}
    decision: dict[str, object] | None = None
    try:
        decision = _select(
            workspace, base, head, tree_diff, relaxed, follow_workflows, trace
        )
    except ScopeError as error:
        record["reason"] = str(error)
    else:
        record["would"] = decision["mode"]
        selected = decision["selected"]
        record["would_select"] = len(selected) if isinstance(selected, list) else 0
        # The files themselves: what tools/scope_shadow_mismatch.py compares
        # with the tests that failed in the whole suite this run still ran.
        record["would_paths"] = selected if isinstance(selected, list) else []
    record["causes"] = relaxed.causes
    record["paths"] = relaxed.paths
    record["readers"] = relaxed.readers
    record["listed"] = relaxed.listed
    return record, decision


def decide(
    workspace: Path,
    base: str,
    head: str,
    *,
    tree_diff: bool = False,
    relaxed: bool = False,
    follow_workflows: bool = False,
    trace: _Trace | None = None,
) -> dict[str, object]:
    """The scope decision; raises ``ScopeError`` for anything unknowable.

    A ``full`` decision for one of the three re-judged reasons carries the
    shadow record (``ScopeError.shadow``). The record never changes the
    decision, unless ``relaxed`` is set: Core sets it for a repository whose
    relaxed selection is activated (``.l9/pr-test-scope.json`` ``relaxed:
    on``), and the relaxed selection is then the decision, marked
    ``relaxed`` with the reasons it re-judged.
    """

    try:
        return _select(workspace, base, head, tree_diff, None, follow_workflows, trace)
    except ScopeError as error:
        if not error.cause:
            raise
        error.shadow, decision = _shadow(
            workspace, base, head, tree_diff, follow_workflows, trace
        )
        if relaxed and decision is not None:
            decision["shadow"] = error.shadow
            decision["relaxed"] = error.shadow["causes"]
            decision["reason"] = f"relaxed ({error}): {decision['reason']}"
            return decision
        raise


def _links(
    changed: Sequence[str], graph: Graph, tests: Sequence[str]
) -> tuple[dict[str, set[str]], set[str]]:
    """The tests one step from each changed file, and those that only share its name.

    One step: the test is the file, imports it, names it with its directory, or sits
    beside it when it is a ``conftest.py``. A file at the repository's root is named when
    it is opened from there. A bare name is weaker: many files are called ``README.md``,
    and many tests write a ``pyproject.toml`` of their own.
    """

    test_set = set(tests)
    links: dict[str, set[str]] = {path: {path} & test_set for path in changed}
    for test in tests:
        for path in links.keys() & graph.imports.get(test, set()):
            links[path].add(test)
    weak: set[str] = set()
    for path in changed:
        folder = PurePosixPath(path).parent
        for test in tests:
            if folder == PurePosixPath(test).parent and path.endswith("conftest.py"):
                links[path].add(test)
            literals = graph.literals.get(test, set())
            named = [literal for literal in literals if names_file(literal, path)]
            # ``ROOT / "cto-mode" / "MODE.yaml"`` names the directory in its own literal.
            # A file at the repository's root has no directory to name.
            if named and (
                folder.name in literals or any(folder.name in text for text in named)
                if folder.name
                else path in graph.rooted.get(test, ())
            ):
                links[path].add(test)
            elif named:
                weak.add(test)
    return links, weak


def _distances(
    changed: Sequence[str], graph: Graph, readers: Iterable[str]
) -> dict[str, int]:
    """Import steps from the change to every Python file that reaches it.

    A file that reads a changed data file is one step from it.
    """

    importers: dict[str, set[str]] = {}
    for path, edges in graph.imports.items():
        for target in edges:
            importers.setdefault(target, set()).add(path)
    steps = {path: 0 for path in changed if path.endswith(".py")}
    frontier, distance = set(steps), 0
    waiting = set(readers)
    while frontier or waiting:
        distance += 1
        following = {user for path in frontier for user in importers.get(path, ())}
        following |= waiting
        waiting = set()
        frontier = following - steps.keys()
        steps.update(dict.fromkeys(frontier, distance))
    return steps


def _kinship(test: str, path: str) -> tuple[bool, int]:
    """Whether ``test`` is named after ``path``, and how many directories they share."""

    stem = PurePosixPath(test).stem.removeprefix("test_").removesuffix("_test")
    name = re.sub(r"[^a-z0-9]+", "_", PurePosixPath(path).stem.lower())
    shared = set(PurePosixPath(test).parts[:-1]) & set(PurePosixPath(path).parts[:-1])
    return bool(name) and (stem == name or stem.startswith(f"{name}_")), len(shared)


def _pick(
    pool: Sequence[str],
    limit: int,
    changed: Sequence[str],
    links: dict[str, set[str]],
    weak: set[str],
    steps: dict[str, int],
) -> list[str]:
    """At most ``limit`` of ``pool``, nearest first: changed tests, then each changed
    file's own tests in turn, so one widely named file cannot take every place, then the
    rest by distance."""

    far = max(steps.values(), default=0) + 1

    def closeness(path: str, test: str) -> tuple[int, int, str]:
        named, shared = _kinship(test, path)
        return -int(named), -shared, test

    allowed = set(pool)
    order = [path for path in changed if path in allowed]
    queues = [
        sorted(links[path] & allowed, key=functools.partial(closeness, path))
        for path in changed
    ]
    for turn in range(max(map(len, queues), default=0)):
        order.extend(queue[turn] for queue in queues if turn < len(queue))
    order.extend(
        sorted(
            pool,
            key=lambda test: (
                steps.get(test, far),
                test not in weak,
                min(closeness(path, test) for path in changed),
            ),
        )
    )
    return sorted(list(dict.fromkeys(order))[:limit])


def in_folders(path: str, folders: Sequence[str]) -> bool:
    """Whether ``path`` lies under one of the declared folder globs."""

    return bool(folders) and bool(_EXPECTED_TESTS.in_roots(path, folders))


def leave_out(decision: dict[str, object], folders: Sequence[str]) -> dict[str, object]:
    """``decision`` without the selected files under ``folders``: the repository's suite
    never runs them, so no pull request waits for them or gives them a place."""

    selected, ignored = decision["selected"], decision["ignored"]
    assert isinstance(selected, list)
    assert isinstance(ignored, list)
    left = [path for path in selected if in_folders(path, folders)]
    if not left:
        return decision
    kept = [path for path in selected if path not in set(left)]
    return {
        **decision,
        "mode": MODE_SCOPED if kept else MODE_NONE,
        "selected": kept,
        "ignored": sorted({*ignored, *left}),
        "reason": f"{decision['reason']}; {len(left)} in folders Core declares as "
        "excluded from the suite left out",
    }


def with_always_run(
    decision: dict[str, object], always_run: Sequence[str]
) -> dict[str, object]:
    """``decision`` with the repository's own always-run files before the selected ones.

    A ``full`` decision names no file: its caller runs them in a run of their own.
    """

    if not always_run or decision["mode"] == MODE_FULL:
        return decision
    selected, ignored = decision["selected"], decision["ignored"]
    assert isinstance(selected, list)
    assert isinstance(ignored, list)
    first = list(always_run)
    return {
        **decision,
        "mode": MODE_SCOPED,
        "selected": first + [path for path in selected if path not in first],
        "ignored": [path for path in ignored if path not in first],
        "reason": f"{decision['reason']}; {len(first)} always-run file(s) first",
        "always_run": first,
    }


def with_changed_first(
    decision: dict[str, object], changed: Iterable[str], always_run: Sequence[str]
) -> dict[str, object]:
    """``decision`` with the test files the change itself touches right after the
    always-run ones, before every test it only reaches.

    ``changed_tests`` names them and ``changed_tests_left`` the touched ones the selection
    left out (the file limit, an excluded folder). A ``full`` decision names no file.
    """

    if decision["mode"] == MODE_FULL:
        return decision
    selected, ignored = decision["selected"], decision["ignored"]
    assert isinstance(selected, list)
    assert isinstance(ignored, list)
    touched = set(changed) - set(always_run)
    first = [path for path in selected if path in always_run]
    tests = [path for path in selected if path in touched]
    return {
        **decision,
        "selected": [
            *first,
            *tests,
            *(p for p in selected if p not in {*first, *tests}),
        ],
        "changed_tests": tests,
        "changed_tests_left": [path for path in ignored if path in touched],
    }


def bound(
    workspace: Path,
    base: str,
    head: str,
    decision: dict[str, object],
    limit: int,
    trace: _Trace,
    *,
    tree_diff: bool = False,
    folders: Sequence[str] = (),
    always_run: Sequence[str] = (),
) -> dict[str, object] | None:
    """The at most ``limit`` test files nearest the change; the rest is the nightly's.

    ``decision`` is ``scoped`` with more files than that, or ``full``: no selection could
    be made. Either way only the tests one step from the change run: they are it, import
    it, name it (:func:`_links`) or read it. ``full`` keeps half as many, and always the
    changed tests that fit ``limit``. When there is none, a ``scoped`` decision
    keeps its nearest files and a ``full`` one gives ``None``. ``bounded`` on the result
    says what was left out: such a run proves the files it ran and nothing about the rest.
    """

    changed = changed_paths(workspace, base, head, tree_diff=tree_diff)
    tracked = tracked_files(workspace)
    tests, excluded, discovery = _candidates(workspace, tracked, head)
    graph = trace.graph
    if graph is None:
        graph = Graph(
            workspace,
            [p for p in tracked if p.endswith(".py") and (workspace / p).is_file()],
        )
        graph.link()
    links, weak = _links(changed, graph, tests)
    steps = _distances(changed, graph, trace.readers)
    reached = decision["selected"]
    assert isinstance(reached, list)
    direct = set().union(*links.values()) | {
        test for test in tests if steps.get(test, len(tests)) <= 1
    }
    direct = {
        test
        for test in direct
        if test not in always_run and not in_folders(test, folders)
    }
    pool = sorted(direct) or reached
    if not pool:
        return None
    scoped = decision["mode"] == MODE_SCOPED
    if not scoped:
        # Nothing says what the change affects, so half the places go to its nearest
        # tests; every test the change itself touches still fits, up to the limit.
        touched = len(set(changed) & set(pool))
        limit = min(limit, max(1, limit // 2, touched))
    selected = _pick(pool, limit, changed, links, weak, steps)
    deferred = len(set(reached) - set(selected)) if scoped else None
    left = (
        "every other test" if deferred is None else f"{deferred} affected test file(s)"
    )
    return {
        **decision,
        "mode": MODE_SCOPED,
        "total": len(tests),
        "changed": len(changed),
        "excluded": excluded,
        "discovery": discovery.as_dict(),
        "selected": selected,
        "ignored": sorted(set(tests) - set(selected)),
        "reason": f"{decision['reason']}; the {len(selected)} test file(s) nearest the "
        f"change run, {left} left to the nightly",
        "bounded": {
            "limit": limit,
            "reached": len(reached) if scoped else None,
            "deferred": deferred,
        },
    }


def proximity(
    workspace: Path,
    base: str,
    head: str,
    selected: Sequence[str],
    trace: _Trace,
    *,
    tree_diff: bool = False,
) -> dict[str, int]:
    """How near each selected test file is to the change, as :func:`bound` reads it:
    0 the change touches the test itself, 1 one step from the change (it imports,
    names or reads a changed file, or sits beside a changed ``conftest.py``), 2 further.

    Record only (``--proximity``, docs/pr-test-scope.md 2026-12-29): no run passes the
    flag, and it changes neither the selection nor the argsfile.
    """

    changed = changed_paths(workspace, base, head, tree_diff=tree_diff)
    tracked = tracked_files(workspace)
    tests = _candidates(workspace, tracked, head)[0]
    graph = trace.graph
    if graph is None:
        graph = Graph(
            workspace,
            [p for p in tracked if p.endswith(".py") and (workspace / p).is_file()],
        )
        graph.link()
    links = _links(changed, graph, tests)[0]
    steps = _distances(changed, graph, trace.readers)
    direct = set().union(*links.values()) | {
        test for test in tests if steps.get(test, len(tests)) <= 1
    }
    touched = set(changed)
    return {
        test: 0 if test in touched else 1 if test in direct else 2 for test in selected
    }


def _ignored_roots(
    selected: Iterable[str], ignored: Iterable[str]
) -> tuple[list[str], list[str]]:
    """``ignored`` as the outermost folders holding no selected file, and the files beside
    one.

    pytest resolves every ignore option again for every path it visits, in every worker,
    so one option a file cost more than the tests (Cursor-Governance#2410, run
    52144291998). The option names what is under a folder, not the folder: pytest never
    ignores a folder its command names.
    """

    kept = {
        parent.as_posix() for path in selected for parent in PurePosixPath(path).parents
    } | {"."}
    folders: set[str] = set()
    files: list[str] = []
    for path in ignored:
        parents = [p.as_posix() for p in reversed(PurePosixPath(path).parents)]
        outermost = next((p for p in parents if p not in kept), None)
        if outermost is None:
            files.append(path)
        else:
            folders.add(outermost)
    return sorted(folders), sorted(files)


def write_argsfile(
    workspace: Path, decision: dict[str, object], output_dir: Path
) -> Path:
    """One pytest argument per line (pytest >= 8.2 ``@argsfile``)."""

    lines = []
    selected, ignored = decision["selected"], decision["ignored"]
    assert isinstance(selected, list)
    assert isinstance(ignored, list)
    # The selection itself: positional, absolute, so a selected file outside
    # the consumer's own test paths is added (CCVC F-001 / L3).
    for path in selected:
        lines.append((workspace / path).as_posix())
    folders, files = _ignored_roots(selected, ignored)
    root = glob.escape(workspace.as_posix())
    lines.extend(f"--ignore-glob={root}/{glob.escape(folder)}/*" for folder in folders)
    lines.extend(f"--ignore={(workspace / path).as_posix()}" for path in files)
    lines.extend(f"--deselect={path}" for path in ignored)
    if decision.get("no_cov"):
        lines.append("--no-cov")
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / ARGSFILE_NAME
    target.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return target


def run(
    workspace: Path,
    base: str,
    head: str,
    output_dir: Path,
    *,
    tree_diff: bool = False,
    relaxed: bool = False,
    follow_workflows: bool = False,
    max_files: int | None = None,
    trace: _Trace | None = None,
    folders: Sequence[str] = (),
    always_run: Sequence[str] = (),
    changed_first: bool = False,
) -> dict[str, object]:
    """The decision as JSON-ready data; any failure is ``full``.

    ``folders`` are left out of it (:func:`leave_out`) and ``always_run`` added in front
    (:func:`with_always_run`), the second after the bound: those files take no place in it.
    ``changed_first`` then puts the change's own tests next (:func:`with_changed_first`).
    """

    root = workspace.resolve()
    decision = _bounded_run(
        root, base, head, output_dir,
        tree_diff=tree_diff, relaxed=relaxed, follow_workflows=follow_workflows,
        max_files=max_files, trace=trace, folders=folders, always_run=always_run,
    )  # fmt: skip
    completed = with_always_run(decision, always_run)
    if changed_first and completed["mode"] != MODE_FULL:
        changed = changed_paths(root, base, head, tree_diff=tree_diff)
        completed = with_changed_first(completed, changed, always_run)
    if completed is not decision and completed["mode"] == MODE_SCOPED:
        completed["argsfile"] = str(write_argsfile(root, completed, output_dir))
    return completed


def _bounded_run(
    workspace: Path,
    base: str,
    head: str,
    output_dir: Path,
    *,
    tree_diff: bool,
    relaxed: bool,
    follow_workflows: bool,
    max_files: int | None,
    trace: _Trace | None,
    folders: Sequence[str],
    always_run: Sequence[str],
) -> dict[str, object]:
    """The change's own selection, within ``max_files``.

    ``relaxed`` applies the relaxed selection (:func:`decide`). It is never
    combined with ``tree_diff``: RECEIPT-REUSE R2's delta stays strict.
    ``max_files`` bounds the result before anything runs (:func:`bound`).
    A ``trace`` is filled with what the selection read; it changes no decision.
    """

    # The default call is unchanged; R2 and an activated relaxed selection each pass
    # their own flag, never both. ``follow_workflows`` is Core's own.
    options: dict[str, Any] = {}
    if follow_workflows:
        options = {"relaxed": relaxed, "follow_workflows": True}
    elif tree_diff:
        options = {"tree_diff": True}
    elif relaxed:
        options = {"relaxed": True}
    kept = trace is not None
    trace = trace or _Trace()
    if max_files is not None or kept:
        options["trace"] = trace
    decision = _run(workspace, base, head, output_dir, options)
    if folders and decision["mode"] == MODE_SCOPED:
        narrowed = leave_out(decision, folders)
        if narrowed is not decision:
            narrowed["argsfile"] = (
                str(write_argsfile(workspace, narrowed, output_dir))
                if narrowed["mode"] == MODE_SCOPED
                else ""
            )
            decision = narrowed
    if always_run and max_files is not None and decision["mode"] == MODE_SCOPED:
        # They run anyway. Inside the bound each would take a selected file's place.
        reached, ignored = decision["selected"], decision["ignored"]
        assert isinstance(reached, list)
        assert isinstance(ignored, list)
        others = [path for path in reached if path not in always_run]
        decision = {
            **decision,
            "mode": MODE_SCOPED if others else MODE_NONE,
            "selected": others,
            "ignored": sorted({*ignored, *reached} - set(others)),
        }
    selected = decision["selected"]
    assert isinstance(selected, list)
    if (
        max_files is None
        or decision["mode"] == MODE_NONE
        or (decision["mode"] == MODE_SCOPED and len(selected) <= max_files)
    ):
        return decision
    try:
        bounded = bound(
            workspace, base, head, decision, max_files, trace,
            tree_diff=tree_diff, folders=folders, always_run=always_run,
        )  # fmt: skip
        if bounded is not None:
            bounded["argsfile"] = str(write_argsfile(workspace, bounded, output_dir))
            return bounded
    except Exception as error:  # noqa: BLE001 - never an unbounded run instead
        decision["reason"] = f"{decision['reason']}; no bound: {error}"
    # Never the oversized selection: the caller runs its own bounded phase.
    return {**decision, "mode": MODE_FULL, "selected": [], "argsfile": ""}


def _run(
    workspace: Path, base: str, head: str, output_dir: Path, options: dict[str, Any]
) -> dict[str, object]:
    """The unbounded decision."""

    shadow: dict[str, object] | None = None
    try:
        decision = decide(workspace.resolve(), base, head, **options)
        if decision["mode"] == MODE_SCOPED:
            decision["argsfile"] = str(
                write_argsfile(workspace.resolve(), decision, output_dir)
            )
        else:
            decision["argsfile"] = ""
        return decision
    except ScopeError as error:
        reason = str(error)
        shadow = error.shadow
    except Exception as error:  # noqa: BLE001 - any doubt runs the whole suite
        reason = f"scope error: {error.__class__.__name__}: {error}"
    return {
        "mode": MODE_FULL,
        "reason": reason,
        "shadow": shadow,
        "relaxed": None,
        "selected": [],
        "ignored": [],
        "total": 0,
        "changed": 0,
        # Core turns coverage off for a catalog it will stop at its ceiling.
        "no_cov": uses_pytest_cov(workspace.resolve()),
        "excluded": [],
        "discovery": None,
        "argsfile": "",
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    parser.add_argument("--output-dir", default="")
    parser.add_argument(
        "--tree-diff",
        action="store_true",
        help="diff base..head exactly (two-dot), never from their merge base",
    )
    parser.add_argument(
        "--relaxed",
        action="store_true",
        help="apply the relaxed selection where the strict one is the whole suite",
    )
    parser.add_argument(
        "--follow-workflows",
        action="store_true",
        help="select the tests that may read a changed workflow, not every test",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="run at most this many test files, the nearest the change",
    )
    parser.add_argument(
        "--excluded-folder",
        action="append",
        default=[],
        help="a folder glob whose test files are never selected (repeated)",
    )
    parser.add_argument(
        "--always-run",
        action="append",
        default=[],
        help="a test file that runs first whatever the change (repeated)",
    )
    parser.add_argument(
        "--changed-first",
        action="store_true",
        help="run the test files the change touches before the others, and name them",
    )
    parser.add_argument(
        "--proximity",
        action="store_true",
        help="record only: add each selected file's distance from the change",
    )
    args = parser.parse_args(argv)
    if args.max_files is not None and args.max_files < 1:
        parser.error("--max-files must be at least 1")
    if args.follow_workflows and args.tree_diff:
        parser.error("--follow-workflows does not combine with --tree-diff")
    output_dir = Path(
        args.output_dir or os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
    )
    decision = run(
        Path(args.workspace),
        args.base,
        args.head,
        output_dir,
        tree_diff=args.tree_diff,
        relaxed=args.relaxed,
        follow_workflows=args.follow_workflows,
        max_files=args.max_files,
        trace=(trace := _Trace() if args.proximity else None),
        folders=args.excluded_folder,
        always_run=args.always_run,
        changed_first=args.changed_first,
    )
    if trace is not None:
        selected = decision["selected"]
        assert isinstance(selected, list)
        try:
            decision["proximity"] = (
                proximity(
                    Path(args.workspace).resolve(), args.base, args.head,
                    selected, trace, tree_diff=args.tree_diff,
                )
                if decision["mode"] == MODE_SCOPED
                else None
            )  # fmt: skip
        except (OSError, ValueError, LookupError, TypeError, RuntimeError,
                subprocess.SubprocessError):  # fmt: skip
            # A record that cannot be made is unknown, never a guess.
            decision["proximity"] = None
    json.dump(decision, sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

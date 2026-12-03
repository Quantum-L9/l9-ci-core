#!/usr/bin/env python3
"""Which of a consumer's pytest files a pull request can affect (PR-TEST-SCOPE).

Core's repository verification (``run-repository-verification/run.py``) runs
this module on a ``pull_request`` event before the consumer's final test phase,
when Core's ``.l9/pr-test-scope.json`` has the repository in ``shadow`` or
``on``. It reads the consumer's git work tree and the change, and decides:

``full``
    Do not scope. Any doubt lands here: an unreadable base or diff, a change to
    a configuration, lock or Make file that can change how every test runs, a
    conftest change, more than ``MAX_CHANGED`` changed paths, a non-Python
    change no test names, no tracked test file at all, or any error.
``scoped``
    Run only the selected test files. The argsfile carries ``--ignore`` and
    ``--deselect`` for every other tracked test file (``--ignore`` skips a
    directory-collected file; ``--deselect`` also removes a file the Makefile
    names explicitly, which ``--ignore`` does not), plus ``--no-cov`` when the
    repository statically uses pytest-cov.
``none``
    No test file is affected. pytest would exit 5 ("no tests ran") with every
    file deselected, so the caller skips the test phase instead.

A test file is selected when it is changed itself, when it transitively
imports a changed Python module, when a ``conftest.py`` in one of its
directories does, or when one of its string literals names a changed file
(its repository path, or its basename as a path component). Imports are read
statically with ``ast``; an import that resolves to no module of the
repository is matched by its dotted suffix (``l9_repo.contract`` reaches
``tools/l9_repo/contract.py``), and a file ``ast`` cannot parse is assumed to
import every changed module. Every approximation selects more, never less.

Standard library only; it imports nothing from Core and runs as

    python3 -I tools/pr_test_scope.py --workspace <dir> --base <sha> \\
        --head <sha> [--output-dir <dir>]

It always exits 0 and prints one JSON object: ``mode``, ``reason``,
``selected``, ``ignored``, ``total``, ``changed``, ``no_cov`` and ``argsfile``
(the written argsfile, or empty).
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath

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


class ScopeError(RuntimeError):
    """The scope cannot be established; the caller runs the whole suite."""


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


def changed_paths(workspace: Path, base: str, head: str) -> list[str]:
    """Every path the change adds, modifies or deletes, renames as both sides.

    ``base...head`` (the change since the merge base); two-dot when the two
    share no merge base in this clone. Renames are split (``--no-renames``)
    so a deleted module's importers are still found.
    """

    if not base or not head:
        raise ScopeError("the base or head revision is not known")
    base_sha = _resolve_commit(workspace, base)
    head_sha = _resolve_commit(workspace, head)
    try:
        _git(workspace, "merge-base", base_sha, head_sha)
        spec = f"{base_sha}...{head_sha}"
    except ScopeError:
        spec = f"{base_sha}..{head_sha}"
    listing = _git(workspace, "diff", "--name-only", "--no-renames", "-z", spec, "--")
    return sorted({item for item in listing.split("\0") if item})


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


def is_docs(path: str) -> bool:
    return path.startswith("docs/") and path.endswith(".md")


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


def string_literals(tree: ast.AST) -> set[str]:
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def names_file(literal: str, path: str) -> bool:
    """True when ``literal`` names ``path`` by its path or as a basename."""

    name = PurePosixPath(path).name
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
        self.unparsed: set[str] = set()
        self._pending: dict[str, list[list[str]]] = {}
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
            tree = ast.parse(source, filename=path)
        except (OSError, SyntaxError, ValueError):
            self.unparsed.add(path)
            return
        literals = string_literals(tree)
        self.literals[path] = literals
        self.imports[path] = set()
        package = self.index.package.get(path, "")
        groups = [
            group
            for node in ast.walk(tree)
            for group in _import_candidates(node, package)
        ]
        self._pending[path] = groups

    def link(self) -> None:
        """Resolve every recorded import against the final module index."""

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

        importers: dict[str, set[str]] = {}
        for path, edges in self.imports.items():
            for target in edges:
                importers.setdefault(target, set()).add(path)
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


def decide(workspace: Path, base: str, head: str) -> dict[str, object]:
    """The scope decision; raises ``ScopeError`` for anything unknowable."""

    changed = changed_paths(workspace, base, head)
    if not changed:
        raise ScopeError("the change lists no path")
    if len(changed) > MAX_CHANGED:
        raise ScopeError(f"{len(changed)} paths changed (more than {MAX_CHANGED})")
    forcing = [path for path in changed if forces_full(path)]
    if forcing:
        shown = ", ".join(forcing[:3]) + (" ..." if len(forcing) > 3 else "")
        raise ScopeError(f"a change to {shown} can change every test")
    tracked = tracked_files(workspace)
    tests = [path for path in tracked if is_test_file(path)]
    if not tests:
        raise ScopeError("the repository tracks no pytest file")
    python_files = [
        path
        for path in tracked
        if path.endswith(".py") and (workspace / path).is_file()
    ]
    graph = Graph(workspace, python_files)
    changed_python = {path for path in changed if path.endswith(".py")}
    graph.add_virtual(path for path in changed_python if path not in graph.imports)
    graph.link()
    unreadable_tests = sorted(
        path for path in graph.unparsed if is_test_file(path) or path in changed
    )
    if unreadable_tests:
        raise ScopeError(f"cannot parse {unreadable_tests[0]}")
    affected = graph.affected(changed_python)
    conftests = {
        path for path in python_files if PurePosixPath(path).name == "conftest.py"
    }

    selected: set[str] = set()
    for test in tests:
        if test in affected or any(
            conftest in affected for conftest in _conftests_for(test, conftests)
        ):
            selected.add(test)

    def referencing(path: str) -> set[str]:
        hits = set()
        for test in tests:
            if any(
                names_file(literal, path) for literal in graph.literals.get(test, ())
            ):
                hits.add(test)
        return hits

    for path in changed:
        if path.endswith(".py"):
            selected |= referencing(path)
            continue
        hits = referencing(path)
        if not hits and not is_docs(path):
            raise ScopeError(f"no test names the changed file {path}")
        selected |= hits

    ignored = sorted(set(tests) - selected)
    decision: dict[str, object] = {
        "mode": MODE_SCOPED if selected else MODE_NONE,
        "selected": sorted(selected),
        "ignored": ignored,
        "total": len(tests),
        "changed": len(changed),
        "no_cov": uses_pytest_cov(workspace),
    }
    decision["reason"] = (
        f"{len(changed)} changed path(s) reach {len(selected)} test file(s)"
        if selected
        else f"{len(changed)} changed path(s) reach no test file"
    )
    return decision


def write_argsfile(
    workspace: Path, decision: dict[str, object], output_dir: Path
) -> Path:
    """One pytest argument per line (pytest >= 8.2 ``@argsfile``)."""

    lines = []
    ignored = decision["ignored"]
    assert isinstance(ignored, list)
    for path in ignored:
        lines.append(f"--ignore={(workspace / path).as_posix()}")
        lines.append(f"--deselect={path}")
    if decision.get("no_cov"):
        lines.append("--no-cov")
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / ARGSFILE_NAME
    target.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return target


def run(workspace: Path, base: str, head: str, output_dir: Path) -> dict[str, object]:
    """The decision as JSON-ready data; any failure is ``full``."""

    try:
        decision = decide(workspace.resolve(), base, head)
        if decision["mode"] == MODE_SCOPED:
            decision["argsfile"] = str(
                write_argsfile(workspace.resolve(), decision, output_dir)
            )
        else:
            decision["argsfile"] = ""
        return decision
    except ScopeError as error:
        reason = str(error)
    except Exception as error:  # noqa: BLE001 - any doubt runs the whole suite
        reason = f"scope error: {error.__class__.__name__}: {error}"
    return {
        "mode": MODE_FULL,
        "reason": reason,
        "selected": [],
        "ignored": [],
        "total": 0,
        "changed": 0,
        "no_cov": False,
        "argsfile": "",
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    parser.add_argument("--output-dir", default="")
    args = parser.parse_args(argv)
    output_dir = Path(
        args.output_dir or os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
    )
    decision = run(Path(args.workspace), args.base, args.head, output_dir)
    json.dump(decision, sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

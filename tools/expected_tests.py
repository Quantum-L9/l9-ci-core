"""Expected pytest test identities, derived from a git tree (CORE-RECEIPT, #447).

The Analyze receipt (``tools/analyze_receipt.py``) proves collection
completeness against this set, not against what the run reported: a run that
collects only some tests can make every count it reports look clean, so the
set of tests that should exist has to come from somewhere the run cannot
narrow. This module reads it from the source tree at the tested revision
(``git ls-tree`` / ``git cat-file`` on that commit, never the working tree), by
pytest's own collection conventions, bounded by the repository's declared
test roots:

* where: the files under the repository's ``test_roots`` (Core's
  ``.l9/pr-classes.json``, PEC-CORE-5): an independent declaration the run's
  own configuration cannot narrow. ``testpaths`` and ``norecursedirs`` are
  therefore not honoured; pytest's default ``norecursedirs`` (``.*``,
  ``venv``, ``build`` ...) still is;
* test files: ``python_files`` (pytest's ``test_*.py`` and ``*_test.py``, and
  any patterns the configuration adds);
* tests: module-level functions matching ``python_functions`` (prefix
  ``test`` and any the configuration adds); in classes matching
  ``python_classes`` (prefix ``Test`` and any added) that define no
  ``__init__``, their matching methods and nested matching classes; in
  ``unittest.TestCase`` subclasses, whatever their name, the methods whose
  name starts with ``test``;
* never: a fixture (a function decorated ``fixture``/``pytest.fixture``), or
  anything ``__test__ = False`` turns off (a module, a class or a function).

The configuration is read from the same tree at the run's rootdir:
``pytest.ini``, then ``pyproject.toml`` (``[tool.pytest.ini_options]`` or
``[tool.pytest]``), ``tox.ini`` ``[pytest]`` and ``setup.cfg``
``[tool:pytest]``, the first that configures pytest. It can only widen what
counts as a test. Nothing a run is given narrows the expected set either:
``addopts`` (``-k``, ``-m``, ``--ignore``, ``--deselect``), ``testpaths``,
``norecursedirs`` and ``conftest.py`` ``collect_ignore`` all leave the tests
they exclude to show up as missing.

Identities are ``path::Class::name`` with the path relative to the tree root;
a parametrized item ``name[id]`` is the test ``name``. Anything this module
cannot read raises :class:`DerivationError`; the receipt records that as
completeness ``unknown``, never as complete.

Stdlib only; Python 3.11 or later (``tomllib``).
"""

from __future__ import annotations

import ast
import configparser
import importlib.util
import fnmatch
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

try:
    import tomllib
except ImportError:  # pragma: no cover - Python older than 3.11
    tomllib = None  # type: ignore[assignment]

DEFAULT_FILES = ("test_*.py", "*_test.py")
DEFAULT_CLASSES = ("Test",)
DEFAULT_FUNCTIONS = ("test",)
DEFAULT_NORECURSE = (
    "*.egg",
    ".*",
    "_darcs",
    "build",
    "CVS",
    "dist",
    "node_modules",
    "venv",
    "{arch}",
)
PYTEST_INI = "pytest.ini"
CONFIG_FILES = (PYTEST_INI, "pyproject.toml", "tox.ini", "setup.cfg")
INI_SECTIONS = {PYTEST_INI: "pytest", "tox.ini": "pytest", "setup.cfg": "tool:pytest"}
GIT_TIMEOUT_SECONDS = 60
PARAMETRIZED = re.compile(r"\[.*\]$", re.DOTALL)
#: pytest-xdist's ``--dist=loadgroup`` appends ``@<group>`` to the node id of an
#: item marked ``xdist_group`` (after any ``[param]``). The test it names is the
#: id without it. A test name cannot hold ``@``; a parametrization may, so only
#: a suffix after the name or after the closing ``]`` is the group.
XDIST_GROUP = re.compile(r"^(?P<test>[^\[@]+(?:\[.*\])?)@[^\[\]]*$", re.DOTALL)
GLOB = re.compile(r"[*?\[]")


class DerivationError(Exception):
    """The expected set cannot be derived; the reason is the message."""


@dataclass(frozen=True)
class Rules:
    """The collection conventions the expected set was derived under."""

    config: str | None = None
    python_files: tuple[str, ...] = DEFAULT_FILES
    python_classes: tuple[str, ...] = DEFAULT_CLASSES
    python_functions: tuple[str, ...] = DEFAULT_FUNCTIONS
    roots: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "config": self.config,
            "python_files": list(self.python_files),
            "python_classes": list(self.python_classes),
            "python_functions": list(self.python_functions),
            "norecursedirs": list(DEFAULT_NORECURSE),
            "declared_roots": list(self.roots),
        }


@dataclass
class Tree:
    """A commit's files, read through git and nothing else."""

    workspace: Path
    revision: str
    files: list[str] = field(default_factory=list)

    @classmethod
    def at(cls, workspace: Path, revision: str) -> Tree:
        listing = _git(workspace, "ls-tree", "-r", "-z", "--name-only", revision)
        names = [name for name in listing.decode("utf-8").split("\0") if name]
        return cls(workspace, revision, names)

    def read(self, path: str) -> str:
        data = _git(self.workspace, "cat-file", "blob", f"{self.revision}:{path}")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise DerivationError(f"{path} is not UTF-8 at the revision") from error


def _git(workspace: Path, *args: str) -> bytes:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=workspace,
            capture_output=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise DerivationError(f"git {args[0]} failed: {error}") from error
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise DerivationError(f"git {args[0]} failed: {detail}")
    return completed.stdout


# --- configuration --------------------------------------------------------------


def _words(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return tuple(value.split())
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(word for item in value for word in item.split())
    raise DerivationError(f"unreadable pytest option value {value!r}")


def _ini_options(tree: Tree, name: str) -> dict[str, object] | None:
    if name == "pyproject.toml":
        if tomllib is None:  # pragma: no cover - Python older than 3.11
            raise DerivationError("pyproject.toml needs Python 3.11 or later")
        try:
            data = tomllib.loads(tree.read(name))
        except tomllib.TOMLDecodeError as error:
            raise DerivationError(f"{name} is not valid TOML: {error}") from error
        options = data.get("tool", {}).get("pytest", {})
        if not isinstance(options, dict):
            raise DerivationError(f"{name} [tool.pytest] is not a table")
        legacy = options.get("ini_options")
        if isinstance(legacy, dict):
            return dict(legacy)
        return {
            key: value for key, value in options.items() if key != "ini_options"
        } or None
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(tree.read(name), source=name)
    except configparser.Error as error:
        raise DerivationError(f"{name} is not readable: {error}") from error
    section = INI_SECTIONS[name]
    if not parser.has_section(section):
        return {} if name == PYTEST_INI else None
    return dict(parser.items(section))


def read_rules(tree: Tree, root: str = "", roots: tuple[str, ...] = ()) -> Rules:
    """The conventions in force at ``root`` (the first config file pytest
    uses), bounded by the declared ``roots``."""

    config, options = pytest_options(tree, root)
    if config is None:
        return Rules(roots=roots)
    return Rules(
        config=config,
        python_files=_widened(DEFAULT_FILES, options.get("python_files")),
        python_classes=_widened(DEFAULT_CLASSES, options.get("python_classes")),
        python_functions=_widened(DEFAULT_FUNCTIONS, options.get("python_functions")),
        roots=roots,
    )


def pytest_options(tree: Tree, root: str = "") -> tuple[str | None, dict[str, object]]:
    """The configuration file pytest uses at ``root`` and its options.

    The first of ``CONFIG_FILES`` present in the tree that configures pytest,
    as a repository path, and its option table; ``(None, {})`` when none does.
    This is Core's one reader of a consumer's pytest configuration:
    :func:`read_rules` and ``tools/pr_test_scope.py`` both read through it.
    """

    present = set(tree.files)
    for name in CONFIG_FILES:
        path = str(PurePosixPath(root, name)) if root else name
        if path not in present:
            continue
        options = _ini_options(_Rooted(tree, root), name)
        if options is None:
            continue
        return path, options
    return None, {}


def _widened(defaults: tuple[str, ...], configured: object) -> tuple[str, ...]:
    """pytest's defaults plus whatever the configuration adds: never fewer."""

    added = () if configured is None else _words(configured)
    return tuple(dict.fromkeys((*defaults, *added)))


class _Rooted(Tree):
    """The same tree, reading names relative to ``root``."""

    def __init__(self, tree: Tree, root: str) -> None:
        super().__init__(tree.workspace, tree.revision, tree.files)
        self.root = root

    def read(self, path: str) -> str:
        return super().read(str(PurePosixPath(self.root, path)) if self.root else path)


# --- test files -----------------------------------------------------------------


def _matches(name: str, patterns: Iterable[str]) -> bool:
    """pytest's rule for classes and functions: a glob, or else a prefix."""

    return any(
        fnmatch.fnmatchcase(name, pattern)
        if GLOB.search(pattern)
        else name.startswith(pattern)
        for pattern in patterns
    )


def _load_pr_class() -> Any:
    """``tools/pr_class.py`` beside this file, which owns how ``test_roots``
    globs read (loaded by path: ``python3 -I`` keeps this directory off
    ``sys.path``)."""

    path = Path(__file__).resolve().with_name("pr_class.py")
    spec = importlib.util.spec_from_file_location("l9_pr_class", path)
    if spec is None or spec.loader is None:  # pragma: no cover - a broken checkout
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_PR_CLASS = _load_pr_class()


def glob_regex(pattern: str) -> re.Pattern[str]:
    """A ``test_roots`` glob, read exactly as ``tools/pr_class.py`` reads it."""

    try:
        return _PR_CLASS.glob_regex(pattern)
    except _PR_CLASS.ClassError as error:
        raise DerivationError(str(error)) from error


def in_roots(path: str, roots: Iterable[str]) -> bool:
    """Whether the repository path ``path`` is under a declared root."""

    return any(glob_regex(root).match(path) for root in roots)


def _named_parts(path: str, roots: Iterable[str]) -> int:
    """How many leading directories of ``path`` a declared root names literally.

    pytest's default ``norecursedirs`` governs recursion from the rootdir. A
    directory the repository's own declaration names (``.claude/skills/x/tests/**``
    names ``.claude``, ``skills``, ``x`` and ``tests``) is not recursed into by
    chance: it is declared, so the defaults never drop it. Directories below
    that literal prefix still are (``tests/**`` still skips ``tests/.cache``).
    """

    parts = PurePosixPath(path).parent.parts
    best = 0
    for declared in roots:
        if not glob_regex(declared).match(path):
            continue
        literal = []
        for part in PurePosixPath(declared).parts:
            if GLOB.search(part):
                break
            literal.append(part)
        count = 0
        for mine, named in zip(parts, literal):
            if mine != named:
                break
            count += 1
        best = max(best, count)
    return best


def discover_files(tree: Tree, rules: Rules, root: str = "") -> list[str]:
    """The tree's test files under the declared roots, relative to ``root``."""

    found = []
    prefix = f"{root.strip('/')}/" if root.strip("/") else ""
    for name in tree.files:
        if not name.startswith(prefix) or not name.endswith(".py"):
            continue
        path = name[len(prefix) :]
        pure = PurePosixPath(path)
        if not any(fnmatch.fnmatchcase(pure.name, glob) for glob in rules.python_files):
            continue
        if not in_roots(name, rules.roots):
            continue
        named = _named_parts(name, rules.roots) - len(PurePosixPath(prefix).parts)
        if any(
            fnmatch.fnmatchcase(part, pattern)
            for part in pure.parent.parts[max(named, 0) :]
            for pattern in DEFAULT_NORECURSE
        ):
            continue
        found.append(path)
    return sorted(found)


# --- tests in one file ----------------------------------------------------------


def _decorated_fixture(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = (
            target.attr
            if isinstance(target, ast.Attribute)
            else getattr(target, "id", "")
        )
        if name == "fixture":
            return True
    return False


def _turned_off(body: Sequence[ast.stmt]) -> set[str]:
    """Names ``__test__ = False`` turns off; ``""`` stands for the scope itself."""

    off = set()
    for node in body:
        if not isinstance(node, ast.Assign) or not (
            isinstance(node.value, ast.Constant) and node.value.value is False
        ):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "__test__":
                off.add("")
            elif (
                isinstance(target, ast.Attribute)
                and target.attr == "__test__"
                and isinstance(target.value, ast.Name)
            ):
                off.add(target.value.id)
    return off


def _base_name(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _functions(
    body: Sequence[ast.stmt],
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        node
        for node in body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


@dataclass
class _FileScan:
    rules: Rules
    unittest_classes: set[str] = field(default_factory=set)

    def is_unittest(self, node: ast.ClassDef) -> bool:
        return any(
            _base_name(base).endswith("TestCase")
            or _base_name(base) in self.unittest_classes
            for base in node.bases
        )

    def pytest_class(self, node: ast.ClassDef, prefix: str) -> list[str]:
        if not _matches(node.name, self.rules.python_classes):
            return []
        if "" in _turned_off(node.body) or any(
            function.name == "__init__" for function in _functions(node.body)
        ):
            return []
        here = f"{prefix}::{node.name}"
        tests = [
            f"{here}::{function.name}"
            for function in _functions(node.body)
            if _matches(function.name, self.rules.python_functions)
            and not _decorated_fixture(function)
        ]
        for inner in node.body:
            if isinstance(inner, ast.ClassDef):
                tests.extend(self.pytest_class(inner, here))
        return tests

    def unittest_class(self, node: ast.ClassDef, prefix: str) -> list[str]:
        if "" in _turned_off(node.body):
            return []
        return [
            f"{prefix}::{node.name}::{function.name}"
            for function in _functions(node.body)
            if function.name.startswith("test")
        ]

    def module(self, tree: ast.Module, path: str) -> list[str]:
        off = _turned_off(tree.body)
        if "" in off:
            return []
        tests = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if (
                    node.name not in off
                    and _matches(node.name, self.rules.python_functions)
                    and not _decorated_fixture(node)
                ):
                    tests.append(f"{path}::{node.name}")
            elif isinstance(node, ast.ClassDef) and node.name not in off:
                if self.is_unittest(node):
                    self.unittest_classes.add(node.name)
                    tests.extend(self.unittest_class(node, path))
                else:
                    tests.extend(self.pytest_class(node, path))
        return tests


def tests_in(source: str, path: str, rules: Rules) -> list[str]:
    """Every test identity ``path`` defines under ``rules``."""

    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as error:
        raise DerivationError(
            f"{path} does not parse: {error.msg} (line {error.lineno})"
        ) from error
    return _FileScan(rules).module(tree, path)


# --- the whole set --------------------------------------------------------------


@dataclass(frozen=True)
class Expected:
    rules: Rules
    files: tuple[str, ...]
    tests: frozenset[str]


def derive(
    workspace: Path,
    revision: str,
    *,
    roots: Sequence[str],
    root: str = "",
    only: Callable[[str], bool] | None = None,
) -> Expected:
    """The expected test identities at ``revision``, relative to ``root``.

    ``roots`` are the repository's declared test roots (repository globs);
    without them nothing can be expected. ``only`` keeps the files the
    selected scope names; it never adds one.
    """

    if not roots:
        raise DerivationError("no declared test roots")
    tree = Tree.at(workspace, revision)
    rules = read_rules(tree, root, tuple(roots))
    files = [
        path for path in discover_files(tree, rules, root) if only is None or only(path)
    ]
    reader = _Rooted(tree, root)
    tests: set[str] = set()
    for path in files:
        tests.update(tests_in(reader.read(path), path, rules))
    return Expected(rules, tuple(files), frozenset(tests))


#: CI-RECEIPT-INTEGRITY: runners with no Python test graph (``test_runner`` in
#: Core's .l9/pr-classes.json). Their tests are often generated at run time
#: (``.each``, loops, template names) and their source is not Python, so the
#: expected set is file-grained: every test file under the declared roots, and
#: a file counts as collected when any test from it ran. The roots name the
#: runner's own file patterns (``tests/**/*.test.ts``).
FILE_RUNNERS = ("node-test", "vitest")


def derive_files(
    workspace: Path,
    revision: str,
    *,
    roots: Sequence[str],
    root: str = "",
    only: Callable[[str], bool] | None = None,
) -> Expected:
    """The expected test files at ``revision`` for a file-grained runner,
    relative to ``root``: each tree file under a declared root, outside the
    default ``norecursedirs`` (``node_modules``, ``dist`` ...) below the roots'
    literal prefix. The identity of a file's tests is its path."""

    if not roots:
        raise DerivationError("no declared test roots")
    tree = Tree.at(workspace, revision)
    rules = Rules(roots=tuple(roots))
    prefix = f"{root.strip('/')}/" if root.strip("/") else ""
    files = []
    for name in tree.files:
        if not name.startswith(prefix) or not in_roots(name, rules.roots):
            continue
        path = name[len(prefix) :]
        named = _named_parts(name, rules.roots) - len(PurePosixPath(prefix).parts)
        if any(
            fnmatch.fnmatchcase(part, pattern)
            for part in PurePosixPath(path).parent.parts[max(named, 0) :]
            for pattern in DEFAULT_NORECURSE
        ):
            continue
        if only is None or only(path):
            files.append(path)
    files.sort()
    return Expected(rules, tuple(files), frozenset(files))


def identity(nodeid: str) -> str:
    """The test a collected node id names: its xdist group suffix and its
    parametrization dropped (CCVC L4: an ``@group`` id counted as missing)."""

    head, sep, tail = nodeid.rpartition("::")
    grouped = XDIST_GROUP.match(tail)
    if sep and grouped:
        nodeid = f"{head}{sep}{grouped.group('test')}"
    return PARAMETRIZED.sub("", nodeid)

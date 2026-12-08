"""Expected pytest test identities, derived from a git tree (CORE-RECEIPT, #447).

The Analyze receipt (``tools/analyze_receipt.py``) proves collection
completeness against this set, not against what the run reported: a run that
collects only some tests can make every count it reports look clean, so the
set of tests that should exist has to come from somewhere the run cannot
narrow. This module reads it from the source tree at the tested revision
(``git ls-tree`` / ``git cat-file`` on that commit, never the working tree), by
pytest's own collection conventions:

* test files: ``python_files`` (default ``test_*.py`` and ``*_test.py``) under
  ``testpaths`` when configured, else the whole tree, outside
  ``norecursedirs`` (pytest's default list when unset);
* tests: module-level functions matching ``python_functions`` (default prefix
  ``test``); in classes matching ``python_classes`` (default prefix ``Test``)
  that define no ``__init__``, their matching methods and nested matching
  classes; in ``unittest.TestCase`` subclasses, whatever their name, the
  methods whose name starts with ``test``;
* never: a fixture (a function decorated ``fixture``/``pytest.fixture``), or
  anything ``__test__ = False`` turns off (a module, a class or a function).

The configuration is read from the same tree: ``pytest.ini``, then
``pyproject.toml`` ``[tool.pytest.ini_options]``, ``tox.ini`` ``[pytest]`` and
``setup.cfg`` ``[tool:pytest]``, the first that exists in pytest's order. Only
the options above are honoured. ``addopts`` (``-k``, ``-m``, ``--ignore``,
``--deselect``) and ``conftest.py`` ``collect_ignore`` narrow a run; they never
narrow what is expected, so a test they exclude shows up as missing.

Identities are ``path::Class::name`` with the path relative to the tree root;
a parametrized item ``name[id]`` is the test ``name``. Anything this module
cannot read raises :class:`DerivationError`; the receipt records that as
completeness ``unknown``, never as complete.

Stdlib only; Python 3.11 or later (``tomllib``).
"""

from __future__ import annotations

import ast
import configparser
import fnmatch
import re
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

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
CONFIG_FILES = ("pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")
INI_SECTIONS = {"pytest.ini": "pytest", "tox.ini": "pytest", "setup.cfg": "tool:pytest"}
GIT_TIMEOUT_SECONDS = 60
PARAMETRIZED = re.compile(r"\[.*\]$", re.DOTALL)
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
    testpaths: tuple[str, ...] = ()
    norecursedirs: tuple[str, ...] = DEFAULT_NORECURSE

    def as_dict(self) -> dict[str, object]:
        return {
            "config": self.config,
            "python_files": list(self.python_files),
            "python_classes": list(self.python_classes),
            "python_functions": list(self.python_functions),
            "testpaths": list(self.testpaths),
            "norecursedirs": list(self.norecursedirs),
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
        return {} if name == "pytest.ini" else None
    return dict(parser.items(section))


def read_rules(tree: Tree, root: str = "") -> Rules:
    """The conventions in force at ``root``: the first config file pytest uses."""

    present = set(tree.files)
    for name in CONFIG_FILES:
        path = str(PurePosixPath(root, name)) if root else name
        if path not in present:
            continue
        options = _ini_options(_Rooted(tree, root), name)
        if options is None:
            continue
        return Rules(
            config=path,
            python_files=_words(options.get("python_files", list(DEFAULT_FILES))),
            python_classes=_words(options.get("python_classes", list(DEFAULT_CLASSES))),
            python_functions=_words(
                options.get("python_functions", list(DEFAULT_FUNCTIONS))
            ),
            testpaths=_words(options.get("testpaths", [])),
            norecursedirs=_words(options.get("norecursedirs", list(DEFAULT_NORECURSE))),
        )
    return Rules()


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


def _under(path: str, anchors: Sequence[str]) -> bool:
    for anchor in anchors:
        clean = anchor.strip("/")
        if clean in ("", "."):
            return True
        if GLOB.search(clean):
            parts = PurePosixPath(path).parts
            for size in range(1, len(parts) + 1):
                if fnmatch.fnmatchcase("/".join(parts[:size]), clean):
                    return True
        elif path == clean or path.startswith(clean + "/"):
            return True
    return False


def discover_files(tree: Tree, rules: Rules, root: str = "") -> list[str]:
    """The tree's test files under ``rules``, as paths relative to ``root``."""

    found = []
    prefix = f"{root.strip('/')}/" if root.strip("/") else ""
    for name in tree.files:
        if not name.startswith(prefix) or not name.endswith(".py"):
            continue
        path = name[len(prefix) :]
        pure = PurePosixPath(path)
        if not any(fnmatch.fnmatchcase(pure.name, glob) for glob in rules.python_files):
            continue
        if rules.testpaths and not _under(path, rules.testpaths):
            continue
        if any(
            fnmatch.fnmatchcase(part, pattern)
            for part in pure.parent.parts
            for pattern in rules.norecursedirs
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
    root: str = "",
    only: Callable[[str], bool] | None = None,
) -> Expected:
    """The expected test identities at ``revision``, relative to ``root``.

    ``only`` keeps the files the selected scope names; it never adds one.
    """

    tree = Tree.at(workspace, revision)
    rules = read_rules(tree, root)
    files = [
        path for path in discover_files(tree, rules, root) if only is None or only(path)
    ]
    reader = _Rooted(tree, root)
    tests: set[str] = set()
    for path in files:
        tests.update(tests_in(reader.read(path), path, rules))
    return Expected(rules, tuple(files), frozenset(tests))


def identity(nodeid: str) -> str:
    """The test a collected node id names: its parametrization dropped."""

    return PARAMETRIZED.sub("", nodeid)

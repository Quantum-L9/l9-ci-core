"""Core-owned consumer files: one stamp, one byte-identity proof.

A *Core-owned* consumer file is one a repository never edits. Core renders it
from data in this Core revision and the repository carries the bytes
unchanged:

========================  ==========================================  ==============
consumer path             Core source                                 profiles
========================  ==========================================  ==============
.l9/repo-workflow.json    the exact Repository Execution V2 contract  all
Makefile                  ``tools/l9_repo/facades/<facade>.mk``       all
.gitleaks.toml            ``presets/security/.gitleaks.toml``         all
requirements-ci.txt       rendered from ``toolchain-lock.json``       python
.python-version           rendered from ``toolchain-lock.json``       python
.pre-commit-config.yaml   rendered from ``toolchain-lock.json``       python
uv.toml                   rendered from ``toolchain-lock.json``       python
ruff.toml                 ``presets/python-tooling/ruff.toml``                python
mypy.ini                  ``presets/python-tooling/mypy.ini``                 python
pytest.ini                ``presets/python-tooling/pytest.ini``               python
biome.json                ``presets/typescript/biome.json``           typescript
.biomeignore              ``presets/typescript/.biomeignore``         typescript
.editorconfig             ``presets/typescript/.editorconfig``        typescript
========================  ==========================================  ==============

``python+typescript`` is the union.

Deliberately not stamped (decision record: ``AGENTS.md`` §25):

* no Semgrep configuration: the rulesets are ``l9-ci-sdk``'s and their
  blocking/advisory policy is Core's ``resolve-governance`` data, both run
  centrally by ``org-ci.yml``. A consumer-side Semgrep file would be a second
  source for the same semantics;
* no Pyright configuration: strict mypy is the single organization CI type
  gate, and Pyright is a gate nowhere (``AGENTS.md`` §26);
* no ESLint, Prettier, tsconfig or vitest configuration, and no Node pin:
  Core runs none of them, so none is locked (``AGENTS.md`` §26).

``.pre-commit-config.yaml`` uses only ``repo: local`` hooks with
``language: unsupported`` (pre-commit 4.4.0's name for ``system``): each hook
runs the tool ``requirements-ci.txt`` installed from the same lock, so a hook
can never carry a second version pin that drifts from the lock. Its formatting
hooks honour the repository's own ``.l9/format-exclude.json`` (l9-ci-core#442;
``declared_format_exclude``), read and never written here; nothing else
rendered here depends on it.

Product-owned files (``Repo.mk``,
``pyproject.toml``, ``package.json``, source) are never written: the file set
above is closed, and nothing outside it is opened for writing.

``stamp`` writes the profile's files and the stamp record
``.l9/core-stamp.json`` (``l9.core-stamp/v1``), which names the Core revision
the bytes came from and the sha256 of every stamped file. ``verify_stamp``
re-renders each file from *this* Core checkout and reports every file whose
bytes differ, are missing, or disagree with the record. Whether a finding
blocks is the caller's decision; the CLI ``validate`` and the organization
admission bridge both fail on any finding (``AGENTS.md`` §25).

A record may instead declare some of its profile's tool configuration as
*inherited* (``l9.core-stamp/v2``, ``AGENTS.md`` §32): the repository does not
carry those bytes, Core resolves them at runtime from the evaluating revision
with a content digest (``tools/l9_repo/inherited_config.py``), and a change to
a Core preset is therefore not drift in that repository. A local copy of an
inherited file that differs from Core's bytes is a consumer override and is a
finding. The contract, the facade and the files the central Biome check reads
are never inheritable. Converting a carried file to inherited removes the
Core-owned copy; nothing else is ever deleted.

Everything here is standard library only, because the admission bridge
imports it from a pinned Core checkout with no third-party packages.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from collections.abc import Iterable, Mapping
from typing import Any, NoReturn

from .contract import (
    CONTRACT_PATH,
    FACADE_TEMPLATES,
    MAKEFILE_PATH,
    PR_TEST_BUDGET_CEILING_SECONDS,
    REPO_MK_PATH,
    TEST_BUDGET_KEY,
    V2_SCHEMA_NAME,
    ContractError,
    facade_phases,
    render_facade,
    valid_test_budget,
    validate_repo_mk_text,
)

CORE_ROOT = pathlib.Path(__file__).resolve().parents[2]
CORE_REPOSITORY = "Quantum-L9/l9-ci-core"
STAMP_RECORD_PATH = pathlib.Path(".l9/core-stamp.json")
STAMP_SCHEMA = "l9.core-stamp/v1"
# v1 plus ``inherited``: profile paths the repository does not carry.
STAMP_SCHEMA_V2 = "l9.core-stamp/v2"
STAMP_SCHEMAS: tuple[str, ...] = (STAMP_SCHEMA, STAMP_SCHEMA_V2)

# A repository-owned declaration of paths the *formatting* hooks of the stamped
# ``.pre-commit-config.yaml`` must not rewrite: byte-exact archives such as raw
# logs (l9-ci-core#442). Core reads it and never writes it. It reaches only the
# ``ruff-check`` (``--fix``) and ``ruff-format`` hooks; ``mypy``, ``ruff.toml``,
# ``.gitleaks.toml`` and every centrally run gate (gitleaks, Semgrep, CodeQL,
# the Ruff lint gate) never see it. Each entry is a pre-commit ``exclude``
# pattern: a Python regular expression ``re.search``-ed against a
# repository-relative path. A malformed declaration fails closed, everywhere.
# Documentation is never generic code-quality scope (Quantum-L9/.github
# ADR-0021; AGENTS.md §67). The stamped pre-commit file excludes it for every
# hook, beside the presets' own root-anchored exclusions; this is a Core
# constant, not a repository declaration, so no consumer narrows or widens it.
DOCUMENTATION_EXCLUDE = "^docs/"

FORMAT_EXCLUDE_PATH = pathlib.Path(".l9/format-exclude.json")
FORMAT_EXCLUDE_SCHEMA = "l9.format-exclude/v1"
FORMAT_EXCLUDE_HOOKS: tuple[str, ...] = ("ruff-check", "ruff-format")
FORMAT_EXCLUDE_MAX_PATTERNS = 32
FORMAT_EXCLUDE_MAX_LENGTH = 200
_FORMAT_EXCLUDE_KEYS = frozenset({"schema", "exclude"})
_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
#: Repository-relative paths of every common shape: root and nested, hidden,
#: upper- and lower-case, digit- and underscore-led, with and without an
#: extension. A pattern (or the combined alternation) that matches all of them
#: excludes every path in practice (``.+``, ``^.``, ``[^@]``), so it would
#: switch formatting off wholesale exactly as one matching the empty string.
_FORMAT_EXCLUDE_PROBES: tuple[str, ...] = (
    "a.py",
    "Z.pyi",
    "0_migration.py",
    "_private.py",
    "Makefile",
    "README.md",
    ".hidden/x.py",
    ".github/workflows/ci.yml",
    "src/pkg/__init__.py",
    "src/pkg/module.py",
    "tests/test_module.py",
    "stubs/pkg/types.pyi",
    "bin/tool",
    "docs/guide/index.md",
)
#: The facade a repository is stamped with when it declares none. A
#: repository that declares another released facade (make-v2) keeps it: the
#: contract and Makefile are rendered for the facade it declares.
STAMP_FACADE = "make-v1"

PRESETS_DIR = CORE_ROOT / "presets"
TOOLCHAIN_LOCK = (
    CORE_ROOT / ".github" / "actions" / "install-consumer-ci" / "toolchain-lock.json"
)
# The pip-installable consumer tools, in the order of the canonical
# install-consumer-ci/requirements-consumer-ci.txt (test-bound to it).
REQUIREMENTS_TOOLS: tuple[str, ...] = (
    "pip",
    "pre-commit",
    "ruff",
    "mypy",
    "pytest",
    "pytest-xdist",
    "uv",
)

PROFILE_PYTHON = "python"
PROFILE_TYPESCRIPT = "typescript"
PROFILE_BOTH = "python+typescript"
PROFILES: tuple[str, ...] = (PROFILE_PYTHON, PROFILE_TYPESCRIPT, PROFILE_BOTH)

GITLEAKS_CONFIG_PATH = ".gitleaks.toml"
_COMMON: tuple[str, ...] = (
    CONTRACT_PATH.as_posix(),
    MAKEFILE_PATH.as_posix(),
    GITLEAKS_CONFIG_PATH,
)
PYTHON_VERSION_PATH = ".python-version"
PRE_COMMIT_PATH = ".pre-commit-config.yaml"
UV_CONFIG_PATH = "uv.toml"
_PYTHON: tuple[str, ...] = (
    "requirements-ci.txt",
    PYTHON_VERSION_PATH,
    PRE_COMMIT_PATH,
    UV_CONFIG_PATH,
    "ruff.toml",
    "mypy.ini",
    "pytest.ini",
)
_TYPESCRIPT: tuple[str, ...] = ("biome.json", ".biomeignore", ".editorconfig")
PROFILE_FILES: Mapping[str, tuple[str, ...]] = {
    PROFILE_PYTHON: _COMMON + _PYTHON,
    PROFILE_TYPESCRIPT: _COMMON + _TYPESCRIPT,
    PROFILE_BOTH: _COMMON + _PYTHON + _TYPESCRIPT,
}
_PRESET_SOURCES: Mapping[str, pathlib.Path] = {
    GITLEAKS_CONFIG_PATH: PRESETS_DIR / "security" / ".gitleaks.toml",
    "ruff.toml": PRESETS_DIR / "python-tooling" / "ruff.toml",
    "mypy.ini": PRESETS_DIR / "python-tooling" / "mypy.ini",
    "pytest.ini": PRESETS_DIR / "python-tooling" / "pytest.ini",
    "biome.json": PRESETS_DIR / "typescript" / "biome.json",
    ".biomeignore": PRESETS_DIR / "typescript" / ".biomeignore",
    ".editorconfig": PRESETS_DIR / "typescript" / ".editorconfig",
}
# The repository-execution contract and its facade are what make a repository
# verifiable at all, so the repository always carries them.
ADMISSION_FILES: frozenset[str] = frozenset(
    {CONTRACT_PATH.as_posix(), MAKEFILE_PATH.as_posix()}
)
# org-ci.yml's blocking Biome check reads these from the checkout before the
# admission bridge runs, and treats a repository without ``biome.json`` as not
# applicable (``biome.json`` sets ``useEditorconfig``). Inheriting them would
# silently switch off the only JS/TS gate, so they stay carried until that
# check resolves its configuration from Core itself.
CENTRALLY_READ_FILES: frozenset[str] = frozenset(
    {"biome.json", ".biomeignore", ".editorconfig"}
)
# Every other Core-owned file is tool configuration and may be inherited.
NEVER_INHERITED: frozenset[str] = ADMISSION_FILES | CENTRALLY_READ_FILES

_RECORD_KEYS = frozenset({"schema", "core", "profile", "files"})
_RECORD_KEYS_V2 = _RECORD_KEYS | {"inherited"}
_CORE_KEYS = frozenset({"repository", "revision"})
_REVISION = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_VERSION = re.compile(r"^[0-9]+(?:\.[0-9]+)+$")


def _fail(message: str) -> NoReturn:
    raise ContractError(message)


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def declared_facade(root: pathlib.Path) -> str:
    """The released facade the repository's contract names, else the default.

    Only a facade Core has released is honoured; anything unreadable or
    unknown renders the default, and contract validation reports the error.
    """

    path = root / CONTRACT_PATH
    if path.is_symlink() or not path.is_file():
        return STAMP_FACADE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return STAMP_FACADE
    facade = data.get("facade") if isinstance(data, dict) else None
    if (
        isinstance(data, dict)
        and data.get("schema") == V2_SCHEMA_NAME
        and isinstance(facade, str)
        and facade in FACADE_TEMPLATES
    ):
        return facade
    return STAMP_FACADE


def declared_budget(root: pathlib.Path, *, strict: bool = False) -> int | None:
    """The valid ``pr_test_budget_seconds`` the repository's contract declares.

    The budget is the repository's declaration inside a Core-owned file, so
    every writer of that file carries it over. Only an admissible value is
    rendered. With ``strict`` (every writer) an invalid declared value raises
    ``ContractError`` naming it, before anything is written: a writer never
    erases a declaration it cannot carry. Without it (the stamp check) an
    invalid value renders no budget, so the file is reported as drift, and
    contract validation names the value.
    """

    path = root / CONTRACT_PATH
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("schema") != V2_SCHEMA_NAME:
        return None
    if TEST_BUDGET_KEY not in data:
        return None
    value = data[TEST_BUDGET_KEY]
    if valid_test_budget(value):
        assert isinstance(value, int)
        return value
    if strict:
        _fail(
            f"{CONTRACT_PATH}: {TEST_BUDGET_KEY} must be an integer from 1 to "
            f"{PR_TEST_BUDGET_CEILING_SECONDS}; got {json.dumps(value)}; "
            "fix the declaration, nothing was written"
        )
    return None


def validate_format_exclude(data: object) -> tuple[str, ...]:
    """The patterns of a ``l9.format-exclude/v1`` document, or ``ContractError``.

    Exactly ``schema`` and ``exclude``; ``exclude`` is a non-empty list of at
    most ``FORMAT_EXCLUDE_MAX_PATTERNS`` distinct strings, each at most
    ``FORMAT_EXCLUDE_MAX_LENGTH`` characters, free of control characters, a
    valid Python regular expression, and unable to match the empty string or
    every one of ``_FORMAT_EXCLUDE_PROBES`` (a pattern that matches every path
    would switch formatting off wholesale); the combined alternation must not
    match every probe either.
    """

    where = FORMAT_EXCLUDE_PATH.as_posix()
    if not isinstance(data, dict) or not all(isinstance(key, str) for key in data):
        _fail(f"{where}: must be a JSON object")
    unknown = sorted(set(data) - _FORMAT_EXCLUDE_KEYS)
    if unknown:
        _fail(f"{where}: unsupported keys: {', '.join(unknown)}")
    if data.get("schema") != FORMAT_EXCLUDE_SCHEMA:
        _fail(f"{where}: schema must be {FORMAT_EXCLUDE_SCHEMA!r}")
    patterns = data.get("exclude")
    if not isinstance(patterns, list) or not patterns:
        _fail(f"{where}: exclude must be a non-empty list of patterns")
    if len(patterns) > FORMAT_EXCLUDE_MAX_PATTERNS:
        _fail(
            f"{where}: exclude holds {len(patterns)} patterns; at most "
            f"{FORMAT_EXCLUDE_MAX_PATTERNS} are allowed"
        )
    for index, pattern in enumerate(patterns):
        name = f"{where}: exclude[{index}]"
        if not isinstance(pattern, str) or not pattern:
            _fail(f"{name} must be a non-empty string; got {json.dumps(pattern)}")
        if len(pattern) > FORMAT_EXCLUDE_MAX_LENGTH:
            _fail(f"{name} is longer than {FORMAT_EXCLUDE_MAX_LENGTH} characters")
        if _CONTROL_CHARACTER.search(pattern):
            _fail(f"{name} contains a control character")
        try:
            compiled = re.compile(pattern)
        except re.error as error:
            _fail(f"{name} is not a valid regular expression ({error}): {pattern!r}")
        if compiled.search(""):
            _fail(f"{name} matches the empty string, so it would exclude every path")
        if all(compiled.search(probe) for probe in _FORMAT_EXCLUDE_PROBES):
            _fail(f"{name} matches every path, so it would exclude every path")
    if len(set(patterns)) != len(patterns):
        _fail(f"{where}: exclude names a pattern more than once")
    # The hooks receive the alternation, so it must compile as a whole too: a
    # pattern can be valid alone and not inside it (a global inline flag such
    # as ``(?i)`` is only accepted at the start of an expression).
    try:
        combined = re.compile(_format_exclude_regex(patterns))
    except re.error as error:
        _fail(f"{where}: the patterns do not combine into one expression ({error})")
    if all(combined.search(probe) for probe in _FORMAT_EXCLUDE_PROBES):
        _fail(f"{where}: the patterns together match every path")
    return tuple(patterns)


def declared_format_exclude(root: pathlib.Path) -> tuple[str, ...]:
    """The repository's validated format-exclude patterns; ``()`` when absent.

    A present declaration that is unreadable or malformed raises
    ``ContractError`` naming the problem, for every caller (stamp, validate,
    inherited resolution): nothing is rendered from a declaration that cannot
    be proven well formed.
    """

    path = root / FORMAT_EXCLUDE_PATH
    if path.is_symlink():
        _fail(f"{FORMAT_EXCLUDE_PATH}: must not be a symlink")
    if not path.exists():
        return ()
    if not path.is_file():
        _fail(f"{FORMAT_EXCLUDE_PATH}: must be a file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        _fail(f"{FORMAT_EXCLUDE_PATH}: unreadable JSON: {error}")
    return validate_format_exclude(data)


def _format_exclude_regex(patterns: Iterable[str]) -> str:
    """One pre-commit ``exclude`` regex: the alternation of the patterns."""

    return "|".join(f"(?:{pattern})" for pattern in patterns)


def render_contract(facade: str = STAMP_FACADE, budget: int | None = None) -> bytes:
    """The exact V2 contract, in its canonical byte form.

    Three fields, plus ``pr_test_budget_seconds`` last when a budget is
    declared. Without one the bytes are exactly the three-field contract.
    """

    document: dict[str, object] = {
        "schema": V2_SCHEMA_NAME,
        "facade": facade,
        "required_phases": list(facade_phases(facade)),
    }
    if budget is not None:
        if not valid_test_budget(budget):
            _fail(f"invalid {TEST_BUDGET_KEY}: {json.dumps(budget)}")
        document[TEST_BUDGET_KEY] = budget
    return (json.dumps(document, indent=2) + "\n").encode("utf-8")


def _load_lock() -> dict[str, Any]:
    try:
        lock = json.loads(TOOLCHAIN_LOCK.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        _fail(f"unreadable Core toolchain lock {TOOLCHAIN_LOCK}: {error}")
    if not isinstance(lock, dict):
        _fail("Core toolchain lock must be a JSON object")
    return lock


def _lock_version(lock: Mapping[str, Any], tool: str) -> str:
    version = lock.get(tool)
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        _fail(f"Core toolchain lock has no exact version for {tool!r}")
    return version


def render_python_version() -> bytes:
    """``.python-version``: the exact interpreter Core's lock selects."""

    return (_lock_version(_load_lock(), "python") + "\n").encode("utf-8")


def render_pre_commit(exclude: Iterable[str] = ()) -> bytes:
    """``.pre-commit-config.yaml`` bound to Core's toolchain lock.

    Every hook is ``repo: local`` and runs the lock-pinned tool that
    ``requirements-ci.txt`` installs (``python -m <tool>``); the only version
    the file names is ``minimum_pre_commit_version``, taken from the lock.

    ``exclude`` is the repository's declared format-exclude patterns
    (``.l9/format-exclude.json``). They become one ``exclude:`` line on each
    formatting hook (``FORMAT_EXCLUDE_HOOKS``) and nowhere else. Without a
    declaration the bytes are exactly those of a repository that never heard
    of it.
    """

    lock = _load_lock()
    for tool in ("ruff", "mypy"):
        _lock_version(lock, tool)
    minimum = _lock_version(lock, "pre-commit")
    declared = list(exclude)
    patterns = (
        validate_format_exclude({"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": declared})
        if declared
        else ()
    )
    # A YAML single-quoted scalar: only ``'`` needs escaping (as ``''``), and
    # validation already refused control characters.
    exclude_line = (
        "        exclude: '"
        + _format_exclude_regex(patterns).replace("'", "''")
        + "'\n"
        if patterns
        else ""
    )
    text = f"""\
# Core-owned: rendered from l9-ci-core
# .github/actions/install-consumer-ci/toolchain-lock.json by
# `python3 -m tools.l9_repo --workspace <repo> stamp`. Do not edit; re-stamp
# from the Core revision org-ci.yml pins. Every hook runs the lock-pinned tool
# installed by `python -m pip install -r requirements-ci.txt`.
minimum_pre_commit_version: "{minimum}"
# docs/** is documentation, never code-quality scope (Quantum-L9/.github ADR-0021).
exclude: '{DOCUMENTATION_EXCLUDE}'
repos:
  - repo: local
    hooks:
      - id: ruff-check
        name: ruff check
        entry: python -m ruff check --fix
        language: unsupported
        types_or: [python, pyi]
{exclude_line}        require_serial: true
      - id: ruff-format
        name: ruff format
        entry: python -m ruff format
        language: unsupported
        types_or: [python, pyi]
{exclude_line}        require_serial: true
      - id: mypy
        name: mypy
        entry: python -m mypy
        language: unsupported
        types_or: [python, pyi]
        require_serial: true
"""
    return text.encode("utf-8")


def render_uv_config() -> bytes:
    """``uv.toml``: refuse any uv but the one Core's lock selects.

    ``required-version`` makes every uv command fail on a different uv
    version. A ``uv.toml`` takes precedence over ``[tool.uv]`` in
    ``pyproject.toml``, which uv then ignores: the product conforms
    (``AGENTS.md`` §26, no per-repository overlay).
    """

    version = _lock_version(_load_lock(), "uv")
    text = f"""\
# Core-owned: rendered from l9-ci-core
# .github/actions/install-consumer-ci/toolchain-lock.json by
# `python3 -m tools.l9_repo --workspace <repo> stamp`. Do not edit; re-stamp
# from the Core revision org-ci.yml pins. uv reads this file instead of
# [tool.uv] in pyproject.toml.
required-version = "=={version}"
"""
    return text.encode("utf-8")


def render_requirements() -> bytes:
    """``requirements-ci.txt`` pinned exactly to Core's toolchain lock."""

    lock = _load_lock()
    lines = [
        "# Core-owned: rendered from l9-ci-core",
        "# .github/actions/install-consumer-ci/toolchain-lock.json by",
        "# `python3 -m tools.l9_repo --workspace <repo> stamp`. Do not edit;",
        "# re-stamp from the Core revision org-ci.yml pins. Product dependencies",
        "# belong in pyproject.toml.",
    ]
    for tool in REQUIREMENTS_TOOLS:
        lines.append(f"{tool}=={_lock_version(lock, tool)}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def render_file(relative: str, facade: str = STAMP_FACADE) -> bytes:
    """The bytes this Core revision owns for one consumer path."""

    if relative == CONTRACT_PATH.as_posix():
        return render_contract(facade)
    if relative == MAKEFILE_PATH.as_posix():
        return render_facade(facade)
    if relative == "requirements-ci.txt":
        return render_requirements()
    if relative == PYTHON_VERSION_PATH:
        return render_python_version()
    if relative == PRE_COMMIT_PATH:
        return render_pre_commit()
    if relative == UV_CONFIG_PATH:
        return render_uv_config()
    source = _PRESET_SOURCES.get(relative)
    if source is None:
        _fail(f"not a Core-owned consumer file: {relative}")
    if source.is_symlink() or not source.is_file():
        _fail(f"missing Core preset source for {relative}: {source}")
    return source.read_bytes()


def render_declared(relative: str, exclude: Iterable[str] = ()) -> bytes:
    """``render_file`` for a repository's declarations.

    Declared format-exclude patterns shape only ``.pre-commit-config.yaml``.
    Without a declaration this is exactly ``render_file(relative)``.
    """

    patterns = tuple(exclude)
    if patterns and relative == PRE_COMMIT_PATH:
        return render_pre_commit(patterns)
    return render_file(relative)


def profile_files(profile: str) -> tuple[str, ...]:
    files = PROFILE_FILES.get(profile)
    if files is None:
        _fail(
            f"unsupported stamp profile {profile!r}; supported: {', '.join(PROFILES)}"
        )
    return files


def render_profile(
    profile: str,
    facade: str = STAMP_FACADE,
    budget: int | None = None,
    exclude: Iterable[str] = (),
) -> dict[str, bytes]:
    """Every Core-owned file of ``profile``. Only the contract and the
    ``Makefile`` depend on the facade, only the contract on a declared
    budget, and only ``.pre-commit-config.yaml`` on declared format-exclude
    patterns; every other path is facade-free."""

    patterns = tuple(exclude)

    facade_owned = {
        CONTRACT_PATH.as_posix(): render_contract(facade, budget),
        MAKEFILE_PATH.as_posix(): render_facade(facade),
    }
    return {
        relative: facade_owned[relative]
        if relative in facade_owned
        else render_declared(relative, patterns)
        for relative in profile_files(profile)
    }


def inheritable_files(profile: str) -> tuple[str, ...]:
    """The profile's tool configuration a repository may inherit, in order."""
    return tuple(
        relative
        for relative in profile_files(profile)
        if relative not in NEVER_INHERITED
    )


def normalize_inherit(profile: str, inherit: Iterable[str]) -> tuple[str, ...]:
    """Validate an inheritance request; ``all`` means every inheritable file."""
    requested = list(inherit)
    allowed = inheritable_files(profile)
    if requested == ["all"]:
        return allowed
    if len(requested) != len(set(requested)):
        _fail("an inherited path is named more than once")
    for relative in requested:
        if relative not in allowed:
            _fail(
                f"{relative} cannot be inherited for the {profile} profile; "
                f"inheritable: {', '.join(allowed)}"
            )
    return tuple(relative for relative in allowed if relative in requested)


def inherited_paths(record: Mapping[str, Any]) -> tuple[str, ...]:
    """The paths a validated record declares as inherited (none for v1)."""
    return tuple(record.get("inherited", ()))


def _destination(root: pathlib.Path, relative: str) -> pathlib.Path:
    path = root / relative
    for parent in [path, *path.parents]:
        if parent == root:
            break
        if parent.is_symlink():
            _fail(f"refusing to write through a symlink: {parent.relative_to(root)}")
    return path


def stamp(
    root: pathlib.Path,
    profile: str,
    core_revision: str,
    inherit: Iterable[str] = (),
    facade: str | None = None,
) -> list[str]:
    """Write every Core-owned file for ``profile`` plus the stamp record.

    Returns the paths whose bytes changed (the record included). Idempotent: a
    second call with the same profile and revision writes nothing.

    Paths named in ``inherit`` are recorded as inherited and are not written:
    the record is then ``l9.core-stamp/v2`` and names digests only for the
    files the repository carries. A copy already at an inherited path is
    removed when it is Core-owned (this revision's bytes, or the bytes the
    previous record stamped), because a tracked copy left behind would become
    an override at the next Core change. Any other content there is refused:
    it is not Core's to delete.
    """

    root = root.resolve()
    if not root.is_dir():
        _fail(f"workspace is not a directory: {root}")
    if not _REVISION.fullmatch(core_revision):
        _fail(
            f"Core revision must be a full 40-character commit SHA: {core_revision!r}"
        )
    inherited = normalize_inherit(profile, inherit)
    everything = render_profile(
        profile,
        facade or declared_facade(root),
        declared_budget(root, strict=True),
        declared_format_exclude(root),
    )
    rendered = {
        relative: data
        for relative, data in everything.items()
        if relative not in inherited
    }
    try:
        previous = load_stamp_record(root) or {}
    except ContractError:
        previous = {}
    stamped_before = previous.get("files", {})
    superseded: list[pathlib.Path] = []
    for relative in inherited:
        path = _destination(root, relative)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            _fail(f"refusing to convert a non-file to inherited: {relative}")
        if not path.is_file():
            continue
        local = path.read_bytes()
        if local != everything[relative] and _digest(local) != stamped_before.get(
            relative
        ):
            _fail(
                f"{relative}: cannot be converted to inherited, its content is "
                f"not Core-owned bytes (local {_digest(local)}); remove or "
                "reconcile it first"
            )
        superseded.append(path)
    record: dict[str, Any] = {
        "schema": STAMP_SCHEMA_V2 if inherited else STAMP_SCHEMA,
        "core": {"repository": CORE_REPOSITORY, "revision": core_revision},
        "profile": profile,
        "files": {
            relative: _digest(data) for relative, data in sorted(rendered.items())
        },
    }
    if inherited:
        record["inherited"] = sorted(inherited)
    outputs = {
        **rendered,
        STAMP_RECORD_PATH.as_posix(): (json.dumps(record, indent=2) + "\n").encode(),
    }
    changed: list[str] = []
    for relative, data in outputs.items():
        path = _destination(root, relative)
        if path.is_file() and path.read_bytes() == data:
            continue
        if path.exists() and not path.is_file():
            _fail(f"refusing to replace a non-file: {relative}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        changed.append(relative)
    for path in superseded:
        path.unlink()
        changed.append(path.relative_to(root).as_posix())
    return changed


def load_stamp_record(root: pathlib.Path) -> dict[str, Any] | None:
    """Return the validated stamp record, ``None`` when absent."""

    path = root / STAMP_RECORD_PATH
    if path.is_symlink():
        _fail(f"{STAMP_RECORD_PATH} must not be a symlink")
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        _fail(f"unreadable stamp record {STAMP_RECORD_PATH}: {error}")
    if not isinstance(data, dict) or data.get("schema") not in STAMP_SCHEMAS:
        _fail(f"stamp record schema must be one of: {', '.join(STAMP_SCHEMAS)}")
    # The key set is exact per schema, so a v1 record cannot smuggle in an
    # inheritance claim and a v2 record cannot omit one.
    keys = _RECORD_KEYS_V2 if data["schema"] == STAMP_SCHEMA_V2 else _RECORD_KEYS
    if set(data) != keys:
        _fail(
            f"{data['schema']} stamp record must be an object with exactly: "
            f"{', '.join(sorted(keys))}"
        )
    core = data["core"]
    if not isinstance(core, dict) or set(core) != _CORE_KEYS:
        _fail("stamp record core must carry exactly repository and revision")
    if core["repository"] != CORE_REPOSITORY:
        _fail(f"stamp record core.repository must be {CORE_REPOSITORY!r}")
    if not isinstance(core["revision"], str) or not _REVISION.fullmatch(
        core["revision"]
    ):
        _fail("stamp record core.revision must be a full 40-character commit SHA")
    expected = set(
        profile_files(data["profile"]) if isinstance(data["profile"], str) else ()
    )
    if not expected:
        _fail("stamp record profile must be a string")
    files = data["files"]
    # A record from an earlier Core revision may predate a file the profile
    # now owns: that is drift (re-stamp), reported per file by verify_stamp,
    # not a malformed record. A record naming a file the profile does not own,
    # or naming none, is malformed.
    if not isinstance(files, dict) or not files or not set(files) <= expected:
        _fail(f"stamp record files must name only {data['profile']} profile files")
    for relative, digest in files.items():
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            _fail(f"stamp record digest for {relative} must be sha256:<64 hex>")
    if data["schema"] == STAMP_SCHEMA_V2:
        inherited = data["inherited"]
        if (
            not isinstance(inherited, list)
            or not inherited
            or not all(isinstance(relative, str) for relative in inherited)
            or len(inherited) != len(set(inherited))
        ):
            _fail("stamp record inherited must be a non-empty list of unique paths")
        allowed = set(inheritable_files(data["profile"]))
        for relative in inherited:
            if relative not in allowed:
                _fail(
                    f"stamp record cannot inherit {relative}: not inheritable "
                    f"configuration of the {data['profile']} profile"
                )
            if relative in files:
                _fail(f"stamp record both carries and inherits {relative}")
    return data


def migrate_facade(root: pathlib.Path, facade: str) -> list[str]:
    """Move a repository onto another released facade: contract and Makefile.

    Both files are Core-owned, so changing the facade a repository declares is
    a Core operation, never a hand edit of a Core-owned file. The repository's
    own ``Repo.mk`` must already implement the target facade's leaves: the ABI
    is validated *before* anything is written, so a repository that has not yet
    added ``repo-test-fast`` is refused and keeps its current facade.

    Returns the paths whose bytes changed, contract first, ``Makefile`` second.
    Idempotent: a second call for the same facade writes nothing. When the
    repository carries a stamp record, the digests it holds for the migrated
    paths are refreshed (the record's revision, profile and every other file
    are left as stamped), because a stale digest would report the migration as
    a consumer edit at the next ``validate``.
    """

    root = root.resolve()
    if not root.is_dir():
        _fail(f"workspace is not a directory: {root}")
    # An unknown facade fails here, before anything is read or written.
    render_facade(facade)
    repo_mk = root / REPO_MK_PATH
    if repo_mk.is_symlink() or not repo_mk.is_file():
        _fail(f"missing repository implementation: {REPO_MK_PATH}")
    validate_repo_mk_text(repo_mk.read_text(encoding="utf-8", errors="replace"), facade)
    outputs = {
        CONTRACT_PATH.as_posix(): render_contract(
            facade, declared_budget(root, strict=True)
        ),
        MAKEFILE_PATH.as_posix(): render_facade(facade),
    }
    # The record is refreshed from the bytes this call is about to write, so it
    # joins the same pass as the two Core-owned files: one place decides what
    # changed, one place writes it, and a migration that changes nothing writes
    # nothing.
    record = _refreshed_record(
        root,
        {
            relative: data
            for relative, data in outputs.items()
            if _differs(root, relative, data)
        },
    )
    if record is not None:
        outputs[STAMP_RECORD_PATH.as_posix()] = record
    changed: list[str] = []
    for relative, data in outputs.items():
        path = _destination(root, relative)
        if path.exists() and not path.is_file():
            _fail(f"refusing to replace a non-file: {relative}")
        if path.is_file() and path.read_bytes() == data:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        changed.append(relative)
    return changed


def _differs(root: pathlib.Path, relative: str, data: bytes) -> bool:
    """Whether writing ``data`` would change ``relative``; a non-file is refused."""

    path = _destination(root, relative)
    if path.exists() and not path.is_file():
        _fail(f"refusing to replace a non-file: {relative}")
    return not path.is_file() or path.read_bytes() != data


def _refreshed_record(
    root: pathlib.Path, rendered: Mapping[str, bytes]
) -> bytes | None:
    """Keep a stamp record truthful about the paths a migration rewrites.

    Returns the record's new bytes, or ``None`` when the repository carries no
    record or every digest already matches — a migration that changes nothing
    must not rewrite the record either.
    """

    if not rendered:
        return None
    record = load_stamp_record(root)
    if record is None:
        return None
    files: dict[str, Any] = record["files"]
    changed = False
    for relative, data in rendered.items():
        digest = _digest(data)
        if relative in files and files[relative] != digest:
            files[relative] = digest
            changed = True
    if not changed:
        return None
    return (json.dumps(record, indent=2) + "\n").encode("utf-8")


def verify_stamp(root: pathlib.Path) -> tuple[dict[str, Any] | None, list[str]]:
    """Compare every stamped file with this Core checkout's rendering.

    Returns ``(record, findings)``. ``record`` is ``None`` when the consumer
    carries no stamp record (nothing to verify). A malformed record raises
    ``ContractError``. Each finding names one file and why it drifted; an empty
    list proves every Core-owned file is byte-identical to this Core revision.
    """

    record, modified, behind = classify_stamp(root)
    return record, modified + behind


def classify_stamp(
    root: pathlib.Path,
) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    """``verify_stamp``'s findings, split by what the repository did.

    Returns ``(record, modified, behind)``.

    ``modified`` is integrity: the repository changed or removed a Core-owned
    file it was stamped with (its bytes match neither this Core revision nor
    the digest the record holds), or carries a local copy overriding inherited
    configuration.

    ``behind`` is drift: the file still carries exactly the bytes it was
    stamped with and Core has moved on, Core added a file the record predates,
    or the record is stale about a file whose bytes are Core's.
    """

    root = root.resolve()
    record = load_stamp_record(root)
    if record is None:
        return None, [], []
    modified: list[str] = []
    behind: list[str] = []
    inherited = set(inherited_paths(record))
    rendered = render_profile(
        record["profile"],
        declared_facade(root),
        declared_budget(root),
        declared_format_exclude(root),
    )
    for relative, expected in rendered.items():
        path = root / relative
        if relative in inherited:
            finding = _inherited_finding(relative, path, expected)
            if finding:
                modified.append(finding)
            continue
        classified = _carried_finding(record, relative, path, expected)
        if classified:
            is_modified, finding = classified
            (modified if is_modified else behind).append(finding)
    return record, modified, behind


def _inherited_finding(
    relative: str, path: pathlib.Path, expected: bytes
) -> str | None:
    """Inherited: the repository does not carry the file, so its absence and any
    change to Core's bytes are both fine. A local copy is accepted only when it
    is exactly Core's bytes at this revision; anything else is a local change.
    """

    if path.is_symlink():
        return f"{relative}: inherited from Core but is a symlink"
    if path.exists() and not path.is_file():
        return f"{relative}: inherited from Core but is not a file"
    if path.is_file() and path.read_bytes() != expected:
        return (
            f"{relative}: local copy overrides configuration inherited "
            f"from Core (central {_digest(expected)}, local "
            f"{_digest(path.read_bytes())}); remove it, then "
            "`materialize` if a local copy is needed"
        )
    return None


def _carried_finding(
    record: Mapping[str, Any], relative: str, path: pathlib.Path, expected: bytes
) -> tuple[bool, str] | None:
    """``(modified, finding)`` for a carried Core-owned file, or ``None``."""

    recorded = record["files"].get(relative)
    if path.is_symlink() or not path.is_file():
        # Absent and never recorded: Core added it after the stamp. Recorded,
        # or present as something other than a file: removed or replaced.
        added_later = recorded is None and not path.is_symlink() and not path.exists()
        return not added_later, f"{relative}: missing (Core-owned; re-stamp)"
    actual = path.read_bytes()
    if actual != expected:
        # Still the stamped bytes: Core moved on. Anything else: edited.
        return recorded != _digest(actual), (
            f"{relative}: differs from Core-owned bytes at this Core revision "
            f"(stamped from {record['core']['revision']}; re-stamp, do not edit)"
        )
    if recorded is None:
        return False, (
            f"{relative}: Core-owned for the {record['profile']} profile but "
            "absent from the stamp record (stamped by an earlier Core; re-stamp)"
        )
    if recorded != _digest(actual):
        return False, f"{relative}: stamp record digest does not match the file"
    return None

#!/usr/bin/env python3
"""The generated-site class: a repository that holds only compiled website output.

Such a repository has no test suite, and none is invented for it (owner
decision 2026-12-30, ``docs/generated-site.md``). Its generator judged the site
before publishing it here. What can still go wrong here is an edit the
generator did not make, or a tree that no longer installs, checks or builds.

The claim is the generator's own manifest, ``.l9/generated-manifest.json``
(``website-bot.generated-manifest/v1``), in a repository that declares no
execution contract. Nothing takes the claim at its word: :func:`inspect` reads
the committed tree and admits the class only when all of these hold.

* Every manifest path is a committed regular file, and the digest over them is
  the manifest's ``sourceDigest``.
* No committed file outside the manifest can change the build.
* All code is generator output: web code at the root, in ``src/`` or in
  ``public/`` that carries the generator's ``L9_META`` line, and no other code.
* ``package.json`` is a private package that builds with ``astro build`` and is
  not a library, a command or a workspace.

A repository that also holds tests is not refused, it is not in the class:
it is judged like any other (``HAS_TESTS``).

Used by the pull-request expense judge and by ``run-repository-verification``.
Standard library only, and it runs no code of the repository it reads.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MANIFEST_PATH = ".l9/generated-manifest.json"
MANIFEST_SCHEMA = "website-bot.generated-manifest/v1"
CONTRACT_PATH = ".l9/repo-workflow.json"

#: No claim: no manifest of that schema, or a declared execution contract.
NOT_CLAIMED = "NOT_CLAIMED"
#: The claim stands on the committed tree.
VERIFIED = "GENERATED_SITE"
#: The repository holds tests or a test runner: it is judged as an ordinary one.
HAS_TESTS = "HAS_TESTS"
#: The manifest claims the class and the tree does not support it.
REFUSED = "GENERATED_SITE_REFUSED"

#: What Core runs for the class, in order. ``integrity`` is :func:`inspect`.
INTEGRITY_PHASE = "integrity"
COMMANDS: Mapping[str, tuple[str, ...]] = {
    "setup": ("npm", "ci", "--ignore-scripts"),
    "check": ("npm", "run", "check"),
    "build": ("npm", "run", "build"),
}
PHASES = (INTEGRITY_PHASE, *COMMANDS)
SCRIPTS = {"check": "astro check", "build": "astro build"}
#: The generator's line on every code file it writes, near the top.
GENERATED_MARK = b"L9_META: layer=generated_site"
_MARK_WINDOW = 512

QUALIFICATION_PATH = ".l9/site-qualification.json"
QUALIFICATION_SCHEMA = "l9.site-qualification/v1"
DIST = "dist"

_HEX64 = re.compile(r"[0-9a-f]{64}")
_PREFIXED = re.compile(r"sha256:[0-9a-f]{64}")
#: The receipt's exact fields, as ``.l9/site-qualification.schema.json`` states them.
QUALIFICATION_FIELDS: Mapping[str, re.Pattern[str]] = {
    "schema": re.compile(re.escape(QUALIFICATION_SCHEMA)),
    "source_digest": _HEX64,
    "dist_digest": _PREFIXED,
    "artifact_manifest_sha256": _HEX64,
    "compiler_version": re.compile(r"[A-Za-z0-9._+-]{1,64}"),
    "authority_revision": re.compile(r"[0-9a-f]{40}"),
    "node_version": re.compile(r"[0-9]+\.[0-9]+\.[0-9]+"),
}
_REGULAR = frozenset({"100644", "100755"})
_SUBMODULE = "160000"
_GIT_TIMEOUT_SECONDS = 120
_SHOWN = 8

# --- what an unlisted file may not be ------------------------------------------

_BUILD_DIRECTORIES = frozenset({"src", "public", "api", "node_modules", ".vercel"})
_BUILD_ROOT_FILES = (
    "vercel.*",
    "now.json",
    ".vercelignore",
    "middleware.*",
    "astro.config.*",
    "vite.config.*",
    "postcss.config.*",
    "tailwind.config.*",
    ".postcssrc*",
    "tsconfig*.json",
    "jsconfig*.json",
    "package.json",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "bun.lock",
    "bun.lockb",
    ".npmrc",
    ".yarnrc*",
    ".env*",
)
#: Ownership proofs a search engine or a certificate authority asks for. They
#: are served as they are and change no page.
_OWNERSHIP_PROOFS = (
    re.compile(r"public/google[0-9a-f]{16}\.html"),
    re.compile(r"public/[A-Za-z0-9-]{8,128}\.txt"),
    re.compile(r"public/\.well-known/[^/.]+(?:\.txt|\.json)?"),
)

# --- code and tests ------------------------------------------------------------

_WEB_CODE = frozenset(
    (".astro", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
    + (".vue", ".svelte")
)
_OTHER_CODE = frozenset(
    (".py", ".pyi", ".ipynb", ".sh", ".bash", ".rb", ".php", ".pl", ".go", ".rs")
    + (".java", ".kt", ".scala", ".swift", ".c", ".h", ".cc", ".cpp", ".cs")
    + (".lua", ".ex", ".exs", ".sql", ".mk", ".tf")
)
_CODE_NAMES = frozenset(
    ("makefile", "gnumakefile", "dockerfile", "pyproject.toml", "setup.cfg")
    + ("go.mod", "cargo.toml", "gemfile", "pom.xml", "build.gradle")
)
_TEST_DIRECTORIES = frozenset({"test", "tests", "e2e", "spec", "specs", "cypress"})
_TEST_FILE = re.compile(
    r"(?:\.(?:test|spec)\.[cm]?[jt]sx?|(?:^|/)test_[^/]*\.py|_test\.(?:py|go)"
    r"|(?:^|/)conftest\.py)$"
)
_RUNNER_CONFIG = re.compile(
    r"(?:vitest|jest|playwright|cypress|karma|ava|wdio)\.(?:config|conf|workspace)\..+"
    r"|\.mocharc.*|pytest\.ini|tox\.ini"
)
_RUNNERS = frozenset(
    ("vitest", "jest", "mocha", "ava", "tap", "jasmine", "karma", "cypress", "uvu")
    + ("playwright", "@playwright/test", "@web/test-runner", "webdriverio")
)


class SiteError(ValueError):
    """The committed tree or the manifest cannot be read."""


@dataclass(frozen=True)
class Outcome:
    state: str
    reasons: tuple[str, ...] = ()
    files: int = 0
    source_digest: str = ""


@dataclass(frozen=True)
class _Entry:
    mode: str
    blob: str


def record(path: str, data: bytes) -> bytes:
    """One file of a tree digest: path, NUL, sha256 hex, NUL, size, LF."""

    return b"%s\0%s\0%d\n" % (
        path.encode("utf-8", "surrogateescape"),
        hashlib.sha256(data).hexdigest().encode("ascii"),
        len(data),
    )


def tree_digest(files: Mapping[str, bytes]) -> str:
    """The generator's digest of ``files``: the records of the paths in UTF-16
    code-unit order (JavaScript's ``<``), hashed together."""

    digest = hashlib.sha256()
    for path in sorted(
        files, key=lambda name: name.encode("utf-16-be", "surrogatepass")
    ):
        digest.update(record(path, files[path]))
    return digest.hexdigest()


def _git(root: Path, args: Sequence[str], stdin: bytes = b"") -> bytes:
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), *args],
            input=stdin,
            capture_output=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise SiteError(f"git cannot read the repository: {error}") from error
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise SiteError(f"git {args[0]} failed: {detail}")
    return completed.stdout


def _tree(root: Path) -> dict[str, _Entry]:
    """Every committed path of HEAD. The commit, not the checkout: no line-ending
    conversion and no untracked file takes part."""

    entries: dict[str, _Entry] = {}
    for row in _git(root, ["ls-tree", "-r", "-z", "--full-tree", "HEAD"]).split(b"\0"):
        if not row:
            continue
        head, _, name = row.partition(b"\t")
        mode, _kind, blob = head.decode("ascii").split(" ")
        entries[name.decode("utf-8", "surrogateescape")] = _Entry(mode, blob)
    return entries


def _blobs(
    root: Path, tree: Mapping[str, _Entry], paths: Iterable[str]
) -> dict[str, bytes]:
    names = list(paths)
    if not names:
        return {}
    stdin = "".join(f"{tree[name].blob}\n" for name in names).encode("ascii")
    output = _git(root, ["cat-file", "--batch"], stdin)
    found: dict[str, bytes] = {}
    position = 0
    for name in names:
        end = output.index(b"\n", position)
        header = output[position:end].split(b" ")
        if len(header) != 3:
            raise SiteError(f"git holds no object for {name}")
        size = int(header[2])
        found[name] = output[end + 1 : end + 1 + size]
        position = end + 1 + size + 1
    return found


def _manifest(root: Path) -> dict[str, Any] | None:
    """The manifest document, or ``None`` when it does not claim the class."""

    path = root / MANIFEST_PATH
    if path.is_symlink():
        raise SiteError(f"{MANIFEST_PATH} is a symbolic link")
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SiteError(f"{MANIFEST_PATH} is unreadable: {error}") from error
    if not isinstance(data, dict) or data.get("schema") != MANIFEST_SCHEMA:
        return None
    return data


def _manifest_paths(data: Mapping[str, Any]) -> list[str]:
    paths = data.get("paths")
    if (
        not isinstance(paths, list)
        or not paths
        or not all(isinstance(path, str) for path in paths)
    ):
        raise SiteError(f"{MANIFEST_PATH} paths must be a non-empty list of strings")
    if len(set(paths)) != len(paths):
        raise SiteError(f"{MANIFEST_PATH} names a path twice")
    for path in paths:
        if (
            path in ("", ".", "..")
            or path.startswith(("/", "../"))
            or posixpath.normpath(path) != path
            or "\\" in path
        ):
            raise SiteError(f"{MANIFEST_PATH} path is not repository-relative: {path}")
    return list(paths)


def claims(root: Path) -> bool:
    """Whether the repository claims the class: the generator's manifest and no
    execution contract. A repository with a contract is held to its contract."""

    contract = root / CONTRACT_PATH
    if contract.exists() or contract.is_symlink():
        return False
    try:
        return _manifest(root) is not None
    except SiteError:
        # The file is there and cannot be read: a claim, and one to refuse.
        return True


def _named(what: str, paths: Iterable[str]) -> list[str]:
    names = sorted(paths)
    if not names:
        return []
    more = f" and {len(names) - _SHOWN} more" if len(names) > _SHOWN else ""
    return [f"{what}: {', '.join(names[:_SHOWN])}{more}"]


def _documentation(path: str) -> bool:
    return path.startswith("docs/")


def _build_affecting(path: str) -> bool:
    if path.split("/", 1)[0] in _BUILD_DIRECTORIES:
        return not any(proof.fullmatch(path) for proof in _OWNERSHIP_PROOFS)
    if "/" in path or path == ".env.example":
        return False
    return any(fnmatch.fnmatchcase(path.lower(), name) for name in _BUILD_ROOT_FILES)


def _web_code(path: str) -> bool:
    return posixpath.splitext(path)[1].lower() in _WEB_CODE


def _other_code(path: str) -> bool:
    name = posixpath.basename(path).lower()
    return name in _CODE_NAMES or posixpath.splitext(name)[1] in _OTHER_CODE


def _site_source(path: str) -> bool:
    return "/" not in path or path.split("/", 1)[0] in ("src", "public")


def _package(root: Path, tree: Mapping[str, _Entry]) -> dict[str, Any]:
    if "package.json" not in tree:
        raise SiteError("package.json is absent")
    try:
        data = json.loads(_blobs(root, tree, ["package.json"])["package.json"])
    except ValueError as error:
        raise SiteError(f"package.json is unreadable: {error}") from error
    if not isinstance(data, dict):
        raise SiteError("package.json is not an object")
    return data


def _table(package: Mapping[str, Any], name: str) -> dict[str, Any]:
    value = package.get(name)
    return value if isinstance(value, dict) else {}


def _tests(tree: Mapping[str, _Entry], package: Mapping[str, Any]) -> list[str]:
    """Every sign of a test suite. One is enough to leave the class."""

    files = [
        path
        for path in tree
        if not _documentation(path)
        and (
            _TEST_FILE.search(path)
            or "__tests__" in path.split("/")
            or ("/" in path and path.split("/", 1)[0] in _TEST_DIRECTORIES)
            or _RUNNER_CONFIG.fullmatch(posixpath.basename(path))
        )
    ]
    declared = {
        name
        for table in ("dependencies", "devDependencies", "optionalDependencies")
        for name in _table(package, table)
        if name in _RUNNERS
    }
    scripts = [
        name
        for name, command in _table(package, "scripts").items()
        if name.split(":", 1)[0] in ("test", "e2e")
        or _RUNNERS & set(str(command).split())
        or "node --test" in str(command)
    ]
    return [
        *_named("test files", files),
        *_named("test runners in package.json", declared),
        *_named("test scripts in package.json", scripts),
    ]


def _package_problems(package: Mapping[str, Any]) -> list[str]:
    problems = []
    if package.get("private") is not True:
        problems.append("package.json is not private")
    problems += _named(
        "package.json publishes code or a workspace",
        {"main", "module", "exports", "bin", "types", "workspaces"} & set(package),
    )
    if "astro" not in _table(package, "dependencies"):
        problems.append("package.json does not depend on astro")
    scripts = _table(package, "scripts")
    for name, command in SCRIPTS.items():
        if scripts.get(name) != command:
            problems.append(f"package.json script {name} is not `{command}`")
    return problems


def _tree_problems(
    root: Path, tree: Mapping[str, _Entry], listed: Sequence[str]
) -> list[str]:
    """What keeps the tree from being only the generator's output."""

    names = set(listed)
    added = {path for path in tree if path not in names and _build_affecting(path)}
    stray = {
        path
        for path in set(tree) - added
        if not _documentation(path)
        and (
            tree[path].mode == _SUBMODULE
            or _other_code(path)
            or (_web_code(path) and (path not in names or not _site_source(path)))
        )
    }
    generated = [path for path in listed if _web_code(path) and _site_source(path)]
    sources = _blobs(root, tree, generated)
    unmarked = [
        path for path in generated if GENERATED_MARK not in sources[path][:_MARK_WINDOW]
    ]
    return [
        *_named(
            "files the manifest does not list that can change the build",
            added,
        ),
        *_named("code outside the generated site source", stray),
        *_named("code without the generator's L9_META line", unmarked),
    ]


def inspect(root: Path) -> Outcome:
    """Judge the claim against the committed tree. What cannot be read is
    refused, never raised."""

    if not claims(root):
        return Outcome(NOT_CLAIMED)
    try:
        data = _manifest(root)
        return Outcome(NOT_CLAIMED) if data is None else _inspect(root, data)
    except SiteError as error:
        return Outcome(REFUSED, (str(error),))


def _inspect(root: Path, data: Mapping[str, Any]) -> Outcome:
    tree = _tree(root)
    package = _package(root, tree)
    tests = _tests(tree, package)
    if tests:
        return Outcome(HAS_TESTS, tuple(tests))
    listed = _manifest_paths(data)
    digest = data.get("sourceDigest")
    if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
        raise SiteError(f"{MANIFEST_PATH} sourceDigest is not a sha256")
    problems = [
        *_named(
            "manifest paths that are not committed",
            (path for path in listed if path not in tree),
        ),
        *_named(
            "manifest paths that are not regular files",
            (
                path
                for path in listed
                if path in tree and tree[path].mode not in _REGULAR
            ),
        ),
    ]
    if problems:
        return Outcome(REFUSED, tuple(problems))
    problems += _named(
        "the manifest does not list",
        {"package.json", "package-lock.json"} - set(listed),
    )
    generated = [path for path in listed if path.split("/", 1)[0] != ".l9"]
    actual = tree_digest(_blobs(root, tree, generated))
    if actual != digest:
        problems.append(
            f"the generated files are not the published ones: their digest is "
            f"{actual[:12]} and sourceDigest is {digest[:12]} (a file was changed "
            "without the generator, or an older generator wrote the manifest)"
        )
    problems += _tree_problems(root, tree, listed)
    problems += _package_problems(package)
    if problems:
        return Outcome(REFUSED, tuple(problems))
    return Outcome(VERIFIED, files=len(listed), source_digest=digest)


# --- the optional qualification receipt ------------------------------------------


def _qualified_dist(path: Path, source_digest: str) -> str:
    """The receipt's ``dist_digest``; :class:`SiteError` says why there is none."""

    if path.is_symlink():
        raise SiteError("it is a symbolic link")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SiteError(f"unreadable: {error}") from error
    if not isinstance(data, dict) or set(data) != set(QUALIFICATION_FIELDS):
        raise SiteError(
            f"its fields are not exactly {', '.join(sorted(QUALIFICATION_FIELDS))}"
        )
    for name, rule in QUALIFICATION_FIELDS.items():
        if not isinstance(data[name], str) or not rule.fullmatch(data[name]):
            raise SiteError(f"{name} is not valid")
    if data["source_digest"] != source_digest:
        raise SiteError("it qualifies another source_digest")
    return str(data["dist_digest"])


def _built(root: Path) -> dict[str, bytes]:
    """Every file of ``dist/`` by its path in it, nothing left out."""

    base = root / DIST
    if base.is_symlink() or not base.is_dir():
        raise SiteError("there is no dist/ directory")
    files: dict[str, bytes] = {}
    for directory, names, leaves in os.walk(base):
        for name in (*names, *leaves):
            path = Path(directory, name)
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise SiteError("dist/ holds an entry that is not a regular file")
        for name in leaves:
            path = Path(directory, name)
            files[path.relative_to(base).as_posix()] = path.read_bytes()
    return files


def qualification(root: Path, source_digest: str) -> tuple[str, bool]:
    """What the qualification receipt says about the built ``dist/``, and whether
    that deserves a warning. Reported, never blocking: that a hosted runner
    rebuilds ``dist/`` byte for byte is not proven yet."""

    path = root / QUALIFICATION_PATH
    if not path.exists() and not path.is_symlink():
        return "qualification receipt absent", False
    try:
        expected = _qualified_dist(path, source_digest)
        actual = f"sha256:{tree_digest(_built(root))}"
    except (OSError, SiteError) as error:
        return f"qualification receipt not compared: {error}", True
    if actual != expected:
        return (
            f"dist differs from the qualified one (built {actual[:19]}, qualified "
            f"{expected[:19]}; reported, not blocking)"
        ), True
    return "dist is the qualified one, byte for byte", False


def _checkout(argument: str) -> Path:
    """The checkout a command-line argument names: an existing directory that
    holds a git repository, as an absolute resolved path. Anything else is
    refused before it reaches git or the filesystem reads."""

    if not argument or argument.startswith("-") or "\0" in argument:
        raise SiteError("the checkout argument is not a directory path")
    try:
        root = Path(argument).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise SiteError(f"the checkout does not exist: {error}") from error
    if not root.is_dir() or not (root / ".git").exists():
        raise SiteError("the checkout is not a git repository directory")
    return root


def main(argv: Sequence[str]) -> int:
    """``generated_site.py [<checkout>]``: the class of a local checkout."""

    try:
        root = _checkout(argv[0] if argv else ".")
    except SiteError as error:
        print(f"refused: {error}")
        return 2
    outcome = inspect(root)
    print(outcome.state)
    for reason in outcome.reasons:
        print(f"- {reason}")
    return 0 if outcome.state == VERIFIED else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

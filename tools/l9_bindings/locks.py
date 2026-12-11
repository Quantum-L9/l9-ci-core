"""Reading a consumer's current pin out of its lock file.

The converge engine never runs a resolver to decide whether a consumer is
behind: a resolver answers "what would I install", which is a different
question from "what is pinned". These readers answer the second one directly
and fail closed on a lock they cannot parse, because an unreadable lock would
otherwise be reported as converged.
"""

from __future__ import annotations

import json
import pathlib
import re
import tomllib

_REQUIREMENT = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+)\s*==\s*(?P<version>[^\s;\\]+)")
# A git dependency rewritten to the source archive of the commit the channel
# resolved to: `name @ https://github.com/<org>/<repo>/archive/<sha>.tar.gz`.
# pip cannot hash-verify a git ref, so a hash-locked requirements file records
# the object instead of the version. That object *is* the pin.
_ARCHIVE = re.compile(
    r"^(?P<name>[A-Za-z0-9_.-]+)\s*@\s*\S*/archive/(?P<commit>[0-9a-f]{40})\.tar\.gz"
)


# The fragment uv appends to a git source: the full commit the ref resolved to.
_GIT_COMMIT = re.compile(r"#(?P<commit>[0-9a-f]{40})$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")


def is_commit(pin: str) -> bool:
    """Whether a pin read from a lock is a resolved commit rather than a version."""
    return bool(_COMMIT.match(pin))


class LockUnreadable(Exception):
    """The lock exists but its pin cannot be established."""


def normalise(name: str) -> str:
    """PEP 503 normalization, so ``l9_ci_sdk`` and ``l9-ci-sdk`` are one name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def kind(path: pathlib.Path) -> str:
    if path.name == "uv.lock":
        return "uv"
    if path.name in {"package-lock.json", "npm-shrinkwrap.json"}:
        return "npm"
    return "requirements"


def pinned(workspace: pathlib.Path, lock: str, package: str) -> str | None:
    path = workspace / lock
    if not path.is_file():
        raise LockUnreadable(f"{lock} is declared but absent")
    flavour = kind(path)
    if flavour == "uv":
        return _uv(path, package)
    if flavour == "npm":
        return _npm(path, package)
    return _requirements(path, package)


def _uv(path: pathlib.Path, package: str) -> str | None:
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise LockUnreadable(f"{path} is not readable TOML: {error}") from error
    entries = document.get("package")
    if not isinstance(entries, list):
        raise LockUnreadable(f"{path} has no [[package]] table")
    wanted = normalise(package)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        version = entry.get("version")
        if isinstance(name, str) and normalise(name) == wanted:
            if not isinstance(version, str):
                raise LockUnreadable(f"{path} pins {name} without a version")
            commit = _uv_git_commit(entry.get("source"))
            return commit if commit is not None else version
    return None


def _uv_git_commit(source: object) -> str | None:
    """The commit a uv ``git`` source resolved to, or ``None`` for any other source.

    uv records a git dependency as ``source = { git = "<url>?<ref>#<commit>" }``.
    For such an entry the commit is the pin and the version is not: a branch or
    an untagged commit can already declare the next release's version before
    that release is tagged, so comparing versions would call a pre-release
    commit converged. An index or path source has no commit, so its version
    stays the pin.
    """
    if not isinstance(source, dict):
        return None
    url = source.get("git")
    if not isinstance(url, str):
        return None
    match = _GIT_COMMIT.search(url)
    if match is None:
        raise LockUnreadable(f"git source {url!r} records no resolved commit")
    return match.group("commit")


def _npm(path: pathlib.Path, package: str) -> str | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise LockUnreadable(f"{path} is not readable JSON: {error}") from error
    packages = document.get("packages")
    if isinstance(packages, dict):
        entry = packages.get(f"node_modules/{package}")
        if isinstance(entry, dict) and isinstance(entry.get("version"), str):
            return entry["version"]
    dependencies = document.get("dependencies")
    if isinstance(dependencies, dict):
        entry = dependencies.get(package)
        if isinstance(entry, dict) and isinstance(entry.get("version"), str):
            return entry["version"]
    return None


def _requirements(path: pathlib.Path, package: str) -> str | None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise LockUnreadable(f"{path} is not readable text: {error}") from error
    wanted = normalise(package)
    for line in text.splitlines():
        stripped = line.strip()
        match = _REQUIREMENT.match(stripped)
        if match and normalise(match.group("name")) == wanted:
            return match.group("version")
        archived = _ARCHIVE.match(stripped)
        if archived and normalise(archived.group("name")) == wanted:
            return archived.group("commit")
    return None

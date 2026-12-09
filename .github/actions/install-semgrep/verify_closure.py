#!/usr/bin/env python3
"""Verify an installed Semgrep closure against its hash-locked contract.

``install.sh`` installs the lock with ``--no-deps``: pip installs exactly the
listed versions from the listed bytes and resolves nothing. This check then
proves the closure is whole and consistent, using the installed packages' own
metadata:

* every locked package is installed at exactly its locked version;
* every requirement of every locked package (and of every extra a locked
  package asks for) whose marker applies here names a locked package;
* every such requirement is satisfied by the locked version, except a
  requirement on a package the lock declares as an override
  (``# override: name==version``, written by ``lock_semgrep.py --override``);
* every declared override is pinned at its declared version and actually
  overrides something: an override no requirement conflicts with is stale and
  refused, the same rule as a stale audit exception.

An override exists only to move a dependency to a patched release that an
upstream package's metadata does not yet allow (Semgrep pins ``mcp==X``); the
lock names it so the exception is reviewable, never silent.

    python verify_closure.py VERSION

``VERSION`` is the exact Semgrep x.y.z; the lock is this action's own
``locks/semgrep-VERSION.txt``, never a caller-chosen path. Exit 0 when the
closure holds; 1 with one ``install-semgrep:`` line per violation; 2 on an
invalid invocation. ``lock_semgrep.py`` runs the same ``check`` against the
downloaded wheels' metadata before it writes a lock.
"""

from __future__ import annotations

import importlib.metadata
import re
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path

# pip's own vendored `packaging`: pip is present wherever this runs (install.sh
# has just run `python -m pip`, lock_semgrep.py drives `pip download`, and the
# lock pins pip), and it evaluates requirements and markers exactly as the
# installer does. The standalone `packaging` is not a Core CI requirement.
from pip._vendor.packaging.markers import default_environment
from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.version import Version

LOCKS = Path(__file__).resolve().parent / "locks"
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+) \\$")
OVERRIDE = re.compile(r"^# override: ([a-z0-9][a-z0-9-]*)==(\S+)$")

Dists = Mapping[str, tuple[str, Sequence[str]]]
Installed = Callable[[Sequence[str]], dict[str, tuple[str, list[str]]]]


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_lock(text: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(pins, overrides)``, both ``{canonical name: version}``."""
    pins: dict[str, str] = {}
    overrides: dict[str, str] = {}
    for line in text.splitlines():
        pin = PIN.match(line)
        if pin:
            pins[canonical(pin.group(1))] = pin.group(2)
        override = OVERRIDE.match(line)
        if override:
            overrides[override.group(1)] = override.group(2)
    return pins, overrides


def _pinning_errors(
    pins: Mapping[str, str], overrides: Mapping[str, str], dists: Dists
) -> list[str]:
    """Overrides name their locked version; every pin is installed as locked."""
    errors = [
        f"override {name}=={version} is not the version the lock pins"
        for name, version in sorted(overrides.items())
        if pins.get(name) != version
    ]
    for name, version in sorted(pins.items()):
        if name not in dists:
            errors.append(f"{name}=={version} is locked but not installed")
        elif Version(dists[name][0]) != Version(version):
            installed = dists[name][0]
            errors.append(
                f"{name} is installed at {installed}, the lock pins {version}"
            )
    return errors


def _applies(
    requirement: Requirement, extra: str, environment: Mapping[str, str]
) -> bool:
    """True when ``requirement`` belongs to the pass for ``extra`` (``""`` = base)."""
    marker = requirement.marker
    if marker is None:
        return not extra
    if not marker.evaluate({**environment, "extra": extra}):
        return False
    # In an extra's pass, a requirement that also holds without the extra is a
    # base requirement, already checked in the base pass.
    return not extra or not marker.evaluate({**environment, "extra": ""})


def _judge(
    where: str,
    requirement: Requirement,
    pins: Mapping[str, str],
    overrides: Mapping[str, str],
    dists: Dists,
) -> tuple[str | None, bool]:
    """``(violation or None, override used)`` for one applicable requirement."""
    dependency = canonical(requirement.name)
    if dependency not in pins:
        return f"{where}, which the lock does not pin", False
    if dependency not in dists:
        return None, False  # reported by _pinning_errors as not installed
    installed = dists[dependency][0]
    if requirement.specifier.contains(installed, prereleases=True):
        return None, False
    if dependency in overrides:
        return None, True
    return f"{where}, but the lock pins {dependency}=={installed}", False


def _requirements(
    pins: Mapping[str, str], dists: Dists, environment: Mapping[str, str]
) -> Iterator[tuple[str, Requirement]]:
    """Yield ``(where, requirement)`` for every applicable requirement.

    Walks each locked package's base requirements and, for every extra a
    requirement asks for on a locked and installed package, that extra's own
    requirements; each ``(package, extra)`` pass runs once.
    """
    todo = [(name, "") for name in sorted(pins) if name in dists]
    seen: set[tuple[str, str]] = set()
    while todo:
        name, extra = todo.pop()
        if (name, extra) in seen:
            continue
        seen.add((name, extra))
        for raw in dists[name][1]:
            requirement = Requirement(raw)
            if not _applies(requirement, extra, environment):
                continue
            yield (
                f"{name}{f'[{extra}]' if extra else ''} requires {requirement}",
                requirement,
            )
            dependency = canonical(requirement.name)
            if dependency in pins and dependency in dists:
                todo.extend(
                    (dependency, canonical(e)) for e in sorted(requirement.extras)
                )


def check(
    pins: Mapping[str, str],
    overrides: Mapping[str, str],
    dists: Dists,
    environment: Mapping[str, str],
) -> list[str]:
    """Return every violation of the closure rules in the module docstring."""
    errors = _pinning_errors(pins, overrides, dists)
    used: set[str] = set()
    for where, requirement in _requirements(pins, dists, environment):
        error, overridden = _judge(where, requirement, pins, overrides, dists)
        if error:
            errors.append(error)
        if overridden:
            used.add(canonical(requirement.name))
    errors.extend(
        f"override {name}=={overrides[name]} is stale: no locked requirement "
        "conflicts with it, so the lock must not declare it"
        for name in sorted(set(overrides) - used)
    )
    return errors


def installed(names: Sequence[str]) -> dict[str, tuple[str, list[str]]]:
    """Version and requirements of each named package in this interpreter."""
    found: dict[str, tuple[str, list[str]]] = {}
    for name in names:
        try:
            distribution = importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        found[name] = (distribution.version, list(distribution.requires or []))
    return found


def verify_text(text: str, inventory: Installed | None = None) -> list[str]:
    """Violations of a lock's text against the packages ``inventory`` reports.

    ``inventory`` defaults to this interpreter's installed packages.
    """
    pins, overrides = parse_lock(text)
    if "semgrep" not in pins:
        return ["the lock pins no semgrep"]
    environment = {str(k): str(v) for k, v in default_environment().items()}
    found = (inventory or installed)(sorted(pins))
    return check(pins, overrides, found, environment)


def main(argv: Sequence[str]) -> int:
    if len(argv) != 2 or not VERSION.match(argv[1]):
        print("usage: verify_closure.py <exact x.y.z Semgrep version>", file=sys.stderr)
        return 2
    lock = LOCKS / f"semgrep-{argv[1]}.txt"
    if not lock.is_file():
        print(f"install-semgrep: no lock at locks/{lock.name}", file=sys.stderr)
        return 2
    text = lock.read_text(encoding="utf-8")
    errors = verify_text(text)
    for error in errors:
        print(f"install-semgrep: closure: {error}", file=sys.stderr)
    if errors:
        return 1
    pins, overrides = parse_lock(text)
    declared = ", ".join(f"{n}=={v}" for n, v in sorted(overrides.items())) or "none"
    print(
        f"install-semgrep: closure verified ({len(pins)} locked packages; "
        f"overrides: {declared})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

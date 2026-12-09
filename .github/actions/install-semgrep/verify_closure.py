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

    python verify_closure.py LOCK

Exit 0 when the closure holds; 1 with one ``install-semgrep:`` line per
violation otherwise. ``lock_semgrep.py`` runs the same ``check`` against the
downloaded wheels' metadata before it writes a lock.
"""

from __future__ import annotations

import importlib.metadata
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

# pip's own vendored `packaging`: pip is present wherever this runs (install.sh
# has just run `python -m pip`, lock_semgrep.py drives `pip download`, and the
# lock pins pip), and it evaluates requirements and markers exactly as the
# installer does. The standalone `packaging` is not a Core CI requirement.
from pip._vendor.packaging.markers import default_environment
from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.version import Version

PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+) \\$")
OVERRIDE = re.compile(r"^# override: ([a-z0-9][a-z0-9-]*)==(\S+)$")

Dists = Mapping[str, tuple[str, Sequence[str]]]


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


def check(
    pins: Mapping[str, str],
    overrides: Mapping[str, str],
    dists: Dists,
    environment: Mapping[str, str],
) -> list[str]:
    """Return every violation of the closure rules in the module docstring."""
    errors: list[str] = []
    for name, version in sorted(overrides.items()):
        if pins.get(name) != version:
            errors.append(
                f"override {name}=={version} is not the version the lock pins"
            )
    for name, version in sorted(pins.items()):
        if name not in dists:
            errors.append(f"{name}=={version} is locked but not installed")
        elif Version(dists[name][0]) != Version(version):
            errors.append(
                f"{name} is installed at {dists[name][0]}, the lock pins {version}"
            )
    used: set[str] = set()
    todo = [(name, "") for name in sorted(pins) if name in dists]
    seen: set[tuple[str, str]] = set()
    while todo:
        name, extra = todo.pop()
        if (name, extra) in seen:
            continue
        seen.add((name, extra))
        for raw in dists[name][1]:
            requirement = Requirement(raw)
            marker = requirement.marker
            if marker is not None:
                if not marker.evaluate({**environment, "extra": extra}):
                    continue
                if extra and marker.evaluate({**environment, "extra": ""}):
                    continue  # a base requirement, already checked with extra ""
            elif extra:
                continue
            dependency = canonical(requirement.name)
            where = f"{name}{f'[{extra}]' if extra else ''} requires {requirement}"
            if dependency not in pins:
                errors.append(f"{where}, which the lock does not pin")
                continue
            if dependency not in dists:
                continue  # reported above as locked but not installed
            installed = dists[dependency][0]
            if not requirement.specifier.contains(installed, prereleases=True):
                if dependency in overrides:
                    used.add(dependency)
                else:
                    errors.append(
                        f"{where}, but the lock pins {dependency}=={installed}"
                    )
            todo.extend((dependency, canonical(e)) for e in sorted(requirement.extras))
    for name in sorted(set(overrides) - used):
        errors.append(
            f"override {name}=={overrides[name]} is stale: no locked requirement conflicts "
            "with it, so the lock must not declare it"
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


def main(argv: Sequence[str]) -> int:
    if len(argv) != 2:
        print("usage: verify_closure.py LOCK", file=sys.stderr)
        return 2
    pins, overrides = parse_lock(Path(argv[1]).read_text(encoding="utf-8"))
    if "semgrep" not in pins:
        print("install-semgrep: the lock pins no semgrep", file=sys.stderr)
        return 1
    environment = {str(k): str(v) for k, v in default_environment().items()}
    errors = check(pins, overrides, installed(sorted(pins)), environment)
    for error in errors:
        print(f"install-semgrep: closure: {error}", file=sys.stderr)
    if errors:
        return 1
    declared = ", ".join(f"{n}=={v}" for n, v in sorted(overrides.items())) or "none"
    print(
        f"install-semgrep: closure verified ({len(pins)} locked packages; overrides: {declared})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

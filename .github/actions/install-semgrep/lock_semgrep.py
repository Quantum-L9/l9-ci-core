#!/usr/bin/env python3
"""Regenerate a hash-locked Semgrep install contract for ``install-semgrep``.

The lock names every package version pip resolves for ``semgrep==<version>``
and every PyPI wheel digest of each exact version, so a runner can only
install those versions from those bytes (``--require-hashes``,
``--only-binary :all:``). Operator tool, run deliberately when Core selects a
new central Semgrep version; never executed by a workflow.

    python3 .github/actions/install-semgrep/lock_semgrep.py --version 1.186.0

Resolution happens through pip itself (``pip download`` for CPython
``--python`` on manylinux x86_64, the runner class ``org-ci.yml`` names), so
the version set is the one pip would choose there. Digests come from the PyPI
JSON API, and the locally downloaded wheel must be among them; every wheel of
the release is listed so the lock stays correct across compatible platform
tags while still refusing any unlisted version or bytes. Source distributions
are never listed.

``--override name==version`` (repeatable) moves one dependency to a release
that Semgrep's own metadata does not allow yet, e.g. a patched ``mcp`` while
Semgrep pins ``mcp==1.29.0``. pip has no override, so with overrides the
closure is resolved by ``uv pip compile --override`` for the same runner class
(``uv`` from PATH), and each resolved pin is then downloaded
with ``pip download --no-deps`` and checked against PyPI's digests exactly as
above. The lock declares every override (``# override: name==version``);
``install.sh`` installs with ``--no-deps`` and ``verify_closure.py`` accepts
only those declared conflicts. Before writing anything the generator runs the
same closure check on the downloaded wheels' metadata, so a stale or
undeclared conflict never reaches a lock.

    python3 .github/actions/install-semgrep/lock_semgrep.py --version 1.188.0 \\
        --override mcp==1.30.0 --override wcmatch==11.2
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from email.parser import Parser
from pathlib import Path

PYPI = "https://pypi.org/pypi"
INDEX = "https://pypi.org/simple"
PLATFORMS = (
    "manylinux_2_34_x86_64",
    "manylinux_2_28_x86_64",
    "manylinux_2_17_x86_64",
    "manylinux2014_x86_64",
)
DEFAULT_PIP = "26.2.1"
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
OVERRIDE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\d[0-9A-Za-z.!+-]*)$")
PINNED = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)$")


def _load_verifier():
    """``verify_closure.py`` beside this script: one closure rule for both."""
    path = Path(__file__).resolve().parent / "verify_closure.py"
    spec = importlib.util.spec_from_file_location(
        "install_semgrep_verify_closure", path
    )
    if spec is None or spec.loader is None:  # pragma: no cover - shipped beside
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify_closure = _load_verifier()


class LockError(RuntimeError):
    """The lock could not be produced honestly."""


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def target_environment(python: str) -> dict[str, str]:
    """PEP 508 marker values of the runner class the lock is built for."""
    return {
        "implementation_name": "cpython",
        "implementation_version": f"{python}.0",
        "os_name": "posix",
        "platform_machine": "x86_64",
        "platform_python_implementation": "CPython",
        "platform_release": "",
        "platform_system": "Linux",
        "platform_version": "",
        "python_full_version": f"{python}.0",
        "python_version": python,
        "sys_platform": "linux",
    }


def pip_download(
    requirements: list[str], python: str, destination: Path, *, no_deps: bool
) -> None:
    """``pip download`` wheels for CPython ``python`` on manylinux x86_64."""
    abi = "cp" + python.replace(".", "")
    argv = [sys.executable, "-m", "pip", "download", *requirements]
    argv += ["--dest", str(destination), "--only-binary", ":all:"]
    argv += ["--python-version", python, "--implementation", "cp", "--abi", abi]
    argv += ["--quiet"]
    if no_deps:
        argv.append("--no-deps")
    for platform in PLATFORMS:
        argv.extend(["--platform", platform])
    completed = subprocess.run(argv, check=False, capture_output=True, text=True)
    if completed.returncode != 0:
        raise LockError(f"pip download failed:\n{completed.stderr.strip()}")


def resolve_closure(version: str, python: str, destination: Path) -> list[Path]:
    """Ask pip for the wheel closure of ``semgrep==version`` on the runner class."""
    pip_download([f"semgrep=={version}"], python, destination, no_deps=False)
    wheels = sorted(destination.glob("*.whl"))
    if not wheels:
        raise LockError("pip download produced no wheels")
    return wheels


def resolve_overridden(
    version: str,
    python: str,
    overrides: dict[str, str],
    destination: Path,
) -> list[Path]:
    """Resolve with ``uv pip compile --override``, then fetch each pin with pip."""
    uv = shutil.which("uv")
    if uv is None:
        raise LockError(
            "--override needs uv on PATH (Core pins it in toolchain-lock.json)"
        )
    override_file = destination / "overrides.txt"
    override_file.write_text(
        "".join(f"{name}=={pinned}\n" for name, pinned in sorted(overrides.items())),
        encoding="utf-8",
    )
    argv = [
        uv, "pip", "compile", "-", "--no-config", "--override", str(override_file),
        "--python-version", python, "--python-platform", "x86_64-manylinux_2_34",
        "--only-binary", ":all:", "--index-url", INDEX,
        "--no-header", "--no-annotate", "--quiet",
    ]  # fmt: skip
    completed = subprocess.run(
        argv, input=f"semgrep=={version}\n", check=False, capture_output=True, text=True
    )
    if completed.returncode != 0:
        raise LockError(f"uv pip compile failed:\n{completed.stderr.strip()}")
    pins = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    for pin in pins:
        if not PINNED.match(pin):
            raise LockError(f"uv pip compile emitted a line that is not a pin: {pin!r}")
    resolved = {canonical(p.split("==", 1)[0]): p.split("==", 1)[1] for p in pins}
    for name, pinned in overrides.items():
        if resolved.get(name) != pinned:
            raise LockError(f"override {name}=={pinned} did not reach the resolution")
    wheels_dir = destination / "wheels"
    wheels_dir.mkdir()
    pip_download(pins, python, wheels_dir, no_deps=True)
    wheels = sorted(wheels_dir.glob("*.whl"))
    if len(wheels) != len(pins):
        raise LockError(
            f"resolved {len(pins)} pins but downloaded {len(wheels)} wheels"
        )
    return wheels


def wheel_metadata(wheel: Path) -> tuple[str, list[str]]:
    """``(version, Requires-Dist)`` from a wheel's own METADATA."""
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        if len(names) != 1:
            raise LockError(f"{wheel.name}: expected one METADATA, found {len(names)}")
        message = Parser().parsestr(archive.read(names[0]).decode("utf-8"))
    return str(message["Version"]), list(message.get_all("Requires-Dist") or [])


def wheel_digests(
    name: str, version: str, context: ssl.SSLContext
) -> tuple[str, list[str]]:
    """Return the canonical project name and every wheel sha256 of the release."""
    url = f"{PYPI}/{name}/{version}/json"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- https PyPI prefix fixed above
    with urllib.request.urlopen(request, context=context, timeout=60) as response:  # noqa: S310
        document = json.load(response)
    files = document.get("urls") or []
    digests = sorted(
        {
            str(entry["digests"]["sha256"])
            for entry in files
            if entry.get("packagetype") == "bdist_wheel" and not entry.get("yanked")
        }
    )
    if not digests:
        raise LockError(f"{name}=={version}: PyPI lists no wheel for this release")
    return canonical(str(document["info"]["name"])), digests


def render(
    version: str,
    python: str,
    entries: list[tuple[str, str, list[str]]],
    overrides: dict[str, str] | None = None,
) -> str:
    """Render lock text; ``entries`` are ``(project, version, digests)``."""
    resolver = "uv --override" if overrides else "pip"
    lines = [
        "# Hash-locked install contract for the central Semgrep provider.",
        f"# Generated by lock_semgrep.py from a {resolver} resolution of semgrep=={version}",
        f"# for CPython {python} on manylinux x86_64; every wheel digest of each",
        "# exact version is listed so pip can only install these versions from",
        "# these bytes (--require-hashes, --only-binary :all:). Regenerate with",
        "# that script when Core selects a new version; never hand-edit a digest.",
    ]
    if overrides:
        lines += [
            "# Each override below pins a release that a locked package's own",
            "# metadata does not allow (uv pip compile --override). install.sh",
            "# installs with --no-deps and verify_closure.py accepts exactly these",
            "# declared conflicts; an undeclared or stale one fails the install.",
        ]
        lines += [f"# override: {n}=={v}" for n, v in sorted(overrides.items())]
    lines.append("")
    for project, pinned, digests in entries:
        lines.append(f"{project}=={pinned} \\")
        for index, digest in enumerate(digests):
            tail = " \\" if index < len(digests) - 1 else ""
            lines.append(f"    --hash=sha256:{digest}{tail}")
    return "\n".join(lines) + "\n"


def build(
    version: str,
    python: str,
    pip_version: str,
    context: ssl.SSLContext,
    overrides: dict[str, str] | None = None,
) -> str:
    overrides = dict(overrides or {})
    with tempfile.TemporaryDirectory() as scratch:
        if overrides:
            wheels = resolve_overridden(version, python, overrides, Path(scratch))
        else:
            wheels = resolve_closure(version, python, Path(scratch))
        entries: list[tuple[str, str, list[str]]] = []
        metadata: dict[str, tuple[str, list[str]]] = {}
        seen: set[str] = set()
        for wheel in wheels:
            name, pinned = wheel.name.split("-")[:2]
            project, digests = wheel_digests(name, pinned, context)
            if project in seen:
                raise LockError(f"{project}: resolved twice")
            local = hashlib.sha256(wheel.read_bytes()).hexdigest()
            if local not in digests:
                raise LockError(f"{project}=={pinned}: downloaded wheel is not on PyPI")
            seen.add(project)
            entries.append((project, pinned, digests))
            metadata[project] = wheel_metadata(wheel)
    if "semgrep" not in seen:
        raise LockError("resolution did not include semgrep itself")
    if "pip" not in seen:
        project, digests = wheel_digests("pip", pip_version, context)
        entries.append((project, pip_version, digests))
        metadata[project] = (pip_version, [])
    pins = {project: pinned for project, pinned, _ in entries}
    errors = verify_closure.check(pins, overrides, metadata, target_environment(python))
    if errors:
        raise LockError("closure check failed:\n" + "\n".join(errors))
    entries.sort(key=lambda entry: entry[0])
    return render(version, python, entries, overrides)


def parse_overrides(values: list[str]) -> dict[str, str]:
    overrides: dict[str, str] = {}
    for value in values:
        match = OVERRIDE.match(value)
        if not match:
            raise ValueError(f"--override must be name==version, got {value!r}")
        name = canonical(match.group(1))
        if name == "semgrep" or name in overrides:
            raise ValueError(f"--override {value!r}: semgrep itself or a repeat")
        overrides[name] = match.group(2)
    return overrides


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--version", required=True, help="exact Semgrep x.y.z")
    parser.add_argument("--python", default="3.12", help="CPython minor, e.g. 3.12")
    parser.add_argument("--pip", default=DEFAULT_PIP, help="pip version to lock")
    parser.add_argument(
        "--override",
        action="append",
        default=[],
        metavar="NAME==VERSION",
        help="pin a dependency release the closure's metadata does not allow",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="lock path (default: locks/semgrep-<version>.txt beside this script)",
    )
    parser.add_argument(
        "--ca-bundle",
        default=os.environ.get("SSL_CERT_FILE") or None,
        help="CA bundle for PyPI (default: SSL_CERT_FILE or the system store)",
    )
    arguments = parser.parse_args(argv)
    if not VERSION.match(arguments.version):
        print("lock_semgrep: --version must be an exact x.y.z", file=sys.stderr)
        return 2
    if not re.fullmatch(r"3\.\d+", arguments.python):
        print("lock_semgrep: --python must be 3.N", file=sys.stderr)
        return 2
    try:
        overrides = parse_overrides(arguments.override)
    except ValueError as error:
        print(f"lock_semgrep: {error}", file=sys.stderr)
        return 2
    locks = Path(__file__).resolve().parent / "locks"
    output = contained_output(
        arguments.output or str(locks / f"semgrep-{arguments.version}.txt"), locks
    )
    if output is None:
        print(
            f"lock_semgrep: --output must lie under {locks} or the system "
            f"temporary directory: {arguments.output!r}",
            file=sys.stderr,
        )
        return 2
    context = ssl.create_default_context(cafile=arguments.ca_bundle)
    try:
        text = build(
            arguments.version,
            arguments.python,
            arguments.pip,
            context,
            overrides,
        )
    except (LockError, OSError, KeyError, ValueError) as error:
        print(f"lock_semgrep: {error}", file=sys.stderr)
        return 1
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    print(f"lock_semgrep: wrote {output}")
    return 0


def contained_output(raw: str, locks: Path) -> Path | None:
    """``raw`` resolved, when it lies under ``locks`` or the system temporary
    directory; else ``None``. The path comes from the command line, so it is
    normalised (symlinks and ``..`` resolved) before the containment check."""

    resolved = os.path.realpath(raw)
    for root in (os.path.realpath(locks), os.path.realpath(tempfile.gettempdir())):
        if os.path.commonpath([root, resolved]) == root and resolved != root:
            return Path(resolved)
    return None


if __name__ == "__main__":
    raise SystemExit(main())

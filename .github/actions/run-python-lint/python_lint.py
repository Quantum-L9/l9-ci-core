#!/usr/bin/env python3
"""Ruff on the Python a change brings in (docs/python-lint-check.md).

Run from the root of the checkout under judgement, at the event's revision:

1. scope: the Python files the event changes against its base, or the whole
   tree when the change moves the repository's Ruff configuration or Ruff pin.
   The root ``docs/`` is never in scope (AGENTS.md section 67);
2. install: the repository's own pinned Ruff, else Core's locked one, from
   PyPI, accepted only at a recorded sha256;
3. judge: ``ruff check`` and ``ruff format --check`` under the repository's own
   configuration, else Core's preset.

Nothing of the checkout is executed: files are read as text and TOML, and Ruff
is a static binary. Anything that keeps the check from judging is a failure.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.request
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

ACTION = Path(__file__).resolve().parent
CORE = ACTION.parents[2]
CORE_LOCK = CORE / ".github/actions/install-consumer-ci/toolchain-lock.json"
PRESET = CORE / "presets/python-tooling/ruff.toml"
HASHES = ACTION / "ruff-hashes.json"

SHA = re.compile(r"[0-9a-f]{40}")
SUFFIXES = (".py", ".pyi")
CONFIG_NAMES = ("ruff.toml", ".ruff.toml")
VERSION = r"([0-9]+\.[0-9]+\.[0-9]+)(?![0-9A-Za-z.])"
#: Where a repository pins Ruff, first match wins. ``requirements-ci.txt`` is the
#: file Core stamps and ``make setup`` installs, so it outranks ``uv.lock``.
PINS: tuple[tuple[str, str], ...] = (
    (r"requirements-ci\.txt", rf"(?m)^ruff=={VERSION}"),
    (r"uv\.lock", rf'(?m)^name = "ruff"\nversion = "{VERSION}"'),
    (r"requirements[^/]*\.(txt|in)|requirements/[^/]+", rf"(?m)^ruff=={VERSION}"),
    (r"pyproject\.toml", rf"[\"']ruff=={VERSION}"),
    (r"Repo\.mk", rf"\bruff=={VERSION}"),
    (
        r"\.pre-commit-config\.yaml",
        rf"/ruff-pre-commit[\"']?\s*\n\s*rev:\s*[\"']?v?{VERSION}",
    ),
)
BATCH = 400
OLD_FORMAT = "Would reformat: "


class Undecidable(Exception):
    """The check cannot judge the change; it fails and says why."""


def escape(text: str, *, name: bool = False) -> str:
    """Text inside a workflow command (GitHub's percent encoding); a property
    value such as a file ``name`` encodes its two separators as well."""
    for raw, code in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A")):
        text = text.replace(raw, code)
    return text.replace(":", "%3A").replace(",", "%2C") if name else text


def git(*arguments: str) -> str:
    done = subprocess.run(["git", *arguments], capture_output=True, check=False)
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip()[-400:]
        raise Undecidable(f"git {arguments[0]} failed: {detail}")
    return done.stdout.decode("utf-8", "surrogateescape")


def names(*arguments: str) -> list[str]:
    return [name for name in git(*arguments).split("\0") if name]


class Tree:
    """One committed revision, read from Git and never from the worktree."""

    def __init__(self, revision: str) -> None:
        self.revision = revision
        self.files = names("ls-tree", "-r", "--name-only", "-z", revision)
        self._known = set(self.files)

    def text(self, path: str) -> str:
        return git("show", f"{self.revision}:{path}") if path in self._known else ""

    def ruff_table(self, path: str) -> Any:
        """``[tool.ruff]`` of a pyproject.toml; None when it has none, and the
        text when it is not TOML: Ruff refuses it, or never reads it when the
        repository excludes its directory, so Ruff decides."""
        text = self.text(path)
        if "ruff" not in text:
            return None
        try:
            return tomllib.loads(text).get("tool", {}).get("ruff")
        except tomllib.TOMLDecodeError:
            return text

    def config_roots(self) -> set[PurePosixPath]:
        """Every directory that configures Ruff for the files under it."""
        roots = set()
        for file in self.files:
            path = PurePosixPath(file)
            if path.name in CONFIG_NAMES or (
                path.name == "pyproject.toml" and self.ruff_table(file) is not None
            ):
                roots.add(path.parent)
        return roots

    def pin(self) -> tuple[str, str]:
        """(version, the file that pins it); ("", "") when nothing does."""
        for name, pattern in PINS:
            for file in self.files:
                if re.fullmatch(name, file):
                    if found := re.search(pattern, self.text(file)):
                        return found[1], file
        return "", ""


def resolve_base(event: str, revision: str) -> str:
    """The commit the change is measured from, present in the local history."""
    env = os.environ
    base = env.get("L9_LINT_BASE", "")
    if not SHA.fullmatch(revision):
        raise Undecidable(f"the revision {revision!r} is not a full commit id")
    if not SHA.fullmatch(base):
        raise Undecidable(f"the {event} base {base!r} is not a full commit id")
    if event == "pull_request":
        # The event's base goes stale when the base branch moves. GitHub's merge
        # commit names the base it really used: its first parent, when its
        # second is the head the event names.
        parents = git("rev-list", "--parents", "-n", "1", revision).split()[1:]
        if len(parents) == 2 and parents[1] == env.get("L9_LINT_HEAD", ""):
            base = parents[0]
    present = subprocess.run(
        ["git", "cat-file", "-e", f"{base}^{{commit}}"], capture_output=True
    )
    if present.returncode != 0:
        token = base64.b64encode(
            f"x-access-token:{env.get('L9_LINT_TOKEN', '')}".encode()
        ).decode()
        header = f"http.https://github.com/.extraheader=Authorization: Basic {token}"
        git("-c", header, "fetch", "-q", "--depth=1", "origin", base)
    return base


def python_files(paths: Iterable[str]) -> list[str]:
    return [p for p in paths if p.endswith(SUFFIXES) and not p.startswith("docs/")]


def whole_tree_reason(base: Tree, head: Tree, touched: Sequence[str]) -> str:
    """Why the change is judged on every file; "" when it is not."""
    for path in touched:
        name = PurePosixPath(path).name
        if path.startswith("docs/"):
            continue
        if name in CONFIG_NAMES:
            return f"{path} changed"
        if name == "pyproject.toml" and base.ruff_table(path) != head.ruff_table(path):
            return f"[tool.ruff] in {path} changed"
    before, after = base.pin()[0], head.pin()[0]
    if before != after:
        return f"the Ruff pin moved from {before or 'none'} to {after or 'none'}"
    return ""


def digests(version: str, uv_lock: str) -> list[str]:
    """The accepted sha256 of this Ruff: Core's record, else the repository's
    own uv.lock (PyPI serves both; a digest only selects a genuine wheel)."""
    recorded = json.loads(HASHES.read_text(encoding="utf-8")).get(version)
    if recorded:
        return list(recorded)
    for package in tomllib.loads(uv_lock).get("package", []):
        if (package.get("name"), package.get("version")) == ("ruff", version):
            wheels = [w.get("hash", "") for w in package.get("wheels", [])]
            return [h.removeprefix("sha256:") for h in wheels if h]
    raise Undecidable(
        f"Ruff {version} has no recorded sha256 in Core's {HASHES.name} or in "
        "uv.lock; record it with `python_lint.py refresh` in l9-ci-core"
    )


def install(version: str, hashes: Sequence[str], temp: Path) -> Path:
    target = temp / "l9-python-lint-ruff"
    requirement = temp / "l9-python-lint-requirements.txt"
    pins = " ".join(f"--hash=sha256:{digest}" for digest in hashes)
    requirement.write_text(f"ruff=={version} {pins}\n", encoding="utf-8")
    command = [
        *(sys.executable, "-I", "-m", "pip", "--isolated", "install", "--quiet"),
        *("--disable-pip-version-check", "--no-deps", "--only-binary=:all:"),
        *("--require-hashes", "--index-url", "https://pypi.org/simple"),
        *("--target", str(target), "--upgrade", "-r", str(requirement)),
    ]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    binary = target / "bin" / "ruff"
    if done.returncode != 0 or not binary.is_file():
        raise Undecidable(f"Ruff {version} did not install: {done.stderr[-400:]}")
    shown = subprocess.run([binary, "--version"], capture_output=True, text=True)
    if shown.stdout.split()[1:2] != [version]:
        raise Undecidable(f"the installed Ruff says {shown.stdout!r}, not {version}")
    return binary


def run(command: Sequence[str | Path]) -> tuple[int, str]:
    done = subprocess.run(command, stdout=subprocess.PIPE, text=True, check=False)
    return done.returncode, done.stdout


def covered(ruff: Path, config: Sequence[str], files: Sequence[str]) -> list[str]:
    """The ``files`` Ruff judges under one configuration.

    Ruff names the files it covers itself, so the repository's own include and
    exclude decide, as they do for a plain ``ruff check .``.
    """
    # Ruff separates names by a newline and replaces what is not UTF-8, so such
    # a name cannot be found in its answer and would pass unjudged.
    for file in files:
        if re.search(r"[\r\n\udc80-\udcff]", file):
            raise Undecidable(f"the file name {file!r} cannot be matched; rename it")
    root = Path.cwd().resolve()
    listing: list[str | Path] = [
        ruff,
        "check",
        "--no-cache",
        *config,
        # Never in scope, so its configurations are not read either.
        *("--extend-exclude", str(root / "docs")),
        "--show-files",
        ".",
    ]
    code, output = run(listing)
    if code != 0:
        raise Undecidable(f"ruff check --show-files exited {code}")
    listed = {str(Path(line).resolve()) for line in output.split("\n")}
    return [f for f in files if str((root / f).resolve()) in listed]


def lint_findings(ruff: Path, batch: Sequence[str]) -> int:
    # --no-fix: a configured `fix = true` would repair the copy and pass.
    options = ["--no-fix", "--no-fix-only", "--output-format=github"]
    code, output = run([ruff, "check", *options, *batch])
    print(output, end="")
    found = sum(line.startswith("::") for line in output.split("\n"))
    if code not in (0, 1) or (code == 1) != bool(found):
        raise Undecidable(f"ruff check exited {code} with {found} finding(s)")
    return found


def annotated_file(line: str) -> str:
    """The file of a ``::error title=...,file=...::text`` annotation, or ``""``."""
    if not line.startswith("::error "):
        return ""
    properties = line.removeprefix("::error ").split(":", 1)[0]
    return properties.partition("file=")[2].split(",", 1)[0]


def unformatted_files(
    ruff: Path, options: Sequence[str], batch: Sequence[str], found: int
) -> int:
    """``found``: the lint findings of the same batch."""
    code, output = run([ruff, "format", "--check", *options, *batch])
    named = set()
    for line in output.split("\n"):
        if line.startswith(OLD_FORMAT):
            name = escape(line.removeprefix(OLD_FORMAT), name=True)
            line = f"::error title=Ruff format,file={name}::not formatted"
        if name := annotated_file(line):
            named.add(name)
            print(line)
    # A file that does not parse exits 2: `ruff check` reported it already.
    parsed = code != 2 or not found
    if parsed and (code not in (0, 1) or (code == 1) != bool(named)):
        raise Undecidable(
            f"ruff format --check exited {code} with {len(named)} file(s)"
        )
    return len(named)


def judge(
    ruff: Path, version: str, config: Sequence[str], files: Sequence[str]
) -> tuple[int, int, int]:
    """(files judged, lint findings, unformatted files) under one configuration."""
    selected = covered(ruff, config, files)
    # Ruff 0.16 dropped "Would reformat: <file>" and can annotate instead.
    annotates = tuple(map(int, version.split("."))) >= (0, 16, 0)
    format_options = ["--output-format=github"] if annotates else []
    lint = unformatted = 0
    for start in range(0, len(selected), BATCH):
        batch = ["--no-cache", *config, "--force-exclude", "--"]
        batch += selected[start : start + BATCH]
        found = lint_findings(ruff, batch)
        lint += found
        unformatted += unformatted_files(ruff, format_options, batch, found)
    return len(selected), lint, unformatted


def check() -> tuple[bool, str]:
    """(passed, the verdict in one line)."""
    env = os.environ
    revision, event = env.get("L9_LINT_REVISION", ""), env.get("L9_LINT_EVENT", "")
    head_tree = git("rev-parse", "HEAD").strip()
    if head_tree != revision:
        raise Undecidable(f"the checkout is at {head_tree}, not {revision}")
    base, head = Tree(resolve_base(event, revision)), Tree(revision)
    span = (base.revision, revision)
    touched = names("diff", "--name-only", "--no-renames", "-z", *span)
    reason = whole_tree_reason(base, head, touched)
    present = set(head.files)
    files = python_files(head.files if reason else [p for p in touched if p in present])
    where = f"the whole tree ({reason})" if reason else "the changed files"
    if not files:
        return True, "not applicable: the change has no Python file outside docs/"
    version, source = head.pin()
    if not version:
        version = json.loads(CORE_LOCK.read_text(encoding="utf-8"))["ruff"]
        source = "Core's lock"
    print(f"Python lint: {len(files)} file(s), {where}; Ruff {version} from {source}")
    temp = Path(env["RUNNER_TEMP"])
    ruff = install(version, digests(version, head.text("uv.lock")), temp)
    roots = head.config_roots()
    own = [f for f in files if roots.intersection(PurePosixPath(f).parents)]
    rest = sorted(set(files).difference(own))
    judged = lint = unformatted = 0
    for config, group in (([], own), (["--config", str(PRESET)], rest)):
        if group:
            found = judge(ruff, version, config, group)
            judged, lint = judged + found[0], lint + found[1]
            unformatted += found[2]
    counts = f"{lint} lint finding(s), {unformatted} unformatted file(s)"
    policy = "Core's preset" if not own else "the repository's configuration"
    if own and rest:
        policy += " and Core's preset"
    verdict = f"{judged} file(s) of {where}: {counts} (Ruff {version}, {policy})"
    if judged < len(files):
        verdict += (
            f"; {len(files) - judged} not judged: the configuration excludes them"
        )
    return not (lint or unformatted), verdict


def linux_wheel(filename: str) -> bool:
    """A glibc wheel for an architecture of GitHub's Linux runners."""
    platform = filename.rpartition("-")[2]
    return (
        platform.startswith("manylinux")
        and platform.endswith(".whl")
        and ("_x86_64" in platform or "_aarch64" in platform)
    )


def refresh() -> None:
    """Rewrite ruff-hashes.json from PyPI: the Linux glibc wheels of 0.6.0 on."""
    with urllib.request.urlopen("https://pypi.org/pypi/ruff/json", timeout=60) as page:
        releases = json.load(page)["releases"]
    record = {}
    for version, files in releases.items():
        parts = version.split(".")
        if not all(p.isdigit() for p in parts) or tuple(map(int, parts)) < (0, 6):
            continue
        wheels = [f["digests"]["sha256"] for f in files if linux_wheel(f["filename"])]
        record[version] = sorted(wheels)
    ordered = sorted(record, key=lambda v: tuple(map(int, v.split("."))))
    text = json.dumps({v: record[v] for v in ordered}, indent=2)
    HASHES.write_text(text + "\n", encoding="utf-8")


def main(arguments: Sequence[str]) -> int:
    if arguments == ["refresh"]:
        refresh()
        return 0
    try:
        passed, verdict = check()
    except (Undecidable, OSError, KeyError, ValueError) as error:
        passed, verdict = False, f"could not judge the change: {error}"
    line = f"{'pass' if passed else 'fail'}: {verdict}"
    if not passed:
        print(f"::error title=Python lint::{escape(verdict)}")
    print(f"Python lint: {line}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write(f"- Python lint (blocking): {line}\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

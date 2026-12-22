#!/usr/bin/env python3
"""What one nightly leg shows about lint and the Gate SDK (docs/leg-evidence.md).

``record`` runs in a full-suite leg, after its Analyze receipt is written, and
writes one ``l9.core-leg-evidence/v1`` document:

* ``lint``: the lint commands of the repository's own ``check`` phase, read from
  ``make -n check`` and each run once more on its own, so a type-check failure
  never reads as a lint failure, or the reverse;
* ``gate_sdk``: whether a manifest declares ``constellation-node-sdk``, the
  version the lock names, the version installed, the current release, and what
  the tests that import it did, read from the leg's own pytest sessions. No test
  runs again.

``project`` runs in the shadow job and asks the admitted SDK for one
observation per check, beside the leg's ``l9.tests`` observation.

Facts only: the SDK derives every status. What cannot be measured is recorded
as unknown with its reason. Neither command fails a leg or a run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import analyze_receipt  # noqa: E402
import nightly_shadow as shadow  # noqa: E402

SCHEMA = "l9.core-leg-evidence/v1"
FILE = "leg-evidence.json"
SDK = "constellation-node-sdk"
SDK_MODULE = "constellation_node_sdk"
CHECKS = ("l9.lint", "l9.transport-packet", "l9.gate-sdk-alignment")
PLAN_SECONDS = 120
LINT_SECONDS = 600

#: A manifest under one of these is a copy (a fixture, a specimen, a receipt),
#: not something the repository installs.
COPIES = frozenset(
    "test tests fixture fixtures specimen specimens receipt receipts example"
    " examples template templates docs vendor node_modules".split()
)
_SHELL = re.compile(r"[;&|<>`]|\$\(|\b(?:if|for|while|case)\b")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_TOOL_WORD = re.compile(r"(?<![\w-])(ruff|biome|eslint|prettier)(?![\w-])")
_NOISE = frozenset({"echo", "printf", ":", "true", "#"})
_MUTATES = frozenset({"--fix", "--write", "-w", "--unsafe-fixes", "--fix-only"})
_RUN_SCRIPT = {("npm", "run"), ("npm", "run-script"), ("pnpm", "run"), ("yarn", "run")}


class Unmeasured(Exception):
    """Why a fact could not be measured."""


# -- lint -------------------------------------------------------------------


def _unwrap(words: list[str]) -> list[str]:
    """``words`` without assignments, ``env``, ``uv run``, ``npx``, ``python -m``."""
    while words:
        head = PurePosixPath(words[0]).name
        if _ASSIGNMENT.match(words[0]) or head in ("env", "npx", "--no-install", "--"):
            words = words[1:]
        elif head == "uv" and words[1:2] == ["run"]:
            words = words[2:]
            while words and words[0].startswith("-"):
                words = words[1:]
        elif re.fullmatch(r"python[\d.]*", head) and words[1:2] == ["-m"]:
            words = words[2:]
        else:
            break
    return words


def lint_tool(argv: Sequence[str]) -> str | None:
    """The linter ``argv`` runs without changing a file, or None."""
    words = _unwrap(list(argv))
    if not words or _MUTATES & set(words):
        return None
    tool, rest = PurePosixPath(words[0]).name, words[1:]
    if tool == "ruff":
        checks = rest[:1] == ["check"] or (
            rest[:1] == ["format"] and bool({"--check", "--diff"} & set(rest))
        )
        return tool if checks else None
    if tool == "biome":
        return (
            tool if rest[:1] and rest[0] in ("ci", "lint", "check", "format") else None
        )
    if tool == "prettier":
        return tool if {"--check", "-c", "--list-different", "-l"} & set(rest) else None
    return tool if tool == "eslint" else None


def _scripts(workspace: Path) -> Mapping[str, str]:
    try:
        found = json.loads((workspace / "package.json").read_text("utf-8"))["scripts"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return found if isinstance(found, dict) else {}


Command = tuple[str, list[str]]


def _expand(
    line: str, scripts: Mapping[str, str], where: str = ".", depth: int = 0
) -> Iterable[Command]:
    """``(directory, words)`` for each simple command of one recipe line.

    ``cd X && ...`` moves the rest of the line; package scripts are resolved.
    A linter this cannot isolate is unmeasured, never left out in silence."""
    if "&&" in line and not _SHELL.search(line.replace("&&", "")):
        for part in line.split("&&"):
            for directory, words in _expand(part.strip(), scripts, where, depth):
                if words[0] == "cd" and len(words) == 2:
                    where = str(PurePosixPath(directory, words[1]))
                else:
                    yield directory, words
        return
    named = _TOOL_WORD.search(line)
    if _SHELL.search(line):
        if named:
            raise Unmeasured(f"{named[1]} runs inside a shell construct: {line[:160]}")
        yield where, [line]
        return
    try:
        words = shlex.split(line, comments=True)
    except ValueError as error:
        raise Unmeasured(f"unreadable recipe line ({error}): {line[:160]}") from None
    head = PurePosixPath(words[0]).name if words else ""
    if head in _NOISE or head in ("", "make"):
        return  # `make -n` prints a sub-make's own commands as well
    if named and head in ("bash", "sh", "dash") and "-c" in words:
        raise Unmeasured(f"{named[1]} runs inside {head} -c: {line[:160]}")
    if tuple(words[:2]) in _RUN_SCRIPT and len(words) > 2 and depth < 4:
        name = next((w for w in words[2:] if not w.startswith("-")), "")
        if where == "." and name in scripts:
            yield from _expand(scripts[name], scripts, where, depth + 1)
            return
    yield where, words


def check_commands(workspace: Path) -> list[Command]:
    """The commands ``make check`` runs, from make's own dry run."""
    try:
        done = subprocess.run(
            ["make", "-n", "--no-print-directory", "check"],
            cwd=workspace, capture_output=True, text=True, timeout=PLAN_SECONDS,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unmeasured(f"make -n check did not finish: {error}") from None
    if done.returncode:
        last = (done.stderr.strip().splitlines() or ["no output"])[-1]
        raise Unmeasured(f"make -n check exited {done.returncode}: {last}")
    scripts = _scripts(workspace)
    lines = done.stdout.replace("\\\n", " ").splitlines()
    return [found for line in lines for found in _expand(line.strip(), scripts)]


def _changed(workspace: Path) -> bool | None:
    try:
        done = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=workspace, capture_output=True, text=True, timeout=PLAN_SECONDS,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    return bool(done.stdout.strip()) if done.returncode == 0 else None


def _run_lint(
    tool: str, where: str, argv: list[str], workspace: Path
) -> dict[str, Any]:
    environment = dict(os.environ)
    local = workspace / "node_modules" / ".bin"
    if local.is_dir():
        environment["PATH"] = f"{local}{os.pathsep}{environment.get('PATH', '')}"
    while argv and _ASSIGNMENT.match(argv[0]):
        name, _, value = argv[0].partition("=")
        environment[name], argv = value, argv[1:]
    started = time.monotonic()
    code: int | None = None
    try:
        code = subprocess.run(
            argv, cwd=workspace / where, env=environment, timeout=LINT_SECONDS
        ).returncode
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"lint evidence: {tool} did not finish: {error}", file=sys.stderr)
    seconds = round(time.monotonic() - started, 1)
    return {"tool": tool, "cwd": where, "argv": argv, "exit": code, "seconds": seconds}


def lint_facts(workspace: Path) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "status": "unknown", "reason": None, "workspace_changed": None,
        "commands": [], "not_lint": [],
    }  # fmt: skip
    try:
        commands = check_commands(workspace)
    except Unmeasured as error:
        return {**facts, "reason": str(error)}
    facts.update(status="known", workspace_changed=_changed(workspace))
    for where, argv in commands:
        tool = lint_tool(argv)
        if tool is None:
            facts["not_lint"].append(shlex.join(argv)[:300])
        else:
            facts["commands"].append(_run_lint(tool, where, argv, workspace))
    return facts


# -- Gate SDK ---------------------------------------------------------------


def _git(workspace: Path, *args: str) -> list[str]:
    done = subprocess.run(
        ["git", *args], cwd=workspace, capture_output=True, text=True, timeout=120
    )
    if done.returncode not in (0, 1):  # git grep exits 1 for no match
        raise Unmeasured(f"git {args[0]} exited {done.returncode}")
    return [line for line in done.stdout.split("\0") if line]


def _names_sdk(requirement: object) -> bool:
    name = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", str(requirement))
    return name is not None and re.sub(r"[-_.]+", "-", name[1]).lower() == SDK


def _declared(document: Mapping[str, Any]) -> list[str]:
    """Every requirement in a pyproject that names the SDK."""
    project = document.get("project") or {}
    groups = [project.get("dependencies") or []]
    groups += (project.get("optional-dependencies") or {}).values()
    groups += (document.get("dependency-groups") or {}).values()
    found = [str(r) for group in groups for r in group if _names_sdk(r)]
    tool = document.get("tool") or {}
    poetry = tool.get("poetry") or {}
    tables = [poetry.get("dependencies") or {}]
    tables += [
        g.get("dependencies") or {} for g in (poetry.get("group") or {}).values()
    ]
    found += [f"{k} {v}" for table in tables for k, v in table.items() if _names_sdk(k)]
    source = next(
        (v for k, v in ((tool.get("uv") or {}).get("sources") or {}).items() if _names_sdk(k)),
        None,
    )  # fmt: skip
    return [f"{r} ({json.dumps(source)})" if source else r for r in found]


def dependency_facts(workspace: Path) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "none", "reason": None, "declared_in": []}
    path = "git ls-files"
    try:
        tracked = _git(workspace, "ls-files", "-z")
        for path in tracked:
            pure = PurePosixPath(path)
            if COPIES & {part.lower() for part in pure.parts[:-1]}:
                continue
            if pure.name == "pyproject.toml":
                document = tomllib.loads((workspace / path).read_text("utf-8"))
                if _names_sdk((document.get("project") or {}).get("name") or ""):
                    result["status"] = "defines"
                found = _declared(document)
            elif re.fullmatch(r"requirements[\w.-]*\.(?:txt|in)", pure.name):
                lines = (workspace / path).read_text("utf-8").splitlines()
                found = [line.strip() for line in lines if _names_sdk(line)]
            else:
                continue
            result["declared_in"] += [{"path": path, "requirement": r} for r in found]
    except (OSError, ValueError, AttributeError, TypeError, Unmeasured,
            subprocess.TimeoutExpired) as error:  # fmt: skip
        return {**result, "status": "unreadable", "reason": f"{path}: {error}"}
    if result["declared_in"] and result["status"] != "defines":
        result["status"] = "declared"
    return result


def _version(version: str | None = None, commit: str | None = None,
             reason: str | None = None) -> dict[str, Any]:  # fmt: skip
    return {"version": version, "commit": commit, "reason": reason}


def locked_facts(
    workspace: Path, declared: Sequence[Mapping[str, str]]
) -> dict[str, Any]:
    """The version the repository resolves to: its uv.lock, else an exact pin."""
    found: set[tuple[str | None, str | None]] = set()
    for entry in declared:
        lock = (workspace / entry["path"]).parent / "uv.lock"
        if not lock.is_file():
            lock = workspace / "uv.lock"
        if lock.is_file():
            try:
                packages = tomllib.loads(lock.read_text("utf-8")).get("package") or []
            except (OSError, ValueError) as error:
                return _version(reason=f"uv.lock is unreadable: {error}")
            for package in packages:
                if _names_sdk(package.get("name") or ""):
                    url = str((package.get("source") or {}).get("git") or "")
                    commit = re.search(r"#([0-9a-f]{40})$", url)
                    found.add((package.get("version"), commit[1] if commit else None))
        else:
            text = entry["requirement"]
            exact = re.search(r"==\s*(\d+\.\d+\.\d+)\s*(?:[;(]|$)", text)
            tag = re.search(r"(?:@|\"tag\": \")v(\d+\.\d+\.\d+)(?![\w.])", text)
            commit = re.search(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", text)
            if match := exact or tag:
                found.add((match[1], None))
            elif commit:
                found.add((None, commit[0]))
            else:
                return _version(reason=f"no lock, and no exact pin: {text[:160]}")
    if len(found) != 1:
        return _version(reason=f"{len(found)} different versions are locked")
    return _version(*found.pop())


_PROBE = (
    "import json,importlib.metadata as m\n"
    f"d=m.distribution({SDK!r})\n"
    "u=json.loads(d.read_text('direct_url.json') or '{}')\n"
    "print(json.dumps([d.version,(u.get('vcs_info') or {}).get('commit_id')]))\n"
)


def installed_facts(workspace: Path) -> dict[str, Any]:
    """The version in the environment the phases ran in."""
    own = workspace / ".venv" / "bin" / "python"
    for python in (str(own), "python3"):
        if python == str(own) and not own.is_file():
            continue
        try:
            done = subprocess.run(
                [python, "-I", "-c", _PROBE],
                cwd=workspace, capture_output=True, text=True, timeout=60,
            )  # fmt: skip
            if done.returncode == 0:
                version, commit = json.loads(done.stdout)
                return _version(str(version), commit)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue
    return _version(reason="not importable in .venv or on PATH")


def release_facts(path: Path | None) -> dict[str, Any]:
    """The SDK's current release, as an earlier step read it from GitHub."""
    try:
        if path is None:
            raise ValueError("no release was read")
        document = json.loads(path.read_text("utf-8"))
        tag = re.fullmatch(r"v(\d+\.\d+\.\d+)", str(document["tag"]))
        commit = str(document["commit"])
        if tag is None or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("the release names no version tag and commit")
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _version(reason=str(error) or type(error).__name__)
    return _version(tag[1], commit)


def packet_test_facts(workspace: Path, receipt: Path) -> dict[str, Any]:
    """What this leg's pytest sessions did with the tests that import the SDK."""
    facts: dict[str, Any] = {
        "status": "unknown", "reason": None, "files": 0,
        "executed": 0, "failed": 0, "skipped": 0, "files_not_run": [],
    }  # fmt: skip
    try:
        pattern = rf"^[[:space:]]*(from|import)[[:space:]]+{SDK_MODULE}([.[:space:]]|$)"
        users = set(_git(workspace, "grep", "-zlE", pattern, "--", "*.py"))
        ran: dict[str, set[str]] = {k: set() for k in ("items", "failed", "skipped")}
        sessions = sorted(receipt.glob("pytest-sessions-*.jsonl"))
        for path in sessions:
            for line in analyze_receipt.read_sessions(path):
                if line["role"] != "session":
                    continue
                if line.get("collection_errors") != 0 or not isinstance(
                    line.get("outcomes"), dict
                ):
                    raise Unmeasured(f"{path.name}: a session has no full outcome list")
                # pytest names a test relative to its own root directory.
                root = Path(line["rootdir"]).resolve().relative_to(workspace)
                for kind, items in (
                    ("items", line["items"]),
                    ("failed", line["outcomes"]["failed"]),
                    ("failed", line["outcomes"]["errored"]),
                    ("skipped", line["outcomes"]["skipped"]),
                ):
                    ran[kind].update((root / item).as_posix() for item in items)
        if not ran["items"]:
            raise Unmeasured("the leg recorded no pytest session")
    except (Unmeasured, OSError, KeyError, TypeError, ValueError,
            subprocess.TimeoutExpired, analyze_receipt.ReceiptError) as error:  # fmt: skip
        return {**facts, "reason": str(error) or type(error).__name__}

    def of_users(items: set[str]) -> set[str]:
        return {item for item in items if item.split("::", 1)[0] in users}

    mine = of_users(ran["items"])
    collected = {item.split("::", 1)[0] for item in mine}
    skipped = of_users(ran["skipped"]) - of_users(ran["failed"])
    tests = {
        u
        for u in users
        if re.fullmatch(r"test_.+\.py|.+_test\.py", PurePosixPath(u).name)
    }
    return {
        **facts,
        "status": "known",
        "files": len(collected),
        "executed": len(mine - skipped),
        "failed": len(of_users(ran["failed"])),
        "skipped": len(skipped),
        "files_not_run": sorted(tests - collected),
    }


def gate_sdk_facts(
    workspace: Path, receipt: Path, release: Path | None
) -> dict[str, Any]:
    dependency = dependency_facts(workspace)
    absent = _version(reason="the repository does not use the Gate SDK")
    if dependency["status"] in ("none", "unreadable"):
        tests = {
            "status": "unknown", "reason": absent["reason"], "files": 0,
            "executed": 0, "failed": 0, "skipped": 0, "files_not_run": [],
        }  # fmt: skip
        return {"dependency": dependency, "locked": absent, "installed": absent,
                "release": absent, "packet_tests": tests}  # fmt: skip
    return {
        "dependency": dependency,
        "locked": locked_facts(workspace, dependency["declared_in"])
        if dependency["status"] == "declared"
        else _version(reason="the repository is the Gate SDK"),
        "installed": installed_facts(workspace),
        "release": release_facts(release),
        "packet_tests": packet_test_facts(workspace, receipt),
    }


def record(args: argparse.Namespace) -> int:
    workspace, receipt = Path(args.workspace).resolve(), Path(args.receipt)
    document = {
        "schema": SCHEMA,
        "repository": args.repository,
        "revision": args.revision,
        "run_id": args.run_id,
        "run_attempt": int(args.attempt),
        "gate_sdk": gate_sdk_facts(
            workspace, receipt, Path(args.release) if args.release else None
        ),
        "lint": lint_facts(workspace),
    }
    # No path of this machine leaves the leg: the workspace is where it ran.
    text = json.dumps(document, indent=2, sort_keys=True) + "\n"
    text = text.replace(f"{workspace}/", "").replace(str(workspace), ".")
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    print(text)
    return 0


def project(args: argparse.Namespace) -> int:
    """One observation per check and leg, beside the leg's `l9.tests` one."""

    roots = shadow.input_roots()
    evidence = shadow.confined(args.evidence, roots)
    observations = shadow.confined(args.observations, roots)
    probe = shadow.run_tool(args.sdk, ["observation", "project-leg", "--help"])
    if probe.returncode:
        print("leg evidence: the pinned SDK cannot project it yet; nothing projected")
        return 0
    plan = json.loads(shadow.confined(args.plan, roots).read_text("utf-8"))
    slugs = {subject: slug for slug, subject in shadow.plan_subjects(plan).items()}
    counts = {"projected": 0, "refused": 0}
    for path in sorted(evidence.glob(f"*/{FILE}")):
        document = json.loads(path.read_text("utf-8"))
        slug = slugs.get((document.get("repository"), document.get("revision")))
        if slug is None:
            print(f"leg evidence: {path.parent.name} is no planned subject")
            continue
        name = f"{shadow.SOURCES['full-suite']}{slug}-{document['run_attempt']}"
        (observations / name).mkdir(parents=True, exist_ok=True)
        now = shadow.utc_now()
        for check in CHECKS:
            target = (
                observations / name / f"{check.removeprefix('l9.')}.observation.json"
            )
            done = shadow.run_tool(args.sdk, ["observation", "project-leg",
                "--check-id", check, "--input", str(path),
                "--repository", document["repository"], "--revision", document["revision"],
                "--configuration-digest", args.configuration_digest,
                "--run-id", document["run_id"], "--attempt", str(document["run_attempt"]),
                "--started-at", now, "--completed-at", now, "--mode", "shadow",
                "--output", str(target), "--format", "json"])  # fmt: skip
            ok = done.returncode == 0 and target.is_file()
            counts["projected" if ok else "refused"] += 1
            if not ok:
                target.unlink(missing_ok=True)
                print(
                    f"leg evidence: {slug} {check} refused: {done.stderr.strip()[:300]}"
                )
    print(f"leg evidence: {counts['projected']} projected, {counts['refused']} refused")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    leg = commands.add_parser("record")
    for name in ("workspace", "receipt", "repository", "revision", "run-id", "attempt"):
        leg.add_argument(f"--{name}", required=True)
    leg.add_argument("--output", required=True)
    leg.add_argument("--release", default="", help="the current Gate SDK release, JSON")
    leg.set_defaults(handler=record)
    join = commands.add_parser("project")
    for name in ("plan", "evidence", "observations", "sdk", "configuration-digest"):
        join.add_argument(f"--{name}", required=True)
    join.set_defaults(handler=project)
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except (OSError, ValueError, KeyError, shadow.InputError) as error:
        # Advisory: no evidence reads as not proven, and never fails the leg.
        print(f"leg evidence: not recorded: {error}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())

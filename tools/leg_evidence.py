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
_SHELL = re.compile(r"[;&|<>`]|\$|\b(?:if|for|while|case)\b")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
LINTERS = ("ruff", "biome", "eslint", "prettier")
_NOISE = frozenset({"echo", "printf", ":", "true", "#"})
_MUTATES = frozenset({"--fix", "--write", "-w", "--unsafe-fixes", "--fix-only"})
_MAKES = ("make", "gmake")
_MANAGERS = ("npm", "pnpm", "yarn")
#: Programs that run other tasks: which ones, only they know.
_TASK_RUNNERS = frozenset(
    "turbo nx lerna npm-run-all run-s run-p concurrently pre-commit tox nox just"
    " pre_commit bun deno hatch poe invoke lint-staged trunk".split()
)
#: What can run a linter, wherever it stands in a line: a linter (`-mruff` and
#: `ruff:0.14` too), a task runner, a make, or a package manager told what to do.
_CAN_LINT = re.compile(
    rf"(?<![\w-])(?:-\w*m)?(?:({'|'.join(LINTERS)})(?![\w-])"
    rf"|({'|'.join(sorted(_TASK_RUNNERS, key=len, reverse=True))})(?![\w./-])"
    rf"|({'|'.join(_MAKES)})(?=\s+[\w-]|\s*(?:$|[;&|)]))"
    rf"|({'|'.join(_MANAGERS)})(?=\s+[\w-]))"
)
#: Package manager commands that run scripts this does not look up.
_OTHER_SCRIPTS = frozenset(
    "workspace workspaces recursive multi m it install-test cit install-ci-test".split()
)
#: ``<installer> ... <fetch> ... ruff`` names a linter without running it...
_INSTALLERS = frozenset(
    "npm pnpm yarn bun pip pip3 pipx uv poetry pdm pipenv apt apt-get apk brew".split()
)
_FETCHES = frozenset("install add sync uninstall remove".split())
_RUNS = frozenset("run exec x dlx".split())
#: ...and so does one of these programs, whatever it is given.
_FILE_TOOLS = frozenset("which type test [ rm mkdir ls touch cp mv chmod".split())
_QUIET = frozenset({"-s", "--silent", "--quiet", "--no-print-directory"})
_FOLDER = re.compile(r"g?make(?:\[\d+\])?: (Entering|Leaving) directory '(.*)'$")
_MAKE_SAYS = re.compile(r"g?make(?:\[\d+\])?: ")
MAKE_DEPTH = 5
#: What stands before a command and leaves it the same command.
_PREFIXES = ("env", "cross-env", "--")
_BUILTIN = "command"
#: Options of `uv run` and `uvx` that take a value (uv 0.13). One that is missing
#: here makes the lint result unknown, never a pass.
_UV_VALUES = frozenset(
    "--extra --no-extra --group --no-group --only-group --env-file -w --with"
    " --with-editable --with-requirements --package --python-platform --index"
    " --default-index -i --index-url --extra-index-url -f --find-links -P"
    " --upgrade-package --resolution --prerelease --exclude-newer --link-mode"
    " --cache-dir -p --python --color --directory --project --config-file --from"
    " -c --constraints --overrides".split()
)
_NPX_VALUES = frozenset({"-p", "--package"})
_TIMEOUT_VALUES = frozenset({"-k", "--kill-after", "-s", "--signal"})


class Unmeasured(Exception):
    """Why a fact could not be measured."""


# -- lint -------------------------------------------------------------------


def _name(word: str) -> str:
    """``eslint`` for ``node_modules/.bin/eslint`` and ``eslint@9``."""
    return PurePosixPath(word).name.split("@")[0]


def _after_options(words: list[str], values: frozenset[str]) -> list[str]:
    """``words`` without leading options; one in ``values`` takes the next word."""
    while words and words[0].startswith("-"):
        words = words[2:] if words[0] in values else words[1:]
    return words


def _python_module(rest: list[str]) -> list[str] | None:
    """The module and its arguments of ``python <flags> -m ...``."""
    module = rest.index("-m") if "-m" in rest else len(rest)
    flags = all(re.fullmatch(r"-[A-Za-z]+", word) for word in rest[:module])
    return rest[module + 1 :] if flags and module < len(rest) else None


#: ``<runner> <words> [options] <command>``, with the options that take a value. An
#: option that holds a command itself (`npx --call`) is caught by _CAN_LINT.
_RUNNERS: tuple[tuple[str, list[str], frozenset[str]], ...] = (
    ("npx", [], _NPX_VALUES),
    ("bunx", [], _NPX_VALUES),
    ("uvx", [], _UV_VALUES),
    ("uv", ["tool", "run"], _UV_VALUES),
    ("uv", ["run"], _UV_VALUES),
    ("poetry", ["run"], frozenset()),
    ("pdm", ["run"], frozenset()),
    ("pipenv", ["run"], frozenset()),
    *((manager, ["exec"], _NPX_VALUES) for manager in _MANAGERS),
)


def _peel(words: list[str]) -> list[str] | None:
    """``words`` without the runner they start with, or None when there is none."""
    head, rest = _name(words[0]), words[1:]
    if _ASSIGNMENT.match(words[0]) or head in _PREFIXES:
        return rest
    for runner, first, values in _RUNNERS:
        if head == runner and rest[: len(first)] == first:
            return _after_options(rest[len(first) :], values)
    if head == _BUILTIN and rest and not rest[0].startswith("-"):
        return rest
    if head in ("pnpm", "yarn") and rest and _name(rest[0]) in LINTERS:
        return rest
    if head == "timeout":
        return _after_options(rest, _TIMEOUT_VALUES)[1:]
    return _python_module(rest) if re.fullmatch(r"python[\d.]*", head) else None


def _unwrap(words: list[str]) -> list[str]:
    """``words`` without assignments and runners: ``uv run``, ``npx``, ``python -m``."""
    while words and (inner := _peel(words)) is not None:
        words = inner
    return words


def lint_tool(argv: Sequence[str]) -> str | None:
    """The linter ``argv`` runs without changing a file, or None."""
    words = _unwrap(list(argv))
    if not words or (_MUTATES | {"--version"}) & set(words):
        return None
    tool, verb, options = _name(words[0]), words[1:2], set(words[1:])
    checks = {
        "ruff": verb == ["check"]
        or (verb == ["format"] and bool({"--check", "--diff"} & options)),
        "biome": bool({"ci", "lint", "check", "format"} & set(verb)),
        "prettier": bool({"--check", "-c", "--list-different", "-l"} & options),
        "eslint": True,
    }
    return tool if checks.get(tool) else None


def _can_lint(text: str) -> list[str]:
    """The programs ``text`` names that can run a linter."""
    return [next(filter(None, names)) for names in _CAN_LINT.findall(text)]


def _unquoted(line: str) -> str:
    return re.sub(r"\\.|'[^']*'|\"[^\"]*\"", "", line)


def _runs_nothing(call: list[str]) -> bool:
    """Whether ``call`` only installs, finds or asks the version of what it names.
    ``ci`` is no sign of that: ``biome ci`` lints."""
    head = _name(call[0])
    if head in LINTERS:
        return "--version" in call or call[1:2] == ["version"]
    if head == _BUILTIN:
        return call[1:2] in (["-v"], ["-V"])
    named = next((i for i, word in enumerate(call) if i and _can_lint(word)), None)
    verbs = set(call[1:named])
    fetches = head in _INSTALLERS and bool(_FETCHES & verbs) and not _RUNS & verbs
    return head in _FILE_TOOLS or fetches


def _not_followed(words: list[str], line: str) -> str | None:
    """Why the linter ``words`` may run cannot be run again as it is, or None."""
    if lint_tool(words):
        glob = re.search(r"[*?\[]", _unquoted(line))
        return glob and f"only the shell expands this file pattern: {line[:160]}"
    call = _unwrap(words)
    if call and _runs_nothing(call):
        return None
    # Unknown unless proven harmless: any other line that names one may run it. The
    # package manager in front is read already: `npm audit` runs no script.
    front = len(words) - len(call) + 1
    rest = [w for w in words[:front] if _name(w) not in _MANAGERS] + words[front:]
    named = next(iter(_can_lint(" ".join(rest))), None)
    return named and f"{named} runs inside a call this cannot repeat: {line[:160]}"


def _npm_arguments(words: list[str], line: str) -> list[str]:
    """What npm passes on to the script: it keeps every option before ``--``."""
    cut = words.index("--") if "--" in words else len(words)
    before = [word for word in words[:cut] if word not in _QUIET]
    if any(word.startswith("-") for word in before):
        raise Unmeasured(f"cannot tell which script this runs: {line[:160]}")
    return [*before, *words[cut + 1 :]]


Command = tuple[str, list[str]]


class _Check:
    """The commands ``make check`` runs, each with the folder it runs in.

    A linter this cannot isolate is unmeasured, never left out in silence."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace

    # make

    def make(
        self, arguments: Sequence[str], where: str = ".", depth: int = 0
    ) -> tuple[list[Command], list[str]]:
        """The commands of ``make <arguments>`` in ``where``, and the lines its dry
        run prints for them."""
        lines = self._dry_run([a for a in arguments if a not in _QUIET], where, depth)
        found: list[Command] = []
        texts = [text for _, text, _ in lines]
        position = 0
        while position < len(lines):
            folder, text, shown = lines[position]
            position += 1
            hidden: list[str] = []
            found += self._line(text, folder, depth, shown, hidden)
            # `$(MAKE)` with its folder hidden: the dry run printed these as well.
            if hidden and texts[position : position + len(hidden)] == hidden:
                position += len(hidden)
        return found, texts

    def _dry_run(
        self, arguments: list[str], where: str, depth: int
    ) -> list[tuple[str, str, bool]]:
        """``(folder, line, shown)`` for each line of the dry run. ``shown``: make
        says next which folder the line's own make entered, so what that runs
        follows."""
        shown_as = shlex.join(["make", "-n", *arguments])
        if depth > MAKE_DEPTH:
            raise Unmeasured(f"make calls itself {depth} deep: {shown_as}")
        try:
            done = subprocess.run(
                ["make", "-n", "-w", *arguments],
                cwd=self.workspace / where, capture_output=True, text=True,
                timeout=PLAN_SECONDS,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Unmeasured(f"{shown_as} did not finish: {error}") from None
        if done.returncode:
            last = (done.stderr.strip().splitlines() or ["no output"])[-1]
            raise Unmeasured(f"{shown_as} exited {done.returncode}: {last}")
        folders, found = [where], []
        lines = [t.strip() for t in done.stdout.replace("\\\n", " ").splitlines()]
        for text, following in zip(lines, [*lines[1:], ""]):
            if moved := _FOLDER.match(text):
                if moved[1] == "Entering":
                    folders.append(self._relative(Path(moved[2])))
                else:
                    folders.pop()
            elif text and not _MAKE_SAYS.match(text):
                entered = _FOLDER.match(following)
                shown = entered is not None and entered[1] == "Entering"
                found.append((folders[-1], text, shown))
        return found

    def _relative(self, folder: Path) -> str:
        try:
            return str(folder.resolve().relative_to(self.workspace))
        except ValueError:
            raise Unmeasured("make check leaves the workspace") from None

    # one recipe line

    def _line(
        self, line: str, where: str, depth: int, shown: bool, hidden: list[str]
    ) -> Iterable[Command]:
        """``(folder, words)`` for each simple command of one line."""
        subshell = re.search(r"[()]", _unquoted(line))
        if "&&" in line and not (subshell or _SHELL.search(line.replace("&&", ""))):
            yield from self._chain(line, where, depth, shown, hidden)
            return
        if subshell or _SHELL.search(line):
            self._refuse_hidden(line, shown)
            yield where, [line]
            return
        try:
            words = shlex.split(line, comments=True)
        except ValueError as error:
            raise Unmeasured(
                f"unreadable recipe line ({error}): {line[:160]}"
            ) from None
        if words and _name(words[0]) not in _NOISE:
            yield from self._command(words, line, where, depth, shown, hidden)

    def _chain(
        self, line: str, where: str, depth: int, shown: bool, hidden: list[str]
    ) -> Iterable[Command]:
        """``a && b``: a ``cd`` moves the rest of the line."""
        for part in line.split("&&"):
            for folder, words in self._line(part.strip(), where, depth, shown, hidden):
                if words[0] == "cd" and len(words) == 2:
                    where = self._relative(self.workspace / folder / words[1])
                else:
                    yield folder, words

    @staticmethod
    def _refuse_hidden(line: str, shown: bool) -> None:
        named = _can_lint(line)
        # One make in it may be shown. Of two, `a || b`, only one ran.
        if named and not (shown and len(named) == 1 and named[0] in _MAKES):
            raise Unmeasured(f"{named[0]} runs inside a shell construct: {line[:160]}")

    def _command(
        self, words: list[str], line: str, where: str, depth: int, shown: bool,
        hidden: list[str],
    ) -> Iterable[Command]:  # fmt: skip
        call = _unwrap(words)
        head = _name(call[0]) if call else ""
        if head in _MAKES:
            if not shown:  # else what it runs follows, with its folder
                found, printed = self.make(call[1:], where, depth + 1)
                hidden += printed
                yield from found
            return
        if head in _MANAGERS and (script := self._script(call, where, line)):
            if depth >= MAKE_DEPTH:
                raise Unmeasured(f"a package script calls itself: {line[:160]}")
            for text in script[1]:
                yield from self._line(text, script[0], depth + 1, False, hidden)
            return
        if reason := _not_followed(words, line):
            raise Unmeasured(reason)
        yield where, words

    # package scripts

    def _script(
        self, call: list[str], where: str, line: str
    ) -> tuple[str, list[str]] | None:
        """The folder and the lines of the package script this runs, or None when it
        runs a command of the package manager itself."""
        manager = _name(call[0])
        where, rest = self._manager_options(call[1:], where, line)
        named = rest[:1] in (["run"], ["run-script"])
        if named:
            rest = _after_options(rest[1:], frozenset())
        name = {"t": "test"}.get(rest[0], rest[0]) if rest else ""
        if not named and name in _OTHER_SCRIPTS:
            raise Unmeasured(f"cannot tell which script this runs: {line[:160]}")
        # npm runs only these by their bare name; pnpm and yarn run any.
        bare = manager != "npm" or name in ("test", "start", "stop", "restart")
        if not name or not (named or bare):
            return None
        scripts = self._scripts(where)
        if name not in scripts:
            if named or manager == "npm":
                raise Unmeasured(f"no such package script: {line[:160]}")
            return None
        if manager != "npm":
            return where, [f"{scripts[name]} {shlex.join(rest[1:])}".strip()]
        text = f"{scripts[name]} {shlex.join(_npm_arguments(rest[1:], line))}".strip()
        around = (scripts.get(f"pre{name}"), text, scripts.get(f"post{name}"))
        return where, [found for found in around if found]

    def _manager_options(
        self, rest: list[str], where: str, line: str
    ) -> tuple[str, list[str]]:
        """The folder the options in front of the command choose, and the rest."""
        while rest and rest[0].startswith("-"):
            flag, _, value = rest[0].partition("=")
            rest = rest[1:]
            if flag in ("--prefix", "-C", "--dir", "--cwd"):
                value, rest = (value, rest) if value else ("".join(rest[:1]), rest[1:])
                where = self._relative(self.workspace / where / value)
            elif flag in ("--version", "-v"):
                return where, []
            elif flag not in _QUIET:
                raise Unmeasured(f"cannot tell which script this runs: {line[:160]}")
        return where, rest

    def _scripts(self, where: str) -> Mapping[str, str]:
        try:
            text = (self.workspace / where / "package.json").read_text("utf-8")
            found = json.loads(text)["scripts"]
        except (OSError, ValueError, KeyError, TypeError):
            return {}
        return found if isinstance(found, dict) else {}


def check_commands(workspace: Path) -> list[Command]:
    """The commands ``make check`` runs, from make's own dry run."""
    return _Check(workspace.resolve()).make(["check"])[0]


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
    folder = (workspace / where).resolve()
    for parent in (*reversed(folder.relative_to(workspace).parents), Path(where)):
        local = workspace / parent / "node_modules" / ".bin"
        if local.is_dir():
            environment["PATH"] = f"{local}{os.pathsep}{environment.get('PATH', '')}"
    while argv and (_ASSIGNMENT.match(argv[0]) or argv[0] == _BUILTIN):
        name, assigned, value = argv[0].partition("=")
        if assigned:  # else it is a word of the shell, with no program to start
            environment[name] = value
        argv = argv[1:]
    started = time.monotonic()
    code: int | None = None
    try:
        # A linter that is not installed exits 1 under `python -m`, the code it uses
        # for findings. So it is asked for its version first, in the same way.
        asked = argv[: len(argv) - len(_unwrap(argv)) + 1] + ["--version"]
        probe = subprocess.run(
            asked, cwd=folder, env=environment, timeout=PLAN_SECONDS,
            capture_output=True, text=True,
        )  # fmt: skip
        if probe.returncode:
            last = (probe.stderr.strip().splitlines() or ["no output"])[-1]
            raise OSError(f"it could not start: {last[:300]}")
        code = subprocess.run(
            argv, cwd=folder, env=environment, timeout=LINT_SECONDS
        ).returncode
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"lint evidence: {tool} gave no result: {error}", file=sys.stderr)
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


Locked = tuple[str | None, str | None]


def _in_lock(lock: Path) -> set[Locked]:
    """The SDK's ``(version, commit)`` in one uv.lock."""
    found: set[Locked] = set()
    try:
        for package in tomllib.loads(lock.read_text("utf-8")).get("package") or []:
            if _names_sdk(package.get("name") or ""):
                url = str((package.get("source") or {}).get("git") or "")
                commit = re.search(r"#([0-9a-f]{40})$", url)
                found.add((package.get("version"), commit[1] if commit else None))
    except (OSError, ValueError, AttributeError, TypeError) as error:
        raise Unmeasured(f"uv.lock is unreadable: {error}") from None
    return found


def _in_requirement(text: str) -> Locked:
    """The exact version, tag or commit a requirement without a lock names."""
    exact = re.search(r"==\s*(\d+\.\d+\.\d+)\s*(?:[;(]|$)", text)
    tag = re.search(r"(?:@|\"tag\": \")v(\d+\.\d+\.\d+)(?![\w.])", text)
    commit = re.search(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", text)
    if match := exact or tag:
        return match[1], None
    if commit:
        return None, commit[0]
    raise Unmeasured(f"no lock, and no exact pin: {text[:160]}")


def locked_facts(
    workspace: Path, declared: Sequence[Mapping[str, str]]
) -> dict[str, Any]:
    """The version the repository resolves to: its uv.lock, else an exact pin."""
    found: set[Locked] = set()
    try:
        for entry in declared:
            beside = (workspace / entry["path"]).parent / "uv.lock"
            lock = beside if beside.is_file() else workspace / "uv.lock"
            if lock.is_file():
                found |= _in_lock(lock)
            else:
                found.add(_in_requirement(entry["requirement"]))
    except Unmeasured as error:
        return _version(reason=str(error))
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


def release_facts(tag: str, commit: str) -> dict[str, Any]:
    """The SDK's current release, as an earlier step read it from GitHub."""
    version = re.fullmatch(r"v(\d+\.\d+\.\d+)", tag)
    if version is None or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return _version(reason="no release with a version tag and a commit was read")
    return _version(version[1], commit)


def _outcomes(workspace: Path, receipt: Path) -> dict[str, set[str]]:
    """The leg's tests by what its pytest sessions did with them, repository-relative:
    ``collected``, ``ran``, ``failed`` (errors included) and ``skipped``."""
    found: dict[str, set[str]] = {
        kind: set() for kind in ("collected", "ran", "failed", "skipped")
    }
    for path in sorted(receipt.glob("pytest-sessions-*.jsonl")):
        for line in analyze_receipt.read_sessions(path):
            if line["role"] != "session":
                continue
            lists = line.get("outcomes")
            kinds = ("failed", "errored", "skipped", "unreported")
            if (
                line.get("collection_errors") != 0
                or not isinstance(lists, dict)
                or not all(isinstance(lists.get(kind), list) for kind in kinds)
            ):
                raise Unmeasured(f"{path.name}: a session has no full outcome list")
            # pytest names a test relative to its own root directory.
            root = Path(line["rootdir"]).resolve().relative_to(workspace)
            items, failed, errored, skipped, unreported = (
                {(root / item).as_posix() for item in listed}
                for listed in (line["items"], *(lists[kind] for kind in kinds))
            )
            found["collected"] |= items
            # A session that stopped early, or only collected, lists the rest of its
            # tests as unreported: nothing says how they would have ended.
            found["ran"] |= items - unreported - skipped
            found["failed"] |= failed | errored
            found["skipped"] |= skipped
    return found


def packet_test_facts(workspace: Path, receipt: Path) -> dict[str, Any]:
    """What this leg's pytest sessions did with the tests that import the SDK."""
    facts: dict[str, Any] = {
        "status": "unknown", "reason": None, "files": 0,
        "executed": 0, "failed": 0, "skipped": 0, "files_not_run": [],
    }  # fmt: skip
    try:
        pattern = rf"^[[:space:]]*(from|import)[[:space:]]+{SDK_MODULE}([.[:space:]]|$)"
        users = set(_git(workspace, "grep", "-zlE", pattern, "--", "*.py"))
        outcomes = _outcomes(workspace, receipt)
        if not outcomes["collected"]:
            raise Unmeasured("the leg recorded no pytest session")
    except (Unmeasured, OSError, KeyError, TypeError, ValueError,
            subprocess.TimeoutExpired, analyze_receipt.ReceiptError) as error:  # fmt: skip
        return {**facts, "reason": str(error) or type(error).__name__}

    def files(items: set[str]) -> set[str]:
        return {item.split("::", 1)[0] for item in items}

    collected, ran, failed, skipped = (
        {item for item in outcomes[kind] if item.split("::", 1)[0] in users}
        for kind in ("collected", "ran", "failed", "skipped")
    )
    ran |= failed
    skipped -= ran
    never = collected - ran - skipped
    tests = {
        u
        for u in users
        if re.fullmatch(r"test_.+\.py|.+_test\.py", PurePosixPath(u).name)
    }
    # A failure is one however the session ended. Without one, a test that never ran
    # leaves the question open: the others passing does not answer it.
    known = not never or bool(failed)
    return {
        **facts,
        "status": "known" if known else "unknown",
        "reason": None
        if known
        else f"{len(never)} collected Gate SDK tests never ran in this leg",
        "files": len(files(collected)),
        "executed": len(ran),
        "failed": len(failed),
        "skipped": len(skipped),
        "files_not_run": sorted((tests - files(collected)) | files(never)),
    }


def gate_sdk_facts(
    workspace: Path, receipt: Path, release: tuple[str, str] = ("", "")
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
        "release": release_facts(*release),
        "packet_tests": packet_test_facts(workspace, receipt),
    }


def record(args: argparse.Namespace) -> None:
    workspace, receipt = Path(args.workspace).resolve(), Path(args.receipt)
    document = {
        "schema": SCHEMA,
        "repository": args.repository,
        "revision": args.revision,
        "run_id": args.run_id,
        "run_attempt": int(args.attempt),
        "gate_sdk": gate_sdk_facts(
            workspace, receipt, (args.release_tag, args.release_commit)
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


def project(args: argparse.Namespace) -> None:
    """One observation per check and leg, beside the leg's `l9.tests` one."""

    roots = shadow.input_roots()
    evidence = shadow.confined(args.evidence, roots)
    observations = shadow.confined(args.observations, roots)
    probe = shadow.run_tool(args.sdk, ["observation", "project-leg", "--help"])
    if probe.returncode:
        print("leg evidence: the pinned SDK cannot project it yet; nothing projected")
        return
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    leg = commands.add_parser("record")
    for name in ("workspace", "receipt", "repository", "revision", "run-id", "attempt"):
        leg.add_argument(f"--{name}", required=True)
    leg.add_argument("--output", required=True)
    leg.add_argument("--release-tag", default="", help="the current Gate SDK release")
    leg.add_argument("--release-commit", default="", help="the commit it was cut from")
    leg.set_defaults(handler=record)
    join = commands.add_parser("project")
    for name in ("plan", "evidence", "observations", "sdk", "configuration-digest"):
        join.add_argument(f"--{name}", required=True)
    join.set_defaults(handler=project)
    args = parser.parse_args(argv)
    try:
        args.handler(args)
    except (OSError, ValueError, KeyError, shadow.InputError) as error:
        # Advisory: no evidence reads as not proven, and never fails the leg.
        print(f"leg evidence: not recorded: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

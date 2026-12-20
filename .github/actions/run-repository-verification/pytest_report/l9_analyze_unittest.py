"""Structured unittest results for the Analyze receipt (CORE-UNITTEST-HOOK).

``sitecustomize.py`` beside this file calls :func:`install` in every Python
process of a reported phase (this directory is on ``PYTHONPATH`` there, as
for the pytest plugin). It does nothing unless the process runs
``python -m unittest`` (directly or under ``python -m coverage run -m
unittest``), or runs a test file directly as a script (``python -B
scripts/tests/test_x.py``, which ``unittest.main()`` runs through the same
runner; the file is named as pytest names test files, ``test_*.py`` or
``*_test.py``), and ``L9_ANALYZE_REPORT`` names the phase's session file. Then it
wraps ``unittest.TextTestRunner.run`` and appends one line per run, the same
``l9.analyze-pytest-session/v2`` line the pytest plugin writes, so the
receipt can prove a unittest test phase complete or incomplete exactly as it
does a pytest one.

The line's ``items`` are the tests the runner was given, as
``path::Class::method`` relative to ``rootdir`` (the working directory),
which is how pytest names the same unittest test. A module that failed to
import (``unittest.loader._FailedTest``) is a collection error, not an item.
A test the run never started (``-f`` stopped it, or its class setup failed)
has no outcome, so the counts read partial. A subtest failure counts once,
for its test.

Nothing here changes a test's outcome or the exit status; every error writing
the report is swallowed. A unittest run started from inside another reported
process records nothing (``L9_ANALYZE_REPORT_OWNER``, shared with the pytest
plugin).
"""

from __future__ import annotations

import fnmatch
import json
import os
import sys
from typing import Any

SCHEMA = "l9.analyze-pytest-session/v2"
REPORT_ENV = "L9_ANALYZE_REPORT"
OWNER_ENV = "L9_ANALYZE_REPORT_OWNER"
RANK = {"errored": 3, "failed": 2, "skipped": 1, "passed": 0}


def runs_unittest(argv: list[str]) -> bool:
    """Whether the interpreter's own command line runs ``-m unittest``."""

    pairs = zip(argv, argv[1:])
    return any(flag == "-m" and module == "unittest" for flag, module in pairs) or (
        "-munittest" in argv
    )


#: pytest's default ``python_files``: a script with one of these names is a test
#: file, so a run of it is a test run whatever runner its ``__main__`` uses.
TEST_SCRIPT_NAMES = ("test_*.py", "*_test.py")
#: Interpreter options whose value is the next argument.
_VALUED_OPTIONS = frozenset({"-W", "-X", "--check-hash-based-pycs"})


#: A short-option cluster runs no script (``-c``/``-m``), takes the next
#: argument as its value (``-W``/``-X`` last), or is self-contained.
_NO_SCRIPT, _TAKES_VALUE, _SELF_CONTAINED = "no-script", "takes-value", "self-contained"


def _cluster(letters: str) -> str:
    """What one short-option cluster (``-BuWerror`` without the dash) does."""

    for index, letter in enumerate(letters):
        if letter in "cm":
            return _NO_SCRIPT
        if letter in "WX":
            return _TAKES_VALUE if index == len(letters) - 1 else _SELF_CONTAINED
    return _SELF_CONTAINED


def _script(argv: list[str]) -> str | None:
    """The script the interpreter's command line runs, or ``None`` when it runs
    a command (``-c``), a module (``-m``) or standard input instead."""

    args = iter(argv[1:])
    for arg in args:
        if arg == "--":
            return next(args, None)
        if arg == "-":
            return None
        if not arg.startswith("-"):
            return arg
        if arg in _VALUED_OPTIONS:
            kind = _TAKES_VALUE
        elif arg.startswith("--"):
            kind = _SELF_CONTAINED
        else:
            kind = _cluster(arg[1:])
        if kind == _NO_SCRIPT:
            return None
        if kind == _TAKES_VALUE:
            next(args, None)
    return None


def runs_test_script(argv: list[str]) -> bool:
    """Whether the interpreter's own command line runs a test file as a script."""

    script = _script(argv)
    if not script:
        return False
    name = os.path.basename(script)
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in TEST_SCRIPT_NAMES)


def _cases(test: Any) -> list[Any]:
    """Every test case in a suite, in order, without running anything."""

    if hasattr(test, "_tests"):
        return [case for child in test for case in _cases(child)]
    return [test]


def _parent(test: Any) -> Any:
    """A subtest's own test case; any other test as it is."""

    return getattr(test, "test_case", test)


def _exitstatus(result: Any) -> int:
    """unittest's own exit status: 1 on failure, 5 when nothing ran."""

    if not result.wasSuccessful():
        return 1
    return 0 if result.testsRun else 5


class _Outcomes:
    """One outcome per started test, the worst it reported."""

    def __init__(self, states: dict[int, str], items: dict[int, str]) -> None:
        self.states = states
        self.items = items
        self.holders = 0  # errors of a class or module setup, not of a test

    def mark(self, entries: list[Any], state: str) -> None:
        for entry in entries:
            key = id(_parent(entry[0] if isinstance(entry, tuple) else entry))
            current = self.states.get(key)
            if current is not None:
                if RANK[state] > RANK[current]:
                    self.states[key] = state
            elif key not in self.items and state == "errored":
                self.holders += 1

    def counts(self) -> dict[str, int]:
        counts = dict.fromkeys(RANK, 0)
        for state in self.states.values():
            counts[state] += 1
        return counts


class Reporter:
    """Names tests as pytest does and writes one session line per run."""

    def __init__(self, path: str, rootdir: str) -> None:
        self.path = path
        self.rootdir = rootdir

    def identity(self, test: Any) -> str | None:
        method = getattr(test, "_testMethodName", None)
        module = sys.modules.get(type(test).__module__)
        filename = getattr(module, "__file__", None)
        # A test class from unittest itself (a loader failure, a
        # FunctionTestCase) names no file of the repository.
        if not method or not filename or type(test).__module__.startswith("unittest."):
            return None
        relative = os.path.relpath(os.path.abspath(filename), self.rootdir)
        name = type(test).__qualname__.replace(".", "::")
        return f"{relative.replace(os.sep, '/')}::{name}::{method}"

    def identities(self, cases: list[Any]) -> tuple[dict[int, str], int]:
        """Each case's identity by object id, and the loader failures."""

        items: dict[int, str] = {}
        failed_imports = 0
        for case in cases:
            ident = self.identity(case)
            if ident is not None:
                items[id(case)] = ident
            elif type(case).__module__ == "unittest.loader":
                failed_imports += 1
        return items, failed_imports

    def line(self, cases: list[Any], started: set[int], result: Any) -> dict[str, Any]:
        items, failed_imports = self.identities(cases)
        outcomes = _Outcomes({key: "passed" for key in items if key in started}, items)
        outcomes.mark(result.skipped, "skipped")
        outcomes.mark(result.failures, "failed")
        outcomes.mark(result.unexpectedSuccesses, "failed")
        outcomes.mark(result.errors, "errored")
        counts = outcomes.counts()
        # An import failure is in result.errors too; it counts as a collection error.
        holders = max(outcomes.holders - failed_imports, 0)
        return {
            "schema": SCHEMA,
            "role": "session",
            "runner": "unittest",
            "pid": os.getpid(),
            "testrunuid": None,
            "xdist": False,
            "selected": len(items),
            "deselected": 0,
            "passed": counts["passed"],
            "failed": counts["failed"],
            "errored": counts["errored"] + holders,
            "skipped": counts["skipped"],
            "collection_errors": failed_imports,
            "exitstatus": _exitstatus(result),
            "items": sorted(set(items.values())),
            "rootdir": self.rootdir,
            "outcomes": self.outcomes(items, outcomes.states),
        }

    @staticmethod
    def outcomes(items: dict[int, str], states: dict[int, str]) -> dict[str, list[str]]:
        """The tests that did not pass, by outcome, as the pytest plugin
        writes them (``l9_analyze_report`` ``_Recorder.outcomes``).

        ``unreported`` is a test the runner was given and never started.
        Every other item passed.
        """

        listed: dict[str, list[str]] = {
            "failed": [],
            "errored": [],
            "skipped": [],
            "unreported": sorted({items[key] for key in items if key not in states}),
        }
        for key, state in states.items():
            if state != "passed":
                listed[state].append(items[key])
        for state in ("failed", "errored", "skipped"):
            listed[state] = sorted(set(listed[state]))
        return listed

    def write(self, record: dict[str, Any]) -> None:
        try:
            with open(self.path, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, sort_keys=True) + "\n")
        except (OSError, TypeError, ValueError):
            pass


WRAPPED = "_l9_analyze_wrapped"


def _wrap(runner_class: Any, reporter: Reporter) -> None:
    original = runner_class.run
    if getattr(original, WRAPPED, False):
        return  # another copy of this hook already reports this runner

    def run(self: Any, test: Any) -> Any:
        cases = _cases(test)
        started: set[int] = set()
        make_result = self._makeResult

        def tracked() -> Any:
            result = make_result()
            start = result.startTest

            def start_test(case: Any) -> None:
                started.add(id(_parent(case)))
                start(case)

            result.startTest = start_test
            return result

        own = self.__dict__.get("_makeResult")
        self._makeResult = tracked
        try:
            result = original(self, test)
        finally:
            if own is None:
                del self._makeResult
            else:
                self._makeResult = own
        try:
            reporter.write(reporter.line(cases, started, result))
        except Exception:  # noqa: BLE001 — the report never fails a run
            pass
        return result

    setattr(run, WRAPPED, True)
    runner_class.run = run


def install(argv: list[str] | None = None) -> bool:
    """Wrap unittest's runner when this process is a reported unittest run."""

    path = os.environ.get(REPORT_ENV, "").strip()
    command = list(getattr(sys, "orig_argv", []) if argv is None else argv)
    if not path or not (runs_unittest(command) or runs_test_script(command)):
        return False
    owner = os.environ.get(OWNER_ENV, "").strip()
    if owner and owner != str(os.getpid()):
        return False  # a unittest run started by a test, not the phase's own
    os.environ[OWNER_ENV] = str(os.getpid())
    import unittest.runner

    _wrap(unittest.runner.TextTestRunner, Reporter(path, os.getcwd()))
    return True

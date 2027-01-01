"""Structured pytest counts for the Analyze receipt (CORE-RECEIPT, l9-ci-core#447).

``run.py`` loads this plugin into every phase of a V2 contract
(``run_reported_phase``: ``l9_analyze_report`` in ``PYTEST_PLUGINS``, this
directory on ``PYTHONPATH``) and names a JSON Lines file in ``L9_ANALYZE_REPORT``. Each pytest
session appends one line when it finishes; ``tools/analyze_receipt.py`` reads
them. The report reads no log text, changes no test's outcome and no exit
status, and fails no run: every error writing it is swallowed, and a missing
report is recorded by the receipt as ``counts: unknown``.

Lines (schema ``l9.analyze-pytest-session/v2``; v1 lacked ``items`` and
``rootdir``):

``role: session``
    A controlling pytest process: ``selected`` (items run after deselection),
    ``deselected``, per-outcome counts, ``collection_errors``, ``exitstatus``,
    ``items`` (the sorted node ids of the selected items, so the receipt can
    compare them with the tests the revision defines) and ``rootdir`` (the
    directory those node ids are relative to) and ``outcomes`` (the node ids
    that did not pass, as ``failed``, ``errored``, ``skipped`` and
    ``unreported``, a selected item no report named; every other selected item
    passed. CI-SELECTIVE-REUSE L2: the per-test record a later run can reuse
    evidence from. A line written before it has no ``outcomes``), ``stopped`` (what
    ended the run before its end, one of ``STOPPED``, else ``null``). Under pytest-xdist ``selected`` comes from the workers'
    collection and ``deselected`` is ``null``: the workers deselect, and each
    writes its own ``worker`` line under the same ``testrunuid``.
``unended`` (only in a stopped session) names tests whose result is in and whose
    teardown, or their module's, was cut.
``role: worker``
    A pytest-xdist worker: ``selected`` and ``deselected`` only (the controller
    receives every test report and counts outcomes once).

Under pytest-xdist the line is written before the workers are torn down: a process that
dies there has already said what its tests did.
A session also keeps an empty file beside the report from its start to its end:
``<report>.<pid>.open`` until its line is written, then ``<report>.<pid>.ending``. One
that is left names a session that never ended: with ``.open`` what ran is unknown, with
``.ending`` the process died after its last test.

Per-file seconds (docs/pr-test-scope.md, 2026-12-29 and 2027-01-01). When
``L9_ANALYZE_FILE_SECONDS`` names a file, which ``run.py`` sets on no judged
event but a pull request that changes tests, a session appends one line there (schema
``l9.analyze-pytest-file-seconds/v1``): its ``pid`` and ``files``, the summed
setup, call and teardown seconds of each test file, keyed by the file part of
the node id. ``running`` beside it holds, by file, the seconds each test that had not
ended had already run. It names no test. The session line above is the same with or
without it.

A pytest started from inside another one (a test that runs pytest in a
subprocess) inherits the environment; it is recognised by
``L9_ANALYZE_REPORT_OWNER`` naming another process and records nothing, so a
suite's own fixtures never inflate its counts.

Coverage export (CORE-COV, docs/campaigns/cg-drain-12-16/lanes/CORE-COV.md).
When ``L9_ANALYZE_COVERAGE`` names a directory, which ``run.py`` sets for the
final test phase of a repository that uses pytest-cov, the phase's own pytest
session writes one Cobertura report there (``coverage-<pid>-<n>.xml``). The
consumer's Sonar step imports it, so no second test run exists. The export is
observational, like the counts: it never changes an option, an outcome, the
exit status or a coverage threshold, and any error writing it is swallowed.

* When the session already measures (pytest-cov's ``--cov``), the report is
  written from pytest-cov's combined data after its own reporting, so the
  repository's ``--cov-fail-under`` and reports are untouched.
* When the session does not measure, the plugin starts coverage.py itself with
  the repository's own configuration (``source``, ``omit``) and no data file,
  and writes only the XML report. It never calls ``report()``, so a configured
  ``fail_under`` cannot fail a run that did not ask for coverage.
* ``--no-cov`` (PR-TEST-SCOPE turns coverage off on a scoped pull request) is
  respected: nothing is measured or written.
* pytest-xdist: pytest-cov combines the workers' data in the controller, which
  writes the one report. Without pytest-cov, a distributing session is not
  measured (its tests run in the workers), so nothing is written rather than a
  report that reads as almost nothing covered.

Named files the scope deselects (docs/pr-test-scope.md, 2026-12-31). This and the order
below are the two things here that change what pytest does. A consumer's command can name test files that
Core's pull-request scope deselects whole. pytest never applies ``--ignore`` to a file its
command names, so it imported each of them only to drop its tests. In the phase's own
session and its xdist workers, those files leave the argument list before collection. The
tests that run are the same. Without Core's argsfile in ``PYTEST_ADDOPTS``, or below
pytest 9, nothing changes.

Tests first (docs/pr-test-scope.md, 2027-01-01). ``L9_ANALYZE_TESTS_FIRST`` is a JSON list
of absolute test files, which ``run.py`` sets for the always-run files and the test files a
pull request changes. Their tests go to the front after collection, in that order; the
others keep theirs. The argument order cannot do it: pytest 9 drops a file argument that a
later folder argument covers, so the folder's place decides. pytest-xdist would start its
larger groups before them, so that reordering is off for such a run (from 3.8 on).
Behind them, where the variable is set at all, come the tests the command itself names, then
the ones only the scope's argsfile adds.
"""

from __future__ import annotations

import importlib
import json
import os
import shlex
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMA = "l9.analyze-pytest-session/v2"
REPORT_ENV = "L9_ANALYZE_REPORT"
OWNER_ENV = "L9_ANALYZE_REPORT_OWNER"
PLUGINS_ENV = "PYTEST_PLUGINS"
PLUGIN_NAME = "l9_analyze_report"
COVERAGE_ENV = "L9_ANALYZE_COVERAGE"
FILE_SECONDS_SCHEMA = "l9.analyze-pytest-file-seconds/v1"
FILE_SECONDS_ENV = "L9_ANALYZE_FILE_SECONDS"
FIRST_ENV = "L9_ANALYZE_TESTS_FIRST"
#: How the pull-request scope reaches pytest: an ``@argsfile`` of this name
#: (tools/pr_test_scope.py ``ARGSFILE_NAME``) in this variable (run.py ``TEST_SCOPE_ENV``).
SCOPE_ENV = "PYTEST_ADDOPTS"
SCOPE_ARGSFILE = "l9-pr-test-scope.args"
DESELECT = "--deselect="
#: The first pytest whose collection does not depend on what stands between two arguments.
#: Before it, ``FILE`` directly followed by ``FILE::test`` collects that one test only, so
#: taking a deselected file out from between them would lose selected tests.
ORDER_FREE_PYTEST = 9
#: pytest-xdist sets this in every worker before the worker's pytest starts.
XDIST_WORKER_ENV = "PYTEST_XDIST_WORKER"
#: ``stopped``: an interrupt (Ctrl-C, or Core at a phase's ceiling); ``pytest.exit``;
#: collection errors; or the run's own stop condition (``--maxfail``, ``-x``).
STOPPED = ("interrupt", "exit", "collection", "limit")
#: The name pytest-cov registers its plugin under when ``--cov`` is given.
PYTEST_COV_PLUGIN = "_cov"


def _hook(**options: bool) -> Any:
    """A hook marked with pluggy's ``options``."""

    try:
        pluggy = importlib.import_module("pluggy")
    except ImportError:  # imported outside pytest, by Core's own tests
        return lambda function: function
    return pluggy.HookimplMarker("pytest")(**options)


def _tests_first(config: Any) -> list[str]:
    """The files whose tests run before every other, for this session and its workers."""

    try:
        files = json.loads(os.environ.get(FIRST_ENV) or "[]")
    except ValueError:
        return []
    if not isinstance(files, list) or not files:
        return []
    if hasattr(getattr(config, "option", None), "loadscopereorder"):
        config.option.loadscopereorder = False
    return [os.path.realpath(str(path)) for path in files]


def _own_arguments(config: Any) -> list[str]:
    """The files and folders the phase's own command names, without what the scope adds."""

    try:
        given = set(config.args)
        start = str(config.invocation_params.dir)
        words = [str(word) for word in config.invocation_params.args]
    except (AttributeError, TypeError):
        return []
    # A word pytest took as a test argument; the value of an option is none.
    named = [
        word.partition("[")[0].partition("::")[0] for word in words if word in given
    ]
    return [os.path.realpath(os.path.join(start, word)) for word in named]


def _forget_plugin(config: Any) -> None:
    """Drop this plugin from ``PYTEST_PLUGINS`` once it is loaded.

    Every process a test starts inherits the environment, and a test that
    starts its own pytest with its own ``PYTHONPATH`` cannot import this
    module: it would fail on ``Error importing plugin``. The one process that
    still needs the name is a controller distributing to pytest-xdist workers,
    which it starts later; each worker drops it in turn.
    """

    if getattr(config, "workerinput", None) is None:
        option = getattr(config, "option", None)
        distributing = getattr(option, "dist", "no") not in (None, "no")
        if config.pluginmanager.hasplugin("xdist") and distributing:
            return
    names = [
        name.strip()
        for name in os.environ.get(PLUGINS_ENV, "").split(",")
        if name.strip() and name.strip() != PLUGIN_NAME
    ]
    if names:
        os.environ[PLUGINS_ENV] = ",".join(names)
    else:
        os.environ.pop(PLUGINS_ENV, None)


def _scope_deselected() -> set[str]:
    """The test files Core's pull-request scope deselects whole; empty without a scope."""

    files: set[str] = set()
    for word in shlex.split(os.environ.get(SCOPE_ENV, "")):
        if word.startswith("@") and os.path.basename(word) == SCOPE_ARGSFILE:
            lines = Path(word[1:]).read_text(encoding="utf-8").splitlines()
            files.update(x[len(DESELECT) :] for x in lines if x.startswith(DESELECT))
    return files


def _drop_deselected_files(config: Any) -> None:
    """Take the named files the scope deselects whole out of pytest's arguments.

    ``--deselect`` compares node ids, whose file part is relative to pytest's root, so an
    argument goes only when its file has exactly that id. A folder, a file that does not
    exist and anything unexpected stay: pytest then does what it did before. So does a
    pytest older than ``ORDER_FREE_PYTEST``, or one that does not say its version.
    """

    try:
        if importlib.import_module("pytest").version_tuple[0] < ORDER_FREE_PYTEST:
            return
        dropped = _scope_deselected() & set(config.option.deselect or ())
        if not dropped or config.option.pyargs:
            return
        start = str(config.invocation_params.dir)
        kept = []
        for argument in config.args:
            named = argument.partition("[")[0].partition("::")[0]
            file = Path(os.path.abspath(os.path.join(start, named)))
            inside = file.is_relative_to(config.rootpath) and file.is_file()
            if (
                not inside
                or file.relative_to(config.rootpath).as_posix() not in dropped
            ):
                kept.append(argument)
    except (AttributeError, ImportError, LookupError, OSError, TypeError, ValueError):
        return
    # With no argument left pytest would collect its whole ``testpaths`` instead.
    if kept:
        config.args = kept


class _Recorder:
    def __init__(self, path: str, role: str, testrunuid: str | None) -> None:
        self.path = path
        self.role = role
        self.testrunuid = testrunuid
        self.selected: int | None = None
        self.deselected = 0
        self.collection_errors = 0
        self.xdist = False
        self.rootdir: str | None = None
        self.items: set[str] = set()
        self.first: list[str] = []
        self.own: list[str] = []
        self.results: dict[str, str] = {}
        self.run: Any = None
        self.interrupt: str | None = None
        self.stopped: str | None = None
        self.written = False
        self.seconds_path = (
            os.environ.get(FILE_SECONDS_ENV, "").strip() if role == "session" else ""
        )
        self.seconds: dict[str, float] = {}
        # The tests that began and have not ended: when, and the seconds reported so far.
        self.begun: dict[str, list[float]] = {}
        # Beside the report until the session ends. A session killed before that
        # leaves it, so nobody reads an absent line as no session or no failure.
        self.marker = f"{path}.{os.getpid()}.open" if role == "session" else ""
        if self.marker:
            try:
                with open(self.marker, "w", encoding="utf-8"):
                    pass
            except OSError:
                pass

    def outcome(self, report: Any) -> None:
        nodeid = str(report.nodeid)
        current = self.results.get(nodeid)
        when = report.when
        if report.failed:
            state = "failed" if when == "call" else "errored"
        elif report.skipped:
            state = "skipped"
        elif when == "call":
            state = "passed"
        else:
            return
        # An error in setup or teardown outranks the call's own outcome, and a
        # failure outranks a pass; a skip in setup stands for the whole test.
        rank = {"errored": 3, "failed": 2, "skipped": 1, "passed": 0}
        if current is None or rank[state] > rank[current]:
            self.results[nodeid] = state

    def timing(self, report: Any) -> None:
        """Add one report's seconds to its test file; never raises."""

        if not self.seconds_path:
            return
        try:
            name = str(report.nodeid).split("::", 1)[0]
            spent = float(report.duration)
        except (AttributeError, TypeError, ValueError):
            return
        if name and spent >= 0:
            self.seconds[name] = self.seconds.get(name, 0.0) + spent
            if str(report.nodeid) in self.begun:
                self.begun[str(report.nodeid)][1] += spent

    def running(self) -> dict[str, list[float]]:
        """By file, what each test that has not ended had run beyond its reports."""

        found: dict[str, list[float]] = {}
        for nodeid, (start, reported) in sorted(self.begun.items()):
            spent = max(0.0, time.monotonic() - start - reported)
            found.setdefault(nodeid.split("::", 1)[0], []).append(round(spent, 3))
        return found

    def write_seconds(self) -> None:
        if not self.seconds_path:
            return
        path, self.seconds_path = self.seconds_path, ""  # once a session
        try:
            line = {
                "schema": FILE_SECONDS_SCHEMA,
                "pid": os.getpid(),
                "files": {
                    name: round(spent, 3)
                    for name, spent in sorted(self.seconds.items())
                },
            }
            if running := self.running():
                line["running"] = running
            with open(path, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(line, sort_keys=True) + "\n")
        except (OSError, TypeError, ValueError):
            pass

    def line(self, exitstatus: Any) -> dict[str, Any]:
        counts = {"passed": 0, "failed": 0, "errored": 0, "skipped": 0}
        for state in self.results.values():
            counts[state] += 1
        record: dict[str, Any] = {
            "schema": SCHEMA,
            "role": self.role,
            "pid": os.getpid(),
            "testrunuid": self.testrunuid,
            "xdist": self.xdist,
            "selected": self.selected,
            "deselected": None
            if (self.xdist and self.role == "session")
            else self.deselected,
        }
        if self.role == "session":
            record.update(counts)
            record["collection_errors"] = self.collection_errors
            record["exitstatus"] = int(exitstatus)
            record["items"] = sorted(self.items)
            record["rootdir"] = self.rootdir
            record["outcomes"] = self.outcomes()
            record["stopped"] = self.stopped
            if self.stopped and (unended := sorted(self.begun.keys() & self.results)):
                # Their own result is in, and their teardown, the module's too, is not.
                record["unended"] = unended
        return record

    def outcomes(self) -> dict[str, list[str]]:
        """The node ids that did not pass, by outcome.

        ``unreported`` is a selected item no test report named: the session
        ended before it ran. Every other selected item passed. A node id that
        reported without being a selected item (a report pytest attributes to
        a collector) is listed under its outcome all the same.
        """

        listed: dict[str, list[str]] = {
            "failed": [],
            "errored": [],
            "skipped": [],
            "unreported": sorted(self.items - set(self.results)),
        }
        for nodeid, state in sorted(self.results.items()):
            if state != "passed":
                listed[state].append(nodeid)
        return listed

    def stop(self) -> None:
        """Name what ended the run early, from pytest's own state, never its text."""

        if self.interrupt == "Interrupted":
            # pytest's own: collection errors, or under xdist a stop condition.
            self.stopped = (
                "collection" if self.collection_errors and not self.results else "limit"
            )
        elif self.interrupt is not None:
            self.stopped = "exit" if self.interrupt == "Exit" else "interrupt"
        elif getattr(self.run, "shouldfail", False) or getattr(
            self.run, "shouldstop", False
        ):
            self.stopped = "limit"

    def write(self, exitstatus: Any) -> None:
        if self.written:
            return
        self.stop()
        try:
            text = json.dumps(self.line(exitstatus), sort_keys=True) + "\n"
            with open(self.path, "a", encoding="utf-8") as stream:
                stream.write(text)
            self.written = True
            if self.marker:
                ending = self.marker.removesuffix(".open") + ".ending"
                os.replace(self.marker, ending)
                self.marker = ending
        except (OSError, TypeError, ValueError):
            pass

    def close(self) -> None:
        """The session ended. Without its line the marker stays: nothing says how."""

        if self.marker and self.written:
            try:
                os.unlink(self.marker)
            except OSError:
                pass


_RECORDER: _Recorder | None = None


class _CoverageExport:
    """One session's Cobertura export: ``own`` is the coverage.py this plugin
    started, or ``None`` when pytest-cov measures the session."""

    def __init__(self, directory: str, own: Any) -> None:
        self.directory = directory
        self.own = own
        self.config: Any = None

    def measured(self) -> Any:
        """The Coverage object holding the session's data, or ``None``."""

        if self.own is not None:
            return self.own
        manager = getattr(self.config, "pluginmanager", None)
        if manager is None:
            return None
        cov_plugin = manager.getplugin(PYTEST_COV_PLUGIN)
        controller = getattr(cov_plugin, "cov_controller", None)
        return getattr(controller, "cov", None)

    def write(self) -> None:
        path = os.path.join(
            self.directory, f"coverage-{os.getpid()}-{uuid.uuid4().hex[:12]}.xml"
        )
        try:
            if self.own is not None:
                self.own.stop()
            cov = self.measured()
            if cov is None:
                return
            os.makedirs(self.directory, exist_ok=True)
            cov.xml_report(outfile=path, ignore_errors=True)
        except Exception:
            # Any error: the export never fails a session.
            try:
                os.unlink(path)
            except OSError:
                pass


_COVERAGE: _CoverageExport | None = None


def _start_own_coverage() -> Any:
    """coverage.py with the repository's configuration and no data file."""

    try:
        # The consumer's coverage.py (pytest-cov's dependency), resolved at run
        # time: it is not a dependency of Core, which loads this plugin only.
        coverage = importlib.import_module("coverage")
        cov = coverage.Coverage(data_file=None)
        cov.start()
    except Exception:
        # No coverage.py, or a configuration it rejects: nothing is exported.
        return None
    return cov


def pytest_load_initial_conftests(early_config: Any) -> None:
    """Decide the coverage export before any conftest or test module imports.

    pluggy passes a hook only the arguments it names, so ``parser`` and
    ``args`` are not taken: the decision reads the parsed options alone.
    """

    global _COVERAGE
    _COVERAGE = None
    directory = os.environ.get(COVERAGE_ENV, "").strip()
    if not directory or os.environ.get(XDIST_WORKER_ENV):
        return
    owner = os.environ.get(OWNER_ENV, "").strip()
    if owner and owner != str(os.getpid()):
        return  # a pytest run by a test, not the phase's own session
    options = getattr(early_config, "known_args_namespace", None)
    if getattr(options, "no_cov", False):
        return  # coverage is off for this session (the pull-request scope)
    if getattr(options, "cov_source", None):
        _COVERAGE = _CoverageExport(directory, None)
        return
    distributing = getattr(options, "dist", "no") not in (None, "no") or bool(
        getattr(options, "numprocesses", None)
    )
    if distributing:
        return
    own = _start_own_coverage()
    if own is not None:
        _COVERAGE = _CoverageExport(directory, own)


def pytest_configure(config: Any) -> None:
    global _RECORDER
    if _COVERAGE is not None:
        _COVERAGE.config = config
    _forget_plugin(config)
    path = os.environ.get(REPORT_ENV, "").strip()
    if not path:
        return
    own = _own_arguments(config) if FIRST_ENV in os.environ else []
    workerinput = getattr(config, "workerinput", None)
    if workerinput is not None:
        _RECORDER = _Recorder(path, "worker", str(workerinput.get("testrunuid") or ""))
        _drop_deselected_files(config)  # a worker parses the command line itself
        _RECORDER.first = _tests_first(config)
        _RECORDER.own = own
        return
    owner = os.environ.get(OWNER_ENV, "").strip()
    if owner and owner != str(os.getpid()):
        return  # a pytest run by a test, not the phase's own session
    os.environ[OWNER_ENV] = str(os.getpid())
    _RECORDER = _Recorder(path, "session", None)
    _drop_deselected_files(config)
    _RECORDER.first = _tests_first(config)
    _RECORDER.own = own
    root = getattr(config, "rootpath", None) or getattr(config, "rootdir", None)
    _RECORDER.rootdir = None if root is None else str(root)
    manager = config.pluginmanager
    if manager.hasplugin("xdist") and not manager.hasplugin("l9_analyze_report_xdist"):
        manager.register(_XdistHooks(), "l9_analyze_report_xdist")


def pytest_sessionstart(session: Any) -> None:
    if _RECORDER is not None:
        _RECORDER.run = session


def pytest_deselected(items: Any) -> None:
    if _RECORDER is not None:
        _RECORDER.deselected += len(items)


@_hook(trylast=True)  # after pytest's own fixture order and the repository's hooks
def pytest_collection_modifyitems(items: Any) -> None:
    if _RECORDER is None or not (_RECORDER.first or _RECORDER.own):
        return
    place = {path: number for number, path in enumerate(_RECORDER.first)}
    last, own = len(place), _RECORDER.own

    def order(item: Any) -> tuple[int, bool]:
        path = os.path.realpath(str(getattr(item, "path", "")))
        named = any(path == one or path.startswith(one + os.sep) for one in own)
        return place.get(path, last), not named

    items.sort(key=order)


def pytest_collection_finish(session: Any) -> None:
    if _RECORDER is not None:
        _RECORDER.selected = len(session.items)
        if _RECORDER.role == "session" and not _RECORDER.xdist:
            _RECORDER.items.update(str(item.nodeid) for item in session.items)


def pytest_collectreport(report: Any) -> None:
    if _RECORDER is not None and _RECORDER.role == "session" and report.failed:
        _RECORDER.collection_errors += 1


def pytest_runtest_logstart(nodeid: Any) -> None:
    if _RECORDER is not None and _RECORDER.role == "session":
        _RECORDER.begun[str(nodeid)] = [time.monotonic(), 0.0]


def pytest_runtest_logreport(report: Any) -> None:
    if _RECORDER is not None and _RECORDER.role == "session":
        _RECORDER.timing(report)
        _RECORDER.outcome(report)
        if report.when == "teardown":
            _RECORDER.begun.pop(str(report.nodeid), None)


def pytest_keyboard_interrupt(excinfo: Any) -> None:
    # KeyboardInterrupt, pytest's Exit, or its own Session.Interrupted.
    if _RECORDER is not None:
        _RECORDER.interrupt = type(excinfo.value).__name__


def pytest_sessionfinish(exitstatus: Any) -> None:
    # pluggy passes a hook only the arguments it names.
    global _COVERAGE
    if _RECORDER is not None:
        _RECORDER.write(exitstatus)
        _RECORDER.close()
        _RECORDER.write_seconds()
    if _COVERAGE is not None:
        export, _COVERAGE = _COVERAGE, None
        export.write()


class _XdistHooks:
    """The hooks a session needs beside pytest-xdist, registered only when it is loaded.

    ``pytest_xdist_node_collection_finished`` exists only with xdist installed, so it
    cannot be a plain module hook; registering it in ``pytest_configure`` needs no
    import of pytest.
    """

    @_hook(tryfirst=True)
    def pytest_sessionfinish(self, exitstatus: Any) -> None:
        # xdist waits for its workers in this hook, and a phase stopped at its
        # ceiling can be killed while it does: say first what the tests did.
        if _RECORDER is not None:
            _RECORDER.write(exitstatus)
            _RECORDER.write_seconds()

    def pytest_xdist_node_collection_finished(self, node: Any, ids: Any) -> None:
        if _RECORDER is None or _RECORDER.role != "session":
            return
        _RECORDER.xdist = True
        _RECORDER.items.update(str(nodeid) for nodeid in ids)
        count = len(ids)
        if _RECORDER.selected is None or count > _RECORDER.selected:
            _RECORDER.selected = count
        workerinput = getattr(node, "workerinput", {}) or {}
        _RECORDER.testrunuid = str(workerinput.get("testrunuid") or "") or None

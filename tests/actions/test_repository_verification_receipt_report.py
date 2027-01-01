"""CORE-RECEIPT (l9-ci-core#447): the structured report repository verification
writes for the Analyze receipt.

The final test phase runs with the ``l9_analyze_report`` pytest plugin
(``PYTEST_PLUGINS``, never ``PYTEST_ADDOPTS``, which the test scope owns) and
records its scope decision. A consumer whose pytest cannot import the plugin is
run again without it, so the report never changes what a phase runs or how it
is judged.

Core's own CI interpreter has no pytest (its suite is unittest), so the
contract is tested without it:

* ``PluginHookTests`` call the plugin's hooks in-process with stand-ins for
  pytest's config, items and reports (the plugin imports nothing from pytest).
* ``ReportedPhaseTests`` run the phase with ``DRIVER``, a stand-in for pytest
  that loads ``PYTEST_PLUGINS`` the way pytest does (the same ``ImportError``
  message when a plugin cannot be imported) and calls the hooks.
* ``RealPytestTests`` run real pytest where it is installed.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import os
import shlex
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github" / "actions" / "run-repository-verification"
RUNNER = ACTION / "run.py"
PLUGIN = ACTION / "pytest_report" / "l9_analyze_report.py"
WRITER = ROOT / "tools" / "analyze_receipt.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


runner = _load("l9_verify_receipt_report", RUNNER)
writer = _load("l9_analyze_receipt_for_report", WRITER)
plugin = _load("l9_analyze_report_under_test", PLUGIN)

HAS_PYTEST = importlib.util.find_spec("pytest") is not None

# A stand-in for pytest's plugin loading and hook calls. It imports each module
# PYTEST_PLUGINS names exactly as pytest does (an unimportable one is the same
# `Error importing plugin` failure) and drives the hooks for the outcomes in its
# first argument: a JSON list of [nodeid, when, outcome] reports, plus a
# deselected count. It exits 1 when a report failed, as pytest does.
DRIVER = textwrap.dedent(
    """
    import importlib
    import json
    import os
    import sys
    import types

    spec = json.loads(sys.argv[1])
    plugins = []
    for name in filter(None, os.environ.get("PYTEST_PLUGINS", "").split(",")):
        try:
            plugins.append(importlib.import_module(name))
        except ImportError as error:
            print(f'ImportError: Error importing plugin "{name}": {error}')
            sys.exit(4)
    print("addopts=" + os.environ.get("PYTEST_ADDOPTS", ""))

    class Manager:
        def hasplugin(self, name):
            return False

        def register(self, plugin, name):
            pass

    config = types.SimpleNamespace(pluginmanager=Manager())

    def call(hook, **kwargs):
        for module in plugins:
            function = getattr(module, hook, None)
            if function is not None:
                function(**kwargs)

    call("pytest_configure", config=config)
    call("pytest_deselected", items=[object()] * spec["deselected"])
    nodeids = sorted({nodeid for nodeid, _when, _outcome in spec["reports"]})
    call("pytest_collection_finish", session=types.SimpleNamespace(
        items=[types.SimpleNamespace(nodeid=nodeid) for nodeid in nodeids]))
    failed = False
    for nodeid, when, outcome in spec["reports"]:
        failed = failed or outcome == "failed"
        report = types.SimpleNamespace(
            nodeid=nodeid, when=when, failed=outcome == "failed",
            skipped=outcome == "skipped", passed=outcome == "passed",
        )
        call("pytest_runtest_logreport", report=report)
    call("pytest_sessionfinish", exitstatus=1 if failed else 0)
    sys.exit(1 if failed else 0)
    """
)
REPORTS = [
    ["t::a", "call", "passed"],
    ["t::b", "call", "failed"],
    ["t::c", "setup", "skipped"],
    ["t::d", "setup", "failed"],
    ["t::e", "call", "passed"],
    ["t::e", "teardown", "failed"],
]


def item(nodeid: str) -> Any:
    """A collected pytest item: the plugin reads only its node id."""
    return types.SimpleNamespace(nodeid=nodeid)


def report(nodeid: str, when: str, outcome: str) -> Any:
    return types.SimpleNamespace(
        nodeid=nodeid,
        when=when,
        failed=outcome == "failed",
        skipped=outcome == "skipped",
        passed=outcome == "passed",
    )


class _Manager:
    def __init__(self, *present: str) -> None:
        self.present = set(present)
        self.registered: list[tuple[Any, str]] = []

    def hasplugin(self, name: str) -> bool:
        return name in self.present or any(n == name for _p, n in self.registered)

    def register(self, plugin_object: Any, name: str) -> None:
        self.registered.append((plugin_object, name))


class PluginCase:
    """What the tests of the plugin's hooks share; each is also a ``TestCase``."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "sessions.jsonl"
        patcher = unittest.mock.patch.dict(
            os.environ, {plugin.REPORT_ENV: str(self.path)}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(plugin.OWNER_ENV, None)
        self.addCleanup(setattr, plugin, "_RECORDER", None)
        plugin._RECORDER = None

    def lines(self) -> list[dict[str, Any]]:
        return writer.read_sessions(self.path) if self.path.exists() else []

    def configure(
        self,
        *present: str,
        workerinput: dict[str, Any] | None = None,
        dist: str | None = None,
    ) -> _Manager:
        manager = _Manager(*present)
        config = types.SimpleNamespace(pluginmanager=manager)
        if dist is not None:
            config.option = types.SimpleNamespace(dist=dist)
        if workerinput is not None:
            config.workerinput = workerinput
        plugin.pytest_configure(config)
        return manager


class PluginHookTests(PluginCase, unittest.TestCase):
    def test_the_plugin_leaves_no_trace_for_processes_the_tests_start(self) -> None:
        # A test that starts its own pytest with its own PYTHONPATH inherits
        # PYTEST_PLUGINS; it must not name a plugin that process cannot import.
        for present, workerinput, kept in (
            ((), None, False),
            (("xdist",), None, True),  # the controller's workers still need it
            (("xdist",), {"testrunuid": "u"}, False),
        ):
            with self.subTest(present=present, worker=workerinput is not None):
                os.environ["PYTEST_PLUGINS"] = "other,l9_analyze_report"
                os.environ.pop(plugin.OWNER_ENV, None)
                self.configure(*present, workerinput=workerinput, dist="load")
                expected = "other,l9_analyze_report" if kept else "other"
                self.assertEqual(expected, os.environ["PYTEST_PLUGINS"])
        os.environ["PYTEST_PLUGINS"] = "l9_analyze_report"
        os.environ.pop(plugin.OWNER_ENV, None)
        self.configure("xdist", dist="no")  # xdist installed, not distributing
        self.assertIsNone(os.environ.get("PYTEST_PLUGINS"))

    def test_a_session_counts_each_test_once_by_its_worst_report(self) -> None:
        self.configure()
        plugin.pytest_deselected(items=[1, 2])
        plugin.pytest_collection_finish(
            session=types.SimpleNamespace(items=[item(name) for name in "abcde"])
        )
        plugin.pytest_collectreport(report=report("t", "collect", "failed"))
        for nodeid, when, outcome in REPORTS:
            plugin.pytest_runtest_logreport(report=report(nodeid, when, outcome))
        plugin.pytest_sessionfinish(exitstatus=1)
        [line] = self.lines()
        self.assertEqual(
            {"role": "session", "selected": 5, "deselected": 2, "passed": 1, "failed": 1,
             "errored": 2, "skipped": 1, "collection_errors": 1, "exitstatus": 1, "xdist": False},
            {k: line[k] for k in ("role", "selected", "deselected", "passed", "failed",
                                  "errored", "skipped", "collection_errors", "exitstatus", "xdist")},
        )  # fmt: skip
        self.assertEqual(list("abcde"), line["items"])
        self.assertEqual("l9.analyze-pytest-session/v2", line["schema"])
        # CI-SELECTIVE-REUSE L2: which tests did not pass, by node id.
        outcomes = line["outcomes"]
        self.assertEqual(
            {"failed": 1, "errored": 2, "skipped": 1},
            {key: len(outcomes[key]) for key in ("failed", "errored", "skipped")},
        )
        reported = {nodeid for nodeid, _when, _outcome in REPORTS}
        self.assertEqual(sorted(set("abcde") - reported), outcomes["unreported"])
        not_passed = {
            nodeid
            for key in ("failed", "errored", "skipped")
            for nodeid in outcomes[key]
        }
        self.assertEqual(line["passed"], len(reported - not_passed))
        counts = writer.summarise(self.lines(), "full")
        self.assertEqual(
            (7, 5, 3), (counts["collected"], counts["executed"], counts["errored"])
        )

    def test_without_a_report_path_nothing_is_recorded(self) -> None:
        del os.environ[plugin.REPORT_ENV]
        self.configure()
        self.assertIsNone(plugin._RECORDER)
        plugin.pytest_deselected(items=[1])
        plugin.pytest_sessionfinish(exitstatus=0)
        self.assertEqual([], self.lines())

    def test_a_pytest_run_by_a_test_records_nothing(self) -> None:
        os.environ[plugin.OWNER_ENV] = str(os.getpid() + 1)
        self.configure()
        self.assertIsNone(plugin._RECORDER)

    def test_the_session_marks_itself_the_owner(self) -> None:
        self.configure()
        self.assertEqual(str(os.getpid()), os.environ[plugin.OWNER_ENV])

    def test_an_xdist_worker_records_its_selection_only(self) -> None:
        self.configure(workerinput={"testrunuid": "u1"})
        plugin.pytest_deselected(items=[1, 2, 3])
        plugin.pytest_collection_finish(
            session=types.SimpleNamespace(items=[item("a")])
        )
        plugin.pytest_runtest_logreport(report=report("t::a", "call", "passed"))
        plugin.pytest_sessionfinish(exitstatus=0)
        [line] = self.lines()
        self.assertEqual(("worker", "u1", 1, 3), (line["role"], line["testrunuid"], line["selected"], line["deselected"]))  # fmt: skip
        self.assertNotIn("passed", line)

    def test_the_xdist_controller_hook_is_registered_only_with_xdist(self) -> None:
        self.assertEqual([], self.configure().registered)
        plugin._RECORDER = None
        os.environ.pop(plugin.OWNER_ENV, None)
        manager = self.configure("xdist")
        [(hooks, name)] = manager.registered
        self.assertEqual("l9_analyze_report_xdist", name)
        node = types.SimpleNamespace(workerinput={"testrunuid": "u2"})
        hooks.pytest_xdist_node_collection_finished(node=node, ids=["a", "b"])
        hooks.pytest_xdist_node_collection_finished(node=node, ids=["a"])
        plugin.pytest_sessionfinish(exitstatus=0)
        [line] = self.lines()
        self.assertEqual((True, 2, "u2", None), (line["xdist"], line["selected"], line["testrunuid"], line["deselected"]))  # fmt: skip
        # The controller collects nothing itself: the identities are the workers'.
        self.assertEqual(["a", "b"], line["items"])

    def test_a_write_error_never_fails_the_session(self) -> None:
        os.environ[plugin.REPORT_ENV] = str(self.path.parent / "missing" / "x.jsonl")
        self.configure()
        plugin.pytest_sessionfinish(exitstatus=0)  # no exception


class SessionEndTests(PluginCase, unittest.TestCase):
    """How a session ended, and that it says so before xdist waits for its workers."""

    def start(self, *present: str, **state: Any) -> _Manager:
        manager = self.configure(*present)
        plugin.pytest_sessionstart(session=types.SimpleNamespace(**state))
        plugin.pytest_collection_finish(
            session=types.SimpleNamespace(items=[item(name) for name in "abc"])
        )
        plugin.pytest_runtest_logreport(report=report("a", "call", "passed"))
        return manager

    def open_sessions(self) -> list[str]:
        return sorted(p.suffix for p in self.path.parent.glob("sessions.jsonl.*"))

    def test_the_line_is_written_before_xdist_ends_the_session(self) -> None:
        # Real pluggy, and a plugin registered after ours, which it calls first: xdist's
        # own place. What it sees is what a process killed there leaves behind.
        try:
            import pluggy
        except ImportError:
            self.skipTest("pluggy is not installed in this interpreter")
        [(hooks, _name)] = self.start("xdist").registered
        seen: list[tuple[int, list[str]]] = []

        class Dsession:
            @pluggy.HookimplMarker("pytest")
            def pytest_sessionfinish(inner) -> None:  # noqa: N805
                seen.append((len(self.lines()), self.open_sessions()))

        class Spec:
            @pluggy.HookspecMarker("pytest")
            def pytest_sessionfinish(self, exitstatus: int) -> None: ...

        manager = pluggy.PluginManager("pytest")
        manager.add_hookspecs(Spec)
        manager.register(hooks)
        manager.register(Dsession())
        manager.hook.pytest_sessionfinish(exitstatus=2)
        self.assertEqual([(1, [".ending"])], seen, "its line, and not yet its end")
        plugin.pytest_sessionfinish(exitstatus=2)
        self.assertEqual((1, []), (len(self.lines()), self.open_sessions()))

    def test_a_session_says_it_is_open_until_it_ends(self) -> None:
        for _ in range(2):  # and again for a second session of the same process
            self.start()
            self.assertEqual([".open"], self.open_sessions())
            plugin.pytest_sessionfinish(exitstatus=0)
            self.assertEqual([], self.open_sessions())

    def test_what_stopped_a_run_is_recorded(self) -> None:
        class Exit(Exception): ...

        class Interrupted(KeyboardInterrupt): ...

        for expected, state, raised, errors in (
            (None, {}, None, 0),
            ("limit", {"shouldfail": "stopping after 1 failures"}, None, 0),
            ("limit", {"shouldstop": "x"}, None, 0),
            ("interrupt", {}, KeyboardInterrupt(), 0),
            ("exit", {}, Exit("a reason nobody should copy"), 0),
            ("limit", {}, Interrupted("stopping after 1 failures"), 0),
        ):
            with self.subTest(expected=expected, state=state, raised=raised):
                self.path.unlink(missing_ok=True)
                self.start(**state)
                if raised is not None:
                    plugin.pytest_keyboard_interrupt(
                        types.SimpleNamespace(value=raised)
                    )
                plugin.pytest_sessionfinish(exitstatus=2)
                [line] = self.lines()
                self.assertEqual(expected, line["stopped"])
                self.assertNotIn("nobody should copy", json.dumps(line))

    def test_a_run_that_collection_errors_stopped_says_so(self) -> None:
        class Interrupted(KeyboardInterrupt): ...

        self.configure()
        plugin.pytest_collectreport(report=report("t", "collect", "failed"))
        plugin.pytest_keyboard_interrupt(types.SimpleNamespace(value=Interrupted()))
        plugin.pytest_sessionfinish(exitstatus=2)
        self.assertEqual("collection", self.lines()[0]["stopped"])

    def test_every_stop_has_words_in_the_receipt(self) -> None:
        self.assertEqual(set(plugin.STOPPED), set(writer.STOPPED_BY))


def _main_stopped_without_failure(report: Path, name: str) -> bool:
    """How main judged a stop before l9-ci-core#865 (9c9f77a7), kept to compare with."""

    try:
        if any(report.glob(f"{name}.*.open")):
            return False
        text = (report / name).read_text(encoding="utf-8")
        lines = [json.loads(line) for line in text.splitlines() if line.strip()]
        sessions = [line for line in lines if line["role"] == "session"]
        return bool(sessions) and all(
            line["exitstatus"] in {0, 2, 5}
            and line["failed"] == line["errored"] == line["collection_errors"] == 0
            for line in sessions
        )
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
        return False


class StoppedPhaseEvidenceTests(unittest.TestCase):
    """What run.py may conclude from the sessions of a phase it stopped."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.report = Path(temp.name) / runner.ANALYZE_REPORT_DIR
        self.report.mkdir()
        patcher = unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": temp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.name = runner.phase_report_file("test")

    def evidence(self, *left: str, **fields: Any) -> tuple[bool, int | None]:
        line = {
            "role": "session", "exitstatus": 2, "passed": 6,
            "failed": 0, "errored": 0, "collection_errors": 0, **fields,
        }  # fmt: skip
        (self.report / self.name).write_text(json.dumps(line) + "\n")
        for state in left:
            (self.report / f"{self.name}.1.{state}").touch()
        return runner.stopped_without_failure("test"), runner.stopped_counts("test")[0]

    def test_no_stop_is_deferred_that_main_failed(self) -> None:
        # Every state of the evidence, one and two sessions: this may only be stricter.
        lines: list[str | None] = [None, "{", "[]"]
        for exitstatus, failed, stopped in itertools.product(
            (0, 1, 2, 3, 5, None), (0, 1), (None, "interrupt", "limit", "exit")
        ):
            line = {"role": "session", "exitstatus": exitstatus, "failed": failed,
                    "errored": 0, "collection_errors": 0, "passed": 1, "stopped": stopped}  # fmt: skip
            lines.append(json.dumps(line))
        stricter = 0
        path = self.report / self.name
        for left in ("", "open", "ending"):
            for file in self.report.glob(f"{self.name}.*"):
                file.unlink()
            if left:
                (self.report / f"{self.name}.1.{left}").touch()
            for written in [(line,) for line in lines] + list(
                itertools.product(lines, lines)
            ):
                text = "".join(f"{line}\n" for line in written if line is not None)
                path.unlink(missing_ok=True)
                if text:
                    path.write_text(text)
                before = _main_stopped_without_failure(self.report, self.name)
                now = runner.stopped_without_failure("test")
                self.assertFalse(now and not before, (left, written))
                stricter += before and not now
        self.assertGreater(stricter, 0, "a session that ended itself is not deferred")

    def test_a_session_that_ended_itself_was_not_ended_by_the_stop(self) -> None:
        for expected, stopped in (
            (True, None),
            (True, "interrupt"),
            (False, "limit"),
            (False, "exit"),
            (False, "collection"),
        ):
            with self.subTest(stopped=stopped):
                self.assertEqual((expected, 6), self.evidence(stopped=stopped))

    def test_what_did_not_run_is_counted_or_unknown(self) -> None:
        known = {"selected": 3, "items": ["a", "b", "c"]}
        for expected, fields in (
            (2, {**known, "outcomes": {"unreported": ["b", "c"]}}),
            (0, {**known, "outcomes": {"unreported": []}}),
            (None, {**known, "selected": None, "outcomes": {"unreported": []}}),
            (None, {**known, "selected": 4, "outcomes": {"unreported": ["b"]}}),
            (None, known),
            (None, {}),
        ):
            with self.subTest(fields=fields):
                self.assertEqual((True, 6), self.evidence(**fields))
                self.assertEqual(expected, runner.stopped_counts("test")[1])
        self.assertEqual((False, None), self.evidence("open"))
        self.assertEqual((None, None), runner.stopped_counts("test"))

    def test_a_session_killed_after_its_line_still_testifies(self) -> None:
        self.assertEqual((True, 6), self.evidence())
        self.assertEqual((True, 6), self.evidence("ending"))
        self.assertEqual((False, 6), self.evidence("ending", failed=1))

    def test_a_session_killed_before_its_line_leaves_nothing_known(self) -> None:
        self.assertEqual((False, None), self.evidence("open"))

    def test_each_verification_starts_without_a_previous_sessions_files(self) -> None:
        self.evidence("open", "ending")
        runner.reset_analyze_report()
        self.assertEqual([], list(self.report.iterdir()))


def recorded_sessions(report: Path, phase: str = "test") -> list[dict[str, object]]:
    path = report / runner.phase_report_file(phase)
    return writer.read_sessions(path) if path.is_file() else []


class ReportedPhaseCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name)
        self.workspace = self.temp / "consumer"
        self.workspace.mkdir()
        self.driver = self.temp / "driver.py"
        self.driver.write_text(DRIVER, encoding="utf-8")
        self.runner_temp = self.temp / "runner"
        self.runner_temp.mkdir()
        environ = {
            "RUNNER_TEMP": str(self.runner_temp),
            "GITHUB_STEP_SUMMARY": str(self.temp / "summary.md"),
            "PYTEST_ADDOPTS": "-p no:cacheprovider",
        }
        patcher = unittest.mock.patch.dict(os.environ, environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (runner.REPORT_ENV, plugin.OWNER_ENV, "PYTEST_PLUGINS"):
            os.environ.pop(name, None)
        runner.reset_analyze_report()
        self.report = self.runner_temp / runner.ANALYZE_REPORT_DIR

    def driver_argv(
        self, reports: list[list[str]], deselected: int = 0, *prefix: str
    ) -> list[str]:
        spec = json.dumps({"reports": reports, "deselected": deselected})
        return [*prefix, sys.executable, str(self.driver), spec]

    def run_phase(
        self, argv: list[str]
    ) -> tuple[dict[str, object], BaseException | None]:
        record: dict[str, object] = {"action": "full", "scope_mode": "off"}
        error: BaseException | None = None
        try:
            runner.run_reported_test_phase(
                "test", argv, self.workspace, None, ("full", ""), record
            )
        except runner.PhaseError as exc:
            error = exc
        return record, error


class ReportedPhaseTests(ReportedPhaseCase):
    def test_the_phase_records_its_sessions_and_scope(self) -> None:
        record, error = self.run_phase(self.driver_argv(REPORTS, deselected=2))
        self.assertIsInstance(
            error, runner.PhaseError
        )  # a test failed, as the driver says
        [line] = recorded_sessions(self.report)
        self.assertEqual((5, 2, 1, 1, 2, 1), tuple(line[k] for k in ("selected", "deselected", "passed", "failed", "errored", "skipped")))  # fmt: skip
        self.assertEqual("fail", record["phase_status"])
        self.assertEqual("plugin", record["report"])
        scope = json.loads((self.report / runner.SCOPE_RECORD_FILE).read_text())
        self.assertEqual(("test", "fail"), (scope["phase"], scope["phase_status"]))

    def test_the_phase_options_are_untouched(self) -> None:
        record, error = self.run_phase(self.driver_argv([["t::a", "call", "passed"]]))
        self.assertIsNone(error)
        self.assertEqual("pass", record["phase_status"])
        self.assertEqual(1, recorded_sessions(self.report)[0]["passed"])
        # The report rides on PYTEST_PLUGINS; the phase's own options and the
        # job's environment are exactly as they were.
        self.assertEqual("-p no:cacheprovider", os.environ["PYTEST_ADDOPTS"])
        for name in ("PYTEST_PLUGINS", runner.REPORT_ENV):
            self.assertNotIn(name, os.environ)

    def test_per_file_seconds_are_asked_for_on_no_judged_event(self) -> None:
        """The test-order shadow's input (docs/pr-test-scope.md, 2026-12-29): a pull
        request, a merge group and a push run with exactly the environment they had."""

        seen: dict[str, str | None] = {}
        real = runner.run_phase

        def run(phase, argv, workspace, budget=None):
            seen[os.environ["GITHUB_EVENT_NAME"]] = os.environ.get(
                runner.FILE_SECONDS_ENV
            )
            return real(phase, [sys.executable, "-c", "pass"], workspace, budget=budget)

        events = (*sorted(runner.FAST_TEST_EVENTS), "schedule", "workflow_dispatch")
        for event in events:
            with (
                unittest.mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": event}),
                unittest.mock.patch.object(runner, "run_phase", run),
            ):
                self.run_phase(["make", "test"])
                self.assertNotIn(runner.FILE_SECONDS_ENV, os.environ)
        named = str(self.report / runner.file_seconds_file("test"))
        self.assertEqual(
            {
                event: None if event in runner.FAST_TEST_EVENTS else named
                for event in events
            },
            seen,
        )
        self.assertNotRegex(runner.file_seconds_file("test"), "^pytest-sessions-")

    def test_a_scoped_phase_keeps_its_argsfile_options(self) -> None:
        seen: list[str] = []
        real = runner.run_phase

        def run(phase, argv, workspace, budget=None):
            seen.append(os.environ.get("PYTEST_ADDOPTS", ""))
            seen.append(os.environ.get("PYTEST_PLUGINS", ""))
            return real(phase, [sys.executable, "-c", "pass"], workspace, budget=budget)

        record: dict[str, object] = {}
        with unittest.mock.patch.object(runner, "run_phase", run):
            runner.run_reported_test_phase(
                "test",
                ["make", "test"],
                self.workspace,
                None,
                ("scoped", "-x @/scope.args"),
                record,
            )
        self.assertEqual(["-x @/scope.args", "l9_analyze_report"], seen)

    def test_a_pytest_that_cannot_load_the_plugin_runs_again_without_it(self) -> None:
        # `env -u PYTHONPATH` is a consumer whose environment drops PYTHONPATH:
        # PYTEST_PLUGINS names a module its pytest cannot import. The rerun is
        # still `env -u PYTHONPATH`, without PYTEST_PLUGINS, and its verdict
        # is the phase's.
        argv = self.driver_argv(
            [["t::a", "call", "passed"]], 0, "env", "-u", "PYTHONPATH"
        )
        record, error = self.run_phase(argv)
        self.assertIsNone(error)
        self.assertEqual("pass", record["phase_status"])
        self.assertIn("could not load the report plugin", str(record["report"]))
        self.assertEqual([], recorded_sessions(self.report))

    def test_a_runner_that_replaces_pythonpath_still_loads_the_plugin(self) -> None:
        # The consumer's suite runner sets its own PYTHONPATH (replacing the
        # action's) and runs the workspace .venv interpreter: the plugin must
        # still import there, with no rerun, and the .pth is gone afterwards.
        subprocess.run(
            [
                sys.executable,
                "-m",
                "venv",
                "--without-pip",
                str(self.workspace / ".venv"),
            ],
            check=True,
        )
        venv_python = self.workspace / ".venv" / "bin" / "python"
        *_, driver, spec = self.driver_argv([["t::a", "call", "passed"]])
        argv = ["env", f"PYTHONPATH={self.workspace}", str(venv_python), driver, spec]
        record, error = self.run_phase(argv)
        self.assertIsNone(error)
        self.assertEqual(("pass", "plugin"), (record["phase_status"], record["report"]))
        [line] = recorded_sessions(self.report)
        self.assertEqual(1, line["passed"])
        self.assertEqual(
            [], list((self.workspace / ".venv").rglob(runner.REPORT_PLUGIN_PTH))
        )

    def test_the_rerun_without_the_plugin_decides_a_failure_too(self) -> None:
        argv = self.driver_argv(
            [["t::a", "call", "failed"]], 0, "env", "-u", "PYTHONPATH"
        )
        record, error = self.run_phase(argv)
        self.assertIsInstance(error, runner.PhaseError)
        self.assertFalse(runner.report_plugin_unloadable(error))
        self.assertEqual("fail", record["phase_status"])
        self.assertIn("could not load", str(record["report"]))

    def test_a_failure_that_is_not_the_plugin_is_never_rerun(self) -> None:
        calls: list[str] = []

        def run(
            phase,
            argv,
            workspace,
            budget,
            scope,
            *,
            budget_scoped_only=False,
            full_argv=None,
            grace=0,
        ):
            calls.append(phase)
            raise runner.PhaseError(phase, argv, 1, ["1 failed\n"])

        with unittest.mock.patch.object(runner, "run_test_phase", run):
            record, error = self.run_phase(["make", "test"])
        self.assertIsInstance(error, runner.PhaseError)
        self.assertEqual(["test"], calls)
        self.assertEqual("fail", record["phase_status"])

    def test_a_budget_overrun_is_never_mistaken_for_the_plugin(self) -> None:
        error = runner.PhaseBudgetExceeded("test", ["make", "test"], 5, 6.0, [])
        error.tail = ['Error importing plugin "l9_analyze_report"\n']
        self.assertFalse(runner.report_plugin_unloadable(error))

    def test_each_verification_starts_without_a_previous_report(self) -> None:
        self.run_phase(self.driver_argv([["t::a", "call", "passed"]]))
        self.assertTrue((self.report / runner.phase_report_file("test")).is_file())
        runner.PhaseLedger(["test"])
        self.assertTrue((self.report / runner.PHASES_RECORD_FILE).is_file())
        runner.reset_analyze_report()
        self.assertFalse((self.report / runner.phase_report_file("test")).exists())
        self.assertFalse((self.report / runner.PHASES_RECORD_FILE).exists())
        self.assertFalse((self.report / runner.SCOPE_RECORD_FILE).exists())

    def test_without_a_runner_directory_the_phase_runs_unreported(self) -> None:
        del os.environ["RUNNER_TEMP"]
        record, error = self.run_phase([sys.executable, "-c", "pass"])
        self.assertIsNone(error)
        self.assertTrue(str(record["report"]).startswith("unavailable"))
        self.assertNotIn("PYTEST_PLUGINS", os.environ)
        runner.reset_analyze_report()  # no runner directory: nothing to clear
        runner.write_scope_record({"x": 1})  # and nowhere to write


class ScopeRecordTests(unittest.TestCase):
    def test_plan_records_an_unscoped_event(self) -> None:
        record: dict[str, object] = {}
        scope = runner.plan_test_scope(
            Path("."), "Quantum-L9/Consumer", {"GITHUB_EVENT_NAME": "push"}, record
        )
        self.assertEqual(("full", ""), scope)
        self.assertEqual("full", record["action"])
        self.assertEqual("off", record["scope_mode"])
        self.assertIn("push", str(record["reason"]))

    def test_plan_records_the_scoped_files(self) -> None:
        # The receipt holds a scoped run to exactly the files the scope chose.
        record: dict[str, object] = {}
        decision = {"mode": "scoped", "reason": "r", "selected": ["tests/test_b.py",
                    "tests/test_a.py"], "total": 9, "argsfile": ""}  # fmt: skip
        with (
            unittest.mock.patch.object(runner, "test_scope_mode", return_value="on"),
            unittest.mock.patch.object(
                runner, "compute_test_scope", return_value=decision
            ),
            unittest.mock.patch.object(runner, "scope_base", return_value="b" * 40),
        ):
            runner.plan_test_scope(Path("."), "Quantum-L9/Consumer",
                                   {"GITHUB_EVENT_NAME": "pull_request"}, record)  # fmt: skip
        self.assertEqual(
            ["tests/test_a.py", "tests/test_b.py"], record["selected_paths"]
        )
        self.assertEqual((2, 9), (record["selected_files"], record["total_files"]))

    def test_plan_without_a_record_behaves_as_before(self) -> None:
        self.assertEqual(
            ("full", ""),
            runner.plan_test_scope(
                Path("."), "Quantum-L9/Consumer", {"GITHUB_EVENT_NAME": "push"}
            ),
        )


# Exception (tests/…/95-test-fix-policy): skipped only where pytest is not
# installed. Condition: Core's CI interpreter has no pytest (requirements-ci.txt,
# requirements-repo-runtime.txt), and adding a test-only dependency is outside
# this lane. The same contract runs there through DRIVER and PluginHookTests
# above; this class proves it against real pytest wherever pytest exists (a
# developer checkout, a consumer). Removal trigger: pytest in Core's CI lock.
@unittest.skipUnless(HAS_PYTEST, "pytest is not installed in this interpreter")
class RealPytestTests(ReportedPhaseCase):
    SUITE = textwrap.dedent(
        """
        import os
        import subprocess
        import sys

        import pytest


        def test_passes():
            pass


        def test_fails():
            assert False


        def test_a_nested_pytest_with_its_own_pythonpath_runs(tmp_path):
            (tmp_path / "test_inner.py").write_text("def test_inner():\\n    pass\\n")
            env = {**os.environ, "PYTHONPATH": str(tmp_path)}
            subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
                check=True, env=env,
            )


        @pytest.mark.skip(reason="skipped")
        def test_skipped():
            pass


        @pytest.fixture
        def broken():
            raise RuntimeError("setup")


        def test_errors(broken):
            pass


        def test_deselected():
            pass


        def test_nested_pytest_is_not_counted(tmp_path):
            (tmp_path / "test_inner.py").write_text("def test_inner():\\n    pass\\n")
            subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
                check=True,
            )
        """
    )

    def test_real_pytest_counts_match_its_own_summary(self) -> None:
        (self.workspace / "test_suite.py").write_text(self.SUITE, encoding="utf-8")
        argv = [sys.executable, "-m", "pytest", "-q", "-k", "not test_deselected"]
        record, error = self.run_phase(argv)
        self.assertIsInstance(error, runner.PhaseError)
        [line] = recorded_sessions(self.report)  # the nested pytest added no line
        # The identities of the selected items, relative to pytest's rootdir.
        self.assertIn("test_suite.py::test_passes", line["items"])
        self.assertNotIn("test_suite.py::test_deselected", line["items"])
        self.assertEqual(len(line["items"]), line["selected"])
        self.assertEqual(self.workspace.resolve(), Path(line["rootdir"]).resolve())
        # The nested pytest with its own PYTHONPATH passed: the plugin was gone
        # from the environment it inherited, and the run stayed reported.
        self.assertIn(
            "test_suite.py::test_a_nested_pytest_with_its_own_pythonpath_runs",
            line["items"],
        )
        self.assertEqual(
            (6, 1, 3, 1, 1, 1),
            tuple(line[k] for k in ("selected", "deselected", "passed", "failed", "errored", "skipped")),
        )  # fmt: skip
        self.assertEqual("plugin", record["report"])
        outcomes = line["outcomes"]
        self.assertEqual(
            (1, 1, 1, 0),
            tuple(
                len(outcomes[key])
                for key in ("failed", "errored", "skipped", "unreported")
            ),
        )
        for key in ("failed", "errored", "skipped"):
            self.assertLessEqual(set(outcomes[key]), set(line["items"]), key)

    def counts(self, *options: str) -> dict[str, Any]:
        argv = [sys.executable, "-m", "pytest", "-q", "test_suite.py", *options]
        _record, error = self.run_phase(argv)
        self.assertIsInstance(error, runner.PhaseError)
        name = runner.phase_report_file("test")
        path = self.report / name
        return writer.counts_for_phase(
            path if path.is_file() else None,
            {"phase": "test", "phase_status": "fail", "report": "plugin"},
            "full",
            [],
            unended=writer.unended_sessions(self.report, "test"),
        )

    THREE = "def test_a():\n    assert {first}\n\ndef test_b():\n    {second}\n\ndef test_c():\n    pass\n"

    def test_a_real_maxfail_run_reads_as_stopped(self) -> None:
        (self.workspace / "test_suite.py").write_text(
            self.THREE.format(first="False", second="pass")
        )
        counts = self.counts("--maxfail=1")
        self.assertEqual((1, True), (counts["failed"], counts["partial"]))
        self.assertIn("stopped by its own stop condition", counts["reason"])
        self.assertIn("2 selected test(s) never ran", counts["reason"])

    def stop(
        self, conftest: str, suite: str, options: tuple[str, ...], *extra: str
    ) -> dict[str, Any]:
        """The scope record of a real pytest stopped at a ceiling of a few seconds."""

        runner.reset_analyze_report()
        (self.workspace / "conftest.py").write_text(conftest)
        (self.workspace / "test_suite.py").write_text(suite)
        record: dict[str, Any] = {"action": "full", "scope_mode": "on"}
        argv = [sys.executable, "-m", "pytest", "-q", *options, *extra]
        if "FIRST" in conftest:
            # A phase of two pytests that keeps the failure of its first one.
            both = f"FIRST=1 {shlex.join(argv)} || rc=1; {shlex.join(argv)}; exit $rc"
            argv = ["sh", "-c", both]
        ceiling = 9 if "-n" in options else 4
        with unittest.mock.patch.object(runner, "BUDGET_STOP_GRACE_SECONDS", 1):
            try:
                runner.run_reported_test_phase(
                    "test", argv, self.workspace, ceiling, ("full", ""), record,
                    nightly_past_budget=True,
                )  # fmt: skip
            except runner.PhaseBudgetExceeded:
                self.assertEqual("fail", record["phase_status"])
        return record

    #: A shutdown that neither ends nor lets the interrupt through, in the session
    #: that runs the phase (not in a pytest-xdist worker).
    HANG = textwrap.dedent(
        """
        import os
        import time

        import pytest

        def hang():
            end = time.time() + 60
            while time.time() < end:
                try:
                    time.sleep(1)
                except KeyboardInterrupt:
                    pass

        def main(config):
            return not hasattr(config, "workerinput")
        """
    )
    FINISH = """
        def pytest_sessionfinish(session):
            if main(session.config):
                hang()
        """
    LOOP = """
        @pytest.hookimpl(wrapper=True)
        def pytest_runtestloop(session):
            result = yield
            if main(session.config):
                {gate}
            return result
        """
    #: Each way a session ends after its last test has passed (the audits of
    #: l9-ci-core#865), whether main defers the stop, and whether this does:
    #: without pytest-xdist, with it installed, and with two workers.
    AFTER_THE_LAST_TEST: dict[str, tuple[str, tuple[int, int, int], tuple[int, int, int]]] = {
        "nothing fails": (FINISH, (0, 1, 1), (0, 1, 1)),
        "a gate at the end of the test loop": (
            LOOP.format(gate="session.testsfailed += 1") + FINISH,
            (0, 0, 0),
            (0, 0, 0),
        ),
        "a stop condition set after the last test": (
            """
        SESSION = []

        def pytest_sessionstart(session):
            SESSION.append(session)

        def pytest_runtest_logfinish(nodeid):
            if nodeid.endswith("test_c"):
                SESSION[0].shouldfail = "a gate"
        """
            + FINISH,
            (0, 0, 1),
            (0, 0, 0),
        ),
        "pytest.exit with a code": (
            LOOP.format(gate="pytest.exit('a gate', returncode=3)") + FINISH,
            (0, 0, 0),
            (0, 0, 0),
        ),
        "pytest.exit with the code of an interrupt": (
            LOOP.format(gate="pytest.exit('a gate', returncode=2)") + FINISH,
            (0, 1, 1),
            (0, 0, 0),
        ),
        "a gate that had not decided yet": (
            LOOP.format(gate="hang()") + FINISH,
            (0, 0, 0),
            (0, 0, 0),
        ),
        "an exit status set while finishing": (
            FINISH.replace("hang()", "session.exitstatus = 1; hang()"),
            (0, 1, 1),
            (0, 1, 1),
        ),
        "a first pytest that died while finishing": (
            FINISH.replace("hang()", 'os._exit(1) if "FIRST" in os.environ else hang()'),
            (0, 1, 1),
            (0, 1, 1),
        ),
    }  # fmt: skip

    def workers(self) -> list[tuple[int, tuple[str, ...]]]:
        """The ways to run a phase that this interpreter has: their column and options."""

        if importlib.util.find_spec("xdist") is None:
            return [(0, ())]
        return [(0, ("-p", "no:xdist")), (1, ()), (2, ("-n", "2"))]

    def test_a_real_stop_after_the_last_test_is_judged_no_weaker_than_on_main(
        self,
    ) -> None:
        clean = self.THREE.format(first="True", second="pass")
        cases = {
            name: (self.HANG + textwrap.dedent(hooks), clean, (), main, now)
            for name, (hooks, main, now) in self.AFTER_THE_LAST_TEST.items()
        }
        finish = self.HANG + textwrap.dedent(self.FINISH)
        never = (0, 0, 0)
        failing = self.THREE.format(first="False", second="pass")
        cases["a failing test"] = (finish, failing, (), never, never)
        if importlib.util.find_spec("pytest_cov") is not None:
            uncovered = clean + "\ndef never():\n    a = 1\n    return a\n"
            extra = ("--cov=.", "--cov-fail-under=100")
            cases["coverage below its threshold"] = (finish, uncovered, extra, never, never)  # fmt: skip
        for name, (conftest, suite, extra, main, now) in cases.items():
            for column, options in self.workers():
                with self.subTest(case=name, options=options):
                    self.assertLessEqual(now[column], main[column], "weaker than main")
                    record = self.stop(conftest, suite, options, *extra)
                    self.assertEqual(now[column], int("stopped" in record))

    def test_a_real_stop_in_the_middle_counts_what_did_not_run(self) -> None:
        hang = self.THREE.format(first="True", second="import time; time.sleep(60)")
        for column, options in self.workers():
            with self.subTest(options=options):
                stopped = self.stop("", hang, options)["stopped"]
                # A second worker runs the third test while the first one hangs.
                passed = 2 if column == 2 else 1
                self.assertEqual(
                    (passed, 3 - passed), (stopped["passed"], stopped["not_run"])
                )

    def test_a_real_session_killed_midway_is_never_a_phase_without_pytest(self) -> None:
        kill = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
        (self.workspace / "test_suite.py").write_text(
            self.THREE.format(first="True", second=kill)
        )
        counts = self.counts()
        self.assertEqual("unknown", counts["status"])
        self.assertIn("started and never recorded an end", counts["reason"])
        self.assertNotIn("ran no pytest", counts["reason"])


if __name__ == "__main__":
    unittest.main()


class EveryPhaseTests(ReportedPhaseCase):
    """CTO answer (a): every phase is reported, and every planned phase listed."""

    def phases(self) -> list[dict[str, object]]:
        return json.loads((self.report / runner.PHASES_RECORD_FILE).read_text())

    def test_a_non_test_phase_records_its_own_sessions(self) -> None:
        record: dict[str, object] = {}
        argv = self.driver_argv([["t::v", "call", "passed"]])
        runner.run_reported_phase(
            "validate",
            lambda: runner.run_phase("validate", argv, self.workspace),
            record,
        )
        self.assertEqual(("pass", "plugin"), (record["phase_status"], record["report"]))
        [line] = recorded_sessions(self.report, "validate")
        self.assertEqual(1, line["passed"])
        self.assertEqual([], recorded_sessions(self.report, "test"))

    def test_a_non_test_phase_that_cannot_load_the_plugin_runs_again(self) -> None:
        record: dict[str, object] = {}
        argv = self.driver_argv(
            [["t::v", "call", "passed"]], 0, "env", "-u", "PYTHONPATH"
        )
        runner.run_reported_phase(
            "check", lambda: runner.run_phase("check", argv, self.workspace), record
        )
        self.assertEqual("pass", record["phase_status"])
        self.assertIn("could not load", str(record["report"]))

    def test_run_v2_lists_every_planned_phase_and_stops_at_the_first_failure(
        self,
    ) -> None:
        ran: list[str] = []

        def run_phase(phase, argv, workspace, budget=None):
            ran.append(phase)
            if phase == "validate":
                raise runner.PhaseError(
                    phase, argv, 2, ["make: *** [validate] Error 2\n"]
                )

        with (
            unittest.mock.patch.object(
                runner, "materialize_inherited", return_value=None
            ),
            unittest.mock.patch.object(
                runner,
                "v2_run_phases",
                return_value=("setup", "validate", "check", "test"),
            ),
            unittest.mock.patch.object(runner, "run_phase", run_phase),
            self.assertRaises(runner.PhaseError),
        ):
            runner.run_v2(self.workspace)
        self.assertEqual(["setup", "validate"], ran)
        self.assertEqual(
            [
                ("setup", "pass"),
                ("validate", "fail"),
                ("check", "not_run"),
                ("test", "not_run"),
            ],
            [(r["phase"], r["phase_status"]) for r in self.phases()],
        )

    def test_a_phase_name_is_never_a_path(self) -> None:
        with self.assertRaises(ValueError):
            runner.phase_report_file("../escape")


class InvokedPhaseDurationTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name)
        self.summary = self.workspace / "summary.md"
        self.summary.write_text("", encoding="utf-8")
        patcher = unittest.mock.patch.dict(
            os.environ, {"GITHUB_STEP_SUMMARY": str(self.summary)}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_unbudgeted_phase_records_its_duration(self) -> None:
        runner.run_phase("setup", [sys.executable, "-c", "pass"], self.workspace)
        text = self.summary.read_text(encoding="utf-8")
        self.assertRegex(text, r"phase setup: `.*` took \d+\.\d s")
        self.assertNotIn("pr_test_budget_seconds", text)

    def test_a_failed_unbudgeted_phase_records_its_duration(self) -> None:
        with self.assertRaises(runner.PhaseError):
            runner.run_phase(
                "validate",
                [sys.executable, "-c", "raise SystemExit(2)"],
                self.workspace,
            )
        text = self.summary.read_text(encoding="utf-8")
        self.assertRegex(text, r"phase validate: `.*` took \d+\.\d s")

    def test_a_budgeted_phase_keeps_its_budget_timing(self) -> None:
        runner.run_phase(
            "test", [sys.executable, "-c", "pass"], self.workspace, budget=30
        )
        text = self.summary.read_text(encoding="utf-8")
        self.assertRegex(
            text, r"phase test: `.*` took \d+\.\d s of pr_test_budget_seconds=30"
        )
        self.assertRegex(text, r"phase test: `.*` took \d+\.\d s\n")

    def test_a_timed_out_phase_records_its_duration(self) -> None:
        with self.assertRaises(runner.PhaseBudgetExceeded):
            runner.run_phase(
                "test",
                [sys.executable, "-c", "import time; time.sleep(5)"],
                self.workspace,
                budget=1,
            )
        text = self.summary.read_text(encoding="utf-8")
        self.assertRegex(
            text,
            r"phase test: `.*` took \d+\.\d s of pr_test_budget_seconds=1 \(exceeded\)",
        )
        self.assertRegex(text, r"phase test: `.*` took \d+\.\d s\n")

    def test_a_skipped_phase_stays_not_run(self) -> None:
        runner_temp = self.workspace / "runner"
        runner_temp.mkdir()
        with unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": str(runner_temp)}):
            record: dict[str, object] = {"action": "none", "scope_mode": "on"}
            runner.run_reported_test_phase(
                "test",
                [sys.executable, "-c", "raise SystemExit(9)"],
                self.workspace,
                None,
                ("none", ""),
                record,
            )
            self.assertEqual("not_run", record["phase_status"])
            self.assertNotEqual("pass", record["phase_status"])
            scope = json.loads(
                (
                    runner_temp / runner.ANALYZE_REPORT_DIR / runner.SCOPE_RECORD_FILE
                ).read_text()
            )
            self.assertEqual("not_run", scope["phase_status"])


# CORE-COV (docs/campaigns/cg-drain-12-16/lanes/CORE-COV.md): the final test
# phase of a repository that uses pytest-cov exports Cobertura XML from that
# same run, through the report plugin, for the consumer's Sonar step.
HAS_COVERAGE = importlib.util.find_spec("coverage") is not None
COBERTURA = '<?xml version="1.0" ?>\n<coverage version="7"><packages/></coverage>\n'


class FakeCoverage:
    """coverage.Coverage's export surface: it records every call it receives."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def stop(self) -> None:
        self.calls.append("stop")

    def xml_report(self, outfile: str, ignore_errors: bool = False) -> float:
        self.calls.append(f"xml_report ignore_errors={ignore_errors}")
        Path(outfile).write_text(COBERTURA, encoding="utf-8")
        if self.fail:
            raise RuntimeError("no source for a measured file")
        return 50.0

    def report(self, *args: Any, **kwargs: Any) -> float:  # pragma: no cover
        self.calls.append("report")  # a threshold check: must never happen
        return 0.0


class Manager:
    def __init__(self, cov_plugin: Any = None) -> None:
        self.cov_plugin = cov_plugin

    def hasplugin(self, name: str) -> bool:
        return False

    def register(self, plugin_object: Any, name: str) -> None:
        pass

    def getplugin(self, name: str) -> Any:
        return self.cov_plugin if name == plugin.PYTEST_COV_PLUGIN else None


def options(**values: Any) -> types.SimpleNamespace:
    defaults: dict[str, Any] = {"cov_source": None, "no_cov": False, "dist": "no",
                                "numprocesses": None}  # fmt: skip
    defaults.update(values)
    return types.SimpleNamespace(**defaults)


class CoverageExportPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name) / "l9-analyze-coverage"
        patcher = unittest.mock.patch.dict(
            os.environ, {plugin.COVERAGE_ENV: str(self.directory)}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (plugin.OWNER_ENV, plugin.XDIST_WORKER_ENV, plugin.REPORT_ENV,
                     "PYTEST_PLUGINS"):  # fmt: skip
            os.environ.pop(name, None)
        for name in ("_COVERAGE", "_RECORDER"):
            self.addCleanup(setattr, plugin, name, None)
            setattr(plugin, name, None)

    def session(
        self, namespace: types.SimpleNamespace, own: Any = None, cov_plugin: Any = None
    ) -> unittest.mock.MagicMock:
        """One pytest session through the plugin's hooks, in pytest's order."""

        with unittest.mock.patch.object(
            plugin, "_start_own_coverage", return_value=own
        ) as start:
            plugin.pytest_load_initial_conftests(
                early_config=types.SimpleNamespace(known_args_namespace=namespace)
            )
            plugin.pytest_configure(
                types.SimpleNamespace(pluginmanager=Manager(cov_plugin))
            )
            plugin.pytest_sessionfinish(exitstatus=1)
        return start

    def reports(self) -> list[Path]:
        return (
            sorted(self.directory.glob("coverage-*.xml"))
            if self.directory.is_dir()
            else []
        )

    def test_a_session_without_pytest_cov_is_measured_and_never_thresholded(
        self,
    ) -> None:
        own = FakeCoverage()
        start = self.session(options(), own=own)
        start.assert_called_once_with()
        [report] = self.reports()
        self.assertRegex(report.name, rf"^coverage-{os.getpid()}-[0-9a-f]{{12}}\.xml$")
        self.assertEqual(COBERTURA, report.read_text(encoding="utf-8"))
        # Stopped, then only the XML: no report(), so no fail_under can apply.
        self.assertEqual(["stop", "xml_report ignore_errors=True"], own.calls)

    def test_a_pytest_cov_session_exports_pytest_covs_own_data(self) -> None:
        measured = FakeCoverage()
        cov_plugin = types.SimpleNamespace(
            cov_controller=types.SimpleNamespace(cov=measured)
        )
        start = self.session(options(cov_source=[True]), cov_plugin=cov_plugin)
        start.assert_not_called()  # one tracer: pytest-cov's
        self.assertEqual(1, len(self.reports()))
        # pytest-cov already stopped and combined it; its thresholds are its own.
        self.assertEqual(["xml_report ignore_errors=True"], measured.calls)

    def test_no_cov_is_respected(self) -> None:
        # PR-TEST-SCOPE adds --no-cov to a scoped pull request.
        for namespace in (
            options(no_cov=True),
            options(no_cov=True, cov_source=[True]),
        ):
            with self.subTest(namespace=namespace):
                start = self.session(namespace, own=FakeCoverage())
                start.assert_not_called()
                self.assertEqual([], self.reports())

    def test_a_distributing_session_without_pytest_cov_writes_nothing(self) -> None:
        # Its tests run in the workers; a controller report would read as
        # almost nothing covered.
        for namespace in (options(numprocesses=2), options(dist="load")):
            with self.subTest(namespace=namespace):
                start = self.session(namespace, own=FakeCoverage())
                start.assert_not_called()
                self.assertEqual([], self.reports())

    def test_workers_and_nested_sessions_write_nothing(self) -> None:
        os.environ[plugin.XDIST_WORKER_ENV] = "gw0"
        self.session(options(cov_source=[True]), own=FakeCoverage()).assert_not_called()
        del os.environ[plugin.XDIST_WORKER_ENV]
        os.environ[plugin.OWNER_ENV] = str(os.getpid() + 1)
        self.session(options(), own=FakeCoverage()).assert_not_called()
        self.assertEqual([], self.reports())

    def test_without_the_export_directory_nothing_is_measured(self) -> None:
        del os.environ[plugin.COVERAGE_ENV]
        self.session(options(), own=FakeCoverage()).assert_not_called()
        self.assertIsNone(plugin._COVERAGE)
        self.assertFalse(self.directory.exists())

    def test_an_export_error_never_fails_the_session_or_leaves_a_partial_report(
        self,
    ) -> None:
        own = FakeCoverage(fail=True)
        self.session(options(), own=own)  # no exception
        self.assertEqual([], self.reports())
        self.assertIn("stop", own.calls)

    def test_no_coverage_module_or_no_pytest_cov_data_writes_nothing(self) -> None:
        self.session(options(), own=None)
        self.session(options(cov_source=[True]), cov_plugin=None)
        self.session(
            options(cov_source=[True]),
            cov_plugin=types.SimpleNamespace(cov_controller=None),
        )
        self.assertEqual([], self.reports())

    def test_the_export_runs_once_per_session(self) -> None:
        own = FakeCoverage()
        self.session(options(), own=own)
        plugin.pytest_sessionfinish(exitstatus=0)  # a second call is a no-op
        self.assertEqual(1, len(self.reports()))


# Exception (95-test-fix-policy): skipped only where coverage.py is absent.
# Condition: a developer interpreter without coverage.py; Core's unit job
# installs it (requirements-coverage.txt), so CI runs this test. The contract
# itself runs everywhere through CoverageExportPluginTests above.
@unittest.skipUnless(HAS_COVERAGE, "coverage.py is not installed in this interpreter")
class RealCoverageExportTests(unittest.TestCase):
    SCRIPT = textwrap.dedent(
        """
        import importlib.util
        import sys
        import types

        spec = importlib.util.spec_from_file_location("l9_plugin", sys.argv[1])
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        namespace = types.SimpleNamespace(cov_source=None, no_cov=False, dist="no",
                                          numprocesses=None)
        plugin.pytest_load_initial_conftests(
            early_config=types.SimpleNamespace(known_args_namespace=namespace))
        import measured
        measured.covered()
        plugin.pytest_sessionfinish(exitstatus=0)
        """
    )

    def test_real_coverage_writes_cobertura_and_ignores_fail_under(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "measured.py").write_text(
                "def covered():\n    return 1\n\n\ndef missed():\n    return 2\n",
                encoding="utf-8",
            )
            # The repository's own threshold: a run that never asked for coverage
            # must not fail on it.
            (workspace / "pyproject.toml").write_text(
                '[tool.coverage.run]\nsource = ["measured"]\n\n'
                "[tool.coverage.report]\nfail_under = 100\n",
                encoding="utf-8",
            )
            (workspace / "drive.py").write_text(self.SCRIPT, encoding="utf-8")
            export = workspace / "export"
            env = {
                **os.environ,
                plugin.COVERAGE_ENV: str(export),
                "PYTHONPATH": str(workspace),
            }
            for name in (
                plugin.OWNER_ENV,
                plugin.XDIST_WORKER_ENV,
                "COVERAGE_PROCESS_START",
            ):
                env.pop(name, None)
            result = subprocess.run(
                [sys.executable, "drive.py", str(PLUGIN)],
                cwd=workspace,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            [report] = sorted(export.glob("coverage-*.xml"))
            text = report.read_text(encoding="utf-8")
            self.assertIn("<coverage ", text)
            self.assertIn('filename="measured.py"', text)
            self.assertFalse((workspace / ".coverage").exists(), "no data file")


HAS_PYTEST_COV = HAS_PYTEST and importlib.util.find_spec("pytest_cov") is not None


# Exception (95-test-fix-policy), as for RealPytestTests: skipped only where
# pytest and pytest-cov are not installed (Core's CI interpreter has neither;
# adding them is outside this lane). The contract runs everywhere through
# CoverageExportPluginTests; this proves it end to end through run.py's own
# phase runner wherever the consumer's tools exist. Removal trigger: pytest and
# pytest-cov in Core's CI lock.
@unittest.skipUnless(HAS_PYTEST_COV, "pytest or pytest-cov is not installed")
class RealPytestCoverageExportTests(ReportedPhaseCase):
    def setUp(self) -> None:
        super().setUp()
        os.environ.pop("PYTEST_ADDOPTS", None)
        os.environ.pop(runner.COVERAGE_ENV, None)
        (self.workspace / "app").mkdir()
        (self.workspace / "app" / "__init__.py").write_text(
            "def covered():\n    return 1\n\n\ndef missed():\n    return 2\n",
            encoding="utf-8",
        )
        (self.workspace / "test_app.py").write_text(
            "from app import covered\n\n\ndef test_covered():\n    assert covered() == 1\n",
            encoding="utf-8",
        )
        # The repository's threshold, which pytest-cov applies to a --cov run.
        (self.workspace / "pyproject.toml").write_text(
            '[tool.coverage.run]\nsource = ["app"]\n\n'
            "[tool.coverage.report]\nfail_under = 90\n",
            encoding="utf-8",
        )
        (self.workspace / "Makefile").write_text(
            "repo-test-deep:\n\tpytest --cov=app\n", encoding="utf-8"
        )
        self.export = self.runner_temp / runner.COVERAGE_DIR

    def exported(self) -> list[str]:
        return [
            path.read_text(encoding="utf-8")
            for path in sorted(self.export.glob("coverage-*.xml"))
        ]

    def pytest(self, *args: str) -> list[str]:
        return [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args]

    def test_a_run_without_cov_exports_and_is_not_held_to_fail_under(self) -> None:
        record, error = self.run_phase(self.pytest())
        self.assertIsNone(error, "the export added no threshold to the run")
        [report] = self.exported()
        self.assertIn('filename="__init__.py"', report)
        self.assertIn('line-rate="0.75"', report)  # 3 of 4 statements
        self.assertFalse((self.workspace / ".coverage").exists(), "no data file")
        self.assertEqual("pass", record["phase_status"])

    def test_a_cov_run_exports_pytest_covs_data_and_keeps_its_threshold(self) -> None:
        _record, error = self.run_phase(self.pytest("--cov=app"))
        # The repository's own fail_under=90 still fails its own --cov run.
        self.assertIsInstance(error, runner.PhaseError)
        [report] = self.exported()
        self.assertIn('line-rate="0.75"', report)

    def test_a_no_cov_run_exports_nothing(self) -> None:
        _record, error = self.run_phase(self.pytest("--cov=app", "--no-cov"))
        self.assertIsNone(error)
        self.assertEqual([], self.exported())


class CoverageEnvironmentTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name)
        self.workspace = self.temp / "consumer"
        self.workspace.mkdir()
        self.runner_temp = self.temp / "runner"
        self.runner_temp.mkdir()
        self.seen = self.temp / "seen.json"
        self.probe = self.temp / "probe.py"
        self.probe.write_text(
            "import json, os, sys\n"
            "with open(sys.argv[1], 'a', encoding='utf-8') as stream:\n"
            "    stream.write(json.dumps(os.environ.get('L9_ANALYZE_COVERAGE')) + '\\n')\n",
            encoding="utf-8",
        )
        environ = {
            "RUNNER_TEMP": str(self.runner_temp),
            "GITHUB_STEP_SUMMARY": str(self.temp / "summary.md"),
        }
        patcher = unittest.mock.patch.dict(os.environ, environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (runner.COVERAGE_ENV, runner.REPORT_ENV, "PYTEST_PLUGINS",
                     "GITHUB_EVENT_NAME"):  # fmt: skip
            os.environ.pop(name, None)
        self.export = self.runner_temp / runner.COVERAGE_DIR

    def use_pytest_cov(self) -> None:
        (self.workspace / "Makefile").write_text(
            "repo-test:\n\tpytest --cov=app tests/\n", encoding="utf-8"
        )

    def run_test_phase(self) -> list[object]:
        record: dict[str, object] = {"action": "full", "scope_mode": "off"}
        argv = [sys.executable, str(self.probe), str(self.seen)]
        runner.run_reported_test_phase(
            "test", argv, self.workspace, None, ("full", ""), record
        )
        return [json.loads(line) for line in self.seen.read_text().splitlines()]

    def test_the_final_test_phase_of_a_pytest_cov_repository_exports(self) -> None:
        self.use_pytest_cov()
        self.assertEqual([str(self.export)], self.run_test_phase())
        self.assertNotIn(runner.COVERAGE_ENV, os.environ, "restored after the phase")
        self.assertIn(
            "analyze coverage: Cobertura XML", (self.temp / "summary.md").read_text()
        )

    def test_a_repository_without_pytest_cov_exports_nothing(self) -> None:
        self.assertEqual([None], self.run_test_phase())
        # Its run and its job summary are exactly as before.
        summary = self.temp / "summary.md"
        text = summary.read_text() if summary.exists() else ""
        self.assertNotIn("analyze coverage", text)

    def test_outside_a_runner_nothing_is_exported(self) -> None:
        self.use_pytest_cov()
        del os.environ["RUNNER_TEMP"]
        self.assertEqual([None], self.run_test_phase())
        self.assertIsNone(runner.analyze_coverage_dir())

    def test_each_verification_starts_without_a_previous_export(self) -> None:
        self.export.mkdir()
        stale = self.export / "coverage-1-aaaaaaaaaaaa.xml"
        stale.write_text(COBERTURA, encoding="utf-8")
        keep = self.export / "README"
        keep.write_text("not a report", encoding="utf-8")
        runner.reset_analyze_report()
        self.assertFalse(stale.exists())
        self.assertTrue(keep.exists())

    def test_only_the_final_test_phase_sees_the_export_never_a_callers_value(
        self,
    ) -> None:
        self.use_pytest_cov()
        os.environ[runner.COVERAGE_ENV] = "/caller/chosen"
        seen: dict[str, object] = {}

        def run_phase(phase, argv, workspace, budget=None):
            seen[phase] = os.environ.get(runner.COVERAGE_ENV)

        with (
            unittest.mock.patch.object(
                runner, "materialize_inherited", return_value=None
            ),
            unittest.mock.patch.object(
                runner, "v2_run_phases", return_value=("setup", "test")
            ),
            unittest.mock.patch.object(runner, "run_phase", run_phase),
        ):
            runner.run_v2(self.workspace)
        self.assertEqual({"setup": None, "test": str(self.export)}, seen)

"""Structured pytest counts for the Analyze receipt (CORE-RECEIPT, l9-ci-core#447).

``run.py`` loads this plugin into the final test phase only
(``l9_analyze_report`` in ``PYTEST_PLUGINS``, this directory on
``PYTHONPATH``) and names a JSON Lines file in ``L9_ANALYZE_REPORT``. Each pytest
session appends one line when it finishes; ``tools/analyze_receipt.py`` reads
them. Nothing here reads log text, changes a test's outcome or the session's
exit status, or fails a run: every error writing the report is swallowed, and
a missing report is recorded by the receipt as ``counts: unknown``.

Lines (schema ``l9.analyze-pytest-session/v2``; v1 lacked ``items`` and
``rootdir``):

``role: session``
    A controlling pytest process: ``selected`` (items run after deselection),
    ``deselected``, per-outcome counts, ``collection_errors``, ``exitstatus``,
    ``items`` (the sorted node ids of the selected items, so the receipt can
    compare them with the tests the revision defines) and ``rootdir`` (the
    directory those node ids are relative to). Under pytest-xdist ``selected`` comes from the workers'
    collection and ``deselected`` is ``null``: the workers deselect, and each
    writes its own ``worker`` line under the same ``testrunuid``.
``role: worker``
    A pytest-xdist worker: ``selected`` and ``deselected`` only (the controller
    receives every test report and counts outcomes once).

A pytest started from inside another one (a test that runs pytest in a
subprocess) inherits the environment; it is recognised by
``L9_ANALYZE_REPORT_OWNER`` naming another process and records nothing, so a
suite's own fixtures never inflate its counts.
"""

from __future__ import annotations

import json
import os
from typing import Any

SCHEMA = "l9.analyze-pytest-session/v2"
REPORT_ENV = "L9_ANALYZE_REPORT"
OWNER_ENV = "L9_ANALYZE_REPORT_OWNER"
PLUGINS_ENV = "PYTEST_PLUGINS"
PLUGIN_NAME = "l9_analyze_report"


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
        self.results: dict[str, str] = {}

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
        return record

    def write(self, exitstatus: Any) -> None:
        try:
            text = json.dumps(self.line(exitstatus), sort_keys=True) + "\n"
            with open(self.path, "a", encoding="utf-8") as stream:
                stream.write(text)
        except (OSError, TypeError, ValueError):
            pass


_RECORDER: _Recorder | None = None


def pytest_configure(config: Any) -> None:
    global _RECORDER
    _forget_plugin(config)
    path = os.environ.get(REPORT_ENV, "").strip()
    if not path:
        return
    workerinput = getattr(config, "workerinput", None)
    if workerinput is not None:
        _RECORDER = _Recorder(path, "worker", str(workerinput.get("testrunuid") or ""))
        return
    owner = os.environ.get(OWNER_ENV, "").strip()
    if owner and owner != str(os.getpid()):
        return  # a pytest run by a test, not the phase's own session
    os.environ[OWNER_ENV] = str(os.getpid())
    _RECORDER = _Recorder(path, "session", None)
    root = getattr(config, "rootpath", None) or getattr(config, "rootdir", None)
    _RECORDER.rootdir = None if root is None else str(root)
    manager = config.pluginmanager
    if manager.hasplugin("xdist") and not manager.hasplugin("l9_analyze_report_xdist"):
        manager.register(_XdistHooks(), "l9_analyze_report_xdist")


def pytest_deselected(items: Any) -> None:
    if _RECORDER is not None:
        _RECORDER.deselected += len(items)


def pytest_collection_finish(session: Any) -> None:
    if _RECORDER is not None:
        _RECORDER.selected = len(session.items)
        if _RECORDER.role == "session" and not _RECORDER.xdist:
            _RECORDER.items.update(str(item.nodeid) for item in session.items)


def pytest_collectreport(report: Any) -> None:
    if _RECORDER is not None and _RECORDER.role == "session" and report.failed:
        _RECORDER.collection_errors += 1


def pytest_runtest_logreport(report: Any) -> None:
    if _RECORDER is not None and _RECORDER.role == "session":
        _RECORDER.outcome(report)


def pytest_sessionfinish(exitstatus: Any) -> None:
    # pluggy passes a hook only the arguments it names.
    if _RECORDER is not None:
        _RECORDER.write(exitstatus)


class _XdistHooks:
    """pytest-xdist's controller hook, registered only when xdist is loaded.

    The hook exists only with xdist installed, so it cannot be a plain module
    hook; registering it in ``pytest_configure`` needs no import of pytest.
    """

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

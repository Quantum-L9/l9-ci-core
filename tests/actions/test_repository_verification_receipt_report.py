"""CORE-RECEIPT (l9-ci-core#447): the structured report repository verification
writes for the Analyze receipt.

The final test phase runs with the ``l9_analyze_report`` pytest plugin
(``PYTEST_PLUGINS``, never ``PYTEST_ADDOPTS``, which the test scope owns) and
records its scope decision. These tests run real pytest: the counts are what
pytest itself reports through hooks, a pytest a test starts adds nothing, and
a consumer whose pytest cannot import the plugin is run again without it, so
the report never changes what a phase runs or how it is judged.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import textwrap
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"
WRITER = ROOT / "tools" / "analyze_receipt.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


runner = _load("l9_verify_receipt_report", RUNNER)
writer = _load("l9_analyze_receipt_for_report", WRITER)

SUITE = textwrap.dedent(
    """
    import os
    import subprocess
    import sys

    import pytest


    def test_passes():
        assert True


    def test_fails():
        assert False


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


    def test_sees_the_phase_addopts():
        assert os.environ.get("PYTEST_ADDOPTS", "") == os.environ["EXPECTED_ADDOPTS"]
    """
)


class ReportedPhaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.temp = Path(self.directory.name)
        self.workspace = self.temp / "consumer"
        self.workspace.mkdir()
        (self.workspace / "test_suite.py").write_text(SUITE, encoding="utf-8")
        self.runner_temp = self.temp / "runner"
        self.runner_temp.mkdir()
        environ = {
            "RUNNER_TEMP": str(self.runner_temp),
            "GITHUB_STEP_SUMMARY": str(self.temp / "summary.md"),
            "PYTEST_ADDOPTS": "-p no:cacheprovider",
            "EXPECTED_ADDOPTS": "-p no:cacheprovider",
        }
        patcher = unittest.mock.patch.dict(os.environ, environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (runner.REPORT_ENV, "L9_ANALYZE_REPORT_OWNER", "PYTEST_PLUGINS"):
            os.environ.pop(name, None)
        runner.reset_analyze_report()
        self.report = self.runner_temp / runner.ANALYZE_REPORT_DIR

    def pytest_argv(self, *prefix: str) -> list[str]:
        return [
            *prefix,
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-k",
            "not test_deselected",
        ]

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

    def sessions(self) -> list[dict[str, object]]:
        path = self.report / runner.PYTEST_REPORT_FILE
        return writer.read_sessions(path) if path.is_file() else []


class ReportedPhaseTests(ReportedPhaseCase):
    def test_a_real_pytest_session_is_counted_by_its_own_hooks(self) -> None:
        record, error = self.run_phase(self.pytest_argv())
        self.assertIsInstance(error, runner.PhaseError)  # the suite fails, as it should
        [session] = self.sessions()  # the nested pytest added no line
        self.assertEqual("session", session["role"])
        self.assertEqual(6, session["selected"])
        self.assertEqual(1, session["deselected"])
        self.assertEqual(
            (3, 1, 1, 1),
            (
                session["passed"],
                session["failed"],
                session["errored"],
                session["skipped"],
            ),
        )
        self.assertEqual(1, session["exitstatus"])
        counts = writer.summarise(self.sessions(), "full")
        self.assertEqual("known", counts["status"])
        self.assertEqual(7, counts["collected"])
        self.assertEqual(5, counts["executed"])
        self.assertTrue(counts["partial"])
        self.assertEqual("fail", record["phase_status"])
        self.assertEqual("plugin", record["report"])
        scope = json.loads((self.report / runner.SCOPE_RECORD_FILE).read_text())
        self.assertEqual("fail", scope["phase_status"])
        self.assertEqual("test", scope["phase"])

    def test_the_phase_options_are_untouched(self) -> None:
        # test_sees_the_phase_addopts passes only when PYTEST_ADDOPTS is the
        # phase's own value: the report rides on PYTEST_PLUGINS.
        argv = [*self.pytest_argv(), "-k", "test_sees_the_phase_addopts"]
        record, error = self.run_phase(argv)
        self.assertIsNone(error)
        self.assertEqual("pass", record["phase_status"])
        [session] = self.sessions()
        self.assertEqual(1, session["passed"])
        self.assertEqual("-p no:cacheprovider", os.environ["PYTEST_ADDOPTS"])
        self.assertNotIn("PYTEST_PLUGINS", os.environ)

    def test_a_pytest_that_cannot_load_the_plugin_runs_again_without_it(self) -> None:
        # `env -u PYTHONPATH` is a consumer whose environment drops PYTHONPATH:
        # PYTEST_PLUGINS names a module its pytest cannot import.
        argv = ["env", "-u", "PYTHONPATH", sys.executable, "-m", "pytest", "-q"]
        argv += ["-k", "test_passes"]
        record, error = self.run_phase(argv)
        # The rerun is still `env -u PYTHONPATH`, but without PYTEST_PLUGINS:
        # its one test passes, and that verdict is the phase's.
        self.assertIsNone(error)
        self.assertEqual("pass", record["phase_status"])
        self.assertIn("could not load the report plugin", str(record["report"]))
        self.assertEqual([], self.sessions())

    def test_the_rerun_without_the_plugin_decides(self) -> None:
        calls: list[str] = []
        real = runner.run_test_phase

        def run(phase, argv, workspace, budget, scope, *, budget_scoped_only=False):
            calls.append(os.environ.get("PYTEST_PLUGINS", ""))
            if os.environ.get("PYTEST_PLUGINS"):
                raise runner.PhaseError(
                    phase, argv, 1,
                    ['ImportError: Error importing plugin "l9_analyze_report": no\n'],
                )  # fmt: skip
            return real(phase, [sys.executable, "-c", "pass"], workspace, budget, scope)

        with unittest.mock.patch.object(runner, "run_test_phase", run):
            record, error = self.run_phase(["make", "test"])
        self.assertIsNone(error)
        self.assertEqual(["l9_analyze_report", ""], calls)
        self.assertEqual("pass", record["phase_status"])
        self.assertTrue(str(record["report"]).startswith("unavailable"))

    def test_a_failure_that_is_not_the_plugin_is_never_rerun(self) -> None:
        calls: list[str] = []

        def run(phase, argv, workspace, budget, scope, *, budget_scoped_only=False):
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
        self.run_phase(self.pytest_argv())
        self.assertTrue((self.report / runner.PYTEST_REPORT_FILE).is_file())
        runner.reset_analyze_report()
        self.assertFalse((self.report / runner.PYTEST_REPORT_FILE).exists())
        self.assertFalse((self.report / runner.SCOPE_RECORD_FILE).exists())

    def test_without_a_runner_directory_the_phase_runs_unreported(self) -> None:
        del os.environ["RUNNER_TEMP"]
        record, error = self.run_phase([sys.executable, "-c", "pass"])
        self.assertIsNone(error)
        self.assertTrue(str(record["report"]).startswith("unavailable"))
        self.assertNotIn("PYTEST_PLUGINS", os.environ)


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

    def test_plan_without_a_record_behaves_as_before(self) -> None:
        self.assertEqual(
            ("full", ""),
            runner.plan_test_scope(
                Path("."), "Quantum-L9/Consumer", {"GITHUB_EVENT_NAME": "push"}
            ),
        )


if __name__ == "__main__":
    unittest.main()

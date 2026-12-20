"""CORE-UNITTEST-HOOK: a unittest test phase is proven complete or incomplete.

A consumer whose test phase runs ``python -m unittest`` (Core's own
``REPO_TEST_RUNNER`` among them) wrote no session line, so its receipt could
only say ``complete: "unknown"``. These tests run real ``python -m unittest``
under the phase's report environment, as ``run-repository-verification``
does, and build the receipt from what it wrote.

The witness: a unittest run that leaves a declared test module out must read
``complete: false`` naming the missing tests, never ``unknown``.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

from tests.actions.test_repository_verification_receipt_report import (
    ReportedPhaseCase,
    runner,
    writer,
)
from tests.tools.test_receipt_completeness import commit, declare_roots
from tests.tools.test_analyze_receipt import ROOT, git

CASE_A = (
    "import unittest\n\n\nclass ATests(unittest.TestCase):\n"
    "    def test_one(self):\n        pass\n\n    def test_two(self):\n        pass\n"
)
CASE_B = (
    "import unittest\n\n\nclass BTests(unittest.TestCase):\n"
    "    def test_three(self):\n        pass\n"
)
FILES = {"tests/__init__.py": "", "tests/test_a.py": CASE_A, "tests/test_b.py": CASE_B}


class UnittestPhaseCase(ReportedPhaseCase):
    def setUp(self) -> None:
        super().setUp()
        git(self.workspace, "init", "-q")
        self.head = commit(self.workspace, FILES)
        self.core = self.temp / "core"
        self.core.mkdir()
        git(self.core, "init", "-q")
        commit(self.core, {".github/workflows/org-ci.yml": "name: x\n"})
        self.core_sha = declare_roots(self.core, {"Quantum-L9/Consumer": ["tests/**"]})

    def unittest_phase(
        self, *modules: str
    ) -> tuple[dict[str, object], BaseException | None]:
        record, error = self.run_phase([sys.executable, "-m", "unittest", *modules])
        final = {"phase": "test", **record}
        (self.report / runner.PHASES_RECORD_FILE).write_text(
            json.dumps([final]), encoding="utf-8"
        )
        return record, error


def build_receipt(case: UnittestPhaseCase) -> dict[str, Any]:
    """The receipt for the phase ``case`` ran, validated."""

    env = {
        "RECEIPT_REPOSITORY": "Quantum-L9/Consumer",
        "RECEIPT_REVISION": case.head,
        "RECEIPT_WORKSPACE": str(case.workspace),
        "RECEIPT_MATRIX_ID": "org-semgrep",
        "RECEIPT_JOB_STATUS": "success",
        "RECEIPT_VERIFY_OUTCOME": "success",
        "CORE_SHA": case.core_sha,
        "GITHUB_RUN_ID": "1",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_JOB": "analyze",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_SHA": case.head,
        "GITHUB_WORKFLOW_REF": "Quantum-L9/l9-ci-core/.github/workflows/org-ci.yml@refs/heads/main",
        "RUNNER_TEMP": str(case.runner_temp),
    }
    receipt = writer.build(env, case.temp / "out", case.core)
    problems = writer.validate(receipt)
    if problems:
        raise AssertionError(f"the receipt is invalid: {problems}")
    return receipt


class UnittestWitnessTests(UnittestPhaseCase):
    """Failing first: before the hook a unittest phase was always unknown."""

    def test_a_unittest_run_missing_a_module_is_incomplete_not_unknown(self) -> None:
        record, error = self.unittest_phase("tests.test_a")
        self.assertIsNone(error)
        completeness = build_receipt(self)["completeness"]
        self.assertIs(False, completeness["complete"], completeness)
        self.assertEqual(
            ["tests/test_b.py::BTests::test_three"], completeness["missing_sample"]
        )

    def test_a_whole_unittest_run_is_complete(self) -> None:
        record, error = self.unittest_phase("tests.test_a", "tests.test_b")
        self.assertIsNone(error)
        receipt = build_receipt(self)
        self.assertIs(
            True, receipt["completeness"]["complete"], receipt["completeness"]
        )
        counts = receipt["phases"][-1]["counts"]
        self.assertEqual(
            ("known", 3, 3), (counts["status"], counts["executed"], counts["passed"])
        )


MAIN = '\n\nif __name__ == "__main__":\n    unittest.main()\n'


class TestScriptWitnessTests(UnittestPhaseCase):
    """CICV-M116: a phase that runs each test file as a script (``python -B
    scripts/tests/test_x.py``, as Cursor-Governance's controller suite does)
    wrote no line, so every test it ran read as not collected."""

    def setUp(self) -> None:
        super().setUp()
        self.head = commit(
            self.workspace,
            {"tests/test_a.py": CASE_A + MAIN, "tests/test_b.py": CASE_B + MAIN},
        )

    def script_phase(self, command: str) -> BaseException | None:
        record, error = self.run_phase(["bash", "-c", command, sys.executable])
        final = {"phase": "test", **record}
        (self.report / runner.PHASES_RECORD_FILE).write_text(
            json.dumps([final]), encoding="utf-8"
        )
        return error

    def test_test_files_run_as_scripts_are_complete(self) -> None:
        # One from the workspace, one from its own directory (a second rootdir).
        error = self.script_phase(
            '"$0" -B tests/test_a.py && cd tests && "$0" test_b.py -v'
        )
        self.assertIsNone(error)
        receipt = build_receipt(self)
        self.assertIs(
            True, receipt["completeness"]["complete"], receipt["completeness"]
        )
        counts = receipt["phases"][-1]["counts"]
        self.assertEqual(("known", 3, 3), (counts["status"], counts["executed"], counts["passed"]))  # fmt: skip

    def test_a_test_file_not_run_is_still_missing(self) -> None:
        self.assertIsNone(self.script_phase('"$0" tests/test_a.py'))
        completeness = build_receipt(self)["completeness"]
        self.assertIs(False, completeness["complete"], completeness)
        self.assertEqual(["tests/test_b.py::BTests::test_three"], completeness["missing_sample"])  # fmt: skip

    def test_a_script_not_named_as_a_test_file_records_nothing(self) -> None:
        commit(
            self.workspace, {"tools/check.py": CASE_A.replace("ATests", "Check") + MAIN}
        )
        self.assertIsNone(self.script_phase('"$0" tools/check.py'))
        path = self.report / runner.phase_report_file("test")
        self.assertFalse(path.is_file() and path.read_text(encoding="utf-8").strip())


SHAPES = """import unittest


class Shapes(unittest.TestCase):
    def test_pass(self):
        pass

    def test_fail(self):
        self.fail("x")

    def test_error(self):
        raise RuntimeError("x")

    @unittest.skip("x")
    def test_skip(self):
        pass

    @unittest.expectedFailure
    def test_expected(self):
        self.fail("x")

    @unittest.expectedFailure
    def test_unexpected(self):
        pass

    def test_subtests(self):
        for value in (1, 2):
            with self.subTest(value=value):
                self.fail("x")


class BrokenSetup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError("setup")

    def test_never(self):
        pass
"""


class UnittestLineTests(UnittestPhaseCase):
    def lines(self) -> list[dict[str, Any]]:
        path = self.report / runner.phase_report_file("test")
        return writer.read_sessions(path) if path.is_file() else []

    def run_files(self, files: dict[str, str], *argv: str) -> BaseException | None:
        commit(self.workspace, files)
        return self.unittest_phase(*argv)[1]

    def test_each_outcome_counts_once_per_test(self) -> None:
        error = self.run_files({"tests/test_shapes.py": SHAPES}, "tests.test_shapes")
        self.assertIsInstance(error, runner.PhaseError)  # the run failed, as it should
        [line] = self.lines()
        self.assertEqual("unittest", line["runner"])
        self.assertEqual(
            {"selected": 8, "passed": 2, "failed": 3, "errored": 2, "skipped": 1,
             "collection_errors": 0, "exitstatus": 1},
            {k: line[k] for k in ("selected", "passed", "failed", "errored", "skipped",
                                  "collection_errors", "exitstatus")},
        )  # fmt: skip
        self.assertIn("tests/test_shapes.py::BrokenSetup::test_never", line["items"])
        self.assertEqual(self.workspace.resolve(), Path(line["rootdir"]).resolve())
        # CI-SELECTIVE-REUSE L2: which tests did not pass, by identity.
        outcomes = line["outcomes"]
        base = "tests/test_shapes.py::"
        self.assertEqual([base + "BrokenSetup::test_never"], outcomes["unreported"])
        self.assertEqual(
            [base + "Shapes::test_fail", base + "Shapes::test_subtests",
             base + "Shapes::test_unexpected"],
            outcomes["failed"],
        )  # fmt: skip
        # The class setup error belongs to no test, so one test errored.
        self.assertEqual([base + "Shapes::test_error"], outcomes["errored"])
        self.assertEqual([base + "Shapes::test_skip"], outcomes["skipped"])
        not_passed = {nodeid for listed in outcomes.values() for nodeid in listed}
        self.assertEqual(line["passed"], len(set(line["items"]) - not_passed))

    def test_a_module_that_fails_to_import_is_a_collection_error(self) -> None:
        error = self.run_files({"tests/test_broken.py": "import nowhere_at_all\n"},
                               "tests.test_broken", "tests.test_a")  # fmt: skip
        self.assertIsInstance(error, runner.PhaseError)
        [line] = self.lines()
        self.assertEqual((1, 2), (line["collection_errors"], line["selected"]))
        self.assertTrue(all("test_broken" not in item for item in line["items"]))

    def test_a_run_stopped_early_reads_partial(self) -> None:
        failing = CASE_A.replace(
            "def test_one(self):\n        pass",
            "def test_one(self):\n        self.fail('x')",
        )
        self.run_files({"tests/test_a.py": failing}, "-f", "tests.test_a")
        receipt = build_receipt(self)
        self.assertTrue(receipt["phases"][-1]["counts"]["partial"])
        self.assertIs(False, receipt["completeness"]["complete"])

    def test_no_tests_exit_five(self) -> None:
        self.run_files({"tests/test_empty.py": "X = 1\n"}, "tests.test_empty")
        [line] = self.lines()
        self.assertEqual(
            (0, 5, []), (line["selected"], line["exitstatus"], line["items"])
        )

    def test_a_nested_unittest_run_records_nothing(self) -> None:
        nested = (
            "import subprocess, sys, unittest\n\n\nclass Nest(unittest.TestCase):\n"
            "    def test_nested(self):\n"
            "        subprocess.run([sys.executable, '-m', 'unittest', 'tests.test_b'], check=True)\n"
        )
        self.run_files({"tests/test_nest.py": nested}, "tests.test_nest")
        [line] = self.lines()
        self.assertEqual(["tests/test_nest.py::Nest::test_nested"], line["items"])

    def test_a_process_that_is_not_unittest_records_nothing(self) -> None:
        record, error = self.run_phase([sys.executable, "-c", "import unittest"])
        self.assertIsNone(error)
        self.assertEqual([], self.lines())


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.hook = runner_hook()

    def test_only_a_unittest_command_line_installs(self) -> None:
        runs = self.hook.runs_unittest
        self.assertTrue(runs(["python", "-m", "unittest", "tests"]))
        self.assertTrue(runs(["python", "-m", "coverage", "run", "--parallel-mode", "-m", "unittest", "x"]))  # fmt: skip
        self.assertTrue(runs(["python", "-munittest"]))
        self.assertFalse(runs(["python", "-m", "pytest"]))
        self.assertFalse(runs(["python", "-c", "import unittest"]))

    def test_only_a_test_file_run_as_a_script_installs(self) -> None:
        runs = self.hook.runs_test_script
        for argv in (
            ["python", "-B", "scripts/tests/test_x.py", "-v"],
            ["python", "tests/test_x.py"],
            ["python", "-W", "error", "-X", "dev", "a/b_test.py"],
            ["python", "-BuWerror", "test_x.py"],
            ["python", "-BW", "error", "test_x.py"],
            ["python", "--check-hash-based-pycs", "never", "test_x.py"],
            ["python", "--", "test_x.py"],
        ):
            self.assertTrue(runs(argv), argv)
        for argv in (
            ["python", "tools/check.py"],
            ["python", "-m", "pytest", "test_x.py"],
            ["python", "-c", "pass", "test_x.py"],
            ["python", "-Bc", "pass", "test_x.py"],
            ["python", "-", "test_x.py"],
            ["python", "-W", "test_x.py", "run.py"],
            ["python"],
        ):
            self.assertFalse(runs(argv), argv)

    def test_a_test_script_installs_with_a_report(self) -> None:
        env = {self.hook.REPORT_ENV: "/nowhere"}
        with (
            unittest.mock.patch.dict(os.environ, env, clear=True),
            unittest.mock.patch.object(self.hook, "_wrap"),
        ):
            self.assertTrue(
                self.hook.install(["python", "-B", "scripts/tests/test_x.py"])
            )
            self.assertFalse(self.hook.install(["python", "scripts/run.py"]))

    def test_without_a_report_or_under_another_owner_nothing_installs(self) -> None:
        argv = ["python", "-m", "unittest"]
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(self.hook.install(argv))
        env = {self.hook.REPORT_ENV: "/nowhere", self.hook.OWNER_ENV: "1"}
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(self.hook.install(argv))

    def test_a_write_error_never_fails_the_run(self) -> None:
        self.hook.Reporter("/nowhere/at/all.jsonl", "/").write({"x": 1})  # no exception


class TwoHookCopiesTests(unittest.TestCase):
    """Core's own test phase runs with the pinned action's hook on PYTHONPATH,
    and its tests start unittest with the repository's copy in front: two
    copies of the hook in one process must still write one line per run
    (#454 canary, run 48089649947, job 147563240699)."""

    def test_two_copies_on_the_path_write_one_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            copies = []
            for name in ("repository", "pinned"):
                copy = root / name
                shutil.copytree(HOOK_DIR, copy)
                copies.append(str(copy))
            suite = root / "suite"
            (suite / "tests").mkdir(parents=True)
            (suite / "tests" / "__init__.py").write_text("", encoding="utf-8")
            (suite / "tests" / "test_one.py").write_text(CASE_B, encoding="utf-8")
            report = root / "sessions.jsonl"
            env = {**os.environ, "PYTHONPATH": os.pathsep.join(copies),
                   runner.REPORT_ENV: str(report)}  # fmt: skip
            env.pop(runner_hook().OWNER_ENV, None)
            subprocess.run(
                [sys.executable, "-m", "unittest", "tests.test_one"],
                cwd=suite, env=env, capture_output=True, text=True, check=True,
            )  # fmt: skip
            lines = report.read_text(encoding="utf-8").splitlines()
            self.assertEqual(1, len(lines), lines)
            self.assertEqual(
                ["tests/test_one.py::BTests::test_three"], json.loads(lines[0])["items"]
            )

    def test_a_second_copy_does_not_wrap_again(self) -> None:
        first, second = runner_hook(), runner_hook()
        self.assertIsNot(first, second)

        Runner = fresh_runner()

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.jsonl"
            first._wrap(Runner, first.Reporter(str(path), str(ROOT)))
            second._wrap(Runner, second.Reporter(str(path), str(ROOT)))
            Runner(stream=io.StringIO()).run(unittest.TestSuite())
            self.assertEqual(1, len(path.read_text(encoding="utf-8").splitlines()))


class SiteCustomizeTests(unittest.TestCase):
    def test_a_shadowed_consumer_sitecustomize_still_runs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            consumer = Path(directory)
            (consumer / "sitecustomize.py").write_text(
                "import os\nos.environ['CONSUMER_SITE'] = 'ran'\n", encoding="utf-8"
            )
            env = {
                **os.environ,
                "PYTHONPATH": os.pathsep.join([str(HOOK_DIR), str(consumer)]),
            }
            env.pop(runner.REPORT_ENV, None)
            out = subprocess.run(
                [sys.executable, "-c", "import os; print(os.environ.get('CONSUMER_SITE'))"],
                env=env, capture_output=True, text=True, check=True,
            )  # fmt: skip
            self.assertEqual("ran", out.stdout.strip())


HOOK_DIR = runner.REPORT_PLUGIN_DIR


def runner_hook() -> Any:
    spec = importlib.util.spec_from_file_location(
        "l9_analyze_unittest_under_test", HOOK_DIR / "l9_analyze_unittest.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def pristine_run() -> Any:
    """TextTestRunner.run with every copy of the hook's wrapper peeled off.

    When this suite itself runs under the activated hook (the canary's Core
    leg), the process's TextTestRunner.run is already wrapped, and a subclass
    inherits that wrapper; the hook's once-only marker then rightly refuses to
    wrap it again. A test that measures its own reporter needs the real run.
    """

    run = unittest.runner.TextTestRunner.run
    while getattr(run, "_l9_analyze_wrapped", False):
        cells = dict(zip(run.__code__.co_freevars, run.__closure__ or ()))
        run = cells["original"].cell_contents
    return run


def fresh_runner() -> type[unittest.TextTestRunner]:
    class Runner(unittest.TextTestRunner):
        run = pristine_run()

    return Runner


def shapes_case() -> type[unittest.TestCase]:
    """In-process cases for the reporter, built on demand so that unittest's
    own loader never collects them from this module."""

    class Shapes(unittest.TestCase):
        def test_pass(self) -> None:
            pass

        def test_fail(self) -> None:
            self.fail("x")

        def test_error(self) -> None:
            raise RuntimeError("x")

        @unittest.skip("x")
        def test_skip(self) -> None:
            pass

        @unittest.expectedFailure
        def test_expected(self) -> None:
            self.fail("x")

        @unittest.expectedFailure
        def test_unexpected(self) -> None:
            pass

        def test_subtests(self) -> None:
            for value in (1, 2):
                with self.subTest(value=value):
                    self.fail("x")

    return Shapes


class InProcessReporterTests(unittest.TestCase):
    """The reporter in this process, so its lines are measured."""

    def setUp(self) -> None:
        self.hook = runner_hook()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "sessions.jsonl"

    def run_suite(self, suite: unittest.TestSuite, **options: Any) -> dict[str, Any]:
        Runner = fresh_runner()

        reporter = self.hook.Reporter(str(self.path), str(ROOT))
        self.hook._wrap(Runner, reporter)
        Runner(stream=io.StringIO(), **options).run(suite)
        [line] = [json.loads(text) for text in self.path.read_text().splitlines()]
        return line

    def test_outcomes_fold_to_one_per_test(self) -> None:
        loader = unittest.TestLoader()
        suite = unittest.TestSuite([loader.loadTestsFromTestCase(shapes_case())])
        line = self.run_suite(suite)
        self.assertEqual(
            {"selected": 7, "passed": 2, "failed": 3, "errored": 1, "skipped": 1,
             "collection_errors": 0, "exitstatus": 1, "runner": "unittest"},
            {k: line[k] for k in ("selected", "passed", "failed", "errored", "skipped",
                                  "collection_errors", "exitstatus", "runner")},
        )  # fmt: skip
        prefix = "tests/actions/test_repository_verification_unittest_report.py::"
        self.assertTrue(
            any(
                item.startswith(prefix) and item.endswith("::test_pass")
                for item in line["items"]
            ),
            line["items"],
        )

    def test_an_import_failure_is_a_collection_error(self) -> None:
        suite = unittest.TestLoader().loadTestsFromName("nowhere_at_all_l9")
        line = self.run_suite(suite)
        self.assertEqual((0, 1, [], 0), (line["selected"], line["collection_errors"], line["items"], line["errored"]))  # fmt: skip

    def test_an_unstarted_test_has_no_outcome(self) -> None:
        suite = unittest.TestLoader().loadTestsFromTestCase(shapes_case())
        line = self.run_suite(suite, failfast=True)
        counted = sum(line[k] for k in ("passed", "failed", "errored", "skipped"))
        self.assertLess(counted, line["selected"])

    def test_an_empty_run_exits_five(self) -> None:
        line = self.run_suite(unittest.TestSuite())
        self.assertEqual((0, 5), (line["selected"], line["exitstatus"]))

    def test_a_runner_with_its_own_make_result_keeps_it(self) -> None:
        Runner = fresh_runner()

        self.hook._wrap(Runner, self.hook.Reporter(str(self.path), str(ROOT)))
        runner_instance = Runner(stream=io.StringIO())
        own = runner_instance._makeResult
        runner_instance._makeResult = own  # an instance attribute, as some runners set
        runner_instance.run(unittest.TestSuite())
        self.assertIs(own, runner_instance.__dict__["_makeResult"])

    def test_a_reporter_failure_never_fails_the_run(self) -> None:
        Runner = fresh_runner()

        reporter = self.hook.Reporter(str(self.path), str(ROOT))
        reporter.line = None  # type: ignore[method-assign]  # calling it raises
        self.hook._wrap(Runner, reporter)
        result = Runner(stream=io.StringIO()).run(unittest.TestSuite())
        self.assertTrue(result.wasSuccessful())
        self.assertFalse(self.path.exists())

    def test_a_case_without_a_file_has_no_identity(self) -> None:
        reporter = self.hook.Reporter(str(self.path), str(ROOT))
        self.assertIsNone(reporter.identity(unittest.FunctionTestCase(lambda: None)))

    def test_install_wraps_the_real_runner_for_a_unittest_process(self) -> None:
        env = {self.hook.REPORT_ENV: str(self.path)}
        with (
            unittest.mock.patch.dict(os.environ, env, clear=True),
            unittest.mock.patch.object(unittest.runner.TextTestRunner, "run",
                                       pristine_run()),
        ):  # fmt: skip
            self.assertTrue(self.hook.install(["python", "-m", "unittest"]))
            self.assertEqual(str(os.getpid()), os.environ[self.hook.OWNER_ENV])
            unittest.runner.TextTestRunner(stream=io.StringIO()).run(
                unittest.TestSuite()
            )
        self.assertTrue(self.path.exists())


class InProcessSiteCustomizeTests(unittest.TestCase):
    def test_it_installs_and_chains_the_shadowed_sitecustomize(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            consumer = Path(directory)
            (consumer / "sitecustomize.py").write_text(
                "import os\nos.environ['CONSUMER_SITE_IN_PROCESS'] = 'ran'\n",
                encoding="utf-8",
            )
            saved = sys.modules.get("sitecustomize")
            self.addCleanup(lambda: sys.modules.__setitem__("sitecustomize", saved) if saved else sys.modules.pop("sitecustomize", None))  # fmt: skip
            with (
                unittest.mock.patch.object(
                    sys, "path", [str(HOOK_DIR), str(consumer), *sys.path]
                ),
                unittest.mock.patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop(runner.REPORT_ENV, None)
                spec = importlib.util.spec_from_file_location(
                    "l9_sitecustomize_under_test", HOOK_DIR / "sitecustomize.py"
                )
                assert spec is not None
                assert spec.loader is not None
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                self.assertEqual("ran", os.environ.get("CONSUMER_SITE_IN_PROCESS"))

    def test_a_broken_hook_never_fails_start_up(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "l9_sitecustomize_broken", HOOK_DIR / "sitecustomize.py"
        )
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        with (
            unittest.mock.patch.dict(sys.modules, {"l9_analyze_unittest": None}),
            unittest.mock.patch.object(sys, "path", [str(HOOK_DIR)]),
        ):
            spec.loader.exec_module(module)  # the import fails inside; nothing raises


if __name__ == "__main__":
    unittest.main()

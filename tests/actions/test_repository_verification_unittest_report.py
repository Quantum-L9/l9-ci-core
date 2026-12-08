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
import json
import os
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
from tests.tools.test_analyze_receipt import git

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

    def receipt(self) -> dict[str, Any]:
        env = {
            "RECEIPT_REPOSITORY": "Quantum-L9/Consumer",
            "RECEIPT_REVISION": self.head,
            "RECEIPT_WORKSPACE": str(self.workspace),
            "RECEIPT_MATRIX_ID": "org-semgrep",
            "RECEIPT_JOB_STATUS": "success",
            "RECEIPT_VERIFY_OUTCOME": "success",
            "CORE_SHA": self.core_sha,
            "GITHUB_RUN_ID": "1",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_JOB": "analyze",
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_SHA": self.head,
            "GITHUB_WORKFLOW_REF": "Quantum-L9/l9-ci-core/.github/workflows/org-ci.yml@refs/heads/main",
            "RUNNER_TEMP": str(self.runner_temp),
        }
        receipt = writer.build(env, self.temp / "out", self.core)
        self.assertEqual([], writer.validate(receipt), receipt)
        return receipt


class UnittestWitnessTests(UnittestPhaseCase):
    """Failing first: before the hook a unittest phase was always unknown."""

    def test_a_unittest_run_missing_a_module_is_incomplete_not_unknown(self) -> None:
        record, error = self.unittest_phase("tests.test_a")
        self.assertIsNone(error)
        completeness = self.receipt()["completeness"]
        self.assertIs(False, completeness["complete"], completeness)
        self.assertEqual(
            ["tests/test_b.py::BTests::test_three"], completeness["missing_sample"]
        )

    def test_a_whole_unittest_run_is_complete(self) -> None:
        record, error = self.unittest_phase("tests.test_a", "tests.test_b")
        self.assertIsNone(error)
        receipt = self.receipt()
        self.assertIs(
            True, receipt["completeness"]["complete"], receipt["completeness"]
        )
        counts = receipt["phases"][-1]["counts"]
        self.assertEqual(
            ("known", 3, 3), (counts["status"], counts["executed"], counts["passed"])
        )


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
        receipt = self.receipt()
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

    def test_without_a_report_or_under_another_owner_nothing_installs(self) -> None:
        argv = ["python", "-m", "unittest"]
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(self.hook.install(argv))
        env = {self.hook.REPORT_ENV: "/nowhere", self.hook.OWNER_ENV: "1"}
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(self.hook.install(argv))

    def test_a_write_error_never_fails_the_run(self) -> None:
        self.hook.Reporter("/nowhere/at/all.jsonl", "/").write({"x": 1})  # no exception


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
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


if __name__ == "__main__":
    unittest.main()

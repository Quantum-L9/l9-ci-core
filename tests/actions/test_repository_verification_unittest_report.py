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

import json
import sys
import unittest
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


if __name__ == "__main__":
    unittest.main()

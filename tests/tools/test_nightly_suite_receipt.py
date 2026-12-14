"""The Analyze receipt a nightly full-suite leg writes (CICV-A1).

nightly-full-suite.yml runs Core's writer (``tools/analyze_receipt.py write``)
after each leg's verification, inside a Core ``schedule`` run that checked out
another repository's planned head in ``./consumer``. These cases build the
receipt from exactly that context: ``GITHUB_SHA`` is Core's revision, never the
tested one, and the subject is the planned consumer revision
(``RECEIPT_REVISION``, ``matrix.revision``).

Every case is a negative control except the first: a failing test, an
incomplete collection, a phase that did not run, a cancelled leg, a leg that
tested another revision than it planned, a missing report and a repository
with no contract must each stay visible and must never read ``pass``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from tests.tools.test_analyze_receipt import TOOL, git, receipt_tool, session
from tests.tools.test_receipt_completeness import (
    CompletenessCase,
    commit,
    declare_roots,
)

NIGHTLY_WORKFLOW = ".github/workflows/nightly-full-suite.yml"
FILES = {
    "tests/test_a.py": "def test_one():\n    pass\n\n\ndef test_two():\n    pass\n",
}
ITEMS = ["tests/test_a.py::test_one", "tests/test_a.py::test_two"]


class NightlyLegCase(CompletenessCase):
    def setUp(self) -> None:
        super().setUp()
        commit(self.core, {NIGHTLY_WORKFLOW: "name: Nightly full suite (Core)\n"})
        self.core_sha = declare_roots(self.core, {"Quantum-L9/Consumer": ["tests/**"]})
        self.nightly_blob = git(
            self.core, "rev-parse", f"{self.core_sha}:{NIGHTLY_WORKFLOW}"
        )
        self.event.write_text(json.dumps({"schedule": "13 10 * * *"}), encoding="utf-8")

    def leg_env(self, **overrides: str) -> dict[str, str]:
        """What nightly-full-suite.yml's receipt step passes for one leg."""
        env = {
            "GITHUB_EVENT_NAME": "schedule",
            # The Core run's own revision: not the consumer's.
            "GITHUB_SHA": self.core_sha,
            "GITHUB_JOB": "suite",
            "GITHUB_WORKFLOW_REF": (
                f"Quantum-L9/l9-ci-core/{NIGHTLY_WORKFLOW}@refs/heads/main"
            ),
            "RECEIPT_MATRIX_ID": "nightly-full-suite-quantum-l9-consumer",
            "RECEIPT_CLASS": "",
            "RECEIPT_CLASS_MODE": "",
        }
        env.update(overrides)
        return env

    def leg(
        self,
        lines: list[dict[str, Any]] | None,
        *,
        items: list[str] | None = None,
        **overrides: str,
    ) -> dict[str, Any]:
        self.head = commit(self.workspace, FILES)
        if lines is not None:
            self.write_report(lines)
        env = self.leg_env(RECEIPT_REVISION=self.head, **overrides)
        return self.build(**env)

    def obligation(self, receipt: dict[str, Any], ident: str) -> str:
        [row] = [row for row in receipt["obligations"] if row["id"] == ident]
        return row["status"]


class NightlyLegReceiptTests(NightlyLegCase):
    def test_a_whole_passing_leg_is_bound_to_the_consumer_revision(self) -> None:
        receipt = self.leg(
            [session(selected=2, passed=2, items=ITEMS, rootdir=str(self.workspace))]
        )
        self.assertEqual("pass", receipt["verdict"]["result"], receipt["obligations"])
        self.assertEqual(self.head, receipt["tested_revision"])
        self.assertEqual(self.head, receipt["requested_revision"])
        self.assertNotEqual(self.core_sha, receipt["tested_revision"])
        self.assertEqual(self.core_sha, receipt["core_sha"])
        self.assertEqual("schedule", receipt["event"])
        self.assertEqual("Quantum-L9/Consumer", receipt["repository"])
        self.assertEqual(NIGHTLY_WORKFLOW, receipt["workflow_path"])
        self.assertEqual(self.nightly_blob, receipt["workflow_blob"])
        self.assertIsNone(receipt["base"]["sha"])
        self.assertIn("nightly leg", receipt["base"]["reason"])
        self.assertIsNone(receipt["class"])
        self.assertEqual(("unscoped", True), (receipt["completeness"]["status"],
                                              receipt["completeness"]["complete"]))  # fmt: skip

    def test_a_failing_test_fails_the_receipt(self) -> None:
        receipt = self.leg(
            [
                session(
                    selected=2,
                    passed=1,
                    failed=1,
                    exitstatus=1,
                    items=ITEMS,
                    rootdir=str(self.workspace),
                )
            ],  # fmt: skip
            RECEIPT_JOB_STATUS="failure",
            RECEIPT_VERIFY_STATUS="fail",
            RECEIPT_VERIFY_FAILURE="command",
        )
        self.assertEqual("fail", receipt["verdict"]["result"])
        self.assertEqual("unsatisfied", self.obligation(receipt, "tests_passed"))
        self.assertEqual(1, receipt["phases"][-1]["counts"]["failed"])

    def test_an_incomplete_collection_is_never_pass(self) -> None:
        receipt = self.leg(
            [
                session(
                    selected=1, passed=1, items=ITEMS[:1], rootdir=str(self.workspace)
                )
            ]
        )
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual(
            (False, 1),
            (receipt["completeness"]["complete"], receipt["completeness"]["missing"]),
        )
        self.assertEqual(
            ["tests/test_a.py::test_two"], receipt["completeness"]["missing_sample"]
        )

    def test_a_phase_that_did_not_run_is_listed_not_run(self) -> None:
        self.head = commit(self.workspace, FILES)
        self.write_phases([
            {"phase": "setup", "phase_status": "fail", "report": "plugin"},
            {"phase": "validate", "phase_status": "not_run", "report": None},
            {"phase": "check", "phase_status": "not_run", "report": None},
            {"phase": "test", "phase_status": "not_run", "report": None},
        ])  # fmt: skip
        receipt = self.build(**self.leg_env(
            RECEIPT_REVISION=self.head, RECEIPT_JOB_STATUS="failure",
            RECEIPT_VERIFY_STATUS="fail", RECEIPT_VERIFY_FAILURE="command",
        ))  # fmt: skip
        self.assertEqual("fail", receipt["verdict"]["result"])
        self.assertEqual(
            ["fail", "not_run", "not_run", "not_run"],
            [phase["status"] for phase in receipt["phases"]],
        )
        self.assertEqual("unknown", receipt["phases"][-1]["counts"]["status"])

    def test_a_cancelled_or_timed_out_leg_reads_cancelled(self) -> None:
        receipt = self.leg(
            None, RECEIPT_JOB_STATUS="cancelled", RECEIPT_VERIFY_OUTCOME="cancelled",
            RECEIPT_VERIFY_STATUS="",
        )  # fmt: skip
        self.assertEqual("cancelled", receipt["verdict"]["result"])
        self.assertEqual([], receipt["phases"])
        self.assertEqual("repository verification cancelled", receipt["phases_reason"])

    def test_a_leg_that_tested_another_revision_is_not_bound(self) -> None:
        planned = "f" * 40
        receipt = self.leg(
            [session(selected=2, passed=2, items=ITEMS, rootdir=str(self.workspace))]
        )
        self.assertEqual("pass", receipt["verdict"]["result"])
        wrong = self.build(**self.leg_env(RECEIPT_REVISION=planned))
        self.assertEqual("unsatisfied", self.obligation(wrong, "revision_bound"))
        self.assertNotEqual("pass", wrong["verdict"]["result"])
        self.assertEqual((self.head, planned), (wrong["tested_revision"],
                                                wrong["requested_revision"]))  # fmt: skip

    def test_a_missing_report_is_never_pass(self) -> None:
        receipt = self.leg(None)
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual([], receipt["phases"])
        self.assertEqual("unknown", receipt["completeness"]["status"])
        self.assertIsNone(receipt["raw_report"]["phases"])

    def test_a_repository_without_a_contract_is_recorded_not_passed(self) -> None:
        # not_applicable: no repository contract, no suite; the leg stays green
        # (Enforce warns) and the receipt says so without reading pass.
        receipt = self.leg(
            None, RECEIPT_VERIFY_STATUS="not_applicable", RECEIPT_VERIFY_MODE="",
            RECEIPT_VERIFY_FAILURE="",
        )  # fmt: skip
        self.assertEqual(
            "not_applicable", receipt["verdict"]["repository_verification"]
        )
        self.assertNotEqual("pass", receipt["verdict"]["result"])


class NightlyLegWriteCommandTests(NightlyLegCase):
    """``write`` as the step runs it: it exits 0 for an incomplete or failed
    leg (the leg's own enforcement decides), and the receipt validates."""

    def write(
        self, **overrides: str
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        env = {**self.env(), **self.leg_env(RECEIPT_REVISION=self.head, **overrides)}
        env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
        env.pop("GITHUB_STEP_SUMMARY", None)
        completed = subprocess.run(
            [sys.executable, "-I", str(TOOL), "write", "--out", str(self.out),
             "--core", str(self.core)],
            env=env, capture_output=True, text=True, check=False, timeout=120,
        )  # fmt: skip
        receipt = json.loads(
            (self.out / receipt_tool.RECEIPT_FILE).read_text(encoding="utf-8")
        )
        self.assertEqual([], receipt_tool.validate(receipt))
        return completed, receipt

    def test_write_records_a_failed_leg_without_masking_it(self) -> None:
        self.head = commit(self.workspace, FILES)
        self.write_report([session(selected=2, passed=1, failed=1, exitstatus=1, items=ITEMS,
                                   rootdir=str(self.workspace))])  # fmt: skip
        completed, receipt = self.write(RECEIPT_JOB_STATUS="failure")
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("fail", receipt["verdict"]["result"])
        attached = sorted(path.name for path in Path(self.out).iterdir())
        self.assertIn(receipt_tool.RECEIPT_FILE, attached)
        self.assertIn(receipt_tool.PHASES_RECORD_FILE, attached)


if __name__ == "__main__":
    import unittest

    unittest.main()

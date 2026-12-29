"""CORE-RECEIPT (l9-ci-core#447): every Analyze job uploads its receipt.

The `analyze` job of org-ci.yml ends with exactly three receipt steps: the
writer (Core's tools/analyze_receipt.py, fetched at `github.workflow_sha`), a
pinned actions/upload-artifact, and a check that the upload named an artifact
(a run without its receipt artifact never ends green). All run on success and
on failure (`if: always()`) and fail closed, as every Core step does. The artifact name embeds the run id, the run attempt and
the matrix id, so it is deterministic per job and attempt and the promotion
canary's legs, which share one run, never collide.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ORG_CI = ROOT / ".github/workflows/org-ci.yml"
CANARY = ROOT / ".github/workflows/promotion-canary.yml"
UPLOAD = "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
NAME = (
    "l9-core-analyze-receipt-${{ github.run_id }}-${{ github.run_attempt }}-"
    "${{ steps.runtime.outputs.matrix-id }}"
)


def analyze_steps() -> list[dict]:
    workflow = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
    return workflow["jobs"]["analyze"]["steps"]


class AnalyzeReceiptWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.steps = analyze_steps()
        self.write, self.upload, self.confirm = self.steps[-3:]

    def test_the_receipt_steps_end_the_analyze_job(self) -> None:
        self.assertEqual("receipt", self.write.get("id"))
        self.assertEqual("Write the Analyze receipt", self.write["name"])
        self.assertEqual("Upload the Analyze receipt", self.upload["name"])
        self.assertEqual("receipt_upload", self.upload.get("id"))
        self.assertEqual("Confirm the Analyze receipt artifact", self.confirm["name"])
        uploads = [s for s in self.steps if "upload-artifact" in str(s.get("uses", ""))]
        # The receipt, the phase durations beside it (CICV-M62 A-1), and the
        # test phase coverage (CORE-COV).
        self.assertEqual(["coverage_upload", "durations_upload", "receipt_upload"],
                         [s.get("id") for s in uploads])  # fmt: skip
        self.assertEqual(self.upload, uploads[-1])

    def test_the_test_phase_coverage_is_exported_as_telemetry(self) -> None:
        # CORE-COV: Analyze's own `make test` coverage, for the consumer's
        # Sonar step (run-sonar `coverage-artifact`); no second test run.
        coverage = next(s for s in self.steps if s.get("id") == "coverage_upload")
        self.assertIs(coverage, self.steps[-5])
        self.assertEqual("always()", str(coverage["if"]))
        self.assertEqual(self.upload["uses"], coverage["uses"])
        settings = coverage["with"]
        self.assertEqual(
            "l9-core-coverage-${{ github.run_id }}-${{ github.run_attempt }}-"
            "${{ steps.runtime.outputs.matrix-id }}",
            settings["name"],
        )
        # run-repository-verification's COVERAGE_DIR.
        self.assertEqual("${{ runner.temp }}/l9-analyze-coverage/", settings["path"])
        # Telemetry, never a gate: a repository without pytest-cov exports none.
        self.assertEqual("ignore", settings["if-no-files-found"])
        self.assertNotIn("continue-on-error", coverage)
        for other in ("l9-analyze-receipt", "l9-phase-durations"):
            self.assertNotIn(other, settings["path"])

    def test_the_durations_artifact_sits_beside_the_receipt(self) -> None:
        durations = next(s for s in self.steps if s.get("id") == "durations_upload")
        self.assertIs(durations, self.steps[-4])
        self.assertEqual("always()", str(durations["if"]))
        self.assertEqual(self.upload["uses"], durations["uses"])
        settings = durations["with"]
        self.assertEqual(
            "l9-core-phase-durations-${{ github.run_id }}-${{ github.run_attempt }}-"
            "${{ steps.runtime.outputs.matrix-id }}",
            settings["name"],
        )
        self.assertEqual("${{ runner.temp }}/l9-phase-durations/", settings["path"])
        # Telemetry, never a gate: a run without durations still gets its receipt.
        self.assertEqual("ignore", settings["if-no-files-found"])
        self.assertNotEqual(
            settings["path"], self.upload["with"]["path"], "never inside the receipt"
        )

    def test_both_always_run_and_fail_closed(self) -> None:
        for step in (self.write, self.upload, self.confirm):
            with self.subTest(step=step["name"]):
                self.assertEqual("always()", str(step["if"]))
                # Fail closed (tests/workflows/test_workflow_integrity_clean.py):
                # a job whose receipt cannot be written or uploaded is red.
                self.assertNotIn("continue-on-error", step)

    def test_the_artifact_is_named_by_run_attempt_and_matrix_id(self) -> None:
        self.assertTrue(str(self.upload["uses"]).startswith(UPLOAD))
        settings = self.upload["with"]
        self.assertEqual(NAME, settings["name"])
        self.assertEqual("${{ runner.temp }}/l9-analyze-receipt/", settings["path"])
        self.assertEqual("error", settings["if-no-files-found"])
        self.assertEqual(90, settings["retention-days"])

    def test_the_writer_is_cores_at_the_workflow_revision(self) -> None:
        env = self.write["env"]
        self.assertEqual("${{ github.workflow_sha }}", env["CORE_SHA"])
        self.assertEqual("${{ job.status }}", env["RECEIPT_JOB_STATUS"])
        self.assertEqual(
            "${{ steps.repository_verify.outcome }}", env["RECEIPT_VERIFY_OUTCOME"]
        )
        self.assertEqual("${{ steps.pr_class.outputs.class }}", env["RECEIPT_CLASS"])
        # The REST job id of this job, needing no permission.
        self.assertEqual("${{ job.check_run_id }}", env["RECEIPT_CHECK_RUN_ID"])
        run = self.write["run"]
        self.assertIn('fetch -q --depth=1 origin "${CORE_SHA}"', run)
        self.assertIn(
            'python3 -I "${core}/tools/analyze_receipt.py" write --out "${out}" --core "${core}"',
            run,
        )
        # Every failing exit says why (signal law).
        exits = run.count("exit 1")
        self.assertEqual(
            exits, len(re.findall(r"::error title=Analyze receipt::", run))
        )

    def test_a_missing_artifact_fails_the_job(self) -> None:
        # .github run 47999410778 emitted no artifact; a run like that is red.
        env = self.confirm["env"]
        self.assertEqual(
            "${{ steps.receipt_upload.outputs.artifact-id }}",
            env["RECEIPT_ARTIFACT_ID"],
        )
        run = self.confirm["run"]
        self.assertIn('if [ -z "${RECEIPT_ARTIFACT_ID}" ]; then', run)
        self.assertEqual(
            run.count("exit 1"),
            len(re.findall(r"::error title=Analyze receipt::", run)),
        )
        self.assertEqual(1, run.count("exit 1"))

    def test_the_writer_reads_no_log(self) -> None:
        self.assertNotIn("GITHUB_STEP_SUMMARY", self.write["run"])
        self.assertNotIn("tail", self.write["run"])


class CanaryReceiptTests(unittest.TestCase):
    def test_each_canary_leg_writes_and_uploads_its_receipt(self) -> None:
        workflow = yaml.safe_load(CANARY.read_text(encoding="utf-8"))
        # The pull request's legs; a base leg renders the base's org-ci.yml,
        # which carries the receipt only once this change is on the base.
        legs = [
            name
            for name, job in workflow["jobs"].items()
            if not name.startswith(("base", "scanbase"))
            and any(s.get("id") == "pr_class" for s in job.get("steps", []))
            and any(s.get("id") == "repository_verify" for s in job.get("steps", []))
        ]
        self.assertTrue(legs)
        for name in legs:
            steps = workflow["jobs"][name]["steps"]
            names = [s.get("name") for s in steps]
            with self.subTest(leg=name):
                self.assertIn("Write the Analyze receipt", names)
                write = next(s for s in steps if s.get("id") == "receipt")
                self.assertEqual(
                    "${{ job.check_run_id }}", write["env"]["RECEIPT_CHECK_RUN_ID"]
                )
                upload = next(
                    s for s in steps if s.get("name") == "Upload the Analyze receipt"
                )
                self.assertEqual(NAME, upload["with"]["name"])
                self.assertIn("Confirm the Analyze receipt artifact", names)
                runtime = next(s for s in steps if s.get("id") == "runtime")
                self.assertIn("canary-", runtime["env"]["INPUT_MATRIX_ID"])


if __name__ == "__main__":
    unittest.main()

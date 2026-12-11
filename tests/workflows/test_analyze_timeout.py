"""The required Analyze job's limit fits the full test phase it can run.

An unscoped test phase runs without a phase budget
(``run_test_phase``: ``full_budget = None`` under ``budget_scoped_only``), so
the ``analyze`` job's ``timeout-minutes`` is its only bound. CI-SCOPE-TIMEOUT
(docs/pr-test-scope.md, amendment 2026-12-11): Cursor-Governance #2002, a PR
changing three governed non-code files that no test names, fell back to the
full phase and was cancelled at the old 30-minute limit, twice, at 98% with no
failure. The measured job times are recorded below; the limit must cover the
worst of them with margin, and must not grow beyond what they justify.
"""

from __future__ import annotations

import math
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
DOC = ROOT / "docs" / "pr-test-scope.md"

#: Worst measured Analyze job time, in minutes, for a full test phase
#: (Cursor-Governance run 48744112693, jobs 149843338201 and 149859062990:
#: cancelled at 30:18 with pytest at 98%, extrapolated to ~32 minutes).
MEASURED_WORST_MINUTES = 32
#: Best measured, same shape (run 48740297183, job 149830757477: 24:17 job,
#: pytest 1407 s).
MEASURED_BEST_MINUTES = 24.3
#: Headroom over the worst observation: the observed spread between the two.
MARGIN = MEASURED_WORST_MINUTES / MEASURED_BEST_MINUTES
#: A limit beyond this is not justified by the measurements.
CEILING_MINUTES = 60


def analyze_timeout() -> int:
    workflow = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
    return int(workflow["jobs"]["analyze"]["timeout-minutes"])


class AnalyzeTimeoutTests(unittest.TestCase):
    def test_limit_covers_the_worst_full_phase_with_margin(self) -> None:
        floor = math.ceil(MEASURED_WORST_MINUTES * MARGIN)
        self.assertGreaterEqual(
            analyze_timeout(),
            floor,
            f"the analyze job must allow the measured full phase "
            f"({MEASURED_WORST_MINUTES} min) plus margin ({floor} min)",
        )

    def test_the_old_limit_is_inside_the_measured_range(self) -> None:
        # The defect: 30 lies between the best and worst measured full phase,
        # so a rerun could not reliably pass.
        self.assertLess(MEASURED_BEST_MINUTES, 30)
        self.assertGreater(MEASURED_WORST_MINUTES, 30)

    def test_limit_is_not_raised_beyond_the_measurements(self) -> None:
        self.assertLessEqual(analyze_timeout(), CEILING_MINUTES)

    def test_the_measurements_are_recorded_with_their_runs(self) -> None:
        text = DOC.read_text(encoding="utf-8")
        for evidence in (
            "48744112693",
            "149859062990",
            "48740297183",
            "149830757477",
            f"timeout-minutes: {analyze_timeout()}",
        ):
            self.assertIn(evidence, text)


if __name__ == "__main__":
    unittest.main()

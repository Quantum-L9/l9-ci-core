"""CCVC L5 Ruff-owner matrix honours its own equivalence contract.

docs/campaigns/ccvc/L5-RUFF-OWNER.json compares Core's Ruff execution (org-ci
repository verification -> Cursor-Governance ``make check``) with the
Cursor-Governance native lint job. The verdict must follow from the rows: a
non-equivalent dimension is a named gap, a guarantee gap makes the verdict
DIFFERENT, and every value carries evidence. This keeps a later edit of the
matrix from asserting a superset that its own rows do not support.
"""

from __future__ import annotations

import json
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
MATRIX = ROOT / "docs" / "campaigns" / "ccvc" / "L5-RUFF-OWNER.json"
SHA = re.compile(r"^[0-9a-f]{40}$")
VERDICTS = {"EQUIVALENT", "CORE-SUPERSET", "DIFFERENT"}


def _load() -> dict:
    return json.loads(MATRIX.read_text(encoding="utf-8"))


class L5RuffOwnerMatrixTests(unittest.TestCase):
    def test_subjects_are_pinned_to_full_revisions(self) -> None:
        subjects = _load()["subjects"]
        for side in ("core", "cg_native"):
            self.assertRegex(subjects[side]["revision"], SHA, side)
        self.assertRegex(subjects["tested_cg_revision"], SHA)

    def test_every_row_states_both_sides_with_evidence(self) -> None:
        bad = []
        for row in _load()["matrix"]:
            for side in ("core", "cg_native"):
                cell = row.get(side) or {}
                if not str(cell.get("value") or "").strip() or not cell.get("evidence"):
                    bad.append(f"{row.get('dimension')}:{side}")
            if not isinstance(row.get("equivalent"), bool):
                bad.append(f"{row.get('dimension')}:equivalent")
        self.assertEqual([], bad)

    def test_every_non_equivalent_row_is_exactly_one_named_gap(self) -> None:
        data = _load()
        dimensions = {row["dimension"] for row in data["matrix"]}
        unequal = {row["dimension"] for row in data["matrix"] if not row["equivalent"]}
        gapped = [gap["dimension"] for gap in data["gaps"]]
        self.assertEqual(len(gapped), len(set(gapped)), "a dimension is gapped twice")
        self.assertLessEqual(set(gapped), dimensions, "a gap names no matrix row")
        self.assertEqual(unequal, set(gapped))
        for gap in data["gaps"]:
            self.assertIn(gap["kind"], {"guarantee", "timing"}, gap["id"])

    def test_verdict_follows_from_the_gaps(self) -> None:
        data = _load()
        self.assertIn(data["verdict"], VERDICTS)
        guarantee = [gap["id"] for gap in data["gaps"] if gap["kind"] == "guarantee"]
        if guarantee:
            self.assertEqual("DIFFERENT", data["verdict"], guarantee)
        else:
            self.assertIn(data["verdict"], {"EQUIVALENT", "CORE-SUPERSET"})

    def test_tool_identity_rows_agree(self) -> None:
        rows = {row["dimension"]: row for row in _load()["matrix"]}
        for dimension in ("ruff_version", "ruff_binary_sha256"):
            row = rows[dimension]
            self.assertTrue(row["equivalent"], dimension)
            self.assertEqual(row["core"]["value"], row["cg_native"]["value"], dimension)

    def test_real_runs_found_the_same_findings(self) -> None:
        runs = _load()["real_runs"]
        self.assertEqual(
            runs["R-A"]["probe"]["findings"], runs["R-B"]["probe"]["findings"]
        )
        self.assertTrue(runs["findings_diff"].startswith("empty"))


if __name__ == "__main__":
    unittest.main()

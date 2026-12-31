"""Every step of org-ci's three jobs has a class in the blocking-check table.

``docs/blocking-check-classification.md`` classifies each ``org-ci.yml``
``analyze``, ``scanners`` and ``codeql`` step as correctness, security,
housekeeping, plumbing or pending.
A step added, renamed or removed without a row fails here, and a step marked
HOUSEKEEPING must carry "(advisory)" in its name: housekeeping never blocks.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "blocking-check-classification.md"
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
CLASSES = {
    "BLOCKING_CORRECTNESS",
    "BLOCKING_SECURITY",
    "HOUSEKEEPING",
    "PLUMBING",
    "PENDING",
    "SPLIT",
}
ROW = re.compile(r"^\| (?P<step>[^|]+?) \| (?P<cls>[A-Z_]+) \|")


#: Each job and the heading its table stands under; ``analyze`` comes first.
SECTIONS = {"scanners": "## Scanners (", "codeql": "## CodeQL ("}


def step_names(job: str = "analyze") -> list[str]:
    workflow = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
    return [
        str(step.get("name") or step.get("id"))
        for step in workflow["jobs"][job]["steps"]
    ]


def classified(job: str = "analyze") -> dict[str, str]:
    text = DOC.read_text(encoding="utf-8")
    if job == "analyze":
        section = text.split("## Repository verification", 1)[0]
    else:
        section = text.split(SECTIONS[job], 1)[1].split("\n## ", 1)[0]
    rows = {}
    for line in section.splitlines():
        match = ROW.match(line)
        if match and match["cls"] in CLASSES:
            rows[match["step"]] = match["cls"]
    return rows


class BlockingCheckClassificationTests(unittest.TestCase):
    def test_every_step_has_exactly_one_row(self) -> None:
        self.assertEqual(sorted(step_names()), sorted(classified()))

    def test_the_other_jobs_have_a_row_per_step_too(self) -> None:
        jobs = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))["jobs"]
        self.assertEqual({"analyze", *SECTIONS}, set(jobs))
        text = DOC.read_text(encoding="utf-8")
        for job, heading in SECTIONS.items():
            with self.subTest(job):
                self.assertIn(heading, text)
                self.assertEqual(sorted(step_names(job)), sorted(classified(job)))

    def test_housekeeping_steps_are_named_advisory(self) -> None:
        for step, cls in classified().items():
            if cls == "HOUSEKEEPING":
                self.assertTrue(step.endswith("(advisory)"), step)


if __name__ == "__main__":
    unittest.main()

"""Toolchain drift is reported once, and never enforced.

Operator decision 2026-11-20: only checks that protect working or secure code
block a merge; toolchain-version drift is housekeeping. org-ci's "Report
toolchain alignment (advisory)" step is the job's one report of it. A second
step used to read the same JSON and annotate every declaration again. These
tests run every ``analyze`` step that reports drift over one workspace and
count what they say about each declaration.
"""

from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
ALIGN = ROOT / ".github" / "actions" / "check-toolchain-alignment" / "align.py"
ACTION = "Quantum-L9/l9-ci-core/.github/actions/check-toolchain-alignment@"
REPORT = ".l9/runtime/toolchain-alignment.json"
ANNOTATION = re.compile(r"^::(warning|notice) file=([^,]+),line=(\d+)::(\S+)", re.M)
EMBEDDED = re.compile(r"<<'PY'\n(.*?)\n\s*PY$", re.S | re.M)


def analyze_steps(workflow: str = "org-ci.yml") -> list[dict[str, object]]:
    document = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    return document["jobs"]["analyze"]["steps"]


def reads_the_report(step: dict[str, object]) -> bool:
    return REPORT in str(step.get("env", "")) or REPORT in str(step.get("run", ""))


class OneReportTests(unittest.TestCase):
    def report(self, requirements: str | None) -> tuple[list[int], str, str]:
        """Every drift-reporting step of the job, in order, over one workspace."""
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            workspace.mkdir()
            summary = Path(temp) / "summary.md"
            summary.touch()
            if requirements is not None:
                (workspace / "requirements.txt").write_text(requirements, "utf-8")
            env = {
                "PATH": os.environ["PATH"],
                "GITHUB_WORKSPACE": str(workspace),
                "GITHUB_STEP_SUMMARY": str(summary),
                "REPORT": REPORT,
            }
            codes, output = [], ""
            for step in analyze_steps():
                if str(step.get("uses", "")).startswith(ACTION):
                    command = [sys.executable, "-I", str(ALIGN)]
                elif reads_the_report(step):
                    source = EMBEDDED.search(str(step["run"]))
                    assert source is not None
                    command = [sys.executable, "-I", "-c", source.group(1)]
                else:
                    continue
                done = subprocess.run(
                    command,
                    cwd=workspace,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                codes.append(done.returncode)
                output += done.stdout + done.stderr
            written = json.loads((workspace / REPORT).read_text(encoding="utf-8"))
            self.assertEqual("l9.toolchain-alignment/v1", written["schema"])
            return codes, output, summary.read_text(encoding="utf-8")

    def test_each_drifting_declaration_is_annotated_once(self) -> None:
        codes, output, summary = self.report(
            "ruff==0.0.1\nmypy==0.0.1\nsemgrep<1.0\npre-commit\nrequests==2.0.0\n"
        )
        self.assertEqual([0], codes)
        self.assertEqual(
            {
                ("warning", "requirements.txt", "1", "ruff"): 1,
                ("warning", "requirements.txt", "2", "mypy"): 1,
                ("warning", "requirements.txt", "3", "semgrep"): 1,
                # No version to compare: said, not called drift.
                ("notice", "requirements.txt", "4", "pre-commit"): 1,
            },
            dict(collections.Counter(ANNOTATION.findall(output))),
        )
        self.assertIn("- Status: `drift`", summary)
        self.assertEqual(1, summary.count("| ruff |"))

    def test_no_state_of_a_repository_fails_the_job(self) -> None:
        for name, requirements in (
            ("drift", "ruff==0.0.1\n"),
            ("unparseable", "ruff @ https://example.invalid/ruff.whl\n"),
            ("nothing declared", "requests==2.0.0\n"),
            ("no file", None),
        ):
            with self.subTest(name):
                codes, output, _ = self.report(requirements)
                self.assertEqual([0], codes)
                self.assertNotIn("::error", output)


class WiringTests(unittest.TestCase):
    def test_the_one_report_is_the_pinned_core_action(self) -> None:
        steps = analyze_steps()
        [report] = [s for s in steps if s.get("id") == "toolchain"]
        self.assertTrue(str(report["uses"]).startswith(ACTION))
        # Drift is housekeeping (operator decision 2026-11-20): the step says so.
        self.assertTrue(str(report["name"]).endswith("(advisory)"))
        self.assertNotIn("continue-on-error", report)
        self.assertNotIn("if", report)
        self.assertEqual([], [s.get("name") for s in steps if reads_the_report(s)])


if __name__ == "__main__":
    unittest.main()

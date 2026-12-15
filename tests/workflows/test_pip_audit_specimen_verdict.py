"""pip-audit's verdict for a specimen-only change and for a lockless root change (G9).

Lane B20-G9-PIP-AUDIT-SPECIMEN (CI-FR01), spec
docs/campaigns/ci-fr01/G9-PIP-AUDIT-SPECIMEN.md. Quantum-L9/l9-semantic-compiler-engine#98
(run 47449925002, job 145448796791) ran org-ci.yml at a52254e4. Its only
manifest change was the immutable specimen
``tests/specimens/l9-state-354a177/pyproject.toml``. The trigger regex took
that as a dependency change, and the job audited a repository root with no
uv.lock, requirements.txt or requirements/*.lock: "the audit is incomplete".

CORE-432 (#433) fixed the trigger with the Core-declared
``PIP_AUDIT_EVIDENCE_ROOTS``. Its tests stub ``python`` to exit before the lock
decision, so they show only whether the audit started. These tests let
acquisition succeed with recording fakes. The step then reaches its lock
decision, and they pin both verdicts end to end:

(a) a specimen-only pull request in the declared repository ends
    ``not_applicable``, and the judge step reports a pass. It never reaches
    "audit incomplete" and installs nothing.
(b) a root ``pyproject.toml`` change in that same lockless repository still
    fails closed: exit 1, ``not_executed (no lock file)``, "the audit is
    incomplete". pip-audit never runs, and the judge step does not run either.
"""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
ENGINE = "Quantum-L9/l9-semantic-compiler-engine"
SPECIMEN = "tests/specimens/l9-state-354a177/pyproject.toml"
INCOMPLETE = (
    "::error::pip-audit: a Python project with no uv.lock, requirements.txt or "
    "requirements/*.lock has no locked set to audit; the audit is incomplete"
)
# The engine's shape at #98: a Python project root with no lock of any kind.
LOCKLESS_ROOT = {
    "pyproject.toml": "[project]\nname = 'l9-semantic-compiler-engine'\n",
    "src/engine/__init__.py": "",
}


def job_steps() -> list[dict[str, Any]]:
    workflow = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
    # P0 C.3: pip-audit is a scanner of the one `scanners` job.
    return workflow["jobs"]["scanners"]["steps"]


def step(identifier: str) -> dict[str, Any]:
    [found] = [s for s in job_steps() if s.get("id") == identifier]
    return found


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(root),
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        },
    ).stdout.strip()


def fake(bin_dir: Path, name: str, log: Path) -> None:
    """A tool that records its arguments and succeeds."""
    tool = bin_dir / name
    tool.write_text(
        f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 0\n', encoding="utf-8"
    )
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)


class Verdict:
    def __init__(
        self, completed: subprocess.CompletedProcess[str], output: str, calls: str
    ):
        self.returncode = completed.returncode
        self.stdout = completed.stdout
        self.stderr = completed.stderr
        self.output = output
        self.calls = calls

    def outcome(self) -> str:
        found = [
            line for line in self.output.splitlines() if line.startswith("outcome=")
        ]
        return found[-1].removeprefix("outcome=") if found else ""


def audit(change: dict[str, str], *, event: str = "pull_request") -> Verdict:
    """Run the pip-audit step on a two-commit repository: LOCKLESS_ROOT, then ``change``."""
    pip_audit = step("pip_audit")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        git(root, "init", "-q", "-b", "main")
        for files in (LOCKLESS_ROOT, change):
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", "c")
        base, head = git(root, "rev-parse", "HEAD~1"), git(root, "rev-parse", "HEAD")
        bin_dir = root / ".bin"
        bin_dir.mkdir()
        calls = root / ".calls"
        calls.write_text("", encoding="utf-8")
        for name in ("python", "pip", "pip-audit", "uv"):
            fake(bin_dir, name, calls)
        output = root / ".out"
        output.write_text("", encoding="utf-8")
        completed = subprocess.run(
            ["bash", "-c", pip_audit["run"]],
            cwd=root,
            env={
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "GITHUB_OUTPUT": str(output),
                "GITHUB_STEP_SUMMARY": str(root / ".summary"),
                "RUNNER_TEMP": str(root / ".tmp"),
                "L9_CI_INSTALL_COMMAND": "",
                "EVENT_NAME": event,
                "PR_BASE": base,
                "PR_HEAD": head,
                "PUSH_BEFORE": base,
                "EVENT_SHA": head,
                "REPOSITORY": ENGINE,
                "PIP_AUDIT_EVIDENCE_ROOTS": pip_audit["env"].get(
                    "PIP_AUDIT_EVIDENCE_ROOTS", ""
                ),
                "PIP_AUDIT_REPORT": str(root / ".tmp" / "pip-audit.json"),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        return Verdict(
            completed,
            output.read_text(encoding="utf-8"),
            calls.read_text(encoding="utf-8"),
        )


def judge(outcome: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the judge step's Python body with the audit step's ``outcome``."""
    script = step("pip_audit_verdict")["run"]
    body = textwrap.dedent(script.split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        summary = root / ".summary"
        summary.write_text("", encoding="utf-8")
        completed = subprocess.run(
            ["python3", "-I", "-"],
            input=body,
            cwd=root,
            env={
                "PATH": os.environ["PATH"],
                "GITHUB_STEP_SUMMARY": str(summary),
                "OUTCOME": outcome,
                "REPORT": str(root / "absent.json"),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        return completed, summary.read_text(encoding="utf-8")


class SpecimenOnlyChangeTests(unittest.TestCase):
    """(a) a specimen-only change gets a correct verdict that does not fail."""

    def test_the_engine_98_change_is_not_applicable_and_never_incomplete(self) -> None:
        verdict = audit({SPECIMEN: "[project]\nname = 'l9-state'\n"})
        self.assertEqual(0, verdict.returncode, verdict.stdout + verdict.stderr)
        self.assertEqual(
            "not_applicable (no dependency manifest or lock changed)", verdict.outcome()
        )
        self.assertIn(
            f"pip-audit: {SPECIMEN}: evidence manifest, not a dependency (declared evidence root tests/specimens/)",
            verdict.stdout,
        )
        self.assertNotIn("audit is incomplete", verdict.stdout)
        self.assertEqual(
            "", verdict.calls, "nothing is installed and pip-audit never runs"
        )

    def test_the_judge_reports_the_not_applicable_outcome_as_a_pass(self) -> None:
        verdict = audit({SPECIMEN: "[project]\nname = 'l9-state'\n"})
        completed, summary = judge(verdict.outcome())
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            "- pip-audit (blocking): pass: dependencies unchanged (no manifest or lock changed)\n",
            summary,
        )


class LocklessRootChangeTests(unittest.TestCase):
    """(b) a real root manifest change with no lock still fails closed."""

    def assert_incomplete(self, verdict: Verdict) -> None:
        self.assertEqual(1, verdict.returncode, verdict.stdout + verdict.stderr)
        self.assertEqual("not_executed (no lock file)", verdict.outcome())
        self.assertIn(INCOMPLETE, verdict.stdout)
        self.assertNotIn("not_applicable", verdict.output)
        # Acquisition ran, so the failure is the lock decision itself, and
        # pip-audit never audited an unlocked set.
        self.assertIn("pip install --only-binary :all: pip-audit==2.9.0", verdict.calls)
        self.assertNotIn("pip-audit ", verdict.calls)

    def test_a_root_pyproject_change_without_a_lock_is_incomplete(self) -> None:
        self.assert_incomplete(
            audit(
                {
                    "pyproject.toml": "[project]\nname = 'x'\ndependencies = ['requests']\n"
                }
            )
        )

    def test_a_specimen_beside_a_root_change_does_not_hide_the_root(self) -> None:
        self.assert_incomplete(
            audit(
                {
                    SPECIMEN: "[project]\nname = 'l9-state'\n",
                    "pyproject.toml": "[project]\nname = 'x'\ndependencies = ['requests']\n",
                }
            )
        )

    def test_a_nested_manifest_outside_the_evidence_root_is_incomplete(self) -> None:
        self.assert_incomplete(
            audit({"tools/helper/pyproject.toml": "[project]\nname = 'h'\n"})
        )

    def test_a_push_of_a_specimen_only_change_still_audits(self) -> None:
        # The evidence roots are read for pull requests only; every other
        # event audits exactly as before CORE-432.
        self.assert_incomplete(
            audit({SPECIMEN: "[project]\nname = 'l9-state'\n"}, event="push")
        )

    def test_the_judge_does_not_run_on_a_failed_audit(self) -> None:
        condition = " ".join(step("pip_audit_verdict")["if"].split())
        self.assertIn("steps.pip_audit.outcome == 'success'", condition)


if __name__ == "__main__":
    unittest.main()

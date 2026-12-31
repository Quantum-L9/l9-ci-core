"""Contract tests for the retained ``security.yml`` reusable workflow inputs.

The v1 ``pr-pipeline.yml`` shim that once called this workflow was retired on
2026-10-22 (``AGENTS.md`` §15). ``security.yml`` stays for its consumer callers;
its inputs keep the explicit, fail-closed semantics below. Core's own
``self-security.yml`` calls it on a push to ``main``, where it is the one
automatic gitleaks scan of the whole Git history, and runs its Bandit step alone
on a pull request or merge group.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
SECURITY = WORKFLOWS / "security.yml"
SELF_SECURITY = WORKFLOWS / "self-security.yml"


def _document(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise AssertionError(f"{path} must contain a YAML mapping")
    return loaded


def _call_inputs(path: Path) -> dict[str, Any]:
    document = _document(path)
    # YAML 1.1 parses the unquoted GitHub Actions key `on` as boolean true.
    trigger = document.get("on", document.get(True))
    return trigger["workflow_call"]["inputs"]


def _job(path: Path, name: str) -> dict[str, Any]:
    return _document(path)["jobs"][name]


class CompatibilityInputTests(unittest.TestCase):
    def test_v1_pr_pipeline_shim_is_retired(self) -> None:
        self.assertFalse((WORKFLOWS / "pr-pipeline.yml").exists())

    def test_security_run_npm_audit_false_never_auto_enables_from_lockfile(
        self,
    ) -> None:
        run_npm_audit = _call_inputs(SECURITY)["run-npm-audit"]
        self.assertEqual("boolean", run_npm_audit["type"])
        self.assertIs(False, run_npm_audit["default"])

        audit = next(
            step
            for step in _job(SECURITY, "security")["steps"]
            if step.get("name") == "Node dependency audit (npm audit)"
        )
        self.assertEqual(
            "steps.detect.outputs.node == 'true' && inputs.run-npm-audit",
            audit["if"],
        )
        self.assertNotIn("hashFiles(", audit["if"])

    def test_security_run_npm_audit_true_runs_or_fails_explicitly(self) -> None:
        audit = next(
            step
            for step in _job(SECURITY, "security")["steps"]
            if step.get("name") == "Node dependency audit (npm audit)"
        )
        script = audit["run"]
        self.assertRegex(script, r'if \[ ! -f "package-lock\.json" \]; then')
        self.assertIn("run-npm-audit=true requires package-lock.json", script)
        self.assertIn("exit 1", script)
        self.assertIn("npm audit --audit-level=high", script)
        self.assertNotIn("skipping npm audit", script)

    def test_security_honors_forwarded_working_directory(self) -> None:
        inputs = _call_inputs(SECURITY)
        self.assertEqual(".", inputs["working-directory"]["default"])
        security_job = _job(SECURITY, "security")
        self.assertEqual(
            "${{ inputs.working-directory }}",
            security_job["defaults"]["run"]["working-directory"],
        )

    def test_self_security_repeats_no_check_on_a_pull_request(self) -> None:
        def bandit(path: Path, job: str) -> dict[str, Any]:
            return next(s for s in _job(path, job)["steps"] if s.get("id") == "bandit")

        jobs = _document(SELF_SECURITY)["jobs"]
        self.assertEqual({"history", "bandit"}, set(jobs))
        self.assertEqual(
            "github.event_name == 'push' || github.event_name == 'workflow_dispatch'",
            jobs["history"]["if"],
        )
        self.assertEqual(
            "github.event_name == 'pull_request' || github.event_name == 'merge_group'",
            jobs["bandit"]["if"],
        )
        self.assertEqual(
            bandit(SECURITY, "security")["run"], bandit(SELF_SECURITY, "bandit")["run"]
        )
        text = "\n".join(str(s.get("run", "")) for s in jobs["bandit"]["steps"])
        self.assertNotIn("gitleaks", text)
        self.assertNotIn("pip-audit", text)

    def test_security_workflow_does_not_add_sdk_semantics(self) -> None:
        combined = SECURITY.read_text(encoding="utf-8")
        for forbidden in (
            "finding-bundle",
            "canonical finding",
            "bundle validate",
            "gate evaluate",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, combined)


#: gitleaks for this test: like the binary, it reads the patches of the commits
#: ``--log-opts`` selects and exits 1 on a finding. Only the detector is a
#: stand-in; the range is the step's own. ``grep -c`` reads to the end: ``-q`` stops at
#: the first match, and git then fails the pipeline on SIGPIPE when it still writes.
GITLEAKS_STAND_IN = """#!/usr/bin/env bash
set -euo pipefail
for argument in "$@"; do
  case "${argument}" in --log-opts=*) options="${argument#--log-opts=}" ;; esac
done
if git log -p ${options} -- | grep -c "${SPECIMEN}" >&2; then exit 1; fi
exit 0
"""

CURL_STAND_IN = """#!/usr/bin/env bash
while [ $# -gt 0 ]; do [ "$1" = -o ] && : > "$2"; shift; done
"""


class CoreHistoryScanTests(unittest.TestCase):
    """The owning job's gitleaks step, executed on real Git histories.

    A secret committed and later deleted is in no current file and in no later
    event's commits, so only a scan of the whole history finds it.
    """

    #: What the stand-in detector looks for: a planted marker, not a credential.
    SPECIMEN = "planted" + "-specimen-" + "0" * 8

    def scan(self, *files: str | None) -> tuple[int, str]:
        """One commit per item: a file's text, or None to delete it. Then scan."""
        job = _job(SELF_SECURITY, "history")
        self.assertEqual("./.github/workflows/security.yml", job["uses"])
        self.assertNotIn("gitleaks-log-opts", job["with"])
        self.assertIn("main", _document(SELF_SECURITY)[True]["push"]["branches"])
        [step] = [
            s for s in _job(SECURITY, "security")["steps"] if s.get("id") == "gitleaks"
        ]
        self.assertNotIn("continue-on-error", step)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            work = root / "repo"
            work.mkdir()

            def git(*arguments: str) -> str:
                return subprocess.run(
                    ["git", "-c", "user.name=core", "-c", "user.email=core@invalid"]
                    + ["-C", str(work), *arguments],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()

            git("init", "--quiet")
            shas = []
            for number, text in enumerate(files):
                (work / "other.txt").write_text(f"{number}\n", encoding="utf-8")
                if text is None:
                    (work / "settings.txt").unlink()
                else:
                    (work / "settings.txt").write_text(text, encoding="utf-8")
                git("add", "--all")
                git("commit", "--quiet", "-m", f"commit {number}")
                shas.append(git("rev-parse", "HEAD"))
            self.assertFalse((work / "settings.txt").exists())

            for name, text in (
                ("gitleaks", GITLEAKS_STAND_IN),
                ("curl", CURL_STAND_IN),
                ("tar", "#!/usr/bin/env bash\n"),
            ):
                (root / name).write_text(text, encoding="utf-8")
                (root / name).chmod(0o755)
            # The downloads are stand-ins (empty), so their pinned digests are too.
            script = re.sub(
                r'(SHA256=)"[0-9a-f]{64}"',
                rf'\1"{hashlib.sha256(b"").hexdigest()}"',
                str(step["run"]),
            ).replace("/tmp/gitleaks", str(root / "gitleaks"))
            output = root / "output"
            completed = subprocess.run(
                ["bash", "-c", script],
                cwd=work,
                env={
                    "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                    "RUNNER_TEMP": temp,
                    "GITHUB_OUTPUT": str(output),
                    "SPECIMEN": self.SPECIMEN,
                    "GITLEAKS_LOG_OPTS": "",
                    "GITLEAKS_SCOPE": str(job["with"]["gitleaks-scope"]),
                    # The push adds the last commit only.
                    "EVENT_NAME": "push",
                    "PUSH_BEFORE": shas[-2],
                    "EVENT_SHA": shas[-1],
                },
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            log = completed.stdout + completed.stderr
            return completed.returncode, log + output.read_text(encoding="utf-8")

    def test_a_leak_deleted_before_the_push_fails_the_job(self) -> None:
        # More text after the marker than a pipe holds: a detector that stopped
        # reading at its first match would end git early and read as clean.
        leak = f"value = {self.SPECIMEN}\n" + "filler\n" * 40_000
        code, log = self.scan(leak, None, "clean\n", None)
        self.assertEqual(1, code, log)
        self.assertIn("outcome=executed_fail", log)

    def test_a_clean_history_passes(self) -> None:
        code, log = self.scan("clean\n", None, "clean\n", None)
        self.assertEqual(0, code, log)
        self.assertIn("outcome=executed_pass", log)


if __name__ == "__main__":
    unittest.main()

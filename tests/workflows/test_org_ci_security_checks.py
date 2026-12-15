"""gitleaks and pip-audit are scanners of org-ci's one `scanners` job (P0 C.3).

Operator decision (docs/security-checks.md): the security scan leaves the
required `analyze` job. Since P0 C.3 (CICV-M68) each tool is a scanner of
"Scanners (central Core)", its verdict its own, judging incoming code only and
always reporting; npm audit (opt-in, off) and bandit are nightly only
(nightly-sink.yml). These tests run each scanner's own scripts against real
git repositories and fake reports, and pin the wiring: no scanner waits on
another, `analyze` needs none of them, and a secret's value never reaches the
log or the summary.
"""

from __future__ import annotations

import json
import os
import re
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
NIGHTLY_SINK = ROOT / ".github" / "workflows" / "nightly-sink.yml"
CHECKS = ("gitleaks", "pip-audit")
ZERO = "0" * 40


def workflow() -> dict[Any, Any]:
    return yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))


def step(job: str, identifier: str) -> dict[str, Any]:
    """A scanner's step by id: org-ci's `scanners` job (P0 C.3), or, for
    npm audit, which runs only in the nightly, the nightly sink's job."""
    if job == "npm-audit":
        steps = yaml.safe_load(NIGHTLY_SINK.read_text(encoding="utf-8"))["jobs"][
            "sink"
        ]["steps"]
    else:
        steps = workflow()["jobs"]["scanners"]["steps"]
    [found] = [s for s in steps if s.get("id") == identifier]
    return found


def heredocs(script: str) -> list[str]:
    """The Python bodies a step runs through ``python3 -I - <<'PY'``."""
    bodies = re.findall(r"<<'PY'\n(.*?)\n\s*PY\n", script, flags=re.S)
    return [textwrap.dedent(body) for body in bodies]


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


def repository(
    root: Path, base: dict[str, str], change: dict[str, str]
) -> tuple[str, str]:
    """A repository with two commits; returns (base sha, head sha)."""
    git(root, "init", "-q", "-b", "main")
    for files in (base, change):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        git(root, "add", "-A")
        git(root, "commit", "-q", "--allow-empty", "-m", "c")
    return git(root, "rev-parse", "HEAD~1"), git(root, "rev-parse", "HEAD")


def run(
    script: str, root: Path, env: dict[str, str], *, program: list[str] | None = None
) -> tuple[subprocess.CompletedProcess[str], str, str]:
    output = root / ".out"
    summary = root / ".summary"
    output.write_text("", encoding="utf-8")
    summary.write_text("", encoding="utf-8")
    completed = subprocess.run(
        program or ["bash", "-c", script],
        input=script if program else None,
        cwd=root,
        env={
            "PATH": os.environ["PATH"],
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
            "RUNNER_TEMP": str(root / ".tmp"),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return completed, output.read_text(), summary.read_text()


class WiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.jobs = workflow()["jobs"]

    def test_the_scanners_are_one_named_read_only_job(self) -> None:
        # P0 C.3: one job, one full-history checkout, no token persisted; no
        # scanner keeps a job of its own, npm audit included.
        job = self.jobs["scanners"]
        self.assertEqual("Scanners (central Core)", job["name"])
        self.assertEqual({"contents": "read"}, job["permissions"])
        self.assertNotIn("needs", job)
        self.assertNotIn("uses", job)
        checkout = job["steps"][0]
        self.assertIs(False, checkout["with"]["persist-credentials"])
        self.assertEqual(0, checkout["with"]["fetch-depth"])
        checkouts = [s for s in job["steps"] if "checkout" in str(s.get("uses", ""))]
        self.assertEqual(1, len(checkouts))
        for name in (
            *CHECKS,
            "npm-audit",
            "no-bytecode",
            "sha-pins",
            "actionlint",
            "biome",
        ):
            with self.subTest(check=name):
                self.assertNotIn(name, self.jobs)

    def test_one_scanner_never_skips_another(self) -> None:
        # Every scanner step runs whatever an earlier scanner concluded: a
        # skipped step would read as success in a single job's result.
        job = self.jobs["scanners"]
        for entry in job["steps"][2:]:
            with self.subTest(step=entry.get("name")):
                self.assertTrue(
                    str(entry.get("if", "")).startswith(
                        ("${{ !cancelled()", "${{ always()")
                    )
                    or str(entry.get("if", "")).startswith("!cancelled() &&"),
                    entry.get("if"),
                )
                self.assertNotIn("continue-on-error", entry)

    def test_the_sidecar_records_every_scanner(self) -> None:
        script = step("scanners", "scanner_verdicts")["run"]
        for name in (
            "gitleaks",
            "pip-audit",
            "no-bytecode",
            "sha-pins",
            "actionlint",
            "biome",
        ):
            self.assertIn(f'"{name}"', script)
        self.assertIn('"schema": "l9.core-scanners/v1"', script)
        self.assertIn("not_applicable", script)

    def test_the_scanners_run_exactly_when_analyze_would(self) -> None:
        gate = " ".join(self.jobs["analyze"]["if"].split())
        prefix = "!cancelled() && ("
        self.assertTrue(gate.startswith(prefix), gate)
        self.assertEqual(
            gate[len(prefix) : -1], " ".join(self.jobs["scanners"]["if"].split())
        )

    def test_analyze_no_longer_waits_for_or_enforces_a_security_scan(self) -> None:
        analyze = self.jobs["analyze"]
        self.assertNotIn("needs", analyze)
        self.assertNotIn("security", self.jobs)
        names = [str(s.get("name", "")) for s in analyze["steps"]]
        self.assertFalse([n for n in names if "security" in n.lower()], names)

    def test_bandit_is_not_a_pull_request_check(self) -> None:
        self.assertNotIn("bandit", self.jobs)
        for name, job in self.jobs.items():
            for entry in job.get("steps", []):
                with self.subTest(
                    job=name, step=entry.get("name") or entry.get("uses")
                ):
                    self.assertNotIn("bandit", yaml.safe_dump(entry).lower())

    def test_gitleaks_and_pip_audit_block_and_npm_audit_stays_opt_in(self) -> None:
        self.assertEqual("event", step("gitleaks", "gitleaks")["env"]["GITLEAKS_SCOPE"])
        self.assertIn('exit "${status}"', step("gitleaks", "gitleaks")["run"])
        self.assertIn("sys.exit(1)", step("pip-audit", "pip_audit_verdict")["run"])
        self.assertEqual("false", step("npm-audit", "npm_audit")["env"]["L9_NPM_AUDIT"])


class GitleaksSignalTests(unittest.TestCase):
    """The summary step names every finding without ever printing its value."""

    SECRET = "ghp_" + "A1b2C3d4" * 5

    def summarize(
        self, status: int, findings: object
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        [_merge, body] = heredocs(step("gitleaks", "gitleaks")["run"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "report.json"
            report.write_text(json.dumps(findings), encoding="utf-8")
            completed, _, summary = run(
                body,
                root,
                {"STATUS": str(status), "REPORT": str(report), "SCOPE_TEXT": "a..b"},
                program=["python3", "-I", "-"],
            )
        return completed, summary

    def test_findings_are_annotated_at_file_and_line_and_never_print_the_value(
        self,
    ) -> None:
        finding = {
            "File": "src/config.py",
            "StartLine": 7,
            "RuleID": "github-pat",
            "Commit": "0123456789abcdef0123",
            "Secret": self.SECRET,
            "Match": f"token = '{self.SECRET}'",
        }
        completed, summary = self.summarize(1, [finding])
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn(
            "::error file=src/config.py,line=7,title=gitleaks github-pat::",
            completed.stdout,
        )
        self.assertIn("::error title=gitleaks::1 secret(s) in a..b", completed.stdout)
        self.assertIn(
            "| `src/config.py` | 7 | `github-pat` | `0123456789ab` |", summary
        )
        for text in (completed.stdout, completed.stderr, summary):
            self.assertNotIn(self.SECRET, text)
            self.assertNotIn("A1b2C3d4", text)

    def test_the_nightly_mode_writes_sarif_and_reports_instead_of_failing(self) -> None:
        [_merge, body] = heredocs(step("gitleaks", "gitleaks")["run"])
        finding = {
            "File": "./src/config.py",
            "StartLine": 3,
            "RuleID": "github-pat",
            "Secret": self.SECRET,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "report.json"
            report.write_text(json.dumps([finding]), encoding="utf-8")
            target = root / "sarif" / "gitleaks.sarif"
            completed, _, _ = run(
                body,
                root,
                {
                    "STATUS": "1",
                    "REPORT": str(report),
                    "SCOPE_TEXT": "the whole tree",
                    "GITLEAKS_SARIF": str(target),
                    "GITLEAKS_FINDINGS_FAIL": "false",
                },
                program=["python3", "-I", "-"],
            )
            sarif = target.read_text(encoding="utf-8")
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertNotIn("::error title=gitleaks::", completed.stdout)
        self.assertIn("reported to code scanning", completed.stdout)
        self.assertNotIn(self.SECRET, sarif)
        [result] = json.loads(sarif)["runs"][0]["results"]
        self.assertEqual("github-pat", result["ruleId"])
        location = result["locations"][0]["physicalLocation"]
        self.assertEqual("src/config.py", location["artifactLocation"]["uri"])
        self.assertEqual(3, location["region"]["startLine"])

    def test_pull_requests_scan_commits_and_fail_on_findings(self) -> None:
        env = step("gitleaks", "gitleaks")["env"]
        self.assertEqual("git", env["GITLEAKS_TARGET"])
        self.assertEqual("true", env["GITLEAKS_FINDINGS_FAIL"])
        self.assertEqual("", env["GITLEAKS_SARIF"])
        script = step("gitleaks", "gitleaks")["run"]
        self.assertIn('/tmp/gitleaks "${GITLEAKS_TARGET}"', script)
        self.assertIn(
            '[ "${status}" -eq 1 ] && [ "${GITLEAKS_FINDINGS_FAIL}" = "false" ]', script
        )

    def test_a_clean_scan_and_an_infrastructure_failure_say_which(self) -> None:
        completed, summary = self.summarize(0, [])
        self.assertIn("pass: no secret in a..b", summary)
        self.assertNotIn("::error", completed.stdout)
        completed, summary = self.summarize(2, None)
        self.assertIn("error: gitleaks exited 2", summary)
        self.assertIn("an infrastructure failure, not a finding", completed.stdout)

    def test_only_the_incoming_commits_are_scanned_on_a_pull_request(self) -> None:
        script = step("gitleaks", "gitleaks")["run"]
        self.assertIn('GITLEAKS_LOG_OPTS="${PR_BASE}..${PR_HEAD}"', script)
        self.assertIn(
            'GITLEAKS_LOG_OPTS="${MERGE_GROUP_BASE}..${MERGE_GROUP_HEAD}"', script
        )
        self.assertIn('--log-opts="${GITLEAKS_LOG_OPTS}"', script)
        self.assertIn("--redact", script)


class PipAuditTests(unittest.TestCase):
    def test_no_python_project_is_not_applicable_and_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            completed, output, summary = run(
                step("pip-audit", "detect")["run"], Path(tmp), {}
            )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("python=false", output)
        self.assertIn("not applicable: no Python project", summary)

    def test_a_change_that_touches_no_manifest_is_not_audited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, head = repository(
                root,
                {"pyproject.toml": "[project]\nname='x'\n", "uv.lock": "v\n"},
                {"src/app.py": "print(1)\n"},
            )
            completed, output, _ = run(
                step("pip-audit", "pip_audit")["run"],
                root,
                {"EVENT_NAME": "pull_request", "PR_BASE": base, "PR_HEAD": head},
            )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("outcome=not_applicable", output)
        # Nothing was installed: the step ended before pip ran.
        self.assertNotIn("pip-audit==", completed.stdout + completed.stderr)

    def test_a_manifest_change_is_audited(self) -> None:
        """The step reaches the install, which a fake python records and fails."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, head = repository(
                root,
                {"pyproject.toml": "[project]\nname='x'\n"},
                {"uv.lock": "changed\n"},
            )
            bin_dir = root / ".bin"
            bin_dir.mkdir()
            fake = bin_dir / "python"
            fake.write_text(
                "#!/bin/sh\necho reached-install\nexit 9\n", encoding="utf-8"
            )
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            completed, output, _ = run(
                step("pip-audit", "pip_audit")["run"],
                root,
                {
                    "EVENT_NAME": "pull_request",
                    "PR_BASE": base,
                    "PR_HEAD": head,
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                },
            )
        self.assertEqual(9, completed.returncode)
        self.assertIn("reached-install", completed.stdout)
        self.assertNotIn("not_applicable", output)

    def verdict(
        self, outcome: str, report: object | None = None
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        [body] = heredocs(step("pip-audit", "pip_audit_verdict")["run"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "uv.lock").write_text("", encoding="utf-8")
            path = root / "pip-audit.json"
            if report is not None:
                path.write_text(json.dumps(report), encoding="utf-8")
            completed, _, summary = run(
                body,
                root,
                {"OUTCOME": outcome, "REPORT": str(path)},
                program=["python3", "-I", "-"],
            )
        return completed, summary

    def test_unchanged_dependencies_and_a_clean_audit_pass(self) -> None:
        completed, summary = self.verdict(
            "not_applicable (no dependency manifest or lock changed)"
        )
        self.assertEqual(0, completed.returncode)
        self.assertIn("pass: dependencies unchanged", summary)
        completed, summary = self.verdict("executed_pass")
        self.assertEqual(0, completed.returncode)
        self.assertIn("pass: no known vulnerability", summary)

    def test_a_known_vulnerability_fails_named_at_the_lock(self) -> None:
        report = {
            "dependencies": [
                {
                    "name": "jinja2",
                    "version": "2.10",
                    "vulns": [{"id": "PYSEC-2019-217"}],
                },
                {"name": "ok", "version": "1", "vulns": []},
            ]
        }
        completed, summary = self.verdict("executed_fail", report)
        self.assertEqual(1, completed.returncode)
        self.assertIn(
            "::error file=uv.lock,title=pip-audit PYSEC-2019-217::jinja2 2.10",
            completed.stdout,
        )
        self.assertIn("| `jinja2` | 2.10 | PYSEC-2019-217 |", summary)

    def test_an_unreadable_report_fails(self) -> None:
        completed, _ = self.verdict("executed_fail")
        self.assertEqual(1, completed.returncode)
        self.assertIn("report is unreadable", completed.stderr)


DECLARED = "Quantum-L9/l9-semantic-compiler-engine"
SPECIMEN = "tests/specimens/l9-state-354a177/pyproject.toml"


class EvidenceRootTests(unittest.TestCase):
    """CORE-432 (Core #432): Core-declared evidence roots leave the manifest trigger.

    A repository's immutable specimen manifests (copied evidence, not its
    dependencies) no longer start pip-audit on the repository root. The list
    is Core's own (`PIP_AUDIT_EVIDENCE_ROOTS` on the step, read at the
    workflow's revision), never consumer metadata. Any other manifest change,
    and every event without a readable range, still audits the root.
    """

    def env(self) -> dict[str, str]:
        return dict(step("pip-audit", "pip_audit")["env"])

    def audit(
        self,
        change: dict[str, str],
        *,
        repository_name: str = DECLARED,
        event: str = "pull_request",
        roots: str | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, head = repository(
                root, {"pyproject.toml": "[project]\nname='x'\n"}, change
            )
            bin_dir = root / ".bin"
            bin_dir.mkdir()
            fake = bin_dir / "python"
            fake.write_text(
                "#!/bin/sh\necho reached-install\nexit 9\n", encoding="utf-8"
            )
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            declared = (
                self.env()["PIP_AUDIT_EVIDENCE_ROOTS"] if roots is None else roots
            )
            completed, output, _ = run(
                step("pip-audit", "pip_audit")["run"],
                root,
                {
                    "EVENT_NAME": event,
                    "PR_BASE": base,
                    "PR_HEAD": head,
                    "REPOSITORY": repository_name,
                    "PIP_AUDIT_EVIDENCE_ROOTS": declared,
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                },
            )
        return completed, output

    def test_the_step_declares_the_compilers_specimens_at_its_own_revision(
        self,
    ) -> None:
        env = self.env()
        self.assertEqual(
            "Quantum-L9/l9-semantic-compiler-engine=tests/specimens",
            env["PIP_AUDIT_EVIDENCE_ROOTS"],
        )
        self.assertEqual("${{ github.repository }}", env["REPOSITORY"])

    def test_a_specimen_only_change_in_the_declared_repository_is_not_audited(
        self,
    ) -> None:
        completed, output = self.audit({SPECIMEN: "[project]\nname='l9-state'\n"})
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("outcome=not_applicable", output)
        self.assertNotIn("reached-install", completed.stdout, "nothing installed")
        self.assertIn(
            f"pip-audit: {SPECIMEN}: evidence manifest, not a dependency",
            completed.stdout,
        )

    def test_the_repository_match_ignores_case(self) -> None:
        completed, output = self.audit(
            {SPECIMEN: "x\n"}, repository_name=DECLARED.upper()
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("outcome=not_applicable", output)

    def test_the_same_change_in_an_undeclared_repository_is_audited(self) -> None:
        completed, output = self.audit(
            {SPECIMEN: "x\n"}, repository_name="Quantum-L9/l9-ci-sdk"
        )
        self.assertEqual(9, completed.returncode)
        self.assertIn("reached-install", completed.stdout)
        self.assertNotIn("not_applicable", output)
        self.assertNotIn("evidence manifest", completed.stdout)

    def test_a_specimen_and_a_root_manifest_change_are_audited(self) -> None:
        completed, output = self.audit(
            {SPECIMEN: "x\n", "pyproject.toml": "[project]\nname='y'\n"}
        )
        self.assertEqual(9, completed.returncode)
        self.assertIn("reached-install", completed.stdout)
        self.assertNotIn("not_applicable", output)

    def test_a_sibling_that_only_shares_the_prefix_is_not_exempt(self) -> None:
        completed, output = self.audit({"tests/specimens-real/pyproject.toml": "x\n"})
        self.assertEqual(9, completed.returncode)
        self.assertIn("reached-install", completed.stdout)
        self.assertNotIn("not_applicable", output)

    def test_a_dispatch_audits_regardless(self) -> None:
        completed, output = self.audit({SPECIMEN: "x\n"}, event="workflow_dispatch")
        self.assertEqual(9, completed.returncode)
        self.assertIn("reached-install", completed.stdout)
        self.assertNotIn("not_applicable", output)

    def test_each_malformed_root_is_a_hard_error(self) -> None:
        for roots in (
            f"{DECLARED}=",
            f"{DECLARED}=.",
            f"{DECLARED}=/tests/specimens",
            f"{DECLARED}=tests/../specimens",
            f"{DECLARED}=..",
            f"{DECLARED}=tests/specimens/",
            f"{DECLARED}",
            "=tests/specimens",
        ):
            with self.subTest(roots=roots):
                completed, output = self.audit({"src/app.py": "x\n"}, roots=roots)
                self.assertEqual(1, completed.returncode)
                self.assertIn("outcome=not_executed (malformed evidence root)", output)
                self.assertNotIn("reached-install", completed.stdout)


class NpmAuditTests(unittest.TestCase):
    def audit(
        self,
        base: dict[str, str],
        change: dict[str, str],
        *,
        enabled: bool,
        npm_exit: int = 0,
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, head = repository(root, base, change)
            bin_dir = root / ".bin"
            bin_dir.mkdir()
            fake = bin_dir / "npm"
            fake.write_text(
                f'#!/bin/sh\necho npm "$@"\nexit {npm_exit}\n', encoding="utf-8"
            )
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            completed, _, summary = run(
                step("npm-audit", "npm_audit")["run"],
                root,
                {
                    "L9_NPM_AUDIT": "true" if enabled else "false",
                    "EVENT_NAME": "pull_request",
                    "PR_BASE": first,
                    "EVENT_SHA": head,
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                },
            )
        return completed, summary

    NODE = {"package.json": "{}\n", "package-lock.json": "{}\n"}

    def test_not_enabled_is_not_applicable(self) -> None:
        completed, summary = self.audit(
            self.NODE, {"package.json": '{"a":1}\n'}, enabled=False
        )
        self.assertEqual(0, completed.returncode)
        self.assertIn("not applicable: npm audit is opt-in and not enabled", summary)

    def test_no_node_project_is_not_applicable(self) -> None:
        completed, summary = self.audit(
            {"a.txt": "a\n"}, {"b.txt": "b\n"}, enabled=True
        )
        self.assertEqual(0, completed.returncode)
        self.assertIn("not applicable: no Node project", summary)

    def test_the_night_audits_the_whole_lock_when_enabled(self) -> None:
        # P0 C.3: npm audit runs only in the nightly sink, which has no base,
        # so when enabled it audits the whole lock, changed or not.
        completed, summary = self.audit(self.NODE, {"src/a.js": "1\n"}, enabled=True)
        self.assertEqual(0, completed.returncode)
        self.assertIn("npm audit --audit-level=high", completed.stdout)
        self.assertIn("pass: no high or critical advisory", summary)

    def test_npm_audit_left_org_ci_and_stays_off_in_the_nightly(self) -> None:
        self.assertNotIn("npm-audit", workflow()["jobs"])
        self.assertNotIn("id: npm_audit", ORG_CI.read_text(encoding="utf-8"))
        self.assertEqual("false", step("npm-audit", "npm_audit")["env"]["L9_NPM_AUDIT"])

    def test_a_changed_lock_is_audited_at_high_and_a_finding_fails(self) -> None:
        completed, summary = self.audit(
            self.NODE, {"package-lock.json": '{"x":1}\n'}, enabled=True, npm_exit=1
        )
        self.assertEqual(1, completed.returncode)
        self.assertIn("npm audit --audit-level=high", completed.stdout)
        self.assertIn(
            "::error file=package-lock.json,title=npm-audit::", completed.stdout
        )
        self.assertIn("findings: npm audit exited 1", summary)

    def test_a_changed_manifest_without_a_lock_fails_named(self) -> None:
        completed, _ = self.audit(
            {"package.json": "{}\n"}, {"package.json": '{"a":1}\n'}, enabled=True
        )
        self.assertEqual(1, completed.returncode)
        self.assertIn("::error file=package.json,title=npm-audit::", completed.stdout)


# --- Auditor findings (CI-CONSTELLATION v4, lane CORE-432, PR #433) ----------
# Added by the independent auditor. The builder must not edit, move or delete
# the class below; fix the pip-audit step instead.


class AuditorEvidenceRootEventTests(unittest.TestCase):
    """Every non-pull-request event still audits a specimen-only change.

    The evidence-root exemption is for pull requests. A push or a merge group
    in the declared repository that changes only a specimen manifest audited
    before CORE-432 and must still audit: the PR states that every non-PR
    path is unchanged.
    """

    def audit_event(self, event: str) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, head = repository(
                root,
                {"pyproject.toml": "[project]\nname='x'\n"},
                {SPECIMEN: "[project]\nname='l9-state'\n"},
            )
            bin_dir = root / ".bin"
            bin_dir.mkdir()
            fake = bin_dir / "python"
            fake.write_text(
                "#!/bin/sh\necho reached-install\nexit 9\n", encoding="utf-8"
            )
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            pip_audit = step("pip-audit", "pip_audit")
            completed, output, _ = run(
                pip_audit["run"],
                root,
                {
                    "EVENT_NAME": event,
                    "PUSH_BEFORE": base,
                    "EVENT_SHA": head,
                    "MERGE_GROUP_BASE": base,
                    "MERGE_GROUP_HEAD": head,
                    "REPOSITORY": DECLARED,
                    "PIP_AUDIT_EVIDENCE_ROOTS": pip_audit["env"][
                        "PIP_AUDIT_EVIDENCE_ROOTS"
                    ],
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                },
            )
        return completed, output

    def test_a_push_with_a_specimen_only_change_is_audited(self) -> None:
        completed, output = self.audit_event("push")
        self.assertIn("reached-install", completed.stdout)
        self.assertNotIn("not_applicable", output)

    def test_a_merge_group_with_a_specimen_only_change_is_audited(self) -> None:
        completed, output = self.audit_event("merge_group")
        self.assertIn("reached-install", completed.stdout)
        self.assertNotIn("not_applicable", output)


if __name__ == "__main__":
    unittest.main()

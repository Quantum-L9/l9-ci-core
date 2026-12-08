"""The nightly gitleaks scan covers this repository's tree, not the job's provisioned runtime.

l9-ci-core#427: the nightly sink runs org-ci.yml's gitleaks step verbatim with
``GITLEAKS_TARGET: dir``. Its scan of the workspace also covered ``.l9/runtime/``,
the job's own untracked state: the SDK it provisions at ``.l9/runtime/sdk`` and the
finding bundles it writes. The SDK's secret-rule test fixtures were then reported
as Core's tree. The scan target now leaves out ``.l9/runtime`` and nothing else;
no rule and no allowlist changes.

These tests run the generated nightly step itself (``nightly-sink.yml``) in a
scratch git repository. The downloads are stubbed with files whose checksums the
step accepts, and the scanner is a stand-in that records every file it reads and
reports a marker string as a finding the way gitleaks' JSON report does.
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

import yaml

ROOT = Path(__file__).resolve().parents[2]
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
NIGHTLY = ROOT / ".github" / "workflows" / "nightly-sink.yml"
MARKER = "L9TESTSECRETMARKER"

FAKE_GITLEAKS = textwrap.dedent(
    f"""\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    args = sys.argv[1:]
    report = Path(args[args.index("--report-path") + 1])
    root = Path(args[-1])
    scanned, findings = [], []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            path = os.path.relpath(os.path.join(dirpath, name), root)
            scanned.append(path)
            text = Path(dirpath, name).read_text(encoding="utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                if "{MARKER}" in line:
                    findings.append({{"File": path, "StartLine": number, "RuleID": "l9-test"}})
    Path(os.environ["SCAN_LOG"]).write_text(json.dumps(sorted(scanned)), encoding="utf-8")
    report.write_text(json.dumps(findings), encoding="utf-8")
    sys.exit(1 if findings else 0)
    """
)


def _nightly_step() -> dict:
    steps = yaml.safe_load(NIGHTLY.read_text(encoding="utf-8"))["jobs"]
    found = [
        step
        for job in steps.values()
        for step in job.get("steps", [])
        if step.get("id") == "gitleaks"
    ]
    assert len(found) == 1, found
    return found[0]


def _org_ci_step() -> dict:
    steps = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))["jobs"]["gitleaks"][
        "steps"
    ]
    [step] = [s for s in steps if s.get("id") == "gitleaks"]
    return step


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


class NightlyGitleaksScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "test@example.invalid")
        _git(self.repo, "config", "user.name", "test")
        (self.repo / "README.md").write_text("clean\n", encoding="utf-8")
        (self.repo / ".gitignore").write_text(".l9/runtime/\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, relative: str, text: str) -> None:
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_step(self) -> tuple[subprocess.CompletedProcess[str], dict, list[str]]:
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "fixture")
        step = _nightly_step()
        script = str(step["run"])
        binary_dir = self.tmp / "bin-dl"
        binary_dir.mkdir()
        # Keep the step's own /tmp binary paths inside this test's scratch directory.
        script = script.replace("/tmp/gitleaks", f"{binary_dir}/gitleaks").replace(
            "-C /tmp gitleaks", f"-C {binary_dir} gitleaks"
        )
        binary_sha = re.search(r'GITLEAKS_SHA256="([0-9a-f]{64})"', script).group(1)
        defaults_sha = re.search(
            r'GITLEAKS_DEFAULTS_SHA256="([0-9a-f]{64})"', script
        ).group(1)

        stage = self.tmp / "stage"
        stage.mkdir()
        (stage / "gitleaks").write_text(FAKE_GITLEAKS, encoding="utf-8")
        (stage / "gitleaks").chmod(0o755)
        tarball = self.tmp / "gitleaks.tar.gz"
        subprocess.run(
            ["tar", "-czf", str(tarball), "-C", str(stage), "gitleaks"], check=True
        )

        tools = self.tmp / "tools"
        tools.mkdir()
        curl = tools / "curl"
        curl.write_text(
            textwrap.dedent(
                f"""\
                #!/usr/bin/env bash
                out=""; url=""
                while [ $# -gt 0 ]; do
                  case "$1" in -o) out="$2"; shift 2 ;; -*) shift ;; *) url="$1"; shift ;; esac
                done
                case "$url" in
                  *.toml) printf 'title = "defaults"\\n' > "$out" ;;
                  *.tar.gz) cp "{tarball}" "$out" ;;
                  *) exit 22 ;;
                esac
                """
            ),
            encoding="utf-8",
        )
        sha = tools / "sha256sum"
        sha.write_text(
            textwrap.dedent(
                f"""\
                #!/usr/bin/env bash
                case "$1" in
                  *defaults*) echo "{defaults_sha}  $1" ;;
                  *) echo "{binary_sha}  $1" ;;
                esac
                """
            ),
            encoding="utf-8",
        )
        for tool in (curl, sha):
            tool.chmod(tool.stat().st_mode | stat.S_IEXEC)

        output = self.tmp / "github_output"
        summary = self.tmp / "summary"
        scan_log = self.tmp / "scanned.json"
        runner_temp = self.tmp / "runner"
        runner_temp.mkdir()
        sarif = runner_temp / "nightly-sarif" / "gitleaks.sarif"
        env = {
            **os.environ,
            **{key: str(value) for key, value in step["env"].items()},
            "GITLEAKS_SARIF": str(sarif),
            "EVENT_SHA": "HEAD",
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
            "RUNNER_TEMP": str(runner_temp),
            "SCAN_LOG": str(scan_log),
        }
        completed = subprocess.run(
            ["bash", "-c", script],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
        )
        outputs = (
            dict(
                line.split("=", 1)
                for line in output.read_text(encoding="utf-8").splitlines()
                if "=" in line
            )
            if output.exists()
            else {}
        )
        scanned = (
            json.loads(scan_log.read_text(encoding="utf-8"))
            if scan_log.exists()
            else []
        )
        return completed, {"outputs": outputs, "sarif": sarif}, scanned

    def test_a_secret_in_repository_content_is_still_reported(self) -> None:
        self.write("src/app.py", f'token = "{MARKER}"\n')
        self.write(".l9/ci.json", f'{{"x": "{MARKER}"}}\n')
        completed, result, scanned = self.run_step()
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            "executed_fail", result["outputs"].get("outcome"), completed.stdout
        )
        uris = sorted(
            r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            for r in json.loads(result["sarif"].read_text(encoding="utf-8"))["runs"][0][
                "results"
            ]
        )
        self.assertEqual([".l9/ci.json", "src/app.py"], uris, "repo-relative paths")
        self.assertIn("src/app.py", scanned)

    def test_the_provisioned_runtime_is_not_scanned(self) -> None:
        self.write(".l9/runtime/sdk/tests/fixtures/rule.py", f'api_key = "{MARKER}"\n')
        self.write(".l9/runtime/nightly/finding-bundle.json", f'"{MARKER}"\n')
        completed, result, scanned = self.run_step()
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            "executed_pass", result["outputs"].get("outcome"), completed.stdout
        )
        self.assertFalse(
            [path for path in scanned if path.startswith(".l9/runtime")], scanned
        )
        self.assertIn("README.md", scanned, "the rest of the tree is still scanned")

    def test_the_rendered_step_is_byte_identical_to_org_ci(self) -> None:
        self.assertEqual(_org_ci_step()["run"], _nightly_step()["run"])
        render = subprocess.run(
            ["python3", "tools/nightly_sink.py", "render", "--check"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, render.returncode, render.stdout + render.stderr)


if __name__ == "__main__":
    unittest.main()

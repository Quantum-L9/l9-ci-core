"""org-ci.yml runs consumer make phases on Core's locked Python in an isolated venv.

Operator decision CI3=A (2026-12-09, docs/campaigns/ci-fr01/VERIFY-VENV.md).
Before it, the ``analyze`` job had no setup-python ahead of repository
verification, so the consumer's ``make setup`` ran on the runner image's system
python3: pip fell back to a ``--user`` install and imports resolved the Ubuntu
image's ``/usr/lib/python3/dist-packages`` first. Quantum-L9/l9-state#9 failed
``make test`` that way (the image's pyOpenSSL against the consumer's
cryptography: ``module 'lib' has no attribute 'GEN_EMAIL'``).

These tests pin what replaced that: a setup-python step pinned by full SHA at
the lock's exact ``python``, then a venv step whose own proof refuses a venv
that can reach the system or user site-packages, both before verification and
under verification's lean gate. The venv step's script is executed here, not
only read: once as written (it must pass and export the venv), and once with
``--system-site-packages`` injected (its proof must refuse it).
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
LOCK = ROOT / ".github" / "actions" / "install-consumer-ci" / "toolchain-lock.json"
SETUP_PYTHON = re.compile(r"^actions/setup-python@[0-9a-f]{40}$")


def analyze_steps() -> list[dict[str, Any]]:
    document = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = document["jobs"]["analyze"]["steps"]
    return steps


def index_of(steps: list[dict[str, Any]], step_id: str) -> int:
    for index, step in enumerate(steps):
        if step.get("id") == step_id:
            return index
    raise AssertionError(f"org-ci analyze job has no step with id {step_id!r}")


class VerificationVenvShapeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.steps = analyze_steps()
        self.python = index_of(self.steps, "verification_python")
        self.venv = index_of(self.steps, "verification_venv")
        self.verify = index_of(self.steps, "repository_verify")

    def test_locked_python_then_venv_precede_verification(self) -> None:
        self.assertEqual(self.python + 1, self.venv)
        self.assertLess(self.venv, self.verify)

    def test_no_other_python_setup_sits_between_venv_and_verification(self) -> None:
        for step in self.steps[self.venv + 1 : self.verify]:
            self.assertNotIn("setup-python", str(step.get("uses", "")), step)
            self.assertNotIn("GITHUB_PATH", str(step.get("run", "")), step)

    def test_setup_python_is_sha_pinned_at_the_lock_version(self) -> None:
        step = self.steps[self.python]
        self.assertRegex(str(step["uses"]), SETUP_PYTHON)
        lock = json.loads(LOCK.read_text(encoding="utf-8"))
        self.assertEqual(lock["python"], str(step["with"]["python-version"]))

    def test_both_steps_share_verification_lean_gate(self) -> None:
        gate = self.steps[self.verify]["if"]
        self.assertEqual(gate, self.steps[self.python]["if"])
        self.assertEqual(gate, self.steps[self.venv]["if"])

    def test_venv_is_built_from_the_locked_interpreter_without_system_packages(
        self,
    ) -> None:
        step = self.steps[self.venv]
        env = step["env"]
        self.assertEqual(
            "${{ steps.verification_python.outputs.python-path }}",
            env["LOCKED_PYTHON"],
        )
        self.assertEqual(
            "${{ steps.verification_python.outputs.python-version }}",
            env["LOCKED_PYTHON_VERSION"],
        )
        script = str(step["run"])
        self.assertIn('"${LOCKED_PYTHON}" -m venv "${venv}"', script)
        self.assertNotRegex(script, r"-m venv[^\n]*--system-site-packages")
        self.assertIn('echo "${venv}/bin" >> "${GITHUB_PATH}"', script)
        self.assertIn('echo "VIRTUAL_ENV=${venv}" >> "${GITHUB_ENV}"', script)


class VerificationVenvExecutionTests(unittest.TestCase):
    """Run the step's script with this interpreter standing in for the locked one."""

    def setUp(self) -> None:
        step = analyze_steps()[index_of(analyze_steps(), "verification_venv")]
        self.script = str(step["run"])
        self.scratch = Path(tempfile.mkdtemp(prefix="l9-venv-step-"))
        self.addCleanup(shutil.rmtree, self.scratch, True)
        self.github_path = self.scratch / "github_path"
        self.github_env = self.scratch / "github_env"
        self.github_path.write_text("", encoding="utf-8")
        self.github_env.write_text("", encoding="utf-8")

    def run_step(
        self, script: str, version: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", str(self.scratch)),
            "RUNNER_TEMP": str(self.scratch),
            "GITHUB_PATH": str(self.github_path),
            "GITHUB_ENV": str(self.github_env),
            "LOCKED_PYTHON": sys.executable,
            "LOCKED_PYTHON_VERSION": version or platform.python_version(),
        }
        return subprocess.run(
            ["bash", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )

    def test_step_builds_an_isolated_venv_and_exports_it(self) -> None:
        result = self.run_step(self.script)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        venv = self.scratch / "l9-verification-venv"
        self.assertEqual(f"{venv}/bin\n", self.github_path.read_text(encoding="utf-8"))
        self.assertEqual(
            f"VIRTUAL_ENV={venv}\n", self.github_env.read_text(encoding="utf-8")
        )
        config = (venv / "pyvenv.cfg").read_text(encoding="utf-8")
        self.assertRegex(config, r"(?m)^include-system-site-packages = false$")
        self.assertTrue((venv / "bin" / "pip").exists(), "consumers install with pip")

    def test_proof_refuses_a_venv_that_reaches_system_site_packages(self) -> None:
        mutated = self.script.replace(
            '-m venv "${venv}"', '-m venv --system-site-packages "${venv}"'
        )
        self.assertNotEqual(self.script, mutated)
        result = self.run_step(mutated)
        self.assertNotEqual(0, result.returncode, result.stdout)
        self.assertIn("::error title=Verification venv::", result.stdout)
        self.assertEqual("", self.github_path.read_text(encoding="utf-8"))

    def test_proof_refuses_an_interpreter_that_is_not_the_locked_version(self) -> None:
        result = self.run_step(self.script, version="0.0.0")
        self.assertNotEqual(0, result.returncode, result.stdout)
        self.assertIn("not the locked 0.0.0", result.stdout)
        self.assertEqual("", self.github_path.read_text(encoding="utf-8"))

    def test_missing_setup_python_output_fails_closed(self) -> None:
        env_script = 'LOCKED_PYTHON="" ' + "bash -c " + _quote(self.script)
        result = self.run_step(env_script)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("setup-python reported no interpreter", result.stderr)
        self.assertEqual("", self.github_path.read_text(encoding="utf-8"))


def _quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


if __name__ == "__main__":
    unittest.main()

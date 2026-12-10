"""The converge job provisions the toolchain a library refresh runs.

A ``library`` binding's declared refresh runs in binding-converge.yml's
``converge`` job, inside the consumer checkout. The Gate SDK consumers'
refreshes call uv (``uv lock --upgrade-package {package}``;
Constellation.Gate ``constellation-gate/scripts/lock_requirements.sh``, which
needs uv, curl and python3). The runner image that job ran on ships no uv
(ubuntu-26.04 20261129.15.1, docs/campaigns/ccvc/C1C-CONVERGE-UV.md), so the
job must install the lock's uv and Python before the Converge step. Version
agreement with toolchain-lock.json is enforced for every workflow by
tests/workflows/test_workflow_toolchain_pins.py; this module enforces presence
and order in the one job that needs them.
"""

from __future__ import annotations

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "binding-converge.yml"
SETUP_UV = "astral-sh/setup-uv@"
SETUP_PYTHON = "actions/setup-python@"


def converge_steps(document: dict) -> list[dict]:
    return list(document["jobs"]["converge"]["steps"])


def provisioning_problems(steps: list[dict]) -> list[str]:
    names = [str(step.get("name", "")) for step in steps]
    if "Converge" not in names:
        return ["no Converge step"]
    converge = names.index("Converge")
    before = steps[:converge]
    problems = []
    for prefix, label in ((SETUP_UV, "uv"), (SETUP_PYTHON, "python")):
        matches = [s for s in before if str(s.get("uses", "")).startswith(prefix)]
        if not matches:
            problems.append(f"no {label} setup before Converge")
            continue
        key = "version" if label == "uv" else "python-version"
        if not str((matches[-1].get("with") or {}).get(key, "")).strip():
            problems.append(f"{label} setup selects no explicit {key}")
    return problems


CORE_REQUIREMENTS = "--requirement requirements-settings.txt"


def dependency_problems(steps: list[dict]) -> list[str]:
    """Core's hash-locked closure must be installed into the selected interpreter.

    tools/l9_bindings imports PyYAML. setup-python's interpreter has no
    third-party packages, so a hash-checked install of requirements-settings.txt
    (Core's hash-locked PyYAML closure for CPython 3.12.14) must follow the last
    setup-python and precede Converge (Binding schedule run 48630943342:
    ``ModuleNotFoundError: No module named 'yaml'`` in every converge job; an
    unhashed install is Sonar githubactions:S8544).
    """
    names = [str(step.get("name", "")) for step in steps]
    if "Converge" not in names:
        return ["no Converge step"]
    converge = names.index("Converge")
    pythons = [
        i
        for i, step in enumerate(steps[:converge])
        if str(step.get("uses", "")).startswith(SETUP_PYTHON)
    ]
    start = pythons[-1] + 1 if pythons else 0
    installs = [
        step
        for step in steps[start:converge]
        if CORE_REQUIREMENTS in " ".join(str(step.get("run", "")).split())
    ]
    if not installs:
        return ["no locked requirements install between python setup and Converge"]
    if any(step.get("working-directory") != "core" for step in installs):
        return ["locked requirements install does not run in the Core checkout"]
    if any("--require-hashes" not in str(step.get("run", "")) for step in installs):
        return ["locked requirements install does not require hashes"]
    return []


PRE_FIX_STEPS = """
- name: Prove the Core checkout is the requested Core commit
  run: "true"
- name: Converge
  run: python3 -m tools.l9_bindings converge
"""


class DetectorTests(unittest.TestCase):
    def test_pre_fix_job_is_caught(self) -> None:
        self.assertEqual(
            ["no uv setup before Converge", "no python setup before Converge"],
            provisioning_problems(yaml.safe_load(PRE_FIX_STEPS)),
        )

    def test_setup_after_converge_does_not_count(self) -> None:
        steps = yaml.safe_load(PRE_FIX_STEPS) + [
            {"uses": SETUP_UV + "x", "with": {"version": "0.13.8"}},
            {"uses": SETUP_PYTHON + "x", "with": {"python-version": "3.12.14"}},
        ]
        self.assertEqual(2, len(provisioning_problems(steps)))

    def test_floating_uv_is_caught(self) -> None:
        steps = yaml.safe_load(PRE_FIX_STEPS)
        steps.insert(1, {"uses": SETUP_UV + "x"})
        steps.insert(
            1, {"uses": SETUP_PYTHON + "x", "with": {"python-version": "3.12.14"}}
        )
        self.assertEqual(
            ["uv setup selects no explicit version"], provisioning_problems(steps)
        )


C1C_STEPS = """
- uses: actions/setup-python@x
  with:
    python-version: "3.12.14"
- uses: astral-sh/setup-uv@x
  with:
    version: "0.13.8"
- name: Converge
  run: python3 -m tools.l9_bindings converge
"""


class DependencyDetectorTests(unittest.TestCase):
    LOCKED = (
        "python -m pip install --require-hashes --only-binary :all: "
        "--requirement requirements-settings.txt"
    )

    def test_python_without_core_requirements_is_caught(self) -> None:
        self.assertEqual(
            ["no locked requirements install between python setup and Converge"],
            dependency_problems(yaml.safe_load(C1C_STEPS)),
        )

    def test_install_before_python_setup_does_not_count(self) -> None:
        install = {"name": "Install", "working-directory": "core", "run": self.LOCKED}
        steps = [install] + yaml.safe_load(C1C_STEPS)
        self.assertEqual(1, len(dependency_problems(steps)))

    def test_install_outside_the_core_checkout_is_caught(self) -> None:
        steps = yaml.safe_load(C1C_STEPS)
        steps.insert(2, {"name": "Install", "run": self.LOCKED})
        self.assertEqual(
            ["locked requirements install does not run in the Core checkout"],
            dependency_problems(steps),
        )

    def test_install_without_hash_checking_is_caught(self) -> None:
        steps = yaml.safe_load(C1C_STEPS)
        unhashed = self.LOCKED.replace("--require-hashes ", "")
        steps.insert(
            2, {"name": "Install", "working-directory": "core", "run": unhashed}
        )
        self.assertEqual(
            ["locked requirements install does not require hashes"],
            dependency_problems(steps),
        )


class ConvergeToolchainTests(unittest.TestCase):
    def test_converge_job_provisions_uv_and_python_first(self) -> None:
        document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        self.assertEqual([], provisioning_problems(converge_steps(document)))

    def test_converge_job_installs_core_requirements_into_its_python(self) -> None:
        document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        self.assertEqual([], dependency_problems(converge_steps(document)))


if __name__ == "__main__":
    unittest.main()

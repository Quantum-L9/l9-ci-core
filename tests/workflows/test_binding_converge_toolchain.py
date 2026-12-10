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


class ConvergeToolchainTests(unittest.TestCase):
    def test_converge_job_provisions_uv_and_python_first(self) -> None:
        document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        self.assertEqual([], provisioning_problems(converge_steps(document)))


if __name__ == "__main__":
    unittest.main()

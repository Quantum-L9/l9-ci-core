"""binding-converge.yml converges Core first, then every other consumer.

Core's core-self binding (AGENTS.md section 84) merges the pin advance that
moves the qualified revision every consumer's core-ref binding follows. So
Core's leg runs alone in ``converge-core``, the consumer matrix waits for it,
and the matrix never lists Core again. The two jobs run the same steps; a YAML
anchor would share them, but Core's PR expense guard reads workflows with a
parser that takes none, so they are written twice and held equal here.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "binding-converge.yml"


def jobs() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def plan_script() -> str:
    for step in jobs()["plan"]["steps"]:
        if step.get("id") == "list":
            return str(step["run"])
    raise AssertionError("plan has no list step")


class CoreFirstTests(unittest.TestCase):
    def test_both_legs_run_identical_steps(self) -> None:
        found = jobs()
        self.assertEqual(found["converge-core"]["steps"], found["converge"]["steps"])
        for key in ("runs-on", "environment"):
            self.assertEqual(found["converge-core"][key], found["converge"][key])

    def test_core_runs_alone_and_the_matrix_waits_for_it(self) -> None:
        found = jobs()
        self.assertEqual(
            ["Quantum-L9/l9-ci-core"],
            found["converge-core"]["strategy"]["matrix"]["consumer"],
        )
        self.assertEqual(["plan", "converge-core"], found["converge"]["needs"])
        condition = found["converge"]["if"]
        self.assertIn("always()", condition)
        self.assertIn("needs.plan.result == 'success'", condition)

    def split(self, names: list[str]) -> dict[str, str]:
        # Run the plan step's split on a consumer list, exactly as written.
        script = plan_script().split("python3 - consumers.json <<'PY'\n", 1)[1]
        script = script.split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            listing = pathlib.Path(folder, "consumers.json")
            listing.write_text(__import__("json").dumps(names), encoding="utf-8")
            output = pathlib.Path(folder, "out")
            output.write_text("", encoding="utf-8")
            subprocess.run(
                ["python3", "-c", script, str(listing)],
                env={**os.environ, "GITHUB_OUTPUT": str(output)},
                check=True,
            )
            return dict(line.split("=", 1) for line in output.read_text().splitlines())

    def test_core_leaves_the_matrix(self) -> None:
        out = self.split(["Quantum-L9/Cursor-Governance", "Quantum-L9/l9-ci-core"])
        self.assertEqual('["Quantum-L9/Cursor-Governance"]', out["consumers"])
        self.assertEqual("true", out["core"])

    def test_a_run_without_core_skips_its_leg(self) -> None:
        out = self.split(["Quantum-L9/Cursor-Governance"])
        self.assertEqual("false", out["core"])

    def test_a_run_for_core_alone_runs_no_matrix(self) -> None:
        out = self.split(["l9-ci-core"])
        self.assertEqual("[]", out["consumers"])
        self.assertEqual("true", out["core"])


if __name__ == "__main__":
    unittest.main()

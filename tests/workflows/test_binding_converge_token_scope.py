"""The converge job's App token carries exactly what converge does with it.

binding-converge.yml mints one installation token per consumer
(``actions/create-github-app-token``, scoped to that repository). Without
``permission-*`` inputs the token inherits every permission of the repo-birth
App installation. Converge needs three:

* ``contents: write`` reads ``.l9/bindings.yaml`` and pushes the proposal
  branch;
* ``pull-requests: write`` finds and opens the proposal, and enables auto-merge
  where a binding's policy allows it;
* ``workflows: write`` lets a core-ref proposal change a file under
  ``.github/workflows/``. GitHub refuses an App push that does so without it:
  run 49671337812 blocked l9-state, Constellation.Gate and l9-graphiti-memory
  with "refusing to allow a GitHub App to create or update workflow ...
  without `workflows` permission" (CI-B15).

Each requested permission must be granted to the installation, or the mint
fails, so this list is also the installation's minimum.
"""

from __future__ import annotations

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "binding-converge.yml"
MINT = "actions/create-github-app-token@"
EXPECTED = {
    "permission-contents": "write",
    "permission-pull-requests": "write",
    "permission-workflows": "write",
}


def mint_inputs(document: dict) -> list[dict]:
    steps = document["jobs"]["converge"]["steps"]
    return [
        dict(step.get("with") or {})
        for step in steps
        if str(step.get("uses", "")).startswith(MINT)
    ]


def permissions(inputs: dict) -> dict:
    return {
        key: str(value)
        for key, value in inputs.items()
        if str(key).startswith("permission-")
    }


class ConvergeTokenScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    def test_the_consumer_token_is_minted_once_for_that_consumer(self) -> None:
        mints = mint_inputs(self.document)
        self.assertEqual(1, len(mints))
        self.assertEqual("${{ steps.name.outputs.repo }}", mints[0]["repositories"])

    def test_the_consumer_token_names_exactly_its_permissions(self) -> None:
        self.assertEqual(EXPECTED, permissions(mint_inputs(self.document)[0]))

    def test_an_unnarrowed_or_unworkflowed_token_is_caught(self) -> None:
        for name, inputs in {
            "inherits everything": {"repositories": "x"},
            "no workflows": {
                "permission-contents": "write",
                "permission-pull-requests": "write",
            },
            "extra permission": {**EXPECTED, "permission-administration": "write"},
        }.items():
            with self.subTest(name):
                self.assertNotEqual(EXPECTED, permissions(inputs))


if __name__ == "__main__":
    unittest.main()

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
  without `workflows` permission" (CI-B15);
* ``actions: read`` lets the MC-A545 merge gate read the proof workflow's runs
  on the proposal head (``converge._proof_green``, ``GET /actions/runs``). No
  ``checks`` permission: ``_checks_refusal`` reads the pull request's
  ``mergeable_state``, never check runs.

A workflow-ref binding reads a non-Core producer that may be private. The
consumer token is not widened for it: a second mint, ``contents: read`` only,
is scoped to exactly the producers ``l9-bindings producers`` lists, is skipped
when that list is empty, and reaches only ``L9_PRODUCER_READ_TOKEN``.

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
    "permission-actions": "read",
}
PRODUCER = {"permission-contents": "read"}


def mints(document: dict) -> dict[str, dict]:
    steps = document["jobs"]["converge"]["steps"]
    return {
        str(step.get("id")): step
        for step in steps
        if str(step.get("uses", "")).startswith(MINT)
    }


def mint_inputs(document: dict) -> list[dict]:
    return [dict(step.get("with") or {}) for step in mints(document).values()]


def step(document: dict, ident: str) -> tuple[int, dict]:
    steps = document["jobs"]["converge"]["steps"]
    for index, candidate in enumerate(steps):
        if candidate.get("id") == ident:
            return index, candidate
    raise AssertionError(f"no step {ident}")


def named(document: dict, name: str) -> tuple[int, dict]:
    steps = document["jobs"]["converge"]["steps"]
    for index, candidate in enumerate(steps):
        if candidate.get("name") == name:
            return index, candidate
    raise AssertionError(f"no step {name}")


def permissions(inputs: dict) -> dict:
    return {
        key: str(value)
        for key, value in inputs.items()
        if str(key).startswith("permission-")
    }


class ConvergeTokenScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    def test_two_tokens_are_minted_the_consumer_and_the_producers(self) -> None:
        self.assertEqual({"app", "producer"}, set(mints(self.document)))
        consumer = dict(mints(self.document)["app"]["with"])
        self.assertEqual("${{ steps.name.outputs.repo }}", consumer["repositories"])

    def test_the_consumer_token_names_exactly_its_permissions(self) -> None:
        consumer = dict(mints(self.document)["app"]["with"])
        self.assertEqual(EXPECTED, permissions(consumer))
        self.assertNotIn("permission-checks", consumer)

    def test_the_producer_token_is_contents_read_on_the_declared_producers(
        self,
    ) -> None:
        producer = mints(self.document)["producer"]
        inputs = dict(producer["with"])
        self.assertEqual(PRODUCER, permissions(inputs))
        self.assertEqual("${{ github.repository_owner }}", inputs["owner"])
        self.assertEqual(
            "${{ steps.producers.outputs.repositories }}", inputs["repositories"]
        )
        # Skipped when no admitted workflow-ref binding names a producer, and
        # never allowed to fail open.
        self.assertEqual("steps.producers.outputs.repositories != ''", producer["if"])
        self.assertNotIn("continue-on-error", producer)

    def test_the_producer_list_comes_from_the_engine_after_checkout(self) -> None:
        listed, lister = step(self.document, "producers")
        minted, _ = step(self.document, "producer")
        checkout, _ = named(self.document, "Check out the consumer")
        install, _ = named(
            self.document, "Install Core-pinned binding engine dependencies"
        )
        converge, _ = named(self.document, "Converge")
        self.assertLess(checkout, listed)
        self.assertLess(install, listed)
        self.assertLess(listed, minted)
        self.assertLess(minted, converge)
        self.assertIn("producers", lister["run"])
        self.assertIn("repositories=", lister["run"])
        self.assertNotIn("continue-on-error", lister)

    def test_each_token_reaches_only_its_own_use(self) -> None:
        _, converge = named(self.document, "Converge")
        env = converge["env"]
        self.assertEqual("${{ steps.app.outputs.token }}", env["TOKEN"])
        self.assertEqual(
            "${{ steps.producer.outputs.token }}", env["L9_PRODUCER_READ_TOKEN"]
        )
        _, checkout = named(self.document, "Check out the consumer")
        self.assertEqual("${{ steps.app.outputs.token }}", checkout["with"]["token"])
        text = WORKFLOW.read_text(encoding="utf-8")
        # Once per converge leg: converge-core and converge run identical steps
        # (tests/workflows/test_binding_converge_core_first.py).
        legs = [
            job
            for job in self.document["jobs"].values()
            if any(step.get("name") == "Converge" for step in job.get("steps", []))
        ]
        self.assertEqual(2, len(legs))
        self.assertEqual(len(legs), text.count("steps.producer.outputs.token"))

    def test_a_wider_producer_token_is_caught(self) -> None:
        for name, inputs in {
            "inherits everything": {"repositories": "x"},
            "write": {"permission-contents": "write"},
            "extra": {**PRODUCER, "permission-pull-requests": "read"},
        }.items():
            with self.subTest(name):
                self.assertNotEqual(PRODUCER, permissions(inputs))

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

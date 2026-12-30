"""nightly-remediation-items.yml: what it listens for and what it may write."""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
LISTENER = WORKFLOWS / "nightly-remediation-items.yml"
#: Every scheduled Core workflow whose failure nobody else turns into an issue.
SOURCES = (
    "nightly-full-suite.yml",
    "nightly-sink.yml",
    "nightly-deep.yml",
    "org-nightly-dispatch.yml",
    "control-plane-attestation.yml",
    "self-toolchain-audit.yml",
    "self-supply-chain.yml",
    "shadow-mismatch.yml",
)


def load(path: Path) -> dict[Any, Any]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    # PyYAML reads the bare key `on` as the boolean True.
    found = workflow.get(True, workflow.get("on"))
    assert isinstance(found, dict)
    return found


class NightlyRemediationItemsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = load(LISTENER)
        self.on = triggers(self.workflow)
        self.jobs = self.workflow["jobs"]

    def test_it_listens_for_each_source_by_its_real_name(self) -> None:
        names = [load(WORKFLOWS / source)["name"] for source in SOURCES]
        self.assertEqual(names, self.on["workflow_run"]["workflows"])
        self.assertEqual(["completed"], self.on["workflow_run"]["types"])

    def test_every_source_has_a_schedule(self) -> None:
        for source in SOURCES:
            with self.subTest(source=source):
                self.assertIn("schedule", triggers(load(WORKFLOWS / source)))

    def test_it_does_not_listen_to_itself_or_to_another_listener(self) -> None:
        listened = set(self.on["workflow_run"]["workflows"])
        self.assertNotIn(self.workflow["name"], listened)
        self.assertNotIn("Core nightly feedback", listened)

    def test_every_conclusion_is_read_so_a_green_run_can_close(self) -> None:
        for job in self.jobs.values():
            self.assertNotIn("conclusion", str(job.get("if")))

    def test_cores_job_writes_only_through_an_issues_only_app_token(self) -> None:
        job = self.jobs["core"]
        self.assertEqual({"contents": "read", "actions": "read"}, job["permissions"])
        self.assertIn("github.repository_owner == 'Quantum-L9'", job["if"])
        mint = next(step for step in job["steps"] if step.get("id") == "token")
        grants = {
            key: value
            for key, value in mint["with"].items()
            if key.startswith("permission-")
        }
        self.assertEqual({"permission-issues": "write"}, grants)
        publish = job["steps"][-1]
        self.assertEqual("", publish["env"]["GITHUB_TOKEN"])
        self.assertIn("--route-legs", publish["run"])
        self.assertIn("--receipts", publish["run"])

    def test_a_caller_brings_its_own_app_key(self) -> None:
        # workflow_call (AGENTS.md §113): a called workflow holds only what its
        # caller passes, so a caller can never borrow Core's App key. The key is
        # required, and never inherited from Core.
        self.assertEqual(
            {"workflow_run", "workflow_dispatch", "workflow_call"}, set(self.on)
        )
        secrets = self.on["workflow_call"]["secrets"]
        self.assertEqual({"L9_NIGHTLY_APP_PRIVATE_KEY"}, set(secrets))
        self.assertIs(True, secrets["L9_NIGHTLY_APP_PRIVATE_KEY"]["required"])
        self.assertEqual(["core"], list(self.jobs))

    def test_no_untrusted_value_is_interpolated_into_a_script(self) -> None:
        for job in self.jobs.values():
            for step in job["steps"]:
                self.assertNotIn("${{", str(step.get("run", "")))

    def test_the_workflow_level_permission_is_read_only(self) -> None:
        self.assertEqual({"contents": "read"}, self.workflow["permissions"])


if __name__ == "__main__":
    unittest.main()

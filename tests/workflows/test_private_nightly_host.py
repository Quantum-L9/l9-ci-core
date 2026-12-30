"""Another repository may run Core's nightlies (AGENTS.md §113).

The five workflows below run in Core on their own triggers and, when a repository
calls them, in that repository. There the ``github`` context is the caller's, so
Core's code must come from the called file's own commit, every secret must be one
the caller passes by name, and nothing may still ask for Core's repository.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import remediation_items  # noqa: E402

WORKFLOWS = ROOT / ".github" / "workflows"
CORE = "Quantum-L9/l9-ci-core"
#: Each callable workflow: the inputs and the secrets a caller may pass.
CALLED: dict[str, tuple[set[str], set[str]]] = {
    "nightly-full-suite.yml": (
        {"targets-file", "repository", "force_full"},
        {"L9_GITHUB_READ_TOKEN", "L9_EXTERNAL_READ_TOKEN"},
    ),
    "nightly-sink.yml": (
        {"targets-file", "repository"},
        {"L9_GITHUB_READ_TOKEN", "L9_NIGHTLY_APP_PRIVATE_KEY"},
    ),
    "pr-failure-harvest.yml": (
        {"targets-file", "repository", "hours"},
        {"L9_GITHUB_READ_TOKEN", "L9_FEEDBACK_TOKEN", "L9_FEEDBACK_PSEUDONYM_KEY"},
    ),
    "core-nightly-feedback.yml": (
        set(),
        {"L9_FEEDBACK_TOKEN", "L9_FEEDBACK_PSEUDONYM_KEY"},
    ),
    "nightly-remediation-items.yml": (
        {"run-id", "run-attempt"},
        {"L9_NIGHTLY_APP_PRIVATE_KEY"},
    ),
}
PLANNED = [name for name, (inputs, _) in CALLED.items() if "targets-file" in inputs]
HOST_LIST = "Check out the calling repository's list of targets"


def load(name: str) -> tuple[str, dict[Any, Any]]:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    document: dict[Any, Any] = yaml.safe_load(text)
    return text, document


def steps(document: dict[Any, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [
        (name, step)
        for name, job in document["jobs"].items()
        for step in job.get("steps") or []
    ]


class CallTests(unittest.TestCase):
    def test_a_call_passes_exactly_these_inputs_and_named_secrets(self) -> None:
        for name, (inputs, secrets) in CALLED.items():
            with self.subTest(workflow=name):
                text, document = load(name)
                call = document[True]["workflow_call"]
                self.assertEqual(inputs, set(call.get("inputs") or {}))
                self.assertEqual(secrets, set(call["secrets"]))
                used = set(re.findall(r"secrets\.([A-Z0-9_]+)", text))
                self.assertEqual(secrets, used - {"GITHUB_TOKEN"})
                self.assertNotIn("secrets: inherit", text)

    def test_cores_own_triggers_are_unchanged(self) -> None:
        for name in PLANNED:
            with self.subTest(workflow=name):
                on = load(name)[1][True]
                self.assertEqual(1, len(on["schedule"]))
                self.assertNotIn("targets-file", on["workflow_dispatch"]["inputs"])
                self.assertIs(
                    True, on["workflow_call"]["inputs"]["targets-file"]["required"]
                )

    def test_no_guard_refuses_the_call(self) -> None:
        for name in CALLED:
            with self.subTest(workflow=name):
                for job in load(name)[1]["jobs"].values():
                    self.assertNotIn(CORE, str(job.get("if", "")))

    def test_the_callers_list_is_checked_out_from_the_caller_and_planned(self) -> None:
        for name in PLANNED:
            with self.subTest(workflow=name):
                _, document = load(name)
                found = [
                    (job, step)
                    for job, step in steps(document)
                    if step.get("name") == HOST_LIST
                ]
                [(job, step)] = found
                self.assertEqual("plan", job)
                self.assertEqual("inputs.targets-file != ''", step["if"])
                # No repository and no ref: the caller's, at the run's commit.
                self.assertNotIn("repository", step["with"])
                self.assertNotIn("ref", step["with"])
                self.assertIs(False, step["with"]["persist-credentials"])
                [plan] = [
                    s
                    for s in document["jobs"]["plan"]["steps"]
                    if s.get("id") == "plan"
                ]
                self.assertEqual(
                    "${{ inputs.targets-file && "
                    "format('.l9-host/{0}', inputs.targets-file) || '' }}",
                    plan["env"]["L9_TARGETS_FILE"],
                )
                self.assertEqual(".l9-host", step["with"]["path"])


class HostedJobNameTests(unittest.TestCase):
    def test_a_hosted_legs_item_still_lands_in_the_repository_it_ran_for(self) -> None:
        # GitHub puts the calling job's name before the called one.
        for name, routed in (
            ("suite / Full suite Quantum-L9/open-repo", "Quantum-L9/open-repo"),
            ("sink / Nightly Quantum-L9/.dotted", "Quantum-L9/.dotted"),
            ("suite / Plan the nightly full suite", None),
        ):
            with self.subTest(name):
                self.assertEqual(
                    routed, remediation_items._leg_repository(name, "Quantum-L9")
                )


class RevisionTests(unittest.TestCase):
    """Core's code is the called file's own commit, never the caller's."""

    def test_every_checkout_names_its_repository_and_core_its_own_commit(self) -> None:
        found = 0
        for name in CALLED:
            for job, step in steps(load(name)[1]):
                if not str(step.get("uses", "")).startswith("actions/checkout@"):
                    continue
                if step.get("name") == HOST_LIST:
                    continue
                with self.subTest(workflow=name, job=job, step=step.get("name")):
                    self.assertIn("repository", step["with"])
                    if step["with"]["repository"] == CORE:
                        found += 1
                        self.assertEqual("${{ job.workflow_sha }}", step["with"]["ref"])
        self.assertEqual(4 + 3 + 3 + 1 + 1, found)

    def test_nothing_reads_the_callers_commit_as_cores(self) -> None:
        for name in CALLED:
            with self.subTest(workflow=name):
                text, _ = load(name)
                code = re.sub(r"(?m)^\s*#.*$", "", text)
                self.assertNotRegex(
                    code, r"\bgithub\.(sha|workflow_sha|workflow_ref)\b"
                )
                self.assertNotRegex(code, r"\bGITHUB_(SHA|WORKFLOW_SHA)\b")

    def test_a_local_action_follows_the_checkout_of_core(self) -> None:
        for name in CALLED:
            for job, body in load(name)[1]["jobs"].items():
                at_core = False
                for step in body.get("steps") or []:
                    with_ = step.get("with") or {}
                    if with_.get("repository") == CORE and "path" not in with_:
                        at_core = True
                    if str(step.get("uses", "")).startswith("./"):
                        with self.subTest(workflow=name, job=job):
                            self.assertTrue(at_core)


if __name__ == "__main__":
    unittest.main()

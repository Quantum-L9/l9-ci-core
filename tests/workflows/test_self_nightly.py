"""A repository's own night (AGENTS.md §113, docs/self-nightly.md).

``self-nightly.yml`` runs Core's nightly workflows on the repository that calls it.
There the ``github`` context is the caller's: Core's code must come from the called
file's own commit, only the caller's token may write, and no job may ask for more than
the caller file in the record grants, because GitHub then starts nothing.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
RECORD = ROOT / "docs" / "self-nightly.md"
CORE = "Quantum-L9/l9-ci-core"
SELF = "self-nightly.yml"
CALLED = ("nightly-sink.yml", "nightly-full-suite.yml", "pr-failure-harvest.yml")
ONLY_IN_CORE = f"github.repository == '{CORE}'"
RANK = {"none": 0, "read": 1, "write": 2}
TRUSTED_CHECKOUT = f"{CORE}/.github/actions/trusted-checkout@"


def load(name: str) -> dict[Any, Any]:
    document: dict[Any, Any] = yaml.safe_load(
        (WORKFLOWS / name).read_text(encoding="utf-8")
    )
    return document


def code(name: str) -> str:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    return re.sub(r"(?m)^\s*#.*$", "", text)


def reference_caller() -> dict[Any, Any]:
    """The caller file the record tells a repository to add."""
    [block] = re.findall(r"(?s)```yaml\n(.*?)```", RECORD.read_text(encoding="utf-8"))
    document: dict[Any, Any] = yaml.safe_load(block)
    return document


def exceeds(asked: dict[str, str], granted: dict[str, str]) -> set[str]:
    return {
        scope
        for scope, level in asked.items()
        if RANK[level] > RANK[granted.get(scope, "none")]
    }


class PermissionTests(unittest.TestCase):
    def test_no_called_job_asks_for_more_than_the_job_that_calls_it(self) -> None:
        for name, job in load(SELF)["jobs"].items():
            called = str(job.get("uses", ""))
            if not called.startswith("./"):
                continue
            document = load(called.rsplit("/", 1)[1])
            for inner, body in document["jobs"].items():
                with self.subTest(job=name, called=inner):
                    asked = body.get("permissions", document["permissions"])
                    self.assertEqual(set(), exceeds(asked, job["permissions"]))

    def test_the_recorded_caller_grants_exactly_the_union(self) -> None:
        (caller,) = reference_caller()["jobs"].values()
        union: dict[str, str] = {}
        for job in load(SELF)["jobs"].values():
            for scope, level in job["permissions"].items():
                if RANK[level] > RANK[union.get(scope, "none")]:
                    union[scope] = level
        self.assertEqual(union, caller["permissions"])
        # One scope less and the check above would name it.
        fewer = {**caller["permissions"], "issues": "read"}
        self.assertEqual({"issues"}, exceeds(union, fewer))

    def test_the_repositorys_own_code_runs_without_a_write_permission(self) -> None:
        jobs = load(SELF)["jobs"]
        writes = {
            name: {s for s, level in job["permissions"].items() if level == "write"}
            for name, job in jobs.items()
        }
        self.assertEqual(
            {
                "sink": {"security-events", "issues"},
                "suite": set(),
                "harvest": set(),
                "items": {"issues"},
                "feedback": set(),
            },
            writes,
        )


class CredentialTests(unittest.TestCase):
    def test_the_nightly_app_is_named_only_where_core_itself_runs(self) -> None:
        self.assertNotIn("L9_NIGHTLY_APP", code(SELF))
        self.assertNotIn("L9_NIGHTLY_APP", RECORD.read_text(encoding="utf-8"))
        found = 0
        for name in CALLED:
            document = load(name)
            call = document[True]["workflow_call"]
            self.assertNotIn("L9_NIGHTLY_APP", yaml.safe_dump(call))
            for job, body in document["jobs"].items():
                for step in body.get("steps") or []:
                    if "L9_NIGHTLY_APP" not in yaml.safe_dump(step):
                        continue
                    found += 1
                    with self.subTest(workflow=name, job=job):
                        self.assertIn(f" && {ONLY_IN_CORE} && ", step["if"])
        self.assertEqual(1, found)

    def test_what_publishes_uses_the_runs_own_token(self) -> None:
        steps = load("nightly-sink.yml")["jobs"]["sink"]["steps"]
        tokens = {
            step["env"]["L9_NIGHTLY_SINK_TOKEN"]
            for step in steps
            if "L9_NIGHTLY_SINK_TOKEN" in (step.get("env") or {})
        }
        self.assertEqual(
            {"${{ steps.sink_token.outputs.token || github.token }}"}, tokens
        )
        publish = load(SELF)["jobs"]["items"]["steps"][-1]
        self.assertEqual(
            "${{ github.token }}", publish["env"]["L9_REMEDIATION_ITEMS_TOKEN"]
        )

    def test_every_secret_is_declared_and_passed_by_name(self) -> None:
        document = load(SELF)
        declared = set(document[True]["workflow_call"]["secrets"])
        self.assertEqual(
            declared, set(re.findall(r"secrets\.([A-Z0-9_]+)", code(SELF)))
        )
        self.assertNotIn("secrets: inherit", code(SELF))
        (caller,) = reference_caller()["jobs"].values()
        self.assertEqual(
            {name: f"${{{{ secrets.{name} }}}}" for name in declared},
            caller["secrets"],
        )
        for name, job in document["jobs"].items():
            called = str(job.get("uses", ""))
            if called.startswith("./"):
                with self.subTest(job=name):
                    accepted = load(called.rsplit("/", 1)[1])[True]["workflow_call"]
                    self.assertLessEqual(set(job["secrets"]), set(accepted["secrets"]))


class RevisionTests(unittest.TestCase):
    """Core's code is the called file's own commit, never the caller's."""

    def test_every_checkout_names_its_repository_and_core_its_own_commit(self) -> None:
        found = 0
        for name in (SELF, *CALLED):
            for job, body in load(name)["jobs"].items():
                if body.get("if", "").endswith(ONLY_IN_CORE):
                    continue
                for step in body.get("steps") or []:
                    if not str(step.get("uses", "")).startswith(
                        ("actions/checkout@", TRUSTED_CHECKOUT)
                    ):
                        continue
                    with self.subTest(workflow=name, job=job):
                        self.assertIn("repository", step["with"])
                        if step["with"]["repository"] == CORE:
                            found += 1
                            self.assertEqual(
                                "${{ job.workflow_sha }}", step["with"]["ref"]
                            )
        self.assertEqual(1 + 2 + 3 + 3, found)

    def test_the_file_nothing_in_core_calls_proves_what_it_fetches(self) -> None:
        # CodeQL finds no caller of this file, so no event, and then takes every
        # expression in it for untrusted (alert #1032, untrusted-checkout).
        called = f"/{SELF}"
        for path in WORKFLOWS.glob("*.yml"):
            for job in (load(path.name).get("jobs") or {}).values():
                self.assertNotIn(called, str(job.get("uses", "")), path.name)
        steps = [
            step
            for body in load(SELF)["jobs"].values()
            for step in body.get("steps") or []
        ]
        [fetch] = [s for s in steps if "checkout@" in str(s.get("uses", ""))]
        self.assertRegex(fetch["uses"], re.escape(TRUSTED_CHECKOUT) + "[0-9a-f]{40}$")
        # Exactly these: no admitted tag, no other token, no path.
        self.assertEqual(
            {"repository": CORE, "ref": "${{ job.workflow_sha }}"}, fetch["with"]
        )
        # The proof comes before Core's code runs with the token that writes.
        self.assertEqual(load(SELF)["jobs"]["items"]["steps"][0], fetch)

    def test_nothing_reads_the_callers_commit_as_cores(self) -> None:
        for name in (SELF, *CALLED):
            with self.subTest(workflow=name):
                self.assertNotRegex(
                    code(name), r"\bgithub\.(sha|workflow_sha|workflow_ref)\b"
                )

    def test_each_plan_is_told_whether_it_is_core(self) -> None:
        for name in CALLED:
            with self.subTest(workflow=name):
                plan = load(name)["jobs"]["plan"]
                self.assertEqual("github.repository_owner == 'Quantum-L9'", plan["if"])
                [step] = [s for s in plan["steps"] if s.get("id") == "plan"]
                self.assertEqual(
                    f"${{{{ github.repository != '{CORE}' }}}}",
                    step["env"]["L9_NIGHTLY_SELF"],
                )


class OneRunTests(unittest.TestCase):
    """Everything is a job of the caller's one run, so nothing listens for it."""

    def test_it_can_only_be_called_and_the_caller_only_calls(self) -> None:
        self.assertEqual(["workflow_call"], list(load(SELF)[True]))
        caller = reference_caller()
        self.assertEqual({"schedule", "workflow_dispatch"}, set(caller[True]))
        (job,) = caller["jobs"].values()
        self.assertTrue(
            job["uses"].startswith(f"{CORE}/.github/workflows/{SELF}@"), job["uses"]
        )

    def test_a_repository_chooses_its_parts_and_gets_all_by_default(self) -> None:
        document = load(SELF)
        inputs = document[True]["workflow_call"]["inputs"]
        self.assertEqual(
            {"suite": True, "findings": True, "harvest": True, "project-dir": "."},
            {name: entry["default"] for name, entry in inputs.items()},
        )
        jobs = document["jobs"]
        for job, switch in (
            ("sink", "findings"),
            ("suite", "suite"),
            ("harvest", "harvest"),
        ):
            self.assertIn(f"inputs.{switch}", jobs[job]["if"])

    def test_the_order_lets_each_reader_find_its_evidence(self) -> None:
        jobs = load(SELF)["jobs"]
        self.assertEqual("sink", jobs["suite"]["needs"])
        self.assertIn("!cancelled()", jobs["suite"]["if"], "a red scan stops nothing")
        # The items job also counts the harvest's failed legs, so it waits for them.
        for reader, needs in (
            ("items", ["sink", "suite", "harvest"]),
            ("feedback", ["sink", "suite"]),
        ):
            self.assertEqual(needs, jobs[reader]["needs"])
            self.assertIn("!cancelled()", jobs[reader]["if"])
        self.assertIn("--current", jobs["items"]["steps"][-1]["run"])
        feedback = jobs["feedback"]
        self.assertEqual("${{ github.run_id }}", feedback["with"]["run-id"])
        self.assertEqual(
            feedback["uses"].rpartition("@")[2], feedback["with"]["resolver_revision"]
        )
        for reader in ("sink", "suite"):
            self.assertIn(f"needs.{reader}.result == 'failure'", feedback["if"])

    def test_the_findings_of_an_own_night_are_the_runs_own(self) -> None:
        steps = load("nightly-full-suite.yml")["jobs"]["shadow"]["steps"]
        [step] = [s for s in steps if s.get("id") == "findings"]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp, "out")
            subprocess.run(
                ["bash", "-c", step["run"]],
                env={
                    "PATH": os.environ["PATH"],
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_RUN_ID": "77",
                    "L9_NIGHTLY_SELF": "true",
                },
                check=True,
                capture_output=True,
            )
            self.assertEqual("run-id=77\nlookup=found\n", output.read_text())


if __name__ == "__main__":
    unittest.main()

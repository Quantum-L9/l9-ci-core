"""WP1 (CodeQL #952-#954): binding-converge.yml trusts only what it can prove.

The workflow runs the binding engine with organization GitHub App tokens. Each
input a caller supplies is qualified before any token is minted:

* revision trust: ``core-ref`` must be the commit GitHub resolved this
  reusable workflow from (``job.workflow_sha``, the caller's ``uses:`` pin), as
  settings-runner.yml requires, so the engine that holds a token is exactly
  the pinned one;
* caller identity: an organization repository on ``refs/heads/main``;
* repository identity: a consumer is an organization repository;
* no expression is expanded into shell text: caller data reaches a script only
  through ``env``.

The step scripts run here under bash with the environment GitHub would give.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "binding-converge.yml"
PIN = "a" * 40


def workflow() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def step(job: str, name_prefix: str) -> dict[str, Any]:
    [found] = [
        s
        for s in workflow()["jobs"][job]["steps"]
        if str(s.get("name", "")).startswith(name_prefix)
    ]
    return found


def run(
    script: str, env: dict[str, str], cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "output"
        output.touch()
        full = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(output), **env}
        done = subprocess.run(
            ["bash", "-e", "-c", script], env=full, cwd=cwd or directory,
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        done.output = output.read_text(encoding="utf-8")  # type: ignore[attr-defined]
        return done


class NoShellExpansionTests(unittest.TestCase):
    def test_no_run_script_expands_an_expression(self) -> None:
        for job, body in workflow()["jobs"].items():
            for entry in body.get("steps", []):
                script = entry.get("run")
                if script is None:
                    continue
                with self.subTest(job=job, step=entry.get("name")):
                    self.assertNotIn("${{", script)


class CoreCheckoutTests(unittest.TestCase):
    def test_a_caller_chosen_revision_is_only_fetched_by_trusted_checkout(self) -> None:
        # CodeQL actions/untrusted-checkout (#953, #954, #963): core-ref is an
        # input, so its trust is proven before the fetch, never after it.
        action = "Quantum-L9/l9-ci-core/.github/actions/trusted-checkout@"
        found = 0
        for job, body in workflow()["jobs"].items():
            for entry in body.get("steps", []):
                settings = entry.get("with") or {}
                if "ref" not in settings:
                    continue
                found += 1
                with self.subTest(job=job, step=entry.get("name")):
                    self.assertEqual("${{ inputs.core-ref }}", settings["ref"])
                    self.assertEqual("Quantum-L9/l9-ci-core", settings["repository"])
                    self.assertTrue(entry["uses"].startswith(action), entry["uses"])
        self.assertEqual(4, found)


class ConsumerLegTests(unittest.TestCase):
    """The first step of each converge leg, before the write token."""

    def name_step(self, job: str) -> dict[str, Any]:
        return step(job, "Name the consumer repository")

    def env(self, **overrides: str) -> dict[str, str]:
        return {"CONSUMER": "Quantum-L9/l9-state", "REQUESTED": PIN, "WORKFLOW_SHA": PIN,
                "GITHUB_REPOSITORY_OWNER": "Quantum-L9", **overrides}  # fmt: skip

    def test_it_precedes_the_write_token_in_both_legs(self) -> None:
        for job in ("converge-core", "converge"):
            steps = workflow()["jobs"][job]["steps"]
            names = [s.get("name") for s in steps]
            with self.subTest(job=job):
                self.assertEqual("Name the consumer repository", names[0])
                self.assertEqual(
                    "${{ job.workflow_sha }}", steps[0]["env"]["WORKFLOW_SHA"]
                )
                self.assertEqual("${{ inputs.core-ref }}", steps[0]["env"]["REQUESTED"])

    def test_an_organization_consumer_at_the_pinned_revision_is_named(self) -> None:
        done = run(self.name_step("converge")["run"], self.env())
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertEqual("repo=l9-state\n", done.output)

    def test_refusals(self) -> None:
        for label, overrides in (
            ("foreign owner", {"CONSUMER": "attacker/l9-state"}),
            ("not owner/name", {"CONSUMER": "l9-state"}),
            ("shell text", {"CONSUMER": 'Quantum-L9/x"; touch pwned; "'}),
            ("unpinned core-ref", {"REQUESTED": "b" * 40}),
        ):
            with self.subTest(label):
                done = run(self.name_step("converge")["run"], self.env(**overrides))
                self.assertNotEqual(0, done.returncode)
                self.assertEqual("", done.output)
                self.assertIn("::error::", done.stdout)

    def test_owner_case_does_not_matter(self) -> None:
        done = run(self.name_step("converge-core")["run"],
                   self.env(CONSUMER="quantum-l9/l9-ci-core"))  # fmt: skip
        self.assertEqual(0, done.returncode, done.stdout)


class PlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())
        self.addCleanup(
            lambda: subprocess.run(["rm", "-r", "--", str(self.directory)], check=False)
        )
        for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit",
                                      "-q", "--allow-empty", "-m", "core"]):  # fmt: skip
            subprocess.run(["git", *args], cwd=self.directory, check=True)
        self.head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.directory,
                                   capture_output=True, text=True, check=True).stdout.strip()  # fmt: skip

    def prove(self, **overrides: str) -> subprocess.CompletedProcess[str]:
        entry = step("plan", "Prove the checkout is the pinned Core commit")
        self.assertEqual("${{ job.workflow_sha }}", entry["env"]["WORKFLOW_SHA"])
        env = {"REQUESTED": self.head, "WORKFLOW_SHA": self.head,
               "GITHUB_REPOSITORY_OWNER": "Quantum-L9", "GITHUB_REPOSITORY": "Quantum-L9/l9-repo-template",
               "GITHUB_REF": "refs/heads/main", **overrides}  # fmt: skip
        return run(entry["run"], env, self.directory)

    def test_the_pinned_revision_from_a_main_caller_is_accepted(self) -> None:
        done = self.prove()
        self.assertEqual(0, done.returncode, done.stdout)

    def test_refusals(self) -> None:
        for label, overrides in (
            ("core-ref is not the uses: pin", {"WORKFLOW_SHA": "b" * 40}),
            ("core-ref is not a commit", {"REQUESTED": "main", "WORKFLOW_SHA": "main"}),
            (
                "checkout is another commit",
                {"REQUESTED": "c" * 40, "WORKFLOW_SHA": "c" * 40},
            ),
            (
                "caller outside the organization",
                {"GITHUB_REPOSITORY_OWNER": "attacker"},
            ),
            ("caller off main", {"GITHUB_REF": "refs/heads/feature"}),
        ):
            with self.subTest(label):
                done = self.prove(**overrides)
                self.assertNotEqual(0, done.returncode)
                self.assertIn("::error::", done.stdout)

    def test_the_proof_precedes_the_first_token(self) -> None:
        names = [s.get("name") for s in workflow()["jobs"]["plan"]["steps"]]
        proof = next(
            i for i, n in enumerate(names) if str(n).startswith("Prove the checkout")
        )
        self.assertLess(proof, names.index("Mint an organization read token"))


class TargetTests(unittest.TestCase):
    """The plan's consumer list from a caller-named target."""

    def resolve(self, target: str) -> subprocess.CompletedProcess[str]:
        script = step("plan", "Resolve the consumer list")["run"]
        # Only the targeted branch: stop before the engine discovery and the
        # Core-first split, which need a checkout and a token.
        head, found, _ = script.partition("\nelse\n")
        self.assertTrue(found, "the targeted branch ends at a top-level else")
        return run(f"{head}\nfi\ncat consumers.json\n",
                   {"TARGET": target, "GITHUB_REPOSITORY_OWNER": "Quantum-L9"})  # fmt: skip

    def test_a_name_becomes_an_organization_repository(self) -> None:
        for target in ("l9-state", "Quantum-L9/l9-state", "quantum-l9/l9-state"):
            with self.subTest(target=target):
                done = self.resolve(target)
                self.assertEqual(0, done.returncode, done.stderr)
                self.assertEqual('["Quantum-L9/l9-state"]', done.stdout.strip())

    def test_a_foreign_or_malformed_target_is_refused(self) -> None:
        for target in ("attacker/l9-state", "Quantum-L9/a b", "../x"):
            with self.subTest(target=target):
                self.assertNotEqual(0, self.resolve(target).returncode)


if __name__ == "__main__":
    unittest.main()

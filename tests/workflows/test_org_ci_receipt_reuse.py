"""RECEIPT-REUSE wiring in org-ci.yml (AGENTS.md §76, docs/receipt-reuse.md).

The reuse step decides before any consumer code runs; it alone holds the job
token; verification and the steps that only serve it skip only on its proof;
the enforce step accepts a skipped verification only with a named source run;
and the receipt step writes the reuse key beside the receipt.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
REUSED = "steps.receipt_reuse.outputs.reused != 'true'"


def _steps() -> list[dict]:
    workflow = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
    return workflow["jobs"]["analyze"]["steps"]


def _index(steps: list[dict], key: str, value: str) -> int:
    return next(i for i, step in enumerate(steps) if step.get(key) == value)


class ReuseWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.steps = _steps()
        self.reuse_at = _index(self.steps, "id", "receipt_reuse")
        self.reuse = self.steps[self.reuse_at]

    def test_the_decision_precedes_every_consumer_step(self) -> None:
        for step_id in (
            "verification_python",
            "verification_venv",
            "apt_archive_cache_dir",
            "apt_archive_cache",
            "repository_verify",
        ):
            with self.subTest(step=step_id):
                self.assertLess(self.reuse_at, _index(self.steps, "id", step_id))

    def test_only_a_pull_request_or_merge_group_of_this_workflow_decides(self) -> None:
        condition = str(self.reuse["if"])
        self.assertIn("steps.pr_class.outputs.lean != 'true'", condition)
        self.assertIn("inputs.event == ''", condition)
        self.assertIn("github.event_name == 'pull_request'", condition)
        self.assertIn("github.event_name == 'merge_group'", condition)

    def test_a_push_decides_only_through_the_push_caller(self) -> None:
        """RECEIPT-REUSE push (AGENTS.md §78): only Core's push caller's call
        (inputs.event push) of a native push reaches the decision; the tool
        refuses any other push itself."""

        condition = " ".join(str(self.reuse["if"]).split())
        self.assertIn(
            "|| steps.pr_class.outputs.lean != 'true' && inputs.event == 'push'"
            " && github.event_name == 'push'",
            condition,
        )
        self.assertEqual(
            "${{ inputs.event || '' }}", self.reuse["env"]["REUSE_INPUT_EVENT"]
        )
        caller = yaml.safe_load(
            (
                ROOT / ".github" / "workflows" / "org-ci-default-branch-push.yml"
            ).read_text(encoding="utf-8")
        )["jobs"]["call"]
        self.assertEqual("push", caller["with"]["event"])
        self.assertEqual("read", caller["permissions"]["actions"])

    def test_a_merge_group_is_decided_by_the_tool_alone(self) -> None:
        # AGENTS.md §99: the workflow never decides for a merge group. The tool
        # proves the source (tests/tools/test_receipt_reuse.py MergeGroupTests),
        # and verification is gated on its `reused` output alone.
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            import receipt_reuse
        finally:
            sys.path.pop(0)
        self.assertEqual(
            frozenset({"pull_request", "push", "merge_group"}),
            receipt_reuse.REUSE_EVENTS,
        )
        verify = next(s for s in self.steps if s.get("id") == "repository_verify")
        self.assertIn("steps.receipt_reuse.outputs.reused != 'true'", str(verify["if"]))
        self.assertNotIn("merge_group", str(verify["if"]))

    def test_the_token_is_the_reuse_steps_alone(self) -> None:
        self.assertEqual("${{ github.token }}", self.reuse["env"]["GH_TOKEN"])
        for step in self.steps:
            if step is self.reuse:
                continue
            with self.subTest(step=step.get("name") or step.get("id")):
                self.assertNotIn("GH_TOKEN", step.get("env") or {})

    def test_the_tool_is_cores_at_the_workflow_revision_and_never_fails_the_job(
        self,
    ) -> None:
        run = self.reuse["run"]
        self.assertEqual("${{ github.workflow_sha }}", self.reuse["env"]["CORE_SHA"])
        self.assertIn('fetch -q --depth=1 origin "${CORE_SHA}"', run)
        self.assertIn('"${core}/tools/receipt_reuse.py" locate', run)
        self.assertIn('no_reuse "the reuse tool did not finish"', run)
        self.assertNotIn("continue-on-error", self.reuse)

    def test_the_delta_base_is_fetched_without_a_token_in_the_url(self) -> None:
        """R2: the delta revision is fetched into the workspace; the token
        travels in a masked header, never a URL or a remote, and a failed
        fetch is a notice, never a failed job."""

        run = self.reuse["run"]
        locate = run.index('"${core}/tools/receipt_reuse.py" locate')
        fetch = run.index('git -C "${GITHUB_WORKSPACE}"')
        self.assertLess(locate, fetch)
        self.assertIn('"${RUNNER_TEMP}/l9-receipt-reuse.json"', run)
        self.assertIn('"https://github.com/${GITHUB_REPOSITORY}.git" "${prev}"', run)
        self.assertIn('echo "::add-mask::${auth}"', run)
        self.assertIn('GIT_CONFIG_VALUE_0="AUTHORIZATION: basic ${auth}"', run)
        self.assertNotIn("x-access-token:${GH_TOKEN}@", run)
        self.assertNotIn("remote add origin https://x-access-token", run)
        self.assertIn("::notice::Receipt reuse: delta base", run)
        # Only a full lowercase revision is fetched.
        self.assertIn('[ "${#prev}" -eq 40 ] || prev=""', run)

    def test_verification_and_its_setup_skip_only_on_the_proof(self) -> None:
        for step_id in (
            "verification_python",
            "verification_venv",
            "apt_archive_cache_dir",
            "apt_archive_cache",
            "repository_verify",
        ):
            with self.subTest(step=step_id):
                step = self.steps[_index(self.steps, "id", step_id)]
                self.assertTrue(str(step["if"]).endswith(" && " + REUSED))

    def test_the_receipt_step_writes_the_key_beside_the_receipt(self) -> None:
        receipt = self.steps[_index(self.steps, "id", "receipt")]
        run = receipt["run"]
        write = run.index('tools/analyze_receipt.py" write')
        key = run.index('tools/receipt_reuse.py" key')
        self.assertLess(write, key)
        self.assertIn("::warning title=Receipt reuse key::", run)


class CanaryTests(unittest.TestCase):
    def test_a_canary_leg_never_reuses(self) -> None:
        """A leg verifies a consumer's main head inside a Core pull_request run:
        its reuse step's condition names an event that never happens, and the
        canary (which declares no inputs) carries no `inputs.event` read."""
        canary = ROOT / ".github" / "workflows" / "promotion-canary.yml"
        text = canary.read_text(encoding="utf-8")
        self.assertIn("&& github.event_name == 'canary-does-not-reuse'", text)
        self.assertNotIn("inputs.event == ''", text)
        # F-683-5: the §78 push branch of the condition is neutralised too. A
        # canary that kept it would let a leg reuse on a push.
        self.assertNotIn("inputs.event == 'push'", text)


class EnforceTests(unittest.TestCase):
    """The enforce step's script, run for real with a stubbed environment."""

    def setUp(self) -> None:
        steps = _steps()
        self.step = steps[_index(steps, "name", "Enforce repository verification")]
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def run_enforce(self, **env: str) -> subprocess.CompletedProcess[str]:
        base = {
            "PATH": "/usr/bin:/bin",
            "RUNNER_TEMP": str(self.tmp),
            "GITHUB_STEP_SUMMARY": str(self.tmp / "summary"),
            "REPOSITORY_VERIFY_STATUS": "",
            "REPOSITORY_VERIFY_MODE": "",
            "REPOSITORY_VERIFY_FAILURE": "",
            "REPOSITORY_VERIFY_OUTCOME": "skipped",
            "PR_CLASS": "code",
            "PR_CLASS_LEAN": "false",
            "RECEIPT_REUSED": "",
            "RECEIPT_REUSE_SOURCE": "",
            "RECEIPT_REUSE_DIGEST": "",
        }
        base.update(env)
        return subprocess.run(
            ["bash", "-c", self.step["run"]],
            env=base,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_a_proven_reuse_passes_and_names_its_source(self) -> None:
        completed = self.run_enforce(
            RECEIPT_REUSED="true", RECEIPT_REUSE_SOURCE="8000",
            RECEIPT_REUSE_DIGEST="a" * 64,
        )  # fmt: skip
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
        self.assertIn("reused (run 8000", completed.stdout)
        self.assertIn("8000", (self.tmp / "summary").read_text(encoding="utf-8"))

    def test_it_says_what_the_source_proved_and_no_more(self) -> None:
        deferred = "verified this exact tree without its tests, which the nightly runs"
        for statement, said in (
            ("passed this exact tree", "passed this exact tree"),
            (deferred, deferred),
            ("", "verified this exact tree"),
        ):
            with self.subTest(statement=statement):
                completed = self.run_enforce(
                    RECEIPT_REUSED="true", RECEIPT_REUSE_SOURCE="8000",
                    RECEIPT_REUSE_DIGEST="a" * 64, RECEIPT_REUSE_STATEMENT=statement,
                )  # fmt: skip
                line = f"(run 8000 {said}; receipt sha256:{'a' * 64})"
                self.assertIn(line, completed.stdout)
                summary = (self.tmp / "summary").read_text(encoding="utf-8")
                self.assertIn(f"run 8000, which {said} (receipt", summary)

    def test_a_skip_without_a_named_source_fails(self) -> None:
        completed = self.run_enforce(RECEIPT_REUSED="true")
        self.assertNotEqual(0, completed.returncode)

    def test_a_skip_without_reuse_fails(self) -> None:
        completed = self.run_enforce(RECEIPT_REUSE_SOURCE="8000")
        self.assertNotEqual(0, completed.returncode)

    def test_a_verification_that_ran_is_judged_as_before(self) -> None:
        completed = self.run_enforce(
            RECEIPT_REUSED="true", RECEIPT_REUSE_SOURCE="8000",
            REPOSITORY_VERIFY_OUTCOME="failure", REPOSITORY_VERIFY_STATUS="fail",
            REPOSITORY_VERIFY_MODE="required",
        )  # fmt: skip
        self.assertNotEqual(0, completed.returncode)


if __name__ == "__main__":
    unittest.main()

"""CI-TEST-SCOPE: a test phase Core scopes through PR-TEST-SCOPE is bounded.

Kept apart from ``test_pr_expense_guard.py``, whose auditor-contributed
classes are not edited here; this module reuses its fixtures by import.
Lane spec: ``docs/campaigns/cg-drain-12-16/lanes/CI-TEST-SCOPE.md``.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from tests.workflows.test_pr_expense_guard import (
    _consumer,
    _github_shape,
    _repo_mk,
    _whole_pytest,
    bounded_test,
    guard,
    judge,
    workflow,
    write,
)


class CoreScopedPhaseTests(unittest.TestCase):
    """On a ``pull_request`` of a repository Core's policy has ``on`` (an
    ``l9.repo-execution/v2`` contract), ``run-repository-verification`` runs the
    required phase's pytest on the affected test files only, so a whole-tree
    pytest selection there is Core's candidate set: ``BOUNDED_FAST``. The same
    selection anywhere Core does not scope it (``shadow``, ``off``, a merge
    group, a push, a consumer's own workflow) is still refused.
    """

    REPOSITORY = "Quantum-L9/Consumer"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.policy = self.temp / "pr-test-scope.json"
        patcher = unittest.mock.patch.object(guard, "SCOPE_POLICY", self.policy)
        patcher.start()
        self.addCleanup(patcher.stop)
        env = unittest.mock.patch.dict(
            os.environ, {"GITHUB_REPOSITORY": self.REPOSITORY}
        )
        env.start()
        self.addCleanup(env.stop)
        self.count = 0

    def set_policy(self, **fields: object) -> None:
        data: dict[str, object] = {
            "schema": "l9.pr-test-scope/v1",
            "kill_switch": False,
            "repositories": {self.REPOSITORY: {"mode": "on"}},
        }
        data.update(fields)
        self.policy.write_text(json.dumps(data), encoding="utf-8")

    def repo(
        self, fast: str = "python -m pytest tests", facade: str = "make-v2"
    ) -> Path:
        self.count += 1
        root = self.temp / f"repo-{self.count}"
        root.mkdir()
        _consumer(root, _repo_mk("python -m pytest", fast=fast), facade=facade)
        bounded_test(root)
        return root

    def test_a_scoped_whole_tree_phase_is_bounded_on_a_pull_request(self) -> None:
        self.set_policy()
        for fast in ("python -m pytest tests", "python -m pytest", "pytest -n auto ."):
            with self.subTest(fast=fast):
                decision = judge(self.repo(fast))
                self.assertEqual("BOUNDED_FAST", decision.status, decision)
                self.assertEqual(0, decision.exit_code)
                self.assertTrue(
                    any(guard._CORE_SCOPED in line for line in decision.findings),
                    decision.findings,
                )

    def test_make_v1_on_a_v2_contract_is_scoped_too(self) -> None:
        self.set_policy()
        root = self.temp / "v1"
        root.mkdir()
        _whole_pytest(root)
        self.assertEqual("BOUNDED_FAST", judge(root).status)

    def test_a_default_on_repository_is_scoped(self) -> None:
        self.set_policy(default_mode="on", repositories={})
        self.assertEqual("BOUNDED_FAST", judge(self.repo()).status)

    def test_the_same_phase_unscoped_is_still_refused(self) -> None:
        for fields in (
            {"repositories": {self.REPOSITORY: {"mode": "shadow"}}},
            {"repositories": {self.REPOSITORY: {"mode": "off"}}},
            {"repositories": {}},
            {"kill_switch": True},
            {"default_mode": "on", "repositories": {self.REPOSITORY: {"mode": "off"}}},
        ):
            with self.subTest(fields=fields):
                self.set_policy(**fields)
                decision = judge(self.repo())
                self.assertEqual("REPO_TEST_FULL", decision.status, decision)
                self.assertEqual(1, decision.exit_code)

    def test_merge_group_and_push_are_not_scoped(self) -> None:
        self.set_policy()
        for event in ("merge_group", "merge", "push"):
            with self.subTest(event=event):
                self.assertEqual(
                    "REPO_TEST_FULL", judge(self.repo(), event=event).status
                )

    def test_an_unreadable_policy_or_a_v1_contract_is_not_scoped(self) -> None:
        self.policy.write_text("{", encoding="utf-8")
        self.assertEqual("REPO_TEST_FULL", judge(self.repo()).status)
        self.set_policy()
        root = self.repo()
        write(root, ".l9/repo-workflow.json", json.dumps({"schema": "x/v1"}))
        self.assertFalse(guard.core_scopes_phase(root, "pull_request"))

    def test_a_consumer_workflow_running_the_whole_suite_is_still_refused(
        self,
    ) -> None:
        self.set_policy()
        root = self.repo()
        write(
            root,
            ".github/workflows/ci.yml",
            workflow(
                "  test:\n    runs-on: ubuntu-latest\n    steps:\n"
                "      - run: python -m pytest tests\n"
            ),
        )
        decision = judge(root)
        self.assertEqual("FULL_PYTEST", decision.status, decision)
        self.assertEqual(1, decision.exit_code)

    def test_non_pytest_whole_suites_keep_their_verdict(self) -> None:
        self.set_policy()
        for fast in ("python -m unittest discover tests", "python -m unittest"):
            with self.subTest(fast=fast):
                decision = judge(self.repo(fast))
                self.assertEqual(1, decision.exit_code, decision)
                self.assertFalse(
                    any(guard._CORE_SCOPED in line for line in decision.findings)
                )
        node_root = self.temp / "node"
        node_root.mkdir()
        _github_shape(node_root)
        self.assertNotIn(judge(node_root).status, {"BOUNDED_FAST", "BUDGETED_FULL"})

    def test_a_literal_bounded_phase_stays_bounded(self) -> None:
        self.set_policy()
        decision = judge(self.repo("python -m pytest tests/unit"))
        self.assertEqual("BOUNDED_FAST", decision.status)

    def test_scope_mode_reads_default_mode_like_the_runner(self) -> None:
        self.set_policy(default_mode="on", repositories={})
        self.assertEqual("on", guard.scope_mode("Quantum-L9/Other"))
        self.assertEqual("off", guard.scope_mode(""))
        for bad in ("maybe", True):
            self.set_policy(default_mode=bad)
            self.assertIsNone(guard.scope_mode(self.REPOSITORY))
        self.set_policy(extra=1)
        self.assertIsNone(guard.scope_mode(self.REPOSITORY))


if __name__ == "__main__":
    unittest.main()

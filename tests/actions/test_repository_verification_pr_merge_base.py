"""PR-TEST-SCOPE pull-request base (L26-TEST-SELECT D1).

On a ``pull_request`` the workspace is GitHub's merge commit of the pull
request's head into the base branch tip as it stood when the merge was built.
The payload's ``pull_request.base.sha`` can be behind that tip: Cursor-Governance
#1926 (run 48687313498, job 149653501440) diffed from a base 22 commits behind
its merge commit's first parent, picked up #1913's files, and ran the whole
suite for a change of two documentation files.

The scope diffs from the merge commit's first parent when HEAD has exactly two
parents and the second is the payload's head. Anything else keeps the payload
base, whose diff is a superset, so the fallback never selects less.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("l9_verify_pr_merge_base", RUNNER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _load_runner()


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class MergeCommitBaseTests(unittest.TestCase):
    """A real repository shaped like the #1926 checkout.

    ``stale`` is the payload base; main then advances with a change that a
    test imports; the pull request changes one documentation file; HEAD is
    the merge of the pull request's head into main's tip.
    """

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.directory.name)
        root = self.temp / "consumer"
        (root / "tests").mkdir(parents=True)
        (root / "docs").mkdir()
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "t@example.invalid")
        git(root, "config", "user.name", "t")
        (root / "mod.py").write_text("X = 1\n", encoding="utf-8")
        (root / "tests" / "test_mod.py").write_text(
            "import mod\n\ndef test_x():\n    assert mod.X\n", encoding="utf-8"
        )
        (root / "tests" / "test_free.py").write_text(
            "def test_y():\n    assert True\n", encoding="utf-8"
        )
        (root / "other.py").write_text("Y = 1\n", encoding="utf-8")
        (root / "tests" / "test_other.py").write_text(
            "import other\n\ndef test_z():\n    assert other.Y\n", encoding="utf-8"
        )
        (root / "docs" / "notes.md").write_text("one\n", encoding="utf-8")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "base")
        self.stale = git(root, "rev-parse", "HEAD")
        git(root, "switch", "-q", "-c", "feature")
        (root / "docs" / "notes.md").write_text("two\n", encoding="utf-8")
        git(root, "commit", "-q", "-am", "docs only")
        self.head = git(root, "rev-parse", "HEAD")
        git(root, "switch", "-q", "main")
        # Another pull request merged after this one's payload base.
        (root / "mod.py").write_text("X = 2\n", encoding="utf-8")
        git(root, "commit", "-q", "-am", "main moved")
        self.tip = git(root, "rev-parse", "HEAD")
        git(root, "switch", "-q", "--detach", self.tip)
        git(root, "merge", "-q", "--no-ff", "--no-edit", self.head)
        self.root = root
        self.event = self.temp / "event.json"
        self.write_event(self.stale, self.head)
        self.environ = {"GITHUB_EVENT_PATH": str(self.event)}

    def tearDown(self) -> None:
        self.directory.cleanup()

    def write_event(self, base: object, head: object) -> None:
        request: dict[str, object] = {"base": {"sha": base}}
        if head is not None:
            request["head"] = {"sha": head}
        self.event.write_text(json.dumps({"pull_request": request}), encoding="utf-8")

    def decide(self, base: str) -> dict[str, object]:
        with unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.temp)}):
            return runner.compute_test_scope(self.root, base)

    def test_the_stale_payload_base_reproduces_the_mismatch(self) -> None:
        # D1 as observed: the payload base pulls main's own change into the diff.
        decision = self.decide(self.stale)
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_mod.py"], decision["selected"])

    def test_a_pull_request_diffs_from_its_merge_commits_first_parent(self) -> None:
        base = runner.scope_base("pull_request", self.environ, self.root)
        self.assertEqual(self.tip, base)
        decision = self.decide(base)
        self.assertEqual("none", decision["mode"], decision["reason"])
        self.assertEqual(1, decision["changed"])

    def test_the_first_parent_keeps_every_change_of_the_pull_request(self) -> None:
        # The pull request itself changes a module: the narrower base still
        # reaches the test that imports it, so detection is not reduced, and
        # main's own change (mod.py) is no longer attributed to it.
        git(self.root, "switch", "-q", "feature")
        (self.root / "other.py").write_text("Y = 2\n", encoding="utf-8")
        git(self.root, "commit", "-q", "-am", "pull request changes other")
        head = git(self.root, "rev-parse", "HEAD")
        git(self.root, "switch", "-q", "--detach", self.tip)
        git(self.root, "merge", "-q", "--no-ff", "--no-edit", head)
        self.write_event(self.stale, head)
        base = runner.scope_base("pull_request", self.environ, self.root)
        self.assertEqual(self.tip, base)
        decision = self.decide(base)
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_other.py"], decision["selected"])
        stale = self.decide(self.stale)
        self.assertEqual(
            ["tests/test_mod.py", "tests/test_other.py"], stale["selected"]
        )

    def test_a_second_parent_other_than_the_payload_head_keeps_the_payload_base(
        self,
    ) -> None:
        self.write_event(self.stale, "e" * 40)
        self.assertEqual(
            self.stale, runner.scope_base("pull_request", self.environ, self.root)
        )

    def test_a_payload_without_a_head_keeps_the_payload_base(self) -> None:
        self.write_event(self.stale, None)
        self.assertEqual(
            self.stale, runner.scope_base("pull_request", self.environ, self.root)
        )

    def test_a_head_that_is_not_a_merge_keeps_the_payload_base(self) -> None:
        git(self.root, "switch", "-q", "--detach", self.head)
        self.assertEqual(
            self.stale, runner.scope_base("pull_request", self.environ, self.root)
        )

    def test_a_workspace_that_is_not_a_repository_keeps_the_payload_base(
        self,
    ) -> None:
        empty = self.temp / "empty"
        empty.mkdir()
        self.assertEqual(
            self.stale, runner.scope_base("pull_request", self.environ, empty)
        )

    def test_a_payload_without_a_base_is_still_the_full_phase(self) -> None:
        # The merge commit never substitutes for a missing payload base.
        self.write_event(None, self.head)
        with self.assertRaises(runner.ScopeUnavailable):
            runner.scope_base("pull_request", self.environ, self.root)

    def test_a_merge_group_still_reads_only_its_group_base(self) -> None:
        group_base = "c" * 40
        self.event.write_text(
            json.dumps({"merge_group": {"base_sha": group_base}}), encoding="utf-8"
        )
        self.assertEqual(
            group_base, runner.scope_base("merge_group", self.environ, self.root)
        )

    def test_plan_test_scope_passes_the_merge_commit_base_to_the_tool(self) -> None:
        calls: list[list[str]] = []

        def fake_tool(argv, **_kwargs):
            calls.append(list(argv))
            decision = {"mode": "none", "reason": "0", "selected": [], "total": 2}
            return subprocess.CompletedProcess(argv, 0, json.dumps(decision), "")

        policy = self.temp / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": False,
                    "repositories": {"Quantum-L9/Consumer": {"mode": "on"}},
                }
            ),
            encoding="utf-8",
        )
        summary = self.temp / "summary.md"
        summary.write_text("", encoding="utf-8")
        environ = {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_EVENT_PATH": str(self.event),
            "GITHUB_STEP_SUMMARY": str(summary),
            "RUNNER_TEMP": str(self.temp),
        }
        with (
            unittest.mock.patch.dict(os.environ, environ),
            unittest.mock.patch.object(runner, "TEST_SCOPE_POLICY", policy),
            unittest.mock.patch.object(runner, "_run_scope_tool", fake_tool),
        ):
            action, _ = runner.plan_test_scope(
                self.root, "Quantum-L9/Consumer", dict(environ)
            )
        self.assertEqual("none", action)
        argv = calls[0]
        self.assertEqual(self.tip, argv[argv.index("--base") + 1])


if __name__ == "__main__":
    unittest.main()

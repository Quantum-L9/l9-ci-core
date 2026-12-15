"""P0 C.1 G1: a change that deletes its base's contract fails.

Migration mode admits a repository that declares no ``.l9/repo-workflow.json``
(``not_applicable``). It must never admit a pull request or merge group that
deletes the contract its base declared: that would turn a required check green
by removing what it verifies. Every case builds a real git repository and runs
``run-repository-verification``'s ``main`` against it.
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
REGISTRY_FIXTURE = (
    ROOT / "tests" / "fixtures" / "repository-registry" / "repository_registry.yaml"
)
CONTRACT = ".l9/repo-workflow.json"
MISSING = "0" * 39 + "1"


def _load_runner():
    spec = importlib.util.spec_from_file_location("l9_verify_removed", RUNNER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.fetch_registry = REGISTRY_FIXTURE.read_text
    return module


runner = _load_runner()


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class ContractRemovedTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "consumer"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "config", "user.name", "test")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def commit(self, files: dict[str, str | None], message: str) -> str:
        for name, text in files.items():
            path = self.root / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "--allow-empty", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def verify(self, event: str, payload: dict[str, object], **extra: str):
        event_path = Path(self._tmp.name) / "event.json"
        event_path.write_text(json.dumps(payload), encoding="utf-8")
        with tempfile.NamedTemporaryFile() as output:
            env = {
                "L9_REPOSITORY_WORKSPACE": str(self.root),
                "GITHUB_OUTPUT": output.name,
                "L9_REPOSITORY_IDENTITY": "Quantum-L9/example-consumer",
                "GITHUB_EVENT_NAME": event,
                "GITHUB_EVENT_PATH": str(event_path),
                "L9_VERIFICATION_EVENT": "",
                **extra,
            }
            with unittest.mock.patch.dict(os.environ, env, clear=False):
                self.assertEqual(0, runner.main())
            outputs = dict(
                line.split("=", 1)
                for line in Path(output.name).read_text(encoding="utf-8").splitlines()
            )
        return outputs["status"], outputs["failure-kind"]

    def pull_request(self, base: str) -> dict[str, object]:
        return {"pull_request": {"base": {"sha": base}, "head": {"sha": ""}}}

    def test_a_pull_request_deleting_the_base_contract_fails(self) -> None:
        # Known bad: before G1 this was `not_applicable` and Analyze passed.
        base = self.commit({CONTRACT: '{"schema_version": 1}\n', "x.py": ""}, "base")
        self.commit({CONTRACT: None}, "delete the contract")
        self.assertEqual(
            ("fail", "contract"), self.verify("pull_request", self.pull_request(base))
        )

    def test_a_merge_group_deleting_the_base_contract_fails(self) -> None:
        base = self.commit({CONTRACT: '{"schema_version": 1}\n', "x.py": ""}, "base")
        self.commit({CONTRACT: None}, "delete the contract")
        payload = {"merge_group": {"base_sha": base}}
        self.assertEqual(("fail", "contract"), self.verify("merge_group", payload))

    def test_a_repository_that_never_declared_a_contract_stays_not_applicable(
        self,
    ) -> None:
        # Known good: migration mode still admits a repository with no contract.
        base = self.commit({"x.py": "print(1)\n"}, "base")
        self.commit({"y.py": "print(2)\n"}, "change")
        for event, payload in (
            ("pull_request", self.pull_request(base)),
            ("merge_group", {"merge_group": {"base_sha": base}}),
        ):
            with self.subTest(event=event):
                self.assertEqual(
                    ("not_applicable", "none"), self.verify(event, payload)
                )

    def test_an_unreadable_base_fails_closed(self) -> None:
        self.commit({"x.py": "print(1)\n"}, "base")
        self.assertEqual(
            ("fail", "infrastructure"),
            self.verify("pull_request", self.pull_request(MISSING)),
        )
        self.assertEqual(
            ("fail", "infrastructure"),
            self.verify("pull_request", {"pull_request": {}}),
        )

    def test_a_branch_head_verification_is_not_judged_as_a_change(self) -> None:
        # The nightly and the canary state a push or schedule event for a
        # branch head; whatever the runner's own event, nothing is removed.
        base = self.commit({CONTRACT: '{"schema_version": 1}\n', "x.py": ""}, "base")
        self.commit({CONTRACT: None}, "delete the contract")
        self.assertEqual(
            ("not_applicable", "none"),
            self.verify("push", {"before": base}),
        )
        self.assertFalse(
            runner.contract_removed(
                self.root,
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    "L9_VERIFICATION_EVENT": "push",
                },
            )
        )


if __name__ == "__main__":
    unittest.main()

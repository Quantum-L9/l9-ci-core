"""PR-TEST-SCOPE wiring in repository verification (``run.py``).

On a ``pull_request`` only, for a repository Core's ``.l9/pr-test-scope.json``
has ``on``, the final test phase runs with ``PYTEST_ADDOPTS`` naming the scope
tool's argsfile, or is skipped when no test is affected. ``shadow`` reports
and changes nothing; ``off``, an unlisted repository, every other event and
every error run the phase exactly as before.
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
POLICY = ROOT / ".l9" / "pr-test-scope.json"
REPOSITORY = "Quantum-L9/Consumer"
BASE = "b" * 40


def _load_runner():
    spec = importlib.util.spec_from_file_location("l9_verify_test_scope", RUNNER)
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


class ScopeWiringCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.directory.name)
        self.workspace = self.temp / "consumer"
        self.workspace.mkdir()
        self.summary = self.temp / "summary.md"
        self.summary.write_text("", encoding="utf-8")
        self.event = self.temp / "event.json"
        self.event.write_text(
            json.dumps({"pull_request": {"base": {"sha": BASE}}}), encoding="utf-8"
        )
        self.argsfile = self.temp / "scope.args"
        self.argsfile.write_text("--deselect=tests/test_x.py\n", encoding="utf-8")
        self.policy = self.temp / "pr-test-scope.json"
        self.set_policy("on")
        self.calls: list[tuple[str, str | None]] = []
        self.tool_calls: list[list[str]] = []
        self.decision: dict[str, object] = self.scoped()
        self.failures: list[Exception] = []
        environ = {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_EVENT_PATH": str(self.event),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "L9_REPOSITORY_IDENTITY": REPOSITORY,
            "RUNNER_TEMP": str(self.temp),
            "PYTEST_ADDOPTS": "-x",
        }
        for patcher in (
            unittest.mock.patch.dict(os.environ, environ),
            unittest.mock.patch.object(runner, "TEST_SCOPE_POLICY", self.policy),
            unittest.mock.patch.object(runner, "run_phase", self.fake_phase),
            unittest.mock.patch.object(runner, "_run_scope_tool", self.fake_tool),
            unittest.mock.patch.object(runner, "materialize_inherited", lambda _: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def set_policy(
        self, mode: str | None, *, kill: bool = False, name: str = REPOSITORY
    ) -> None:
        repositories = {} if mode is None else {name: {"mode": mode}}
        self.policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": kill,
                    "repositories": repositories,
                }
            ),
            encoding="utf-8",
        )

    def scoped(self) -> dict[str, object]:
        return {
            "mode": "scoped",
            "reason": "1 changed path(s) reach 1 test file(s)",
            "selected": ["tests/test_y.py"],
            "ignored": ["tests/test_x.py"],
            "total": 2,
            "changed": 1,
            "no_cov": True,
            "argsfile": str(self.argsfile),
        }

    def fake_phase(self, phase, argv, workspace, budget=None) -> None:
        self.calls.append((phase, os.environ.get("PYTEST_ADDOPTS")))
        if self.failures and phase == argv[-1] and phase.startswith("test"):
            raise self.failures.pop(0)

    def fake_tool(self, argv, **_kwargs):
        self.tool_calls.append(list(argv))
        if isinstance(self.decision, Exception):
            raise self.decision
        return subprocess.CompletedProcess(argv, 0, json.dumps(self.decision), "")

    def run_v2(self, facade: str = "make-v2") -> None:
        runner.run_v2(self.workspace, facade)

    def summary_text(self) -> str:
        return self.summary.read_text(encoding="utf-8")


class ScopeAppliedTests(ScopeWiringCase):
    def test_on_scopes_only_the_test_phase(self) -> None:
        self.run_v2()
        self.assertEqual(
            [
                ("setup", "-x"),
                ("validate", "-x"),
                ("check", "-x"),
                ("test-fast", f"-x @{self.argsfile}"),
            ],
            self.calls,
        )
        self.assertEqual("-x", os.environ["PYTEST_ADDOPTS"])
        self.assertIn("run 1 of 2 test file(s)", self.summary_text())
        self.assertIn("coverage off", self.summary_text())
        self.assertIn(BASE, self.tool_calls[0])
        self.assertEqual(
            "HEAD", self.tool_calls[0][self.tool_calls[0].index("--head") + 1]
        )

    def test_make_v1_scopes_its_test_phase(self) -> None:
        self.run_v2("make-v1")
        self.assertEqual(("test", f"-x @{self.argsfile}"), self.calls[-1])

    def test_unset_addopts_is_the_argsfile_alone_and_stays_unset(self) -> None:
        del os.environ["PYTEST_ADDOPTS"]
        self.run_v2()
        self.assertEqual(("test-fast", f"@{self.argsfile}"), self.calls[-1])
        self.assertNotIn("PYTEST_ADDOPTS", os.environ)

    def test_no_affected_test_skips_the_phase_and_says_so(self) -> None:
        self.decision = dict(self.scoped(), mode="none", selected=[], argsfile="")
        self.run_v2()
        self.assertEqual(["setup", "validate", "check"], [c[0] for c in self.calls])
        self.assertIn("scope: no affected tests", self.summary_text())

    def test_scope_misfire_reruns_the_phase_unscoped(self) -> None:
        self.failures = [
            runner.PhaseError(
                "test-fast", ["make", "test-fast"], 2, ["3 deselected in 0.10s\n"]
            )
        ]
        self.run_v2()
        self.assertEqual(
            [("test-fast", f"-x @{self.argsfile}"), ("test-fast", "-x")],
            self.calls[-2:],
        )
        self.assertIn("running the full test phase", self.summary_text())

    def test_a_real_failure_of_a_scoped_phase_is_the_phase_failure(self) -> None:
        self.failures = [
            runner.PhaseError(
                "test-fast", ["make", "test-fast"], 2, ["1 failed, 1 passed\n"]
            )
        ]
        with self.assertRaises(runner.PhaseError):
            self.run_v2()
        self.assertEqual(1, sum(1 for phase, _ in self.calls if phase == "test-fast"))
        self.assertEqual("-x", os.environ["PYTEST_ADDOPTS"])

    def test_a_budget_overrun_is_never_retried(self) -> None:
        error = runner.PhaseBudgetExceeded(
            "test-fast", ["make", "test-fast"], 10, 11.0, ["no tests ran\n"]
        )
        self.assertFalse(runner.scope_misfired(error))


class ScopeNotAppliedTests(ScopeWiringCase):
    def assert_unchanged(self) -> None:
        self.assertEqual(
            [
                ("setup", "-x"),
                ("validate", "-x"),
                ("check", "-x"),
                (self.calls[-1][0], "-x"),
            ],
            self.calls,
        )

    def test_shadow_reports_and_changes_nothing(self) -> None:
        self.set_policy("shadow")
        self.run_v2()
        self.assert_unchanged()
        self.assertIn(
            "(shadow, nothing changed): would run 1 of 2", self.summary_text()
        )

    def test_shadow_none_still_runs_the_phase(self) -> None:
        self.set_policy("shadow")
        self.decision = dict(self.scoped(), mode="none", argsfile="")
        self.run_v2()
        self.assert_unchanged()
        self.assertIn("would skip the test phase", self.summary_text())

    def test_off_unlisted_and_kill_switch_never_run_the_tool(self) -> None:
        for kwargs in (
            {"mode": "off"},
            {"mode": None},
            {"mode": "on", "name": "Quantum-L9/Other"},
            {"mode": "on", "kill": True},
        ):
            with self.subTest(**kwargs):
                self.calls.clear()
                self.set_policy(**kwargs)
                self.run_v2()
                self.assert_unchanged()
                self.assertEqual([], self.tool_calls)
                self.assertEqual("", self.summary_text())

    def test_other_events_are_never_scoped(self) -> None:
        for event in ("merge_group", "push", "schedule", "workflow_dispatch"):
            with self.subTest(event=event):
                self.calls.clear()
                os.environ["GITHUB_EVENT_NAME"] = event
                self.run_v2()
                self.assert_unchanged()
                self.assertEqual([], self.tool_calls)

    def test_a_canary_push_context_is_never_scoped(self) -> None:
        git(self.workspace, "init", "-q", "-b", "main")
        git(self.workspace, "config", "user.email", "t@example.invalid")
        git(self.workspace, "config", "user.name", "t")
        git(self.workspace, "commit", "-q", "--allow-empty", "-m", "c")
        environ = dict(os.environ)
        environ["L9_VERIFICATION_EVENT"] = "push"
        environ["L9_VERIFICATION_REF"] = "refs/heads/main"
        runner.apply_event_context(self.workspace, REPOSITORY, environ)
        os.environ.update(environ)
        self.run_v2()
        self.assertEqual([], self.tool_calls)

    def test_every_tool_failure_is_the_full_phase(self) -> None:
        cases: list[object] = [
            OSError("no python"),
            subprocess.TimeoutExpired(["tool"], 180),
            {"mode": "sideways"},
            dict(self.scoped(), argsfile=str(self.temp / "missing.args")),
        ]
        for decision in cases:
            with self.subTest(decision=repr(decision)[:40]):
                self.calls.clear()
                self.decision = decision  # type: ignore[assignment]
                self.run_v2()
                self.assert_unchanged()
        self.assertIn("pr-test-scope: full test phase", self.summary_text())

    def test_a_non_zero_tool_exit_or_garbage_is_the_full_phase(self) -> None:
        for completed in (
            subprocess.CompletedProcess([], 1, "", "Traceback\nBoom\n"),
            subprocess.CompletedProcess([], 0, "not json", ""),
        ):
            with self.subTest(stdout=completed.stdout):
                self.calls.clear()
                with unittest.mock.patch.object(
                    runner, "_run_scope_tool", lambda *_a, c=completed, **_k: c
                ):
                    self.run_v2()
                self.assert_unchanged()

    def test_an_unreadable_payload_or_policy_is_the_full_phase(self) -> None:
        self.event.write_text("{}", encoding="utf-8")
        self.run_v2()
        self.assert_unchanged()
        self.assertIn("no pull request base", self.summary_text())
        self.calls.clear()
        self.policy.write_text("{", encoding="utf-8")
        self.run_v2()
        self.assert_unchanged()


class ShippedPolicyTests(unittest.TestCase):
    def test_shipped_policy_is_valid_and_scopes_only_cursor_governance(self) -> None:
        # 2026-12-03, operator: shadow mode off, Cursor-Governance scoped (on).
        data = json.loads(POLICY.read_text(encoding="utf-8"))
        self.assertFalse(data["kill_switch"])
        self.assertEqual(
            {"Quantum-L9/Cursor-Governance": {"mode": "on"}},
            data["repositories"],
        )
        self.assertEqual(
            "on",
            runner.test_scope_mode("quantum-l9/cursor-governance", POLICY),
        )
        self.assertEqual("off", runner.test_scope_mode("Quantum-L9/Other", POLICY))


class RealToolTests(unittest.TestCase):
    """The shipped tool, through ``compute_test_scope``, on a real repository."""

    def test_compute_runs_the_tool_against_the_workspace_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "consumer"
            (root / "tests").mkdir(parents=True)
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
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", "base")
            base = git(root, "rev-parse", "HEAD")
            (root / "mod.py").write_text("X = 2\n", encoding="utf-8")
            git(root, "commit", "-q", "-am", "change")
            with unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
                decision = runner.compute_test_scope(root, base)
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_mod.py"], decision["selected"])
        self.assertTrue(str(decision["argsfile"]).startswith(tmp))


if __name__ == "__main__":
    unittest.main()

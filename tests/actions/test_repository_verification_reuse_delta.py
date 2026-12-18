"""RECEIPT-REUSE R2 in repository verification (``run.py``, docs/receipt-reuse.md).

When Core's reuse step found an earlier proven pass of this pull request on
another tree (its decision's ``delta``), the final test phase may be scoped to
the change since that tree instead of the change since the base. Both
selections are sound; ``on`` runs the smaller (``none`` wins, then ``scoped``
beats ``full``, then fewer files), ``shadow`` reports it, ``off`` never reads
the decision. Every invalid or unprovable delta keeps today's selection, and a
job that used the delta is marked so it is never a source.
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"
REPOSITORY = "Quantum-L9/Consumer"
BASE = "b" * 40
SOURCE_RUN = 8000
DIGEST = "f" * 64


def _load_runner() -> Any:
    spec = importlib.util.spec_from_file_location("l9_verify_reuse_delta", RUNNER)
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


def scoped(count: int, argsfile: str) -> dict[str, object]:
    return {
        "mode": "scoped",
        "reason": f"{count} file(s)",
        "selected": [f"tests/test_{i}.py" for i in range(count)],
        "total": 50,
        "argsfile": argsfile,
    }


FULL: dict[str, object] = {"mode": "full", "reason": "pyproject.toml changed"}
NONE: dict[str, object] = {"mode": "none", "reason": "no affected test"}


class DeltaCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.workspace = tmp / "ws"
        self.workspace.mkdir()
        git(self.workspace, "init", "-q")
        git(self.workspace, "config", "user.email", "ci@example.invalid")
        git(self.workspace, "config", "user.name", "ci")
        (self.workspace / "a.py").write_text("a = 1\n", encoding="utf-8")
        git(self.workspace, "add", "a.py")
        git(self.workspace, "commit", "-q", "-m", "proven")
        self.prev = git(self.workspace, "rev-parse", "HEAD")
        self.prev_tree = git(self.workspace, "rev-parse", "HEAD^{tree}")
        (self.workspace / "b.py").write_text("b = 1\n", encoding="utf-8")
        git(self.workspace, "add", "b.py")
        git(self.workspace, "commit", "-q", "-m", "main moved")
        self.temp = tmp / "runner"
        self.temp.mkdir()
        self.argsfile = tmp / "args"
        self.argsfile.write_text("tests\n", encoding="utf-8")
        self.environ: dict[str, str] = {
            "GITHUB_EVENT_NAME": "merge_group",
            "RUNNER_TEMP": str(self.temp),
        }
        self.calls: list[tuple[str, bool]] = []

    def write_decision(self, **delta: Any) -> None:
        block: dict[str, Any] = {
            "source_run_id": SOURCE_RUN,
            "source_receipt_sha256": DIGEST,
            "prev_revision": self.prev,
            "prev_tree": self.prev_tree,
        }
        block.update(delta)
        (self.temp / runner.REUSE_DECISION_FILE).write_text(
            json.dumps(
                {
                    "schema": runner.REUSE_DECISION_SCHEMA,
                    "reused": False,
                    "delta": block,
                }
            ),
            encoding="utf-8",
        )

    def plan(
        self,
        current: dict[str, object],
        delta: dict[str, object] | Exception,
        *,
        mode: str = "on",
        delta_base: tuple[dict[str, object] | None, str] | None = None,
    ) -> tuple[tuple[str, str], dict[str, object]]:
        def compute(workspace: Path, base: str, *, tree_diff: bool = False):
            self.calls.append((base, tree_diff))
            if not tree_diff:
                return current
            if isinstance(delta, Exception):
                raise delta
            return delta

        record: dict[str, object] = {}
        with (
            unittest.mock.patch.object(runner, "test_scope_mode", lambda _r: mode),
            unittest.mock.patch.object(runner, "scope_base", lambda *_a: BASE),
            unittest.mock.patch.object(runner, "compute_test_scope", compute),
            unittest.mock.patch.object(runner, "_summary", lambda _m: None),
        ):
            result = runner.plan_test_scope(
                self.workspace, REPOSITORY, self.environ, record, delta_base
            )
        return result, record

    @property
    def marked(self) -> bool:
        return (self.temp / runner.REUSE_DELTA_USED_FILE).is_file()


class DeltaChoiceTests(DeltaCase):
    def test_a_smaller_delta_selection_runs_and_is_recorded(self) -> None:
        self.write_decision()
        big = scoped(9, "/nonexistent")
        small = scoped(2, str(self.argsfile))
        (action, addopts), record = self.plan(big, small)
        self.assertEqual("scoped", action)
        self.assertIn(f"@{self.argsfile}", addopts)
        self.assertEqual((self.prev, True), self.calls[1])
        self.assertEqual("delta_scope", record["rule"])
        self.assertEqual(SOURCE_RUN, record["delta_source_run_id"])
        self.assertEqual(2, record["delta_selected_files"])
        self.assertEqual(2, record["selected_files"])
        self.assertTrue(self.marked)
        marker = json.loads((self.temp / runner.REUSE_DELTA_USED_FILE).read_text())
        self.assertEqual(SOURCE_RUN, marker["source_run_id"])
        self.assertEqual(DIGEST, marker["source_receipt_sha256"])

    def test_a_smaller_current_selection_keeps_todays_rule(self) -> None:
        self.write_decision()
        (action, addopts), record = self.plan(
            scoped(2, str(self.argsfile)), scoped(9, "/nonexistent")
        )
        self.assertEqual("scoped", action)
        self.assertEqual("current_base", record["rule"])
        self.assertEqual(9, record["delta_selected_files"])
        self.assertFalse(self.marked)

    def test_none_beats_scoped_and_scoped_beats_full(self) -> None:
        cases = {
            "delta none over current scoped": (scoped(3, str(self.argsfile)), NONE, "none", "delta_scope"),
            "current none over delta scoped": (NONE, scoped(1, str(self.argsfile)), "none", "current_base"),
            "delta scoped over current full": (FULL, scoped(4, str(self.argsfile)), "scoped", "delta_scope"),
            "current scoped over delta full": (scoped(4, str(self.argsfile)), FULL, "scoped", "current_base"),
            "a tie keeps today's": (scoped(3, str(self.argsfile)), scoped(3, str(self.argsfile)), "scoped", "current_base"),
        }  # fmt: skip
        for what, (current, delta, action, rule) in cases.items():
            with self.subTest(case=what):
                self.write_decision()
                (self.temp / runner.REUSE_DELTA_USED_FILE).unlink(missing_ok=True)
                (got, _), record = self.plan(current, delta)
                self.assertEqual(action, got)
                self.assertEqual(rule, record["rule"])
                self.assertEqual(rule == "delta_scope", self.marked)

    def test_a_delta_scope_error_keeps_todays_selection(self) -> None:
        self.write_decision()
        (action, _), record = self.plan(
            scoped(5, str(self.argsfile)), runner.ScopeUnavailable("boom")
        )
        self.assertEqual("scoped", action)
        self.assertEqual("current_base", record["rule"])
        self.assertIn("delta scope unavailable", str(record["delta_reason"]))
        self.assertFalse(self.marked)

    def test_shadow_reports_the_delta_and_changes_nothing(self) -> None:
        self.write_decision()
        (action, addopts), record = self.plan(
            scoped(9, str(self.argsfile)), NONE, mode="shadow"
        )
        self.assertEqual(("full", ""), (action, addopts))
        self.assertEqual("current_base", record["rule"])
        self.assertEqual("none", record["delta_action"])
        self.assertFalse(self.marked)

    def test_off_never_reads_the_decision(self) -> None:
        self.write_decision()
        (action, _), record = self.plan(scoped(9, str(self.argsfile)), NONE, mode="off")
        self.assertEqual("full", action)
        self.assertEqual([], self.calls)
        self.assertNotIn("delta_reason", record)
        self.assertFalse(self.marked)


class DeltaRefusalTests(DeltaCase):
    def assert_today(self, why: str) -> None:
        (action, _), record = self.plan(scoped(9, str(self.argsfile)), NONE)
        self.assertEqual("scoped", action)
        self.assertEqual("current_base", record["rule"])
        self.assertIn(why, str(record["delta_reason"]))
        self.assertEqual(1, len(self.calls), "the delta selection never ran")
        self.assertFalse(self.marked)

    def test_no_decision_file(self) -> None:
        self.assert_today("no reuse decision")

    def test_an_unreadable_decision(self) -> None:
        (self.temp / runner.REUSE_DECISION_FILE).write_text("{bad", encoding="utf-8")
        self.assert_today("unreadable")

    def test_another_schema_or_a_reused_decision(self) -> None:
        for what, body in {
            "another schema": {"schema": "other", "reused": False, "delta": {}},
            "reused": {"schema": runner.REUSE_DECISION_SCHEMA, "reused": True, "delta": {}},
            "no delta": {"schema": runner.REUSE_DECISION_SCHEMA, "reused": False, "delta": None},
        }.items():  # fmt: skip
            with self.subTest(case=what):
                self.calls.clear()
                (self.temp / runner.REUSE_DECISION_FILE).write_text(
                    json.dumps(body), encoding="utf-8"
                )
                (action, _), record = self.plan(scoped(9, str(self.argsfile)), NONE)
                self.assertEqual("current_base", record["rule"])
                self.assertEqual(1, len(self.calls))

    def test_a_delta_that_names_no_full_source(self) -> None:
        for field, value in {
            "source_run_id": "8000",
            "source_receipt_sha256": "abc",
            "prev_revision": "a" * 39,
            "prev_tree": "XYZ",
        }.items():
            with self.subTest(field=field):
                self.calls.clear()
                self.write_decision(**{field: value})
                self.assert_today("full source")

    def test_a_revision_not_in_the_workspace(self) -> None:
        self.write_decision(prev_revision="a" * 40)
        self.assert_today("is not in the workspace")

    def test_a_revision_without_the_proven_tree(self) -> None:
        self.write_decision(prev_tree="e" * 40)
        self.assert_today("does not have the proven tree")


class DecisionReadBeforePhasesTests(DeltaCase):
    """F-681-3: the phases run the repository's own make recipes, which can
    write RUNNER_TEMP and create local commits. The decision is read before
    them, and what is written afterwards is never read."""

    def forge(self) -> None:
        """A decision naming a commit the workspace made itself, as a phase can."""
        (self.workspace / "forged.py").write_text("f = 1\n", encoding="utf-8")
        git(self.workspace, "add", "forged.py")
        git(self.workspace, "commit", "-q", "-m", "forged")
        self.write_decision(
            prev_revision=git(self.workspace, "rev-parse", "HEAD"),
            prev_tree=git(self.workspace, "rev-parse", "HEAD^{tree}"),
        )

    def test_a_decision_written_after_the_read_is_not_used(self) -> None:
        before = runner.reuse_delta(self.workspace, self.environ)
        self.assertEqual((None, "no reuse decision"), before)
        self.forge()
        (action, _), record = self.plan(
            scoped(9, str(self.argsfile)), NONE, delta_base=before
        )
        self.assertEqual("scoped", action)
        self.assertEqual("current_base", record["rule"])
        self.assertEqual("no reuse decision", record["delta_reason"])
        self.assertEqual(1, len(self.calls), "the delta selection never ran")
        self.assertFalse(self.marked)

    def test_a_decision_replaced_after_the_read_keeps_the_proven_base(self) -> None:
        self.write_decision()
        before = runner.reuse_delta(self.workspace, self.environ)
        self.forge()
        _, record = self.plan(
            scoped(9, "/nonexistent"),
            scoped(2, str(self.argsfile)),
            delta_base=before,
        )
        self.assertEqual((self.prev, True), self.calls[1])
        self.assertEqual("delta_scope", record["rule"])

    def test_run_v2_reads_the_decision_before_its_first_phase(self) -> None:
        source = inspect.getsource(runner.run_v2)
        read = source.index("delta_base = reuse_delta(workspace, os.environ)")
        self.assertLess(read, source.index("for phase in phases:"))
        self.assertIn("os.environ, record, delta_base", source)


class TreeDiffArgumentTests(unittest.TestCase):
    def test_tree_diff_is_passed_to_the_scope_tool_only_when_asked(self) -> None:
        seen: list[list[str]] = []

        def tool(argv: list[str], **_k: Any) -> subprocess.CompletedProcess[str]:
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps(NONE), "")

        with unittest.mock.patch.object(runner, "_run_scope_tool", tool):
            runner.compute_test_scope(Path("."), BASE)
            runner.compute_test_scope(Path("."), BASE, tree_diff=True)
        self.assertNotIn("--tree-diff", seen[0])
        self.assertEqual("--tree-diff", seen[1][-1])


if __name__ == "__main__":
    unittest.main()


class BaseProofRecordTests(unittest.TestCase):
    """Step 3: the scope record carries the decision's base proof, unchanged
    in meaning, and nothing about what runs depends on it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.temp = Path(self._tmp.name)
        self.env = {"RUNNER_TEMP": str(self.temp)}

    def write(self, decision: object) -> None:
        (self.temp / runner.REUSE_DECISION_FILE).write_text(
            json.dumps(decision), encoding="utf-8"
        )

    def test_the_proof_fields_are_copied(self) -> None:
        proof = {
            "proven": True,
            "revision": BASE,
            "tree": "1" * 40,
            "run_id": 7000,
            "receipt_sha256": DIGEST,
            "rule": "full",
            "reason": "merge_group run 7000 passed",
            "refused": [{"run_id": 1, "reason": "x"}],
        }
        self.write({"schema": runner.REUSE_DECISION_SCHEMA, "base_proof": proof})
        copied = runner.base_proof(self.env)
        self.assertEqual(copied, {k: v for k, v in proof.items() if k != "refused"})

    def test_no_or_another_decision_records_none(self) -> None:
        self.assertIsNone(runner.base_proof(self.env))
        self.assertIsNone(runner.base_proof({}))
        for decision in (
            {"schema": "other", "base_proof": {}},
            [1],
            {"schema": runner.REUSE_DECISION_SCHEMA},
        ):
            with self.subTest(decision=decision):
                self.write(decision)
                self.assertIsNone(runner.base_proof(self.env))
        (self.temp / runner.REUSE_DECISION_FILE).write_text("{", encoding="utf-8")
        self.assertIsNone(runner.base_proof(self.env))

    def test_the_scope_record_holds_it_even_when_scope_is_off(self) -> None:
        self.write(
            {"schema": runner.REUSE_DECISION_SCHEMA, "base_proof": {"proven": False}}
        )
        record: dict[str, object] = {}
        env = {**self.env, "GITHUB_EVENT_NAME": "push"}
        self.assertEqual(
            runner.plan_test_scope(self.temp, REPOSITORY, env, record), ("full", "")
        )
        self.assertEqual(record["base_proof"]["proven"], False)  # type: ignore[index]

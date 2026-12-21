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
        # R2 is the test phase's own narrowing: these cases run that phase on a
        # pull request, so they hold TEST-NIGHTLY off (TestPhaseNightlyTests
        # in test_repository_verification_test_phase_nightly.py owns the rule).
        nightly = unittest.mock.patch.object(
            runner, "test_phase_nightly", return_value=False
        )
        nightly.start()
        self.addCleanup(nightly.stop)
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
            # R2 narrows a pull request only. A merge group always runs the
            # whole suite (CI-TEST-SCOPE): MergeGroupNeverNarrowsTests.
            "GITHUB_EVENT_NAME": "pull_request",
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
        read = source.index(
            "delta_base = read_reuse_delta(workspace, repository, os.environ)"
        )
        self.assertLess(read, source.index("for phase in phases:"))
        self.assertIn("os.environ, record, delta_base", source)


class MergeGroupNeverNarrowsTests(DeltaCase):
    """CI-TEST-SCOPE: the merge queue runs the complete required suite. A
    valid delta, even one whose selection is ``none``, never narrows it, and
    the decision file is not opened for it."""

    def setUp(self) -> None:
        super().setUp()
        self.environ["GITHUB_EVENT_NAME"] = "merge_group"
        self.write_decision()

    def test_a_valid_delta_leaves_a_merge_group_full(self) -> None:
        for delta in (NONE, scoped(1, str(self.argsfile))):
            with self.subTest(delta=delta["mode"]):
                self.calls.clear()
                (action, addopts), record = self.plan(
                    scoped(9, str(self.argsfile)), delta
                )
                self.assertEqual(("full", ""), (action, addopts))
                self.assertEqual("current_base", record["rule"])
                self.assertEqual([], self.calls, "no scope tool run, no delta run")
                self.assertNotIn("delta_source_run_id", record)
                self.assertFalse(self.marked)

    def test_a_delta_read_before_the_phases_is_ignored_too(self) -> None:
        proven = runner.reuse_delta(self.workspace, self.environ)
        self.assertIsNotNone(proven[0])
        (action, _), record = self.plan(
            scoped(9, str(self.argsfile)), NONE, delta_base=proven
        )
        self.assertEqual("full", action)
        self.assertEqual("current_base", record["rule"])
        self.assertFalse(self.marked)

    def test_the_decision_is_not_opened_for_a_merge_group(self) -> None:
        with unittest.mock.patch.object(
            runner, "reuse_delta", side_effect=AssertionError("decision opened")
        ):
            delta, why = runner.read_reuse_delta(
                self.workspace, REPOSITORY, self.environ
            )
        self.assertIsNone(delta)
        self.assertIn("merge_group takes no delta", why)


class DecisionReadGateTests(DeltaCase):
    """F-682-13: ``off``, the kill switch, an unreadable policy and an event
    that is never scoped do not open the decision file; ``on`` and ``shadow``
    do."""

    def read(self, mode: str | Exception) -> tuple[dict[str, object] | None, str]:
        def scope_mode(_repository: str) -> str:
            if isinstance(mode, Exception):
                raise mode
            return mode

        with unittest.mock.patch.object(runner, "test_scope_mode", scope_mode):
            return runner.read_reuse_delta(self.workspace, REPOSITORY, self.environ)

    def test_off_or_an_unreadable_policy_never_opens_the_decision(self) -> None:
        self.write_decision()
        with unittest.mock.patch.object(
            runner, "reuse_delta", side_effect=AssertionError("decision opened")
        ):
            self.assertEqual((None, "scope off for this repository"), self.read("off"))
            delta, why = self.read(runner.ScopeUnavailable("bad policy"))
            self.assertIsNone(delta)
            self.assertIn("scope unavailable: bad policy", why)
            for event in ("push", "schedule", "workflow_dispatch", ""):
                with self.subTest(event=event):
                    self.environ["GITHUB_EVENT_NAME"] = event
                    self.assertIsNone(self.read("on")[0])

    def test_on_and_shadow_read_it(self) -> None:
        self.write_decision()
        for mode in ("on", "shadow"):
            with self.subTest(mode=mode):
                delta, why = self.read(mode)
                self.assertEqual("", why)
                assert delta is not None
                self.assertEqual(self.prev, delta["prev_revision"])


class DeltaMarkerSealTests(DeltaCase):
    """F-682-14: the delta-used marker is written before the final phase, and
    that phase runs the repository's own recipes. After every phase the marker
    is written again from what this process decided."""

    def run_v2(self, during_test_phase: Any, delta: dict[str, object]) -> None:
        self.write_decision()

        def compute(workspace: Path, base: str, *, tree_diff: bool = False):
            return delta if tree_diff else scoped(9, str(self.argsfile))

        def phase(name: str, argv: list[str], workspace: Path, budget=None) -> None:
            if name == argv[-1] and name.startswith("test"):
                during_test_phase()

        environ = dict(self.environ, L9_REPOSITORY_IDENTITY=REPOSITORY)
        with (
            unittest.mock.patch.dict(runner.os.environ, environ),
            unittest.mock.patch.object(runner, "test_scope_mode", lambda *_a: "on"),
            unittest.mock.patch.object(runner, "scope_base", lambda *_a: BASE),
            unittest.mock.patch.object(runner, "compute_test_scope", compute),
            unittest.mock.patch.object(
                runner, "materialize_inherited", lambda _w: None
            ),
            unittest.mock.patch.object(runner, "run_phase", phase),
            unittest.mock.patch.object(runner, "_summary", lambda _m: None),
        ):
            runner.run_v2(self.workspace, "make-v2")

    @property
    def marker(self) -> Path:
        return self.temp / runner.REUSE_DELTA_USED_FILE

    def test_a_recipe_that_deletes_the_marker_does_not_unmark_the_job(self) -> None:
        seen: list[bool] = []

        def delete() -> None:
            seen.append(self.marker.is_file())
            self.marker.unlink()

        self.run_v2(delete, scoped(2, str(self.argsfile)))
        self.assertEqual([True], seen, "the test phase ran with the marker written")
        self.assertTrue(self.marked)
        self.assertEqual(
            {
                "source_run_id": SOURCE_RUN,
                "source_receipt_sha256": DIGEST,
                "prev_revision": self.prev,
            },
            json.loads(self.marker.read_text(encoding="utf-8")),
        )

    def test_a_recipe_that_rewrites_the_marker_does_not_change_its_source(self) -> None:
        self.run_v2(
            lambda: self.marker.write_text('{"source_run_id": 1}', encoding="utf-8"),
            scoped(2, str(self.argsfile)),
        )
        self.assertEqual(
            SOURCE_RUN,
            json.loads(self.marker.read_text(encoding="utf-8"))["source_run_id"],
        )

    def test_a_job_that_kept_todays_selection_carries_no_marker(self) -> None:
        # The delta is no smaller, so it did not run; a marker a recipe wrote
        # is removed, and the key records no delta source.
        self.run_v2(
            lambda: self.marker.write_text("{}", encoding="utf-8"),
            scoped(9, str(self.argsfile)),
        )
        self.assertFalse(self.marked)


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


class BaseProofReadBeforePhasesTests(DeltaCase):
    """F-685-5: the base proof is record only, and it is still read before any
    phase, so a recipe cannot write a "proven" proof into the scope record."""

    def forge(self) -> None:
        (self.temp / runner.REUSE_DECISION_FILE).write_text(
            json.dumps(
                {
                    "schema": runner.REUSE_DECISION_SCHEMA,
                    "reused": False,
                    "base_proof": {"proven": True, "revision": BASE, "rule": "full"},
                }
            ),
            encoding="utf-8",
        )

    def test_a_proof_written_after_the_read_is_not_recorded(self) -> None:
        before = (runner.base_proof(self.environ),)
        self.assertEqual((None,), before)
        self.forge()
        record: dict[str, object] = {}
        with (
            unittest.mock.patch.object(runner, "test_scope_mode", lambda _r: "on"),
            unittest.mock.patch.object(runner, "scope_base", lambda *_a: BASE),
            unittest.mock.patch.object(
                runner, "compute_test_scope", lambda *_a, **_k: NONE
            ),
            unittest.mock.patch.object(runner, "_summary", lambda _m: None),
        ):
            runner.plan_test_scope(
                self.workspace, REPOSITORY, self.environ, record, None, before
            )
        self.assertIsNone(record["base_proof"])

    def test_run_v2_reads_the_proof_before_its_first_phase(self) -> None:
        source = inspect.getsource(runner.run_v2)
        read = source.index("proven_base = (base_proof(os.environ),)")
        self.assertLess(read, source.index("for phase in phases:"))
        self.assertIn("record, delta_base, proven_base", source)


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

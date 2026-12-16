"""MC-A543: the narrow core-ref auto-merge opt-in (Constellation.Gate only).

Founder ruling (2026-12-16), verbatim: "Core version bumps for Gate: no full pr
scan / Automate merging these: true". A core-ref binding may auto-merge only
when ALL of these hold, and every other core-ref auto_merge is still refused:

(a) the consumer is in Core's release plane ``auto_merge_consumers`` (Gate is
    the only entry, with the ruling quoted) and declares auto_merge on every
    core-ref binding (a split declaration is refused when loaded);
(b) one proposal moves EVERY core-ref pin of the consumer to the same revision;
(c) the proposal carries a consistency proof that every Core pin is equal, and
    the consumer's own consistency test is present in its checkout.

The merge transport is only the engine's own ``converge._auto_merge``.
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
import unittest.mock as mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import converge, core_ref, model  # noqa: E402

from tests.bindings.test_core_ref import (  # noqa: E402
    ANALYZE,
    BINDING,
    GATE,
    GATE_BEFORE,
    MAIN,
    OLD,
    QUALIFIED,
    SCAN_PROOF,
    WORKFLOW,
    git,
    run,
)

RULING = "Core version bumps for Gate: no full pr scan / Automate merging these: true"
CONSISTENCY_TEST = "constellation-gate/tests/config/test_release_scan_proof_workflow.py"
MERGING = {"auto_merge": True}
CORE = {**BINDING, "policy": MERGING}
SCAN = {**BINDING, "id": "core-release-scan", "file": SCAN_PROOF, "policy": MERGING}


def gate(*bindings: dict, consumer: str = GATE) -> dict:
    return {"schema": model.SCHEMA, "consumer": consumer, "bindings": list(bindings)}


class ReleasePlaneTests(unittest.TestCase):
    """The allowlist is Core's release plane, Gate only, the ruling quoted."""

    def test_gate_is_the_only_entry_and_carries_the_ruling(self) -> None:
        plane = yaml.safe_load(model.RELEASE_PLANE.read_text(encoding="utf-8"))
        channel = plane["core_release"]["optional_integration_channel"]
        self.assertEqual(
            [
                {
                    "repository": GATE,
                    "decision": "MC-A543",
                    "ruling": RULING,
                    "consistency_test": CONSISTENCY_TEST,
                }
            ],
            channel["auto_merge_consumers"],
        )
        self.assertEqual(
            {GATE: model.AutoMergeConsumer(GATE, CONSISTENCY_TEST)},
            model.core_ref_auto_merge_consumers(),
        )
        safeguards = channel["safeguards"]
        self.assertIn("reviewed_consumer_change_before_use", safeguards)
        self.assertIn(
            "auto_merge_only_grouped_equal_and_proven_for_listed_consumers",
            safeguards,
        )

    def test_the_schema_enum_is_the_release_plane_list(self) -> None:
        schema = json.loads(
            (ROOT / ".l9" / "bindings.schema.json").read_text(encoding="utf-8")
        )
        (rule,) = schema["allOf"]
        self.assertEqual(
            sorted(model.core_ref_auto_merge_consumers()),
            sorted(rule["if"]["properties"]["consumer"]["enum"]),
        )

    def test_a_malformed_or_unreadable_plane_allows_nobody(self) -> None:
        base = pathlib.Path(tempfile.mkdtemp(prefix="l9-auto-merge-plane-"))
        entry = {
            "repository": GATE,
            "decision": "MC-A543",
            "ruling": RULING,
            "consistency_test": CONSISTENCY_TEST,
        }
        cases = {
            "no ruling": {**entry, "ruling": ""},
            "no test": {k: v for k, v in entry.items() if k != "consistency_test"},
            "escaping test": {**entry, "consistency_test": "../outside.py"},
            "absolute test": {**entry, "consistency_test": "/etc/test.py"},
            "bad repository": {**entry, "repository": "Gate"},
        }
        for name, bad in cases.items():
            with self.subTest(name):
                plane = base / f"{name}.yaml"
                plane.write_text(
                    yaml.safe_dump(
                        {
                            "core_release": {
                                "optional_integration_channel": {
                                    "auto_merge_consumers": [bad]
                                }
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertEqual({}, model.core_ref_auto_merge_consumers(plane))
        self.assertEqual({}, model.core_ref_auto_merge_consumers(base / "absent.yaml"))


class ModelTests(unittest.TestCase):
    def test_gate_with_every_core_ref_auto_merged_parses(self) -> None:
        parsed = model.parse(gate(CORE, SCAN))
        self.assertTrue(all(b.policy.auto_merge for b in parsed.bindings))

    def test_a_non_allowlisted_consumer_is_refused_with_the_existing_message(
        self,
    ) -> None:
        for consumer in ("Quantum-L9/l9-state", "Quantum-L9/Cognitive.Engine.Graphs"):
            with self.subTest(consumer):
                with self.assertRaises(model.BindingsInvalid) as raised:
                    model.parse(gate(CORE, consumer=consumer))
                self.assertIn(model.CORE_REF_AUTO_MERGE_REFUSED, str(raised.exception))

    def test_an_emptied_allowlist_refuses_gate_too(self) -> None:
        with (
            mock.patch.object(model, "core_ref_auto_merge_consumers", return_value={}),
            self.assertRaisesRegex(
                model.BindingsInvalid, "reviewed_consumer_change_before_use"
            ),
        ):
            model.parse(gate(CORE, SCAN))

    def test_a_split_declaration_is_refused(self) -> None:
        held = {**SCAN, "policy": {"auto_merge": False}}
        with self.assertRaisesRegex(model.BindingsInvalid, "every core-ref binding"):
            model.parse(gate(CORE, held))

    def test_a_contract_or_workflow_env_auto_merge_is_still_refused(self) -> None:
        # The opt-in is core-ref only; the other refusals are untouched.
        with self.assertRaisesRegex(
            model.BindingsInvalid, "workflow-env binding is never auto-merged"
        ):
            model.parse(
                gate(
                    {
                        "id": "env",
                        "producer": model.CORE_REPOSITORY,
                        "channel": "v2",
                        "class": "workflow-env",
                        "form": "commit",
                        "version_source": {"kind": "core-qualified"},
                        "env": [{"file": WORKFLOW, "key": "PIN"}],
                        "policy": MERGING,
                    }
                )
            )


class ConvergeTests(unittest.TestCase):
    """The engine enables the merge only for a grouped, equal, proven proposal."""

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-ref-auto-merge-"))

    def checkout(
        self,
        *bindings: dict,
        scan_pin: str = OLD,
        consistency_test: bool = True,
    ) -> tuple[pathlib.Path, model.Bindings]:
        origin = self.base / "origin.git"
        work = self.base / "gate"
        run(
            self.base,
            "git",
            "init",
            "--quiet",
            "--bare",
            "--initial-branch=main",
            str(origin),
        )
        run(self.base, "git", "init", "--quiet", "--initial-branch=main", str(work))
        git(work, "remote", "add", "origin", str(origin))
        (work / ".l9").mkdir()
        (work / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(gate(*bindings), sort_keys=False), encoding="utf-8"
        )
        (work / ".github" / "workflows").mkdir(parents=True)
        (work / WORKFLOW).write_bytes(GATE_BEFORE.read_bytes())
        (work / SCAN_PROOF).write_text(
            f"jobs:\n  scan:\n    uses: Quantum-L9/l9-ci-core/{ANALYZE}@{scan_pin}\n",
            encoding="utf-8",
        )
        if consistency_test:
            test = work / CONSISTENCY_TEST
            test.parent.mkdir(parents=True)
            test.write_text("def test_same_revision() -> None: ...\n", encoding="utf-8")
        git(work, "add", "--all")
        git(work, "commit", "--quiet", "-m", "gate")
        git(work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        loaded = model.load(work)
        assert loaded is not None
        return work, loaded

    def converge(
        self, work: pathlib.Path, bindings: model.Bindings
    ) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        pull = mock.Mock(return_value={"number": 150, "node_id": "PR_NODE"})
        merge = mock.Mock()
        with (
            mock.patch.object(
                core_ref,
                "qualified_revision",
                mock.Mock(return_value=core_ref.Qualified(QUALIFIED, MAIN)),
            ),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_auto_merge", merge),
        ):
            verdicts = converge.converge(bindings, work, "token", dry_run=False)
        return verdicts, pull, merge

    def test_gate_grouped_equal_pins_are_auto_merged_with_a_proof(self) -> None:
        verdicts, pull, merge = self.converge(*self.checkout(CORE, SCAN))
        self.assertEqual(
            [converge.PROPOSED, converge.PROPOSED], [v.state for v in verdicts]
        )
        pull.assert_called_once()
        merge.assert_called_once_with(GATE, "token", "PR_NODE")
        self.assertIn("(auto-merge enabled)", verdicts[0].detail)
        body = pull.call_args.args[5]
        self.assertIn(f"Consistency proof: every Core pin equals `{QUALIFIED}`.", body)
        self.assertIn(f"`{SCAN_PROOF}:3`", body)
        self.assertIn(f"`{WORKFLOW}:", body)
        self.assertIn(CONSISTENCY_TEST, body)
        self.assertNotIn(OLD, body.split("Consistency proof", 1)[1])

    def test_a_non_allowlisted_consumer_is_never_auto_merged(self) -> None:
        work, bindings = self.checkout(CORE, SCAN)
        with mock.patch.object(model, "core_ref_auto_merge_consumers", return_value={}):
            verdicts, pull, merge = self.converge(work, bindings)
        pull.assert_called_once()
        merge.assert_not_called()
        self.assertIn("auto_merge_consumers", verdicts[0].detail)
        self.assertNotIn("auto-merge enabled", verdicts[0].detail)

    def test_a_split_move_is_never_auto_merged(self) -> None:
        # The scan proof already pins the target: this run moves `core` alone,
        # so the proposal does not move every core-ref pin of the consumer.
        verdicts, pull, merge = self.converge(
            *self.checkout(CORE, SCAN, scan_pin=QUALIFIED)
        )
        pull.assert_called_once()
        merge.assert_not_called()
        self.assertIn("does not move every core-ref binding", verdicts[0].detail)
        self.assertIn("core-release-scan", verdicts[0].detail)

    def test_unequal_pins_are_never_auto_merged(self) -> None:
        work, bindings = self.checkout(CORE, SCAN)
        real = core_ref.pins

        def skewed(workspace: pathlib.Path, binding: model.Binding):
            found = real(workspace, binding)
            if binding.id == "core-release-scan":
                return [(n, s, OLD) for n, s, _ in found]
            return found

        with mock.patch.object(core_ref, "pins", side_effect=skewed):
            verdicts, pull, merge = self.converge(work, bindings)
        pull.assert_called_once()
        merge.assert_not_called()
        self.assertIn("Core pins are not all equal", verdicts[0].detail)

    def test_a_missing_consistency_test_is_never_auto_merged(self) -> None:
        verdicts, pull, merge = self.converge(
            *self.checkout(CORE, SCAN, consistency_test=False)
        )
        pull.assert_called_once()
        merge.assert_not_called()
        self.assertIn("consistency test", verdicts[0].detail)

    def test_without_auto_merge_nothing_changes(self) -> None:
        plain = {k: v for k, v in CORE.items() if k != "policy"}
        scan = {k: v for k, v in SCAN.items() if k != "policy"}
        verdicts, pull, merge = self.converge(*self.checkout(plain, scan))
        pull.assert_called_once()
        merge.assert_not_called()
        self.assertNotIn("Consistency proof", pull.call_args.args[5])
        self.assertNotIn("withheld", verdicts[0].detail)


if __name__ == "__main__":
    unittest.main()

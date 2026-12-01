"""Lane L7 (ci-core-analyze-01, F6/D8/M2): Constellation.Gate as a deep entry point.

Spec: docs/campaigns/ci-core-analyze-01/lanes/L7-gate-deep-entrypoint.md,
acceptance criteria 1-5. Written failing first by the auditor; the builder
admits Gate in ``.github/nightly/deep-entrypoints.json``.

These tests read Core's committed admission file and registry projection, not
a fixture copy, so they go green only when Gate is really admitted. Criterion
4 pins the merge-order reason (Gate PR first): a missing entry point on Gate's
default branch is UNKNOWN_PERMISSION and fails the apply run.
"""

from __future__ import annotations

import json
import sys
import unittest
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import nightly_apply as apply  # noqa: E402
import nightly_dispatch as nightly  # noqa: E402

GATE = "Quantum-L9/Constellation.Gate"
GATE_ENTRY = {
    "repository": GATE,
    "workflow": ".github/workflows/deep-plan.yml",
    "contract": "gate-deep/v1",
    "scheduling": "dispatch",
}
BASE = f"/repos/{GATE}"
WORKFLOW_PATH = f"{BASE}/actions/workflows/deep-plan.yml"
EVALUATED = datetime(2026, 12, 2, 7, 17, tzinfo=timezone.utc)
HEAD = "c" * 40
OLD = "d" * 40
OPEN = {apply.SWITCH_ENV: "open"}


class GateGitHub:
    """In-memory REST surface for Constellation.Gate only. Records every call."""

    def __init__(
        self,
        *,
        head: str = HEAD,
        runs: list[dict[str, object]] | None = None,
        workflow_status: int = 200,
    ) -> None:
        self.head = head
        self.runs = runs if runs is not None else []
        self.workflow_status = workflow_status
        self.calls: list[tuple[str, str]] = []
        self.dispatched: list[Mapping[str, object]] = []

    def __call__(
        self, method: str, path: str, body: Mapping[str, object] | None
    ) -> tuple[int, object]:
        self.calls.append((method, path))
        if method == "POST":
            if path != f"{WORKFLOW_PATH}/dispatches":
                raise AssertionError(path)
            assert body is not None
            self.dispatched.append(body)
            return 204, None
        if path == BASE:
            return 200, {
                "id": 77,
                "default_branch": "main",
                "archived": False,
                "disabled": False,
                "fork": False,
            }
        if path == f"{BASE}/commits/main":
            return 200, {
                "sha": self.head,
                "commit": {"committer": {"date": "2026-12-02T03:00:00Z"}},
            }
        if path == WORKFLOW_PATH:
            if self.workflow_status == 404:
                return 404, {"message": "Not Found"}
            return self.workflow_status, {"state": "active"}
        if path.startswith(f"{WORKFLOW_PATH}/runs?"):
            return 200, {"workflow_runs": list(self.runs)}
        raise AssertionError(path)


def successful_apply(sha: str) -> dict[str, object]:
    return {
        "id": 7,
        "display_title": f"deep apply 2026-12-01 gate-deep/v1 nd1-{'0' * 40}",
        "head_sha": sha,
        "conclusion": "success",
        "status": "completed",
    }


def committed_raw_entries() -> list[dict[str, object]]:
    data = json.loads(nightly.ENTRYPOINTS.read_text(encoding="utf-8"))
    entries = data["entrypoints"]
    assert isinstance(entries, list)
    return entries


def committed_gate_entry(test: unittest.TestCase) -> nightly.DeepEntrypoint:
    gate = [entry for entry in nightly.load_entrypoints() if entry.repository == GATE]
    test.assertEqual(
        1, len(gate), f"{GATE} is not admitted in .github/nightly/deep-entrypoints.json"
    )
    return gate[0]


def gate_row(result: Mapping[str, object]) -> Mapping[str, object]:
    rows = result["rows"]
    assert isinstance(rows, list)
    [row] = [row for row in rows if row["repository"] == GATE]
    return row


class L7GateAdmissionTests(unittest.TestCase):
    # 1. The admission file validates and names Gate exactly.

    def test_l7_c1_admission_file_names_gate_exactly(self) -> None:
        nightly.load_entrypoints()  # validates l9.nightly-deep-entrypoints/v1
        gate = [
            entry
            for entry in committed_raw_entries()
            if entry.get("repository") == GATE
        ]
        self.assertEqual([GATE_ENTRY], gate)

    def test_l7_c1_no_duplicate_repository_or_contract(self) -> None:
        entries = committed_raw_entries()
        repositories = [entry["repository"] for entry in entries]
        contracts = [entry["contract"] for entry in entries]
        self.assertEqual(len(set(repositories)), len(repositories))
        self.assertEqual(len(set(contracts)), len(contracts))

    # 2. Gate is a member of the registry projection; not skipped if absent.

    def test_l7_c2_gate_is_in_the_registry_projection(self) -> None:
        self.assertIn(GATE, nightly.load_registry_projection().members)

    # 3. Plan: a changed head is ELIGIBLE, the tested head is skipped.

    def run_gate(self, github: GateGitHub) -> dict[str, object]:
        entry = committed_gate_entry(self)
        return apply.apply_plan(
            nightly.load_registry_projection(),
            (entry,),
            env=OPEN,
            transport=github,
            evaluated_at=EVALUATED,
        )

    def test_l7_c3_changed_gate_head_is_eligible_and_dispatched(self) -> None:
        github = GateGitHub(head=HEAD, runs=[successful_apply(OLD)])
        result = self.run_gate(github)
        row = gate_row(result)
        self.assertEqual("DISPATCHED", row["verdict"])
        self.assertEqual(HEAD, row["expected_sha"])
        [dispatch] = github.dispatched
        inputs = dispatch["inputs"]
        assert isinstance(inputs, dict)
        self.assertEqual(
            (HEAD, "gate-deep/v1", "apply"),
            (inputs["expected_sha"], inputs["deep_contract"], inputs["mode"]),
        )
        self.assertEqual(0, apply.apply_exit_code(result))

    def test_l7_c3_changed_gate_head_plans_eligible(self) -> None:
        entry = committed_gate_entry(self)
        github = GateGitHub(head=HEAD, runs=[successful_apply(OLD)])
        window_start = EVALUATED.replace(day=1)
        raw = apply.read_evidence(entry, github, window_start=window_start)
        row = nightly._classify(
            raw,
            window_start=window_start,
            window_end=EVALUATED,
            slot="2026-12-02",
            seen=set(),
        )
        self.assertEqual("ELIGIBLE", row["verdict"])

    def test_l7_c3_tested_gate_head_is_skipped_already_tested(self) -> None:
        github = GateGitHub(head=HEAD, runs=[successful_apply(HEAD)])
        result = self.run_gate(github)
        self.assertEqual("SKIPPED_ALREADY_TESTED", gate_row(result)["verdict"])
        self.assertEqual([], github.dispatched)

    # 4. Merge order: a 404 entry point is UNKNOWN_PERMISSION and fails apply.

    def test_l7_c4_missing_gate_entrypoint_is_unknown_permission_and_fails(
        self,
    ) -> None:
        entry = nightly.DeepEntrypoint(**GATE_ENTRY)
        github = GateGitHub(workflow_status=404)
        result = apply.apply_plan(
            nightly.load_registry_projection(),
            (entry,),
            env=OPEN,
            transport=github,
            evaluated_at=EVALUATED,
        )
        row = gate_row(result)
        self.assertEqual("UNKNOWN_PERMISSION", row["verdict"])
        self.assertIs(False, row["dispatched"])
        self.assertEqual([], github.dispatched)
        self.assertIs(True, result["alert"])
        self.assertEqual(1, apply.apply_exit_code(result))


if __name__ == "__main__":
    unittest.main()

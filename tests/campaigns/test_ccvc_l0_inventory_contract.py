"""CCVC L0 inventory honours its own stated record and census contracts.

docs/campaigns/ccvc/L0-INVENTORY.md states: "Each record gives repo, event,
revision, tool, version, configuration and assertion ... A value that cannot be
determined statically is marked UNKNOWN with the reason", and "A group is a
duplicate only if it runs the same tool, at the same version, with equivalent
configuration and scope, on the same revision."
"""

from __future__ import annotations

import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
INVENTORY = ROOT / "docs" / "campaigns" / "ccvc" / "L0-INVENTORY.json"


def _load() -> dict:
    return json.loads(INVENTORY.read_text(encoding="utf-8"))


def _events(check: dict) -> set[str]:
    """Trigger names, filters dropped ('pull_request types:...' is 'pull_request');
    a schedule keeps its cron, since two crons are two different times."""
    names = set()
    for event in check.get("events") or []:
        name = (
            event
            if event.startswith("schedule:")
            else event.split(" ", 1)[0].split(":", 1)[0]
        )
        if name != "workflow_dispatch":
            names.add(name)
    return names


class L0InventoryRecordContractTests(unittest.TestCase):
    def test_every_record_names_what_it_executes(self) -> None:
        """A job record carries tools, or is a pure reusable-workflow call."""
        bare = [
            check["id"]
            for check in _load()["checks"]
            if not check.get("tools")
            and not str(check.get("steps_summary") or "").startswith("calls ")
        ]
        self.assertEqual([], bare, "records with no tool, version, config or assertion")

    def test_no_tool_field_is_silently_empty(self) -> None:
        """version and config are a value or an explicit UNKNOWN/N/A with a reason, never null."""
        empty = sorted(
            {
                f"{check['id']}:{field}"
                for check in _load()["checks"]
                for tool in check.get("tools") or []
                for field in ("version", "config", "assertion")
                if not str(tool.get(field) or "").strip()
            }
        )
        self.assertEqual([], empty)


class L0CensusDefinitionTests(unittest.TestCase):
    def test_duplicate_groups_can_run_on_the_same_revision(self) -> None:
        """Members of a 'duplicate' group share a triggering event, so one revision can be shown."""
        data = _load()
        checks = {check["id"]: check for check in data["checks"]}
        wrong = []
        for group in data["duplicate_census"]:
            if not str(group.get("verdict", "")).startswith("duplicate"):
                continue
            members = [checks[i] for i in group.get("checks", []) if i in checks]
            common = (
                set.intersection(*(_events(c) for c in members)) if members else set()
            )
            if not common:
                wrong.append(
                    f"{group['group']}: no shared trigger {[sorted(_events(c)) for c in members]}"
                )
        self.assertEqual([], wrong)

    def test_duplicate_groups_leave_no_defining_criterion_unknown(self) -> None:
        """A group whose own keep_apart says a defining criterion is UNKNOWN is not a proven duplicate."""
        unresolved = [
            group["group"]
            for group in _load()["duplicate_census"]
            if str(group.get("verdict", "")).startswith("duplicate")
            and "UNKNOWN" in str(group.get("keep_apart", ""))
        ]
        self.assertEqual([], unresolved)


if __name__ == "__main__":
    unittest.main()

"""binding-converge.yml forwards an l9.deployed.v1 event to ``converge --event``.

CICV-M75 WP4 (CTO approval CICV-M95). The template caller receives the
deployed event (``repository_dispatch`` ``l9.deployed.v1``), but the reusable
workflow had no input for it, so every event ran every binding of every
consumer. The ``event`` input closes that gap with the engine's existing
selection (``tools/l9_bindings/event.py``); nothing else about the run changes.

The event is untrusted: it must reach the engine as standard input from a file,
never through a ``${{ }}`` expression inside a ``run:`` script (script
injection) and never as a command-line argument.
"""

from __future__ import annotations

import pathlib
import re
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "binding-converge.yml"


def load() -> dict[object, object]:
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def converge_step() -> dict[str, object]:
    steps = load()["jobs"]["converge"]["steps"]  # type: ignore[index]
    (step,) = [s for s in steps if s.get("name") == "Converge"]
    return step


class EventInputTests(unittest.TestCase):
    def test_the_event_input_is_optional_and_empty_by_default(self) -> None:
        trigger = load().get(True, load().get("on"))
        assert isinstance(trigger, dict)
        event = trigger["workflow_call"]["inputs"]["event"]
        self.assertEqual("string", event["type"])
        self.assertFalse(event["required"])
        self.assertEqual("", event["default"])

    def test_the_event_reaches_the_step_only_through_its_environment(self) -> None:
        step = converge_step()
        self.assertEqual("${{ inputs.event }}", step["env"]["EVENT"])
        # No expression in the script reads the event or any caller input.
        self.assertNotRegex(
            str(step["run"]),
            re.compile(r"\$\{\{[^}]*\b(inputs\.|github\.event)"),
        )

    def test_the_event_is_standard_input_and_only_narrows_the_run(self) -> None:
        run = str(converge_step()["run"])
        self.assertIn('if [ -n "$EVENT" ]; then', run)
        self.assertIn(
            'printf \'%s\' "$EVENT" > "$RUNNER_TEMP/l9-deployed-event.json"', run
        )
        self.assertIn('exec 0< "$RUNNER_TEMP/l9-deployed-event.json"', run)
        self.assertIn("args+=(--event)", run)
        # The event never becomes an argument value: `--event` is a flag.
        self.assertNotRegex(run, re.compile(r"--event\s+\S*EVENT"))

    def test_discover_stays_whole_under_an_event(self) -> None:
        # The plan job lists every consumer whatever the event says; each
        # consumer's converge narrows its own bindings. A lost or duplicate
        # event therefore changes only when a consumer converges, not which
        # consumers are looked at.
        plan = load()["jobs"]["plan"]  # type: ignore[index]
        self.assertNotIn("inputs.event", yaml.safe_dump(plan))


if __name__ == "__main__":
    unittest.main()

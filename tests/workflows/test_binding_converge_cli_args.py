"""Every l9-bindings invocation in binding-converge.yml parses with the CLI.

The scheduled ``plan`` job ran ``python3 -m tools.l9_bindings discover --org
... --token "$TOKEN"``. ``--token`` is a top-level option of the parser
(tools/l9_bindings/converge.py ``_parser``), so argparse rejected it after the
stage: ``l9-bindings: error: unrecognized arguments: --token ***`` (exit 2,
l9-repo-template Binding schedule run 48491332954). This module feeds each
literal invocation in the workflow to the real parser, so a workflow and the
CLI it calls cannot drift apart again.
"""

from __future__ import annotations

import contextlib
import io
import pathlib
import re
import shlex
import sys
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import converge  # noqa: E402

WORKFLOW = ROOT / ".github" / "workflows" / "binding-converge.yml"
MODULE = "tools.l9_bindings"


ARRAY = re.compile(r"^\s*args(\+?)=\((.*)\)\s*$")


def invocations(script: str) -> list[list[str]]:
    """Argument vectors after ``python3 -m tools.l9_bindings`` in a run script.

    The Converge step builds its arguments in a bash array (``args=(...)``,
    then conditional ``args+=(...)``) and runs ``"${args[@]}"``. That form
    yields two vectors: the unconditional base, and the base with every
    conditional addition, so both ends of the branch are parsed.
    """
    joined = re.sub(r"\\\n\s*", " ", script)
    base: list[str] = []
    extra: list[str] = []
    found = []
    for line in joined.splitlines():
        array = ARRAY.match(line)
        if array:
            words = shlex.split(array.group(2))
            if array.group(1):
                extra.extend(words)
            else:
                base, extra = words, []
            continue
        line = re.split(r"\s[>|]", line, maxsplit=1)[0]
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            continue
        if MODULE not in words or words[: words.index(MODULE)][-1:] != ["-m"]:
            continue
        argv = words[words.index(MODULE) + 1 :]
        if argv == ["${args[@]}"]:
            found.extend([list(base), base + extra])
        else:
            found.append(argv)
    return found


def parse_problem(argv: list[str]) -> str | None:
    """The parser's complaint about ``argv``, or None when it parses."""
    stderr = io.StringIO()
    try:
        with contextlib.redirect_stderr(stderr):
            converge._parser().parse_args(argv)
    except SystemExit:
        return stderr.getvalue().strip() or "rejected"
    return None


def workflow_invocations() -> list[list[str]]:
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    found = []
    # converge-core and converge run identical steps (held equal by
    # tests/workflows/test_binding_converge_core_first.py), so each distinct
    # step list is read once: the invocations are the workflow's, not per job.
    seen: list[object] = []
    for job in document["jobs"].values():
        steps = job.get("steps", [])
        if steps in seen:
            continue
        seen.append(steps)
        for step in steps:
            found.extend(invocations(str(step.get("run", ""))))
    return found


PRE_FIX = """
python3 -m tools.l9_bindings discover \\
  --org "${GITHUB_REPOSITORY_OWNER}" --token "$TOKEN" > consumers.json
"""


class DetectorTests(unittest.TestCase):
    def test_pre_fix_discover_is_caught(self) -> None:
        (argv,) = invocations(PRE_FIX)
        problem = parse_problem(argv)
        self.assertIsNotNone(problem)
        self.assertIn("unrecognized arguments: --token", problem)

    def test_token_before_the_stage_parses(self) -> None:
        argv = ["--token", "$TOKEN", "discover", "--org", "Quantum-L9"]
        self.assertIsNone(parse_problem(argv))


class WorkflowTests(unittest.TestCase):
    def test_discover_is_invoked(self) -> None:
        stages = [argv for argv in workflow_invocations() if "discover" in argv]
        self.assertTrue(stages, "binding-converge.yml no longer runs discover")

    def test_converge_array_form_is_resolved(self) -> None:
        stages = [argv for argv in workflow_invocations() if "converge" in argv]
        self.assertEqual(len(stages), 2, stages)
        self.assertIn("--dispatch", stages[1])

    def test_every_invocation_parses(self) -> None:
        for argv in workflow_invocations():
            with self.subTest(argv=argv):
                self.assertIsNone(parse_problem(argv))


if __name__ == "__main__":
    unittest.main()

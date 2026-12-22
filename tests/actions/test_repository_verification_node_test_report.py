"""CI-RECEIPT-INTEGRITY: node:test reports through the existing session capture.

A repository whose Core declaration says ``test_runner: node-test`` (Core's
.l9/pr-classes.json) runs each phase with ``l9_analyze_node_test.mjs`` attached
through ``NODE_OPTIONS``, beside the run's default reporter. When the run ends
the reporter appends one ``l9.analyze-pytest-session/v2`` session line, tagged
``runner: node-test``, to the phase's report file, which the Analyze receipt
reads like any other session. Nothing about what runs, or its output, changes.

vitest takes a reporter only from its own config, so a repository declared
``vitest`` gets the path of ``l9_analyze_vitest.mjs`` in
``L9_ANALYZE_VITEST_REPORTER`` instead, which its config names. The reporter's
own tests are ``tests/actions/node/l9_analyze_vitest*.test.mjs``.

``RealNodeTests`` run real Node where it is installed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github" / "actions" / "run-repository-verification"
RUNNER = ACTION / "run.py"
REPORTER = ACTION / "pytest_report" / "l9_analyze_node_test.mjs"
NODE = shutil.which("node")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


runner = _load("l9_verify_node_test_report", RUNNER)

SAMPLE = (
    'import test, { describe } from "node:test";\n'
    'describe("group", () => {\n'
    '  test("a", () => {});\n'
    '  test("b", { skip: true }, () => {});\n'
    "});\n"
    'test("c", () => {});\n'
)
FAILING = (
    'import test from "node:test";\ntest("boom", () => { throw new Error("x"); });\n'
)


class DeclarationTests(unittest.TestCase):
    def classes(self, entry: dict) -> Path:
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        path = directory / "pr-classes.json"
        path.write_text(
            json.dumps({"repositories": {"Quantum-L9/Site": entry}}), encoding="utf-8"
        )
        return path

    def test_the_declared_runner_is_read(self) -> None:
        path = self.classes({"test_runner": "node-test"})
        self.assertEqual(
            "node-test", runner.declared_test_runner("Quantum-L9/Site", path)
        )
        self.assertEqual(
            "pytest", runner.declared_test_runner("Quantum-L9/Other", path)
        )

    def test_an_unreadable_declaration_is_pytest(self) -> None:
        missing = Path(tempfile.gettempdir()) / "no-such-pr-classes.json"
        self.assertEqual(
            "pytest", runner.declared_test_runner("Quantum-L9/Site", missing)
        )

    def test_core_ships_its_own_declaration_beside_the_action(self) -> None:
        self.assertEqual(ROOT / ".l9" / "pr-classes.json", runner.CORE_PR_CLASSES)
        self.assertTrue(runner.NODE_TEST_REPORTER.is_file())


class OptionsTests(unittest.TestCase):
    def test_only_the_reporter_is_added_and_it_writes_stdout(self) -> None:
        # The default reporter depends on the Node version and the TTY, so it
        # is chosen inside the runner (the reporter delegates to it), never here.
        self.assertEqual(
            "--max-old-space-size=4096 "
            f"--test-reporter={REPORTER} --test-reporter-destination=stdout",
            runner.node_test_options("--max-old-space-size=4096"),
        )

    def test_a_run_that_chooses_its_reporters_is_left_alone(self) -> None:
        self.assertIsNone(runner.node_test_options("--test-reporter=dot"))

    def test_only_a_declared_node_test_repository_gets_the_reporter(self) -> None:
        for declared, attached in (
            ("node-test", True),
            ("pytest", False),
            ("vitest", False),
        ):
            env = {"L9_VERIFICATION_REPOSITORY": "Quantum-L9/Site", "NODE_OPTIONS": ""}
            with (
                self.subTest(declared=declared),
                unittest.mock.patch.dict(os.environ, env),
                unittest.mock.patch.object(
                    runner, "declared_test_runner", return_value=declared
                ),
                runner._node_test_environment(),
            ):
                self.assertEqual(
                    attached, "--test-reporter" in os.environ["NODE_OPTIONS"]
                )

    def test_only_a_declared_vitest_repository_gets_the_vitest_reporter(self) -> None:
        self.assertTrue(runner.VITEST_REPORTER.is_file())
        for declared, expected in (
            ("vitest", str(runner.VITEST_REPORTER)),
            ("node-test", None),
            ("pytest", None),
        ):
            env = {"L9_VERIFICATION_REPOSITORY": "Quantum-L9/Site", "NODE_OPTIONS": ""}
            with (
                self.subTest(declared=declared),
                unittest.mock.patch.dict(os.environ, env),
                unittest.mock.patch.object(
                    runner, "declared_test_runner", return_value=declared
                ),
            ):
                os.environ.pop(runner.VITEST_REPORTER_ENV, None)
                with runner._node_test_environment():
                    self.assertEqual(
                        expected, os.environ.get(runner.VITEST_REPORTER_ENV)
                    )
                self.assertNotIn(runner.VITEST_REPORTER_ENV, os.environ)


@unittest.skipIf(NODE is None, "node is not installed")
class RealNodeTests(unittest.TestCase):
    """The reporter in a real ``node --test`` run, attached through NODE_OPTIONS
    exactly as run.py attaches it."""

    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.directory, True)
        (self.directory / "tests").mkdir()
        (self.directory / "tests" / "sample.test.mjs").write_text(
            SAMPLE, encoding="utf-8"
        )
        (self.directory / "tests" / "failing.test.mjs").write_text(
            FAILING, encoding="utf-8"
        )
        self.report = self.directory / "report.jsonl"

    def run_node(self, *files: str, **extra: str) -> subprocess.CompletedProcess[str]:
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("L9_ANALYZE", "NODE_"))}  # fmt: skip
        env.update({"L9_ANALYZE_REPORT": str(self.report),
                    "NODE_OPTIONS": runner.node_test_options(""), **extra})  # fmt: skip
        return subprocess.run([NODE, "--test", *files], cwd=self.directory, env=env,
                              capture_output=True, text=True, timeout=120, check=False)  # fmt: skip

    def lines(self) -> list[dict]:
        return [
            json.loads(line)
            for line in self.report.read_text(encoding="utf-8").splitlines()
        ]

    def test_a_session_line_names_every_test_and_outcome(self) -> None:
        done = self.run_node("tests/sample.test.mjs", "tests/failing.test.mjs")
        self.assertEqual(1, done.returncode)
        [line] = self.lines()
        self.assertEqual(("l9.analyze-pytest-session/v2", "session", "node-test"),
                         (line["schema"], line["role"], line["runner"]))  # fmt: skip
        self.assertEqual(["tests/failing.test.mjs::boom", "tests/sample.test.mjs::c",
                          "tests/sample.test.mjs::group::a", "tests/sample.test.mjs::group::b"],
                         line["items"])  # fmt: skip
        self.assertEqual((4, 0, 2, 1, 0, 1, 1),
                         tuple(line[k] for k in ("selected", "deselected", "passed", "failed",
                                                 "errored", "skipped", "exitstatus")))  # fmt: skip
        self.assertEqual(str(self.directory), line["rootdir"])
        self.assertEqual(["tests/failing.test.mjs::boom"], line["outcomes"]["failed"])

    def test_the_output_and_outcome_are_unchanged(self) -> None:
        reported = self.run_node("tests/sample.test.mjs")
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("L9_ANALYZE", "NODE_"))}  # fmt: skip
        plain = subprocess.run([NODE, "--test", "tests/sample.test.mjs"], cwd=self.directory,
                               env=env, capture_output=True, text=True, timeout=120,
                               check=False)  # fmt: skip

        def stable(text: str) -> list[str]:
            # Timings differ run to run: tap's duration_ms lines, spec's
            # "(0.42ms)" suffixes and its summary line.
            return [
                re.sub(r" \(\d+(?:\.\d+)?ms\)", "", line)
                for line in text.splitlines()
                if "duration_ms" not in line
            ]

        self.assertEqual((0, 0), (plain.returncode, reported.returncode))
        self.assertEqual(stable(plain.stdout), stable(reported.stdout))
        self.assertEqual("", reported.stderr)

    def test_a_nested_run_records_nothing(self) -> None:
        self.run_node("tests/sample.test.mjs", L9_ANALYZE_REPORT_OWNER="1")
        self.assertFalse(self.report.exists())

    def test_a_test_that_runs_the_test_runner_adds_no_session(self) -> None:
        # Website-Bot's logger-test-runner-stderr.test.ts runs `node --test` from
        # a test; the inner run inherits the outer run as the report's owner.
        (self.directory / "inner").mkdir()
        (self.directory / "inner" / "inner.test.mjs").write_text(
            SAMPLE, encoding="utf-8"
        )
        outer = (
            'import test from "node:test";\n'
            'import { spawnSync } from "node:child_process";\n'
            'test("runs the runner", () => {\n'
            '  const done = spawnSync(process.execPath, ["--test", "inner/inner.test.mjs"],'
            ' { encoding: "utf8" });\n'
            "  if (done.status !== 0) throw new Error(done.stdout + done.stderr);\n"
            "});\n"
        )
        (self.directory / "tests" / "outer.test.mjs").write_text(
            outer, encoding="utf-8"
        )
        done = self.run_node("tests/outer.test.mjs")
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        [line] = self.lines()
        self.assertEqual(["tests/outer.test.mjs::runs the runner"], line["items"])


if __name__ == "__main__":
    unittest.main()

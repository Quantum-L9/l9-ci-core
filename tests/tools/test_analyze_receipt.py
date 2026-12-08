"""CORE-RECEIPT (l9-ci-core#447): the Analyze receipt writer and its schema.

``tools/analyze_receipt.py`` reads only the structured report repository
verification wrote (``pytest-sessions.jsonl``, ``test-scope.json``) and the
job's own context. A run is full, partial or failed as pytest recorded it; a
missing or unreadable report is ``counts: unknown`` with a reason and never a
pass. Every receipt the writer builds is valid against
``.l9/core-analyze-receipt.schema.json``, and the stdlib validator agrees with
the schema on what it rejects.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "analyze_receipt.py"
SCHEMA_PATH = ROOT / ".l9" / "core-analyze-receipt.schema.json"


def _load():
    spec = importlib.util.spec_from_file_location("l9_analyze_receipt", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["l9_analyze_receipt"] = module
    spec.loader.exec_module(module)
    return module


receipt_tool = _load()
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
SESSION = "l9.analyze-pytest-session/v1"


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def session(**fields: Any) -> dict[str, Any]:
    line = {
        "schema": SESSION,
        "role": "session",
        "pid": 1,
        "testrunuid": None,
        "xdist": False,
        "selected": 10,
        "deselected": 0,
        "passed": 10,
        "failed": 0,
        "errored": 0,
        "skipped": 0,
        "collection_errors": 0,
        "exitstatus": 0,
    }
    line.update(fields)
    return line


class WriterCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.temp = Path(self.directory.name)
        self.workspace = self.temp / "workspace"
        self.workspace.mkdir()
        git(self.workspace, "init", "-q")
        git(self.workspace, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
            "--allow-empty", "-m", "head")  # fmt: skip
        self.head = git(self.workspace, "rev-parse", "HEAD")
        self.runner_temp = self.temp / "runner"
        self.report = self.runner_temp / receipt_tool.REPORT_DIR
        self.report.mkdir(parents=True)
        self.out = self.temp / "out"
        self.event = self.temp / "event.json"
        self.event.write_text(
            json.dumps({"pull_request": {"base": {"sha": "b" * 40}}}), encoding="utf-8"
        )
        self.core = self.temp / "core"
        self.core.mkdir()
        git(self.core, "init", "-q")
        (self.core / ".github/workflows").mkdir(parents=True)
        (self.core / ".github/workflows/org-ci.yml").write_text(
            "name: x\n", encoding="utf-8"
        )
        git(self.core, "add", ".")
        git(
            self.core,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "c",
        )
        self.core_sha = git(self.core, "rev-parse", "HEAD")
        self.blob = git(
            self.core, "rev-parse", f"{self.core_sha}:.github/workflows/org-ci.yml"
        )

    def env(self, **overrides: str) -> dict[str, str]:
        env = {
            "RECEIPT_REPOSITORY": "Quantum-L9/Consumer",
            "RECEIPT_REVISION": self.head,
            "RECEIPT_WORKSPACE": str(self.workspace),
            "RECEIPT_MATRIX_ID": "org-semgrep",
            "RECEIPT_CLASS": "code",
            "RECEIPT_CLASS_MODE": "off",
            "RECEIPT_JOB_STATUS": "success",
            "RECEIPT_VERIFY_STATUS": "pass",
            "RECEIPT_VERIFY_OUTCOME": "success",
            "RECEIPT_VERIFY_MODE": "required",
            "RECEIPT_VERIFY_FAILURE": "none",
            "CORE_SHA": self.core_sha,
            "GITHUB_RUN_ID": "47960870613",
            "GITHUB_RUN_ATTEMPT": "2",
            "GITHUB_JOB": "analyze",
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_EVENT_PATH": str(self.event),
            "GITHUB_SHA": self.head,
            "GITHUB_WORKFLOW_REF": (
                "Quantum-L9/l9-ci-core/.github/workflows/org-ci.yml@refs/heads/main"
            ),
            "RUNNER_TEMP": str(self.runner_temp),
        }
        env.update(overrides)
        return env

    def write_report(
        self, lines: list[dict[str, Any]], scope: dict[str, Any] | None = None
    ) -> None:
        (self.report / receipt_tool.PYTEST_REPORT_FILE).write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
        )
        self.write_scope(scope or {"phase": "test", "action": "full", "scope_mode": "off",
                                    "reason": "scope off", "selected_files": None,
                                    "total_files": None, "report": "plugin",
                                    "phase_status": "pass"})  # fmt: skip

    def write_scope(self, scope: dict[str, Any]) -> None:
        (self.report / receipt_tool.SCOPE_RECORD_FILE).write_text(
            json.dumps(scope), encoding="utf-8"
        )

    def build(self, **overrides: str) -> dict[str, Any]:
        receipt = receipt_tool.build(self.env(**overrides), self.out, self.core)
        self.assertEqual([], receipt_tool.validate(receipt), receipt)
        jsonschema.validate(receipt, SCHEMA)
        return receipt


class CountsTests(WriterCase):
    def test_a_full_run(self) -> None:
        self.write_report([session()])
        receipt = self.build()
        counts = receipt["counts"]
        self.assertEqual("known", counts["status"])
        self.assertEqual(
            {"collected": 10, "executed": 10, "passed": 10, "failed": 0, "errored": 0,
             "skipped": 0, "deselected": 0},
            {name: counts[name] for name in receipt_tool.COUNT_FIELDS},
        )  # fmt: skip
        self.assertFalse(counts["partial"])
        self.assertEqual("pass", receipt["verdict"]["result"])
        self.assertEqual("full", receipt["selected_suite"]["action"])
        self.assertEqual(self.head, receipt["tested_revision"])
        self.assertEqual("b" * 40, receipt["base"]["sha"])
        self.assertEqual("pull_request.base.sha", receipt["base"]["source"])
        self.assertEqual(self.core_sha, receipt["core_sha"])
        self.assertEqual(self.blob, receipt["workflow_blob"])
        self.assertEqual(".github/workflows/org-ci.yml", receipt["workflow_path"])
        self.assertEqual((47960870613, 2), (receipt["run_id"], receipt["run_attempt"]))
        attached = receipt["raw_report"]["pytest_sessions"]
        self.assertEqual("pytest-sessions.jsonl", attached["file"])
        self.assertTrue((self.out / "pytest-sessions.jsonl").is_file())
        self.assertEqual([], receipt["errors"])

    def test_a_partial_run_by_deselection(self) -> None:
        self.write_report([session(selected=7, deselected=3, passed=7)])
        counts = self.build()["counts"]
        self.assertEqual(
            (10, 7, 3), (counts["collected"], counts["executed"], counts["deselected"])
        )
        self.assertTrue(counts["partial"])

    def test_a_partial_run_that_stopped_early(self) -> None:
        # -x: ten selected, three ran.
        self.write_report([session(passed=2, failed=1, exitstatus=1)])
        counts = self.build(RECEIPT_JOB_STATUS="failure", RECEIPT_VERIFY_STATUS="fail")[
            "counts"
        ]
        self.assertEqual(3, counts["executed"])
        self.assertTrue(counts["partial"])

    def test_a_scoped_run_is_partial(self) -> None:
        self.write_report(
            [session()],
            {"phase": "test-fast", "action": "scoped", "scope_mode": "on", "reason": "mapped",
             "selected_files": 2, "total_files": 40, "report": "plugin", "phase_status": "pass"},
        )  # fmt: skip
        receipt = self.build()
        self.assertTrue(receipt["counts"]["partial"])
        self.assertEqual(
            ("scoped", 2, 40, "test-fast"),
            tuple(receipt["selected_suite"][k] for k in ("action", "selected_files", "total_files", "phase")),
        )  # fmt: skip

    def test_a_failed_run(self) -> None:
        self.write_report(
            [session(passed=6, failed=2, errored=1, skipped=1, exitstatus=1)]
        )
        receipt = self.build(
            RECEIPT_JOB_STATUS="failure",
            RECEIPT_VERIFY_STATUS="fail",
            RECEIPT_VERIFY_FAILURE="command",
        )
        counts = receipt["counts"]
        self.assertEqual(
            (9, 6, 2, 1, 1),
            tuple(
                counts[k]
                for k in ("executed", "passed", "failed", "errored", "skipped")
            ),
        )
        self.assertFalse(counts["partial"])
        self.assertEqual("fail", receipt["verdict"]["result"])
        self.assertEqual("command", receipt["verdict"]["failure_kind"])

    def test_collection_errors_are_errors(self) -> None:
        self.write_report(
            [session(selected=8, passed=8, collection_errors=2, exitstatus=2)]
        )
        counts = self.build(RECEIPT_JOB_STATUS="failure")["counts"]
        self.assertEqual((2, 10), (counts["errored"], counts["executed"]))

    def test_several_sessions_add_up(self) -> None:
        self.write_report(
            [session(), session(selected=5, deselected=1, passed=4, skipped=1)]
        )
        counts = self.build()["counts"]
        self.assertEqual((2, 16, 14, 1), (counts["sessions"], counts["collected"], counts["executed"], counts["deselected"]))  # fmt: skip

    def test_xdist_deselection_comes_from_its_workers(self) -> None:
        uid = "e06fb9ad"
        self.write_report([
            {"schema": SESSION, "role": "worker", "testrunuid": uid, "selected": 4, "deselected": 2},
            {"schema": SESSION, "role": "worker", "testrunuid": uid, "selected": 4, "deselected": 2},
            session(xdist=True, testrunuid=uid, selected=4, deselected=None, passed=4),
        ])  # fmt: skip
        counts = self.build()["counts"]
        self.assertEqual(
            (6, 2, 4), (counts["collected"], counts["deselected"], counts["executed"])
        )

    def test_xdist_without_its_workers_is_unknown(self) -> None:
        self.write_report([session(xdist=True, testrunuid="x", deselected=None)])
        counts = self.build()["counts"]
        self.assertEqual("unknown", counts["status"])
        self.assertIn("deselected", counts["reason"])

    def test_a_skipped_test_phase_is_known_and_partial(self) -> None:
        self.write_scope({"phase": "test-fast", "action": "none", "scope_mode": "on",
                          "reason": "no affected tests", "selected_files": 0, "total_files": 9,
                          "report": "plugin", "phase_status": "pass"})  # fmt: skip
        counts = self.build()["counts"]
        self.assertEqual(
            ("known", 0, True),
            (counts["status"], counts["collected"], counts["partial"]),
        )


class UnknownCountsTests(WriterCase):
    def assertUnknown(self, receipt: dict[str, Any], fragment: str) -> None:
        counts = receipt["counts"]
        self.assertEqual("unknown", counts["status"])
        self.assertIn(fragment, counts["reason"])
        for name in (*receipt_tool.COUNT_FIELDS, "partial"):
            self.assertIsNone(counts[name], name)

    def test_a_missing_report_is_unknown_never_pass(self) -> None:
        # A green job with no structured report: the verdict is the job's, the
        # counts are not invented from it.
        receipt = self.build()
        self.assertUnknown(receipt, "no structured report")
        self.assertEqual("unknown", receipt["selected_suite"]["action"])
        self.assertEqual("pass", receipt["verdict"]["result"])
        self.assertIsNone(receipt["raw_report"]["pytest_sessions"])

    def test_a_phase_that_ran_no_pytest_is_unknown(self) -> None:
        self.write_scope(
            {
                "phase": "test",
                "action": "full",
                "report": "plugin",
                "phase_status": "pass",
            }
        )
        self.assertUnknown(self.build(), "no pytest session")

    def test_a_plugin_that_could_not_load_is_unknown(self) -> None:
        self.write_scope({"phase": "test", "action": "full", "phase_status": "pass",
                          "report": "unavailable: the phase's pytest could not load the report plugin"})  # fmt: skip
        self.assertUnknown(self.build(), "could not load")

    def test_an_unreadable_report_is_unknown_and_named(self) -> None:
        self.write_report([session()])
        with (self.report / receipt_tool.PYTEST_REPORT_FILE).open("a") as stream:
            stream.write("{not json\n")
        receipt = self.build()
        self.assertUnknown(receipt, "line 2")
        self.assertTrue(receipt["errors"])

    def test_a_line_of_another_schema_is_unknown(self) -> None:
        self.write_report([{"schema": "other", "role": "session"}])
        self.assertUnknown(self.build(), "is not l9.analyze-pytest-session/v1")

    def test_skipped_verification_is_not_run(self) -> None:
        receipt = self.build(RECEIPT_VERIFY_OUTCOME="skipped", RECEIPT_VERIFY_STATUS="")
        self.assertEqual("not_run", receipt["selected_suite"]["action"])
        self.assertUnknown(receipt, "no test phase ran")


class ContextTests(WriterCase):
    def test_a_leg_testing_another_head_has_no_base(self) -> None:
        receipt = self.build(GITHUB_SHA="c" * 40)
        self.assertIsNone(receipt["base"]["sha"])
        self.assertIn(
            "does not describe the tested revision", receipt["base"]["reason"]
        )

    def test_merge_group_and_push_bases(self) -> None:
        self.event.write_text(json.dumps({"merge_group": {"base_sha": "d" * 40}}))
        self.assertEqual(
            "d" * 40, self.build(GITHUB_EVENT_NAME="merge_group")["base"]["sha"]
        )
        self.event.write_text(json.dumps({"before": "e" * 40}))
        self.assertEqual("e" * 40, self.build(GITHUB_EVENT_NAME="push")["base"]["sha"])
        self.event.write_text(json.dumps({"before": "0" * 40}))
        base = self.build(GITHUB_EVENT_NAME="push")["base"]
        self.assertIsNone(base["sha"])
        self.assertIn("new branch", base["reason"])

    def test_a_workflow_outside_core_has_no_blob(self) -> None:
        receipt = self.build(
            GITHUB_WORKFLOW_REF="Quantum-L9/Consumer/.github/workflows/ci.yml@refs/heads/main"
        )
        self.assertIsNone(receipt["workflow_blob"])
        self.assertTrue(any("workflow_blob" in error for error in receipt["errors"]))

    def test_cancelled_and_unknown_job_status(self) -> None:
        self.assertEqual(
            "cancelled", self.build(RECEIPT_JOB_STATUS="cancelled")["verdict"]["result"]
        )
        self.assertEqual(
            "unknown", self.build(RECEIPT_JOB_STATUS="")["verdict"]["result"]
        )


class CommandLineTests(WriterCase):
    def run_tool(
        self, *args: str, env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", str(TOOL), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_write_then_validate(self) -> None:
        self.write_report([session()])
        written = self.run_tool(
            "write", "--out", str(self.out), "--core", str(self.core), env=self.env()
        )
        self.assertEqual(0, written.returncode, written.stdout + written.stderr)
        self.assertIn("counts known", written.stdout)
        path = self.out / receipt_tool.RECEIPT_FILE
        jsonschema.validate(json.loads(path.read_text()), SCHEMA)
        checked = self.run_tool("validate", str(path), env=self.env())
        self.assertEqual(0, checked.returncode, checked.stdout)

    def test_a_broken_context_still_writes_a_receipt(self) -> None:
        env = self.env(RECEIPT_REPOSITORY="not a repository")
        written = self.run_tool("write", "--out", str(self.out), env=env)
        self.assertEqual(0, written.returncode, written.stdout + written.stderr)
        self.assertIn("::error title=Analyze receipt::", written.stdout)
        receipt = json.loads((self.out / receipt_tool.RECEIPT_FILE).read_text())
        jsonschema.validate(receipt, SCHEMA)
        self.assertEqual("unknown", receipt["counts"]["status"])
        self.assertTrue(receipt["errors"])

    def test_validate_reports_an_invalid_receipt(self) -> None:
        path = self.temp / "bad.json"
        path.write_text(json.dumps({"schema": receipt_tool.SCHEMA}))
        checked = self.run_tool("validate", str(path), env=self.env())
        self.assertEqual(1, checked.returncode)
        self.assertIn("::error::", checked.stdout)
        path.write_text("{")
        self.assertEqual(
            2, self.run_tool("validate", str(path), env=self.env()).returncode
        )


class SchemaTests(WriterCase):
    def valid(self) -> dict[str, Any]:
        self.write_report([session()])
        return self.build()

    def test_the_schema_is_a_valid_draft_2020_12_schema(self) -> None:
        jsonschema.Draft202012Validator.check_schema(SCHEMA)
        self.assertEqual(receipt_tool.SCHEMA, SCHEMA["properties"]["schema"]["const"])

    def test_the_schema_and_the_validator_name_the_same_fields(self) -> None:
        receipt = self.valid()
        self.assertEqual(set(SCHEMA["required"]), set(receipt))
        self.assertEqual(set(SCHEMA["properties"]), set(receipt))

    def test_the_validator_and_the_schema_reject_the_same_receipts(self) -> None:
        good = self.valid()
        mutations = {
            "known counts with a null": lambda r: r["counts"].__setitem__(
                "passed", None
            ),
            "unknown counts with a number": lambda r: r["counts"].update(
                status="unknown", reason="x"
            ),
            "unknown counts without a reason": lambda r: r["counts"].update(
                {
                    **dict.fromkeys((*receipt_tool.COUNT_FIELDS, "partial")),
                    "status": "unknown",
                    "reason": "",
                }
            ),
            "a short sha": lambda r: r.__setitem__("tested_revision", "abc"),
            "run id zero": lambda r: r.__setitem__("run_id", 0),
            "an unknown action": lambda r: r["selected_suite"].__setitem__(
                "action", "most"
            ),
            "an unknown result": lambda r: r["verdict"].__setitem__("result", "green"),
            "an extra field": lambda r: r.__setitem__("note", "x"),
            "a missing field": lambda r: r.pop("verdict"),
            "a negative count": lambda r: r["counts"].__setitem__("skipped", -1),
            "a bad attachment": lambda r: r["raw_report"].__setitem__(
                "test_scope", {"file": "x"}
            ),
        }
        for name, mutate in mutations.items():
            with self.subTest(mutation=name):
                receipt = copy.deepcopy(good)
                mutate(receipt)
                self.assertTrue(receipt_tool.validate(receipt), name)
                with self.assertRaises(jsonschema.ValidationError):
                    jsonschema.validate(receipt, SCHEMA)


if __name__ == "__main__":
    unittest.main()

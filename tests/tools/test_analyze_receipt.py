"""CORE-RECEIPT (l9-ci-core#447): the Analyze receipt writer and its schema.

``tools/analyze_receipt.py`` reads only the structured report repository
verification wrote (``phases.json``, ``pytest-sessions-<phase>.jsonl``,
``test-scope.json``) and the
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
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["l9_analyze_receipt"] = module
    spec.loader.exec_module(module)
    return module


receipt_tool = _load()
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
# jsonschema.validate, without checking the constant SCHEMA again on every call
# (test_the_schema_is_a_valid_draft_2020_12_schema checks it).
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)
SESSION = "l9.analyze-pytest-session/v1"


def git(root: Path, *args: str) -> str:
    # Throwaway commits: never signed, whatever the developer's git signs, and no
    # background maintenance that could still hold a lock while a test copies them.
    settings = ("-c", "commit.gpgsign=false", "-c", "maintenance.auto=false")
    return subprocess.run(
        ["git", *settings, "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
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


def last_phase_counts(receipt: dict[str, Any]) -> dict[str, Any]:
    """The counts of the receipt's last phase (the test phase)."""
    return receipt["phases"][-1]["counts"]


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

    def write_sessions(self, phase: str, lines: list[dict[str, Any]]) -> Path:
        path = self.report / receipt_tool.phase_report_file(phase)
        path.write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
        )
        return path

    def write_report(
        self, lines: list[dict[str, Any]], scope: dict[str, Any] | None = None
    ) -> None:
        scope = scope or {"phase": "test", "action": "full", "scope_mode": "off",
                          "reason": "scope off", "selected_files": None,
                          "total_files": None, "report": "plugin",
                          "phase_status": "pass"}  # fmt: skip
        self.write_sessions(str(scope.get("phase") or "test"), lines)
        self.write_scope(scope)

    def write_scope(self, scope: dict[str, Any]) -> None:
        """The scope record, and the phase record run.py writes beside it: the
        earlier phases passed with the plugin, the test phase's entry is the
        scope record itself."""
        (self.report / receipt_tool.SCOPE_RECORD_FILE).write_text(
            json.dumps(scope), encoding="utf-8"
        )
        earlier = [
            {"phase": name, "phase_status": "pass", "report": "plugin"}
            for name in ("setup", "validate", "check")
        ]
        final = {"phase": "test", **scope}
        self.write_phases([*earlier, final])

    def write_phases(self, records: list[dict[str, Any]]) -> None:
        (self.report / receipt_tool.PHASES_RECORD_FILE).write_text(
            json.dumps(records), encoding="utf-8"
        )

    def build(self, **overrides: str) -> dict[str, Any]:
        receipt = receipt_tool.build(self.env(**overrides), self.out, self.core)
        self.assertEqual([], receipt_tool.validate(receipt), receipt)
        VALIDATOR.validate(receipt)
        return receipt


class CountsTests(WriterCase):
    def test_a_full_run(self) -> None:
        self.write_report([session()])
        receipt = self.build()
        counts = last_phase_counts(receipt)
        self.assertEqual("known", counts["status"])
        self.assertEqual(
            {"collected": 10, "executed": 10, "passed": 10, "failed": 0, "errored": 0,
             "skipped": 0, "deselected": 0},
            {name: counts[name] for name in receipt_tool.COUNT_FIELDS},
        )  # fmt: skip
        self.assertFalse(counts["partial"])
        # Clean counts are not completeness: nothing independent declares which
        # tests must run (no test roots in Core's pr-classes), so the receipt
        # cannot prove the collection was whole.
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual("unknown", receipt["completeness"]["complete"])
        self.assertIn(".l9/pr-classes.json", receipt["completeness"]["reason"])
        self.assertEqual("full", receipt["selected_suite"]["action"])
        self.assertEqual(self.head, receipt["tested_revision"])
        self.assertEqual("b" * 40, receipt["base"]["sha"])
        self.assertEqual("pull_request.base.sha", receipt["base"]["source"])
        self.assertEqual(self.core_sha, receipt["core_sha"])
        self.assertEqual(self.blob, receipt["workflow_blob"])
        self.assertEqual(".github/workflows/org-ci.yml", receipt["workflow_path"])
        self.assertEqual((47960870613, 2), (receipt["run_id"], receipt["run_attempt"]))
        attached = receipt["phases"][-1]["raw_report"]
        self.assertEqual("pytest-sessions-test.jsonl", attached["file"])
        self.assertTrue((self.out / "pytest-sessions-test.jsonl").is_file())
        self.assertEqual("phases.json", receipt["raw_report"]["phases"]["file"])
        self.assertEqual([], receipt["errors"])

    def test_a_partial_run_by_deselection(self) -> None:
        self.write_report([session(selected=7, deselected=3, passed=7)])
        counts = last_phase_counts(self.build())
        self.assertEqual(
            (10, 7, 3), (counts["collected"], counts["executed"], counts["deselected"])
        )
        self.assertTrue(counts["partial"])

    def test_a_partial_run_that_stopped_early(self) -> None:
        # -x: ten selected, three ran.
        self.write_report([session(passed=2, failed=1, exitstatus=1)])
        counts = last_phase_counts(
            self.build(RECEIPT_JOB_STATUS="failure", RECEIPT_VERIFY_STATUS="fail")
        )
        self.assertEqual(3, counts["executed"])
        self.assertTrue(counts["partial"])

    def test_a_scoped_run_is_partial(self) -> None:
        self.write_report(
            [session()],
            {"phase": "test-fast", "action": "scoped", "scope_mode": "on", "reason": "mapped",
             "selected_files": 2, "total_files": 40, "report": "plugin", "phase_status": "pass"},
        )  # fmt: skip
        receipt = self.build()
        self.assertTrue(last_phase_counts(receipt)["partial"])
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
        counts = last_phase_counts(receipt)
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
        counts = last_phase_counts(self.build(RECEIPT_JOB_STATUS="failure"))
        self.assertEqual((2, 10), (counts["errored"], counts["executed"]))

    def test_several_sessions_add_up(self) -> None:
        self.write_report(
            [session(), session(selected=5, deselected=1, passed=4, skipped=1)]
        )
        counts = last_phase_counts(self.build())
        self.assertEqual((2, 16, 14, 1), (counts["sessions"], counts["collected"], counts["executed"], counts["deselected"]))  # fmt: skip

    def test_xdist_deselection_comes_from_its_workers(self) -> None:
        uid = "e06fb9ad"
        self.write_report([
            {"schema": SESSION, "role": "worker", "testrunuid": uid, "selected": 4, "deselected": 2},
            {"schema": SESSION, "role": "worker", "testrunuid": uid, "selected": 4, "deselected": 2},
            session(xdist=True, testrunuid=uid, selected=4, deselected=None, passed=4),
        ])  # fmt: skip
        counts = last_phase_counts(self.build())
        self.assertEqual(
            (6, 2, 4), (counts["collected"], counts["deselected"], counts["executed"])
        )

    def test_xdist_without_its_workers_is_unknown(self) -> None:
        self.write_report([session(xdist=True, testrunuid="x", deselected=None)])
        counts = last_phase_counts(self.build())
        self.assertEqual("unknown", counts["status"])
        self.assertIn("deselected", counts["reason"])

    def test_a_skipped_test_phase_is_known_and_partial(self) -> None:
        self.write_scope({"phase": "test-fast", "action": "none", "scope_mode": "on",
                          "reason": "no affected tests", "selected_files": 0, "total_files": 9,
                          "report": "plugin", "phase_status": "pass"})  # fmt: skip
        counts = last_phase_counts(self.build())
        self.assertEqual(
            ("known", 0, True),
            (counts["status"], counts["collected"], counts["partial"]),
        )


class UnknownCountsTests(WriterCase):
    def assertUnknown(self, receipt: dict[str, Any], fragment: str) -> None:
        counts = last_phase_counts(receipt)
        self.assertEqual("unknown", counts["status"])
        self.assertIn(fragment, counts["reason"])
        for name in (*receipt_tool.COUNT_FIELDS, "partial"):
            self.assertIsNone(counts[name], name)

    def test_a_missing_report_is_unknown_never_pass(self) -> None:
        # A green job with no structured report: the verdict is the job's, the
        # counts are not invented from it.
        receipt = self.build()
        self.assertEqual([], receipt["phases"])
        self.assertIn("no phase record", receipt["phases_reason"])
        self.assertEqual("unknown", receipt["selected_suite"]["action"])
        self.assertEqual("success", receipt["verdict"]["job_status"])
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertIsNone(receipt["raw_report"]["phases"])

    def test_a_phase_that_ran_no_pytest_is_unknown(self) -> None:
        self.write_scope(
            {
                "phase": "test",
                "action": "full",
                "report": "plugin",
                "phase_status": "pass",
            }
        )
        self.assertUnknown(self.build(), "ran no pytest or unittest session")

    def test_a_plugin_that_could_not_load_is_unknown(self) -> None:
        self.write_scope({"phase": "test", "action": "full", "phase_status": "pass",
                          "report": "unavailable: the phase's pytest could not load the report plugin"})  # fmt: skip
        self.assertUnknown(self.build(), "could not load")

    def test_an_unreadable_report_is_unknown_and_named(self) -> None:
        self.write_report([session()])
        with (self.report / receipt_tool.phase_report_file("test")).open("a") as stream:
            stream.write("{not json\n")
        receipt = self.build()
        self.assertUnknown(receipt, "line 2")
        self.assertTrue(receipt["errors"])

    def test_a_line_of_another_schema_is_unknown(self) -> None:
        self.write_report([{"schema": "other", "role": "session"}])
        self.assertUnknown(self.build(), "is not one of")

    def test_skipped_verification_is_not_run(self) -> None:
        receipt = self.build(RECEIPT_VERIFY_OUTCOME="skipped", RECEIPT_VERIFY_STATUS="")
        self.assertEqual("not_run", receipt["selected_suite"]["action"])
        self.assertEqual([], receipt["phases"])
        self.assertEqual("repository verification skipped", receipt["phases_reason"])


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
        self.assertEqual([], receipt["phases"])
        self.assertIn("could not be built", receipt["phases_reason"])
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
            "known counts with a null": lambda r: r["phases"][-1]["counts"].__setitem__(
                "passed", None
            ),
            "unknown counts with a number": lambda r: r["phases"][-1]["counts"].update(
                status="unknown", reason="x"
            ),
            "unknown counts without a reason": lambda r: r["phases"][-1][
                "counts"
            ].update(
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
            "a negative count": lambda r: r["phases"][-1]["counts"].__setitem__(
                "skipped", -1
            ),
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


class InProcessCase(WriterCase):
    """The command line in this process, so its paths are measured as well."""

    def main(self, *argv: str, **env: str) -> tuple[int, str]:
        import contextlib
        import io
        import os
        from unittest import mock

        stdout = io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env(**env), clear=True),
            contextlib.redirect_stdout(stdout),
        ):
            code = receipt_tool.main(list(argv))
        return code, stdout.getvalue()

    def receipt(self) -> dict[str, Any]:
        return json.loads((self.out / receipt_tool.RECEIPT_FILE).read_text())


class InProcessCommandLineTests(InProcessCase):
    def test_write_a_known_receipt_and_its_summary(self) -> None:
        self.write_report([session(selected=4, deselected=1, passed=4)])
        summary = self.temp / "summary.md"
        summary.write_text("")
        code, out = self.main("write", "--out", str(self.out), "--core", str(self.core),
                              GITHUB_STEP_SUMMARY=str(summary))  # fmt: skip
        self.assertEqual(0, code)
        self.assertIn("collected 5", out)
        self.assertIn("partial", out)
        self.assertIn("completeness unknown: Core's .l9/pr-classes.json", out)
        self.assertIn("Analyze receipt:", summary.read_text())
        jsonschema.validate(self.receipt(), SCHEMA)

    def test_write_an_unknown_receipt_names_the_reason(self) -> None:
        code, out = self.main("write", "--out", str(self.out))
        self.assertEqual(0, code)
        self.assertIn("no phases (no phase record", out)
        self.write_phases(
            [{"phase": "validate", "phase_status": "pass", "report": "plugin"}]
        )
        code, out = self.main("write", "--out", str(self.out))
        self.assertIn(
            "phase validate (pass): counts unknown (no structured report", out
        )
        receipt = self.receipt()
        self.assertIsNone(receipt["workflow_blob"])  # no Core checkout given
        self.assertTrue(any("no Core checkout" in error for error in receipt["errors"]))

    def test_an_unbuildable_receipt_falls_back(self) -> None:
        code, out = self.main(
            "write",
            "--out",
            str(self.out),
            GITHUB_RUN_ID="zero",
            GITHUB_RUN_ATTEMPT="x",
        )
        self.assertEqual(0, code)
        self.assertIn("::error title=Analyze receipt::", out)
        receipt = self.receipt()
        jsonschema.validate(receipt, SCHEMA)
        self.assertEqual((1, 1), (receipt["run_id"], receipt["run_attempt"]))
        self.assertEqual([], receipt["phases"])
        self.assertIn("could not be built", receipt["phases_reason"])

    def test_a_receipt_that_cannot_be_written_fails(self) -> None:
        blocker = self.temp / "file"
        blocker.write_text("")
        code, out = self.main("write", "--out", str(blocker / "out"))
        self.assertEqual(1, code)
        self.assertIn("no receipt could be written", out)

    def test_an_invalid_build_is_replaced_by_the_fallback(self) -> None:
        from unittest import mock

        self.write_report([session()])
        with mock.patch.object(receipt_tool, "validate", side_effect=[["bad"], []]):
            code, out = self.main("write", "--out", str(self.out))
        self.assertEqual(0, code)
        self.assertIn("::error title=Analyze receipt::bad", out)
        self.assertEqual([], self.receipt()["phases"])

    def test_validate_in_process(self) -> None:
        self.write_report([session()])
        self.main("write", "--out", str(self.out), "--core", str(self.core))
        path = self.out / receipt_tool.RECEIPT_FILE
        self.assertEqual(0, self.main("validate", str(path))[0])
        path.write_text(json.dumps([]))
        code, out = self.main("validate", str(path))
        self.assertEqual(1, code)
        self.assertIn("a receipt is a JSON object", out)
        self.assertEqual(2, self.main("validate", str(self.temp / "absent.json"))[0])


class JobIdentityTests(InProcessCase):
    """The job that wrote the receipt, in its own document beside it
    (docs/specs/RECEIPT-JOB-IDENTITY-AND-RUNNERS.md, slice 1)."""

    CHECK_RUN = "162416300907"

    def write(self, **env: str) -> str:
        self.write_report([session()])
        code, out = self.main(
            "write", "--out", str(self.out), "--core", str(self.core),
            **{"GITHUB_REPOSITORY": "Quantum-L9/l9-ci-core",
               "RECEIPT_CHECK_RUN_ID": self.CHECK_RUN, **env},
        )  # fmt: skip
        self.assertEqual(0, code, out)
        return out

    def path(self) -> Path:
        return self.out / receipt_tool.JOB_FILE

    def check(self) -> tuple[int, str]:
        return self.main("validate", str(self.out / receipt_tool.RECEIPT_FILE))

    def test_the_job_is_named_beside_the_receipt(self) -> None:
        import hashlib

        out = self.write()
        raw = (self.out / receipt_tool.RECEIPT_FILE).read_bytes()
        self.assertEqual(
            {
                "schema": "l9.core-analyze-receipt-job/v1",
                # The run's repository, not the one a nightly leg tested.
                "run_repository": "Quantum-L9/l9-ci-core",
                "run_id": 47960870613,
                "run_attempt": 2,
                "check_run_id": 162416300907,
                "receipt_sha256": hashlib.sha256(raw).hexdigest(),
            },
            json.loads(self.path().read_text()),
        )
        self.assertEqual("Quantum-L9/Consumer", self.receipt()["repository"])
        self.assertIn(f"job identity: check run {self.CHECK_RUN}", out)
        self.assertEqual(0, self.check()[0])

    def test_the_receipt_itself_does_not_change(self) -> None:
        """Byte for byte: a deployed v4 reader refuses any key it does not know."""
        self.write()
        named = (self.out / receipt_tool.RECEIPT_FILE).read_bytes()
        self.path().unlink()
        self.write(RECEIPT_CHECK_RUN_ID="")
        self.assertFalse(self.path().exists())
        self.assertEqual(named, (self.out / receipt_tool.RECEIPT_FILE).read_bytes())
        VALIDATOR.validate(json.loads(named))
        # An older receipt has no identity and is as valid as before.
        self.assertEqual(0, self.check()[0])

    def test_nothing_is_guessed_when_the_runner_names_no_job(self) -> None:
        for env in (
            {"RECEIPT_CHECK_RUN_ID": ""},
            {"RECEIPT_CHECK_RUN_ID": "0"},
            {"RECEIPT_CHECK_RUN_ID": "1.62416300907E+11"},
            {"GITHUB_REPOSITORY": ""},
            {"GITHUB_RUN_ID": "zero"},
        ):
            with self.subTest(env=env):
                out = self.write(**env)
                self.assertIn("job identity not recorded", out)
                self.assertFalse(self.path().exists())

    def test_an_identity_that_cannot_be_written_never_fails_the_job(self) -> None:
        self.path().mkdir(parents=True)
        self.assertIn("job identity not recorded (", self.write())

    def test_validate_refuses_an_identity_of_another_receipt(self) -> None:
        self.write()
        good = json.loads(self.path().read_text())
        for change, fragment in (
            ({"receipt_sha256": "0" * 64}, "another receipt's"),
            ({"run_id": 1}, "run_id is not the receipt's"),
            ({"run_attempt": 1}, "run_attempt is not the receipt's"),
            ({"check_run_id": "162416300907"}, "check_run_id must be"),
            ({"schema": "l9.core-analyze-receipt-job/v2"}, "schema must be"),
            ({"job": "analyze"}, "must hold exactly"),
        ):
            with self.subTest(change=change):
                self.path().write_text(json.dumps({**good, **change}))
                code, out = self.check()
                self.assertEqual(1, code)
                self.assertIn(fragment, out)
        self.path().write_text("{")
        code, out = self.check()
        self.assertEqual(1, code)
        self.assertIn("job identity unreadable", out)


class ContextEdgeTests(WriterCase):
    def test_a_workspace_without_git_has_no_tested_revision(self) -> None:
        bare = self.temp / "bare"
        bare.mkdir()
        receipt = self.build(RECEIPT_WORKSPACE=str(bare))
        self.assertIsNone(receipt["tested_revision"])
        self.assertEqual("tested revision unknown", receipt["base"]["reason"])
        self.assertTrue(any("no readable HEAD" in error for error in receipt["errors"]))

    def test_an_unreadable_or_odd_event_payload_has_no_base(self) -> None:
        for content in (
            "{",
            "[]",
            json.dumps({"pull_request": {"base": {"sha": "short"}}}),
        ):
            with self.subTest(content=content):
                self.event.write_text(content)
                base = self.build()["base"]
                self.assertIsNone(base["sha"])
        base = self.build(GITHUB_EVENT_PATH="")["base"]
        self.assertIsNone(base["sha"])
        base = self.build(GITHUB_EVENT_PATH=str(self.temp / "absent.json"))["base"]
        self.assertIsNone(base["sha"])

    def test_other_events_have_no_base(self) -> None:
        base = self.build(GITHUB_EVENT_NAME="workflow_dispatch")["base"]
        self.assertEqual((None, None), (base["sha"], base["source"]))
        self.assertIn("workflow_dispatch", base["reason"])

    def test_workflow_refs_that_name_no_core_file(self) -> None:
        cases = {
            "garbage": "workflow ref unreadable",
            "Quantum-L9/l9-ci-core/.github/workflows/absent.yml@refs/heads/main": "is not in Core",
        }
        for ref, fragment in cases.items():
            with self.subTest(ref=ref):
                receipt = self.build(GITHUB_WORKFLOW_REF=ref)
                self.assertIsNone(receipt["workflow_blob"])
                self.assertTrue(
                    any(fragment in error for error in receipt["errors"]),
                    receipt["errors"],
                )

    def test_a_called_workflow_is_named_by_its_own_ref(self) -> None:
        # A repository's own night (AGENTS.md section 113): GITHUB_WORKFLOW_REF is
        # the calling file's, and the job states the called one.
        own = self.build()
        called = self.build(
            GITHUB_WORKFLOW_REF="Quantum-L9/x/.github/workflows/l9-nightly.yml@main",
            RECEIPT_WORKFLOW_REF=self.env()["GITHUB_WORKFLOW_REF"],
        )
        self.assertIsNotNone(called["workflow_blob"])
        for field in ("workflow_path", "workflow_blob", "errors"):
            self.assertEqual(own[field], called[field])

    def test_a_bad_core_sha_is_recorded_as_null(self) -> None:
        receipt = self.build(CORE_SHA="not-a-sha")
        self.assertIsNone(receipt["core_sha"])
        self.assertIsNone(receipt["workflow_blob"])

    def test_a_malformed_scope_record_is_an_error(self) -> None:
        (self.report / receipt_tool.SCOPE_RECORD_FILE).write_text("{")
        receipt = self.build()
        self.assertTrue(
            any("test-scope.json unreadable" in error for error in receipt["errors"])
        )
        self.assertEqual("unknown", receipt["selected_suite"]["action"])

    def test_a_scope_record_with_odd_values_is_normalised(self) -> None:
        self.write_scope({"action": "most", "phase": 3, "scope_mode": None, "reason": 1,
                          "selected_files": -1, "total_files": "x", "report": "plugin",
                          "selection": "maybe"})  # fmt: skip
        suite = self.build()["selected_suite"]
        self.assertEqual(
            {"action": "unknown", "phase": None, "scope_mode": None, "selection": None,
             "selected_files": None, "total_files": None, "reason": None},
            suite,
        )  # fmt: skip

    def test_a_session_missing_a_count_is_unknown(self) -> None:
        line = session()
        del line["passed"]
        self.write_report([line])
        counts = last_phase_counts(self.build())
        self.assertEqual("unknown", counts["status"])
        self.assertIn("passed", counts["reason"])

    def test_a_line_without_a_role_is_unknown(self) -> None:
        self.write_report([{"schema": SESSION, "role": "other"}])
        self.assertIn("no known role", last_phase_counts(self.build())["reason"])

    def test_blank_lines_are_ignored(self) -> None:
        self.write_report([session()])
        with (self.report / receipt_tool.phase_report_file("test")).open("a") as stream:
            stream.write("\n")
        self.assertEqual("known", last_phase_counts(self.build())["status"])


class ValidatorBranchTests(WriterCase):
    """Each rule of the validator rejects exactly what the schema rejects."""

    def setUp(self) -> None:
        super().setUp()
        self.write_report([session()])
        self.good = self.build()

    def assertRejected(self, mutate: Any, fragment: str) -> None:
        receipt = copy.deepcopy(self.good)
        mutate(receipt)
        problems = receipt_tool.validate(receipt)
        self.assertTrue(any(fragment in problem for problem in problems), problems)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(receipt, SCHEMA)

    def test_each_rule(self) -> None:
        unknown = {**dict.fromkeys((*receipt_tool.COUNT_FIELDS, "partial")), "status": "unknown", "reason": "r", "sessions": None}  # fmt: skip
        cases = [
            (lambda r: r.__setitem__("schema", "other"), "schema must be"),
            (lambda r: r.__setitem__("repository", "x"), "owner/name"),
            (lambda r: r.__setitem__("run_attempt", True), "run_attempt must be"),
            (lambda r: r.__setitem__("job", 1), "job must be a string"),
            (lambda r: r.__setitem__("workflow_path", 1), "workflow_path must be"),
            (lambda r: r.__setitem__("base", {"sha": None}), "base must hold"),
            (lambda r: r["base"].__setitem__("sha", "short"), "base.sha"),
            (lambda r: r["base"].__setitem__("source", 1), "base.source"),
            (lambda r: r.__setitem__("selected_suite", {}), "selected_suite must hold"),
            (
                lambda r: r["selected_suite"].__setitem__("phase", 1),
                "selected_suite.phase",
            ),
            (
                lambda r: r["selected_suite"].__setitem__("total_files", -1),
                "selected_suite.total_files",
            ),
            (
                lambda r: r["phases"][-1].__setitem__("counts", {}),
                "phases[3].counts must hold",
            ),
            (lambda r: r.__setitem__("phases", {}), "phases must be a list"),
            (
                lambda r: r["phases"][0].__setitem__("status", "green"),
                "phases[0].status",
            ),
            (lambda r: r["phases"][0].__setitem__("phase", "Setup"), "phases[0].phase"),
            (lambda r: r["phases"][0].pop("report"), "phases[0] must hold"),
            (
                lambda r: r.__setitem__("phases_reason", "x"),
                "phases_reason must be null",
            ),
            (
                lambda r: r.update(phases=[], phases_reason=None),
                "phases_reason must say why",
            ),
            (
                lambda r: r["phases"][-1]["counts"].__setitem__("status", "maybe"),
                "phases[3].counts.status",
            ),
            (
                lambda r: r["phases"][-1]["counts"].__setitem__("sessions", None),
                "phases[3].counts.sessions",
            ),
            (
                lambda r: r["phases"][-1]["counts"].__setitem__("partial", None),
                "phases[3].counts.partial",
            ),
            (
                lambda r: r["phases"][-1]["counts"].__setitem__("reason", 1),
                "phases[3].counts.reason",
            ),
            (
                lambda r: r["phases"][0].__setitem__(
                    "counts", {**unknown, "sessions": -1}
                ),
                "phases[0].counts.sessions",
            ),
            (
                lambda r: r["phases"][0].__setitem__(
                    "counts", {**unknown, "partial": True}
                ),
                "phases[0].counts.partial",
            ),
            (lambda r: r.__setitem__("verdict", {}), "verdict must hold"),
            (lambda r: r["verdict"].__setitem__("job_status", 1), "verdict.job_status"),
            (lambda r: r.__setitem__("raw_report", {}), "raw_report must hold"),
            (
                lambda r: r["raw_report"].__setitem__(
                    "phases", {"file": "x", "sha256": "0", "bytes": 1}
                ),
                "raw_report.phases",
            ),  # fmt: skip
            (lambda r: r.__setitem__("errors", [1]), "errors must be"),
        ]
        for mutate, fragment in cases:
            with self.subTest(rule=fragment):
                self.assertRejected(mutate, fragment)


class PhaseTests(WriterCase):
    """v2 (CTO answer (a)): every phase that ran is listed with its own counts."""

    def test_a_phase_name_is_never_a_path(self) -> None:
        for name in ("../test", "test/x", "Test", ""):
            with self.subTest(name=name), self.assertRaises(ValueError):
                receipt_tool.phase_report_file(name)

    def test_only_listed_session_files_are_read(self) -> None:
        self.write_report([session(selected=2, passed=2)])
        (self.report / "pytest-sessions-Bad.jsonl").write_text("x\n")
        (self.report / "pytest-sessions-dir.jsonl").mkdir()
        (self.report / "notes.txt").write_text("x\n")
        files = receipt_tool.session_files(self.report)
        self.assertEqual({"test"}, set(files))
        self.assertEqual({}, receipt_tool.session_files(self.report / "absent"))

    def test_each_phase_has_its_own_counts(self) -> None:
        self.write_sessions("validate", [session(selected=3, passed=3)])
        self.write_report([session(selected=7, passed=6, failed=1, exitstatus=1)])
        receipt = self.build(RECEIPT_JOB_STATUS="failure")
        by_phase = {entry["phase"]: entry for entry in receipt["phases"]}
        self.assertEqual(["setup", "validate", "check", "test"], list(by_phase))
        self.assertEqual(3, by_phase["validate"]["counts"]["executed"])
        self.assertEqual((7, 1), (by_phase["test"]["counts"]["executed"], by_phase["test"]["counts"]["failed"]))  # fmt: skip
        self.assertEqual(
            "pytest-sessions-validate.jsonl", by_phase["validate"]["raw_report"]["file"]
        )

    def test_a_phase_with_no_structured_report_is_listed_unknown_never_omitted(
        self,
    ) -> None:
        # .github's repo-validate runs `python3 -m unittest`: no pytest session.
        self.write_report([session()])
        receipt = self.build()
        validate = next(
            entry for entry in receipt["phases"] if entry["phase"] == "validate"
        )
        self.assertEqual("pass", validate["status"])
        self.assertEqual("unknown", validate["counts"]["status"])
        self.assertIn("no structured report", validate["counts"]["reason"])
        self.assertIn("unittest", validate["counts"]["reason"])
        self.assertIsNone(validate["raw_report"])
        self.assertEqual("known", last_phase_counts(receipt)["status"])

    def test_phases_after_a_failure_are_not_run(self) -> None:
        self.write_phases([
            {"phase": "setup", "phase_status": "pass", "report": "plugin"},
            {"phase": "validate", "phase_status": "fail", "report": "plugin"},
            {"phase": "check", "phase_status": "not_run", "report": None},
            {"phase": "test", "phase_status": "not_run", "report": None},
        ])  # fmt: skip
        receipt = self.build(RECEIPT_JOB_STATUS="failure")
        statuses = [
            (e["phase"], e["status"], e["counts"]["status"]) for e in receipt["phases"]
        ]
        self.assertEqual(
            [("setup", "pass", "unknown"), ("validate", "fail", "unknown"),
             ("check", "not_run", "unknown"), ("test", "not_run", "unknown")],
            statuses,
        )  # fmt: skip
        self.assertIn("did not run", receipt["phases"][2]["counts"]["reason"])

    def stopped_scope(self, **stopped: Any) -> dict[str, Any]:
        return {"phase": "test", "action": "nightly", "whole_suite": "nightly",
                "scope_mode": "on", "report": "plugin", "phase_status": "not_run",
                "reason": "tests stopped at 120 s", "stopped": stopped}  # fmt: skip

    def test_a_phase_stopped_at_its_ceiling_is_not_reported_as_never_run(self) -> None:
        # l9-semantic-compiler-engine, 2026-12-25..29: the receipt said "the phase
        # did not run (an earlier phase failed or the job stopped)" of a phase
        # that ran 120 s.
        self.write_report(
            [session(selected=7300, passed=412, exitstatus=2)],
            self.stopped_scope(ceiling_seconds=120, elapsed_seconds=121.0, passed=412),
        )
        receipt = self.build()
        entry = receipt["phases"][-1]
        self.assertEqual("not_run", entry["status"])
        self.assertEqual("unknown", entry["counts"]["status"])
        reason = entry["counts"]["reason"]
        self.assertTrue(reason.startswith(receipt_tool.STOPPED_AT_CEILING), reason)
        self.assertIn("of 120 s; 412 test(s) had passed", reason)
        self.assertNotIn("did not run", reason)
        self.assertIn(reason, receipt_tool._phase_summary(entry))
        # Never a pass, and exactly the receipt a stop gave before.
        rows = {row["id"]: row for row in receipt["obligations"]}
        self.assertEqual("unknown", rows["tests_passed"]["status"])
        self.assertEqual(receipt_tool.DEFERRED, rows["tests_passed"]["detail"])
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual("nightly", receipt["selected_suite"]["action"])

    def test_a_stop_with_no_count_says_the_count_is_unknown(self) -> None:
        for stopped in ({}, {"ceiling_seconds": 120, "passed": None}, {"passed": "x"}):
            with self.subTest(stopped=stopped):
                self.write_report([], self.stopped_scope(**stopped))
                reason = self.build()["phases"][-1]["counts"]["reason"]
                self.assertIn("how many tests had passed is unknown", reason)
                self.assertNotIn("did not run", reason)

    def test_a_stop_says_how_many_selected_tests_never_ran(self) -> None:
        for not_run, words in (
            (6888, "412 test(s) had passed and 6888 selected test(s) never ran"),
            (0, "412 test(s) had passed and 0 selected test(s) never ran"),
            (None, "and how many selected tests never ran is unknown"),
        ):
            with self.subTest(not_run=not_run):
                scope = self.stopped_scope(
                    ceiling_seconds=120, passed=412, not_run=not_run
                )
                self.write_report([], scope)
                self.assertIn(words, self.build()["phases"][-1]["counts"]["reason"])

    def test_a_stop_changes_no_verdict_beside_its_wording(self) -> None:
        with_stop = self.stopped_scope(ceiling_seconds=120, passed=412)
        without = {k: v for k, v in with_stop.items() if k != "stopped"}
        receipts = []
        for scope in (with_stop, without):
            self.write_report([session(selected=9, passed=4, exitstatus=2)], scope)
            receipts.append(self.build())
        new, old = receipts
        self.assertIn("did not run", old["phases"][-1]["counts"]["reason"])
        for field in ("obligations", "verdict", "selected_suite", "completeness"):
            self.assertEqual(old[field], new[field], field)
        self.assertEqual(
            [(e["phase"], e["status"], e["counts"]["status"]) for e in old["phases"]],
            [(e["phase"], e["status"], e["counts"]["status"]) for e in new["phases"]],
        )

    def test_an_unfinished_phase_is_unknown(self) -> None:
        self.write_phases(
            [{"phase": "test", "phase_status": "running", "report": "plugin"}]
        )
        entry = self.build()["phases"][0]
        self.assertEqual("unknown", entry["status"])
        self.assertIn("did not finish", entry["counts"]["reason"])

    def test_a_malformed_phase_record_is_reported(self) -> None:
        (self.report / receipt_tool.PHASES_RECORD_FILE).write_text("{")
        receipt = self.build()
        self.assertEqual([], receipt["phases"])
        self.assertIn("unreadable", receipt["phases_reason"])
        self.write_phases([{"phase": "Not A Phase"}, "x"])
        self.assertIn("names no phase", self.build()["phases_reason"])

    def test_a_skipped_phase_reported_as_not_run_is_never_pass(self) -> None:
        self.write_phases(
            [
                {"phase": "setup", "phase_status": "pass", "report": "plugin"},
                {"phase": "validate", "phase_status": "pass", "report": "plugin"},
                {"phase": "check", "phase_status": "pass", "report": "plugin"},
                {"phase": "test", "phase_status": "not_run", "report": None},
            ]
        )
        receipt = self.build()
        status = {entry["phase"]: entry["status"] for entry in receipt["phases"]}
        self.assertEqual("not_run", status["test"])
        self.assertNotEqual("pass", status["test"])

    def test_a_malformed_contract_phase_status_is_not_a_pass(self) -> None:
        self.write_phases(
            [{"phase": "validate", "phase_status": "green", "report": "plugin"}]
        )
        receipt = self.build()
        self.assertEqual("unknown", receipt["phases"][0]["status"])
        self.assertNotEqual("pass", receipt["phases"][0]["status"])

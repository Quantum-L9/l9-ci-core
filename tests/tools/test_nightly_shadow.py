"""The nightly sink's shadow evaluation (CICV-A2).

REHEARSAL. The fixtures under tests/fixtures/nightly-shadow are genuine: the
observation artifacts of three legs of the natural nightly sink run 49089340838
(attempt 1), byte for byte, with the digests GitHub reported recorded in
SOURCE.json. The evaluator and Harness are replaced by a runner that keeps
their documented contracts (exit codes, output files). Real-tool operation is
witnessed only by a natural hosted sink run (CTO ANSWER CICV-M4).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "nightly_shadow.py"
FIXTURES = ROOT / "tests" / "fixtures" / "nightly-shadow"
RUN = FIXTURES / "run-49089340838-1"
PLAN = FIXTURES / "plan-49089340838.json"
WORKFLOW = ROOT / ".github" / "workflows" / "nightly-sink.yml"


def _load():
    spec = importlib.util.spec_from_file_location("l9_nightly_shadow", TOOL)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["l9_nightly_shadow"] = module
    spec.loader.exec_module(module)
    return module


shadow = _load()


class FakeTools:
    """l9-harness and l9-assurance, reduced to their contracts."""

    def __init__(self, **faults: Any) -> None:
        self.faults = faults
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.evaluations = 0
        self.projections: list[str] = []

    def __call__(
        self, executable: str, args: Sequence[str]
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((executable, tuple(args)))
        value = dict(zip(args[::1], list(args[1:]) + [""]))

        def done(code: int, stdout: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess([executable, *args], code, stdout, "")

        if executable == "l9-ci":
            self.projections.append(value["--input"])
            code = self.faults.get("project", 0)
            if code == 0:
                Path(value["--output"]).write_text(json.dumps(
                    {"execution": {"completedAt": value["--completed-at"]}}))  # fmt: skip
            return done(code)
        if executable == "harness":
            command = args[1]
            if command == "collect":
                code = self.faults.get("collect", 0)
                if code in (0, 10):
                    Path(value["--output"]).write_text('{"counts": {"invalid": 0}}\n')
                return done(code)
            if command == "replay":
                return done(self.faults.get("replay", 0))
            if command == "package":
                body = b"zip"
                if self.faults.get("package_nondeterministic") and Path(
                    value["--output"]
                ).name.endswith("2.zip"):
                    body = b"zip-other"
                Path(value["--output"]).write_bytes(body)
                return done(0)
        if args[:2] == ["evidence", "admit"] or tuple(args[:2]) == (
            "evidence",
            "admit",
        ):
            out = Path(value["--output"])
            (out / "accepted").mkdir(parents=True, exist_ok=True)
            rejected = self.faults.get("rejected", 0)
            (out / "admission-report.json").write_text(
                json.dumps(
                    {
                        "accepted": ["a"],
                        "rejectedCount": rejected,
                        "quarantinedCount": 0,
                    }
                )
            )
            return done(self.faults.get("admit", 0))
        if args[0] == "evaluate":
            self.evaluations += 1
            verdict = self.faults.get("verdict", "fail")
            exit_code = self.faults.get(
                "evaluate", {"pass": 0, "fail": 20, "indeterminate": 30}[verdict]
            )
            out = Path(value["--output"])
            out.mkdir(parents=True, exist_ok=True)
            decision = {
                "verdict": verdict,
                "decisionId": "d",
                "controlResults": self.faults.get(
                    "controls",
                    [
                        {
                            "controlId": "SDK_VALIDATION",
                            "status": "pass",
                            "reasons": [{"code": "CONTROL_REQUIREMENT_SATISFIED"}],
                        }
                    ],
                ),
            }
            if self.faults.get("nondeterministic") and self.evaluations % 2 == 0:
                decision["decisionId"] = "other"
            (out / "decision.json").write_text(json.dumps(decision, sort_keys=True))
            return done(exit_code)
        if args[0] == "verify":
            valid = not self.faults.get("unverified")
            return done(
                0 if valid else 1, json.dumps({"valid": valid, "digest": "sha256:dd"})
            )
        raise AssertionError(f"unexpected call {executable} {args}")


class ShadowCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="l9-shadow-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.artifacts = self.tmp / "artifacts"
        shutil.copytree(
            RUN, self.artifacts, ignore=shutil.ignore_patterns("SOURCE.json")
        )
        self.matrix = json.loads(PLAN.read_text(encoding="utf-8"))

    def evaluate(self, tools: FakeTools | None = None) -> dict[str, Any]:
        return shadow.evaluate(self.matrix, self.artifacts, "1", "assurance", "harness",
                               self.tmp / "out", tools or FakeTools())  # fmt: skip

    def by_repo(self, result: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {r["repository"]: r for r in result["subjects"] if r.get("repository")}


class GenuineFixtureTests(ShadowCase):
    def test_the_fixtures_are_the_artifacts_github_served(self) -> None:
        source = json.loads((RUN / "SOURCE.json").read_text(encoding="utf-8"))
        self.assertEqual((49089340838, 1), (source["run_id"], source["run_attempt"]))
        for name, entry in source["artifacts"].items():
            for member, digest in entry["files"].items():
                data = (RUN / name / member).read_bytes()
                self.assertEqual(
                    digest, "sha256:" + hashlib.sha256(data).hexdigest(), member
                )

    def test_each_subject_is_bound_from_the_plan_and_evaluated_twice(self) -> None:
        tools = FakeTools()
        result = self.evaluate(tools)
        records = self.by_repo(result)
        self.assertEqual(3, len(records))
        harness = records["Quantum-L9/l9-harness"]
        self.assertEqual(
            "c0d16f4312df646f10a95c915574401e5f776af3", harness["revision"]
        )
        self.assertEqual(
            "2026-12-13T08:52:26Z", harness["evaluationTime"]
        )  # the latest completedAt
        self.assertEqual(3, len(harness["observations"]))
        self.assertTrue(harness["replayByteIdentical"])
        subject = json.loads(
            (self.tmp / "out/subjects/quantum-l9-l9-harness/subject.json").read_text()
        )
        self.assertEqual(
            "c0d16f4312df646f10a95c915574401e5f776af3", subject["revision"]["commit"]
        )
        evaluations = [c for c in tools.calls if c[1][0] == "evaluate"]
        self.assertEqual(6, len(evaluations))
        self.assertTrue(all("--evaluation-time" in c[1] for c in evaluations))

    def test_a_determinate_decision_is_never_an_agreement_without_a_leg_verdict(
        self,
    ) -> None:
        result = self.evaluate(FakeTools(verdict="pass"))
        for record in result["subjects"]:
            # Not missing evidence either: Assurance decided (CICV-M24).
            self.assertEqual("not-comparable", record["category"])
            self.assertEqual("not_comparable", record["comparison"]["status"])
            self.assertEqual("pass", record["verdict"])
        self.assertEqual(
            0, result["counts"]["agreement"] + result["counts"]["disagreement"]
        )

    MISSING = {
        "controlId": "TESTS",
        "status": "indeterminate",
        "unknownCategory": "missing-evidence",
        "reasons": [{"code": "CONTROL_EVIDENCE_MISSING"}],
    }
    ERRORED = {
        "controlId": "LINT",
        "status": "indeterminate",
        "unknownCategory": "environment-uncertainty",
        "reasons": [{"code": "CONTROL_EVIDENCE_ERROR"}],
    }

    def test_indeterminate_with_only_missing_controls_is_missing_evidence(self) -> None:
        result = self.evaluate(
            FakeTools(verdict="indeterminate", controls=[self.MISSING])
        )
        self.assertEqual(3, result["counts"]["missing-evidence"])
        detail = result["subjects"][0]["detail"]
        self.assertIn("TESTS (missing-evidence: CONTROL_EVIDENCE_MISSING)", detail)

    def test_an_evidence_error_is_inconclusive_not_missing(self) -> None:
        result = self.evaluate(
            FakeTools(verdict="indeterminate", controls=[self.MISSING, self.ERRORED])
        )
        counts = result["counts"]
        self.assertEqual(3, counts["inconclusive-evidence"])
        self.assertEqual(0, counts["missing-evidence"])
        detail = result["subjects"][0]["detail"]
        self.assertIn("LINT (environment-uncertainty: CONTROL_EVIDENCE_ERROR)", detail)
        self.assertIn("TESTS (missing-evidence", detail)
        controls = result["subjects"][0]["controls"]
        self.assertEqual(["CONTROL_EVIDENCE_ERROR"], controls["LINT"]["reasons"])

    def test_indeterminate_naming_no_undecided_control_is_inconclusive(self) -> None:
        result = self.evaluate(FakeTools(verdict="indeterminate"))
        self.assertEqual(3, result["counts"]["inconclusive-evidence"])
        self.assertIn("names no undecided control", result["subjects"][0]["detail"])

    def test_the_output_is_written_and_deterministic(self) -> None:
        first = self.evaluate()
        text = (self.tmp / "out/shadow.json").read_text()
        second = self.evaluate()
        self.assertEqual(first, second)
        self.assertEqual(text, (self.tmp / "out/shadow.json").read_text())
        self.assertEqual(shadow.SCHEMA, json.loads(text)["schema"])


class NegativeControlTests(ShadowCase):
    def category(
        self, result: dict[str, Any], repo: str = "Quantum-L9/l9-harness"
    ) -> str:
        return self.by_repo(result)[repo]["category"]

    def test_a_planned_subject_without_an_artifact_is_missing_evidence(self) -> None:
        shutil.rmtree(
            self.artifacts
            / "l9-assurance-observations-shadow-nightly-quantum-l9-l9-harness-1"
        )
        record = self.by_repo(self.evaluate())["Quantum-L9/l9-harness"]
        self.assertEqual(
            ("missing-evidence", None), (record["category"], record["artifact"])
        )

    def test_an_unplanned_artifact_is_invalid(self) -> None:
        self.matrix["include"] = [
            leg for leg in self.matrix["include"] if "harness" not in leg["slug"]
        ]
        result = self.evaluate()
        [stray] = [r for r in result["subjects"] if r.get("repository") is None]
        self.assertEqual("invalid-evidence", stray["category"])

    def test_another_attempts_artifact_is_not_this_attempts(self) -> None:
        source = (
            self.artifacts
            / "l9-assurance-observations-shadow-nightly-quantum-l9-l9-harness-1"
        )
        source.rename(
            self.artifacts
            / "l9-assurance-observations-shadow-nightly-quantum-l9-l9-harness-2"
        )
        self.assertEqual("missing-evidence", self.category(self.evaluate()))

    def test_a_non_json_member_or_nested_directory_is_refused(self) -> None:
        directory = (
            self.artifacts
            / "l9-assurance-observations-shadow-nightly-quantum-l9-l9-harness-1"
        )
        (directory / "notes.txt").write_text("x")
        self.assertEqual("invalid-evidence", self.category(self.evaluate()))
        (directory / "notes.txt").unlink()
        (directory / "nested").mkdir()
        self.assertEqual("invalid-evidence", self.category(self.evaluate()))

    def test_a_symlinked_member_is_refused(self) -> None:
        directory = (
            self.artifacts
            / "l9-assurance-observations-shadow-nightly-quantum-l9-l9-harness-1"
        )
        (directory / "link.json").symlink_to(directory / "sdk-validation.json")
        self.assertEqual("invalid-evidence", self.category(self.evaluate()))

    def test_harness_partial_collection_is_invalid_evidence(self) -> None:
        self.assertEqual(
            "invalid-evidence", self.category(self.evaluate(FakeTools(collect=10)))
        )

    def test_assurance_rejection_is_invalid_evidence(self) -> None:
        self.assertEqual(
            "invalid-evidence", self.category(self.evaluate(FakeTools(rejected=1)))
        )

    def test_tool_contract_violations_are_malfunctions(self) -> None:
        for fault in ({"collect": 40}, {"replay": 10}, {"package_nondeterministic": True},
                      {"admit": 2}, {"evaluate": 99}, {"nondeterministic": True},
                      {"unverified": True}, {"verdict": "pass", "evaluate": 20}):  # fmt: skip
            with self.subTest(fault=fault):
                result = self.evaluate(FakeTools(**fault))
                self.assertEqual(
                    3, result["counts"]["malfunction"], result["subjects"][0]["detail"]
                )


class CommandLineTests(ShadowCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = unittest.mock.patch.dict("os.environ", {"RUNNER_TEMP": str(self.tmp)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plan = self.tmp / "plan.json"
        shutil.copyfile(PLAN, self.plan)

    def test_an_output_or_summary_outside_runner_temp_is_refused(self) -> None:
        outside = Path(tempfile.mkdtemp(prefix="l9-shadow-outside-"))
        self.addCleanup(shutil.rmtree, outside, True)
        marker = outside / "keep"
        marker.write_text("x")
        self.assertEqual(2, shadow.main(["--plan", str(self.plan), "--artifacts", str(self.artifacts),
                                         "--attempt", "1", "--assurance", "a", "--harness", "h",
                                         "--output", str(outside)]))  # fmt: skip
        self.assertTrue(marker.exists())
        self.assertEqual(2, self.run_main("--summary", str(outside / "summary.md")))
        self.assertEqual(2, self.run_main_output(str(self.tmp / ".." / "escape")))

    def run_main_output(self, output: str) -> int:
        return shadow.main(["--plan", str(self.plan), "--artifacts", str(self.artifacts),
                            "--attempt", "1", "--assurance", "a", "--harness", "h",
                            "--output", output])  # fmt: skip

    def test_a_plan_outside_runner_temp_is_refused(self) -> None:
        self.assertEqual(2, self.run_main(plan=PLAN))

    def test_a_slug_that_is_not_a_plain_name_is_refused(self) -> None:
        self.matrix["include"][0]["slug"] = "../escape"
        with self.assertRaises(shadow.InputError):
            self.evaluate()

    def run_main(self, *extra: str, plan: Path | None = None) -> int:
        return shadow.main(["--plan", str(plan or self.plan), "--artifacts", str(self.artifacts),
                            "--attempt", "1", "--assurance", "/nonexistent/assurance",
                            "--harness", "/nonexistent/harness",
                            "--output", str(self.tmp / "out"), *extra])  # fmt: skip

    def test_an_unreadable_plan_exits_2(self) -> None:
        bad = self.tmp / "plan.json"
        bad.write_text(
            '{"include": [{"repository": "x", "revision": "y", "slug": "z"}]}'
        )
        self.assertEqual(2, self.run_main(plan=bad))

    def test_an_empty_plan_is_nothing_to_evaluate(self) -> None:
        empty = self.tmp / "plan.json"
        empty.write_text("")
        self.assertEqual(0, self.run_main(plan=empty))

    def test_a_tool_that_cannot_run_is_a_malfunction_and_exits_3(self) -> None:
        self.assertEqual(127, shadow.run_tool("/nonexistent/tool", []).returncode)
        self.assertEqual(3, self.run_main())
        result = json.loads((self.tmp / "out" / "shadow.json").read_text())
        self.assertEqual(3, result["counts"]["malfunction"])


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
        self.job = self.jobs["shadow"]

    def test_the_shadow_job_reads_this_run_only_and_is_advisory(self) -> None:
        self.assertEqual(["plan", "sink"], self.job["needs"])
        self.assertEqual("always() && needs.plan.outputs.matrix != ''", self.job["if"])
        self.assertEqual({"contents": "read"}, self.job["permissions"])
        text = yaml.safe_dump(self.job)
        for forbidden in ("secrets.", "github.token", "schedule", "semgrep ", "pytest"):
            self.assertNotIn(forbidden, text)
        # No other job depends on it, so it never reaches the sink's verdict.
        for name, job in self.jobs.items():
            needs = job.get("needs") or []
            self.assertNotIn(
                "shadow", needs if isinstance(needs, list) else [needs], name
            )

    def test_the_tools_are_pinned_by_full_sha(self) -> None:
        pins = (
            self.job["env"]["L9_ASSURANCE_RELEASE"],
            self.job["env"]["L9_HARNESS_PIN"],
        )
        self.assertEqual(pins, shadow_pins())
        for step in self.job["steps"]:
            if "uses" in step:
                self.assertRegex(step["uses"], r"@[0-9a-f]{40}$")

    def test_it_downloads_this_attempts_observations(self) -> None:
        [download] = [
            s for s in self.job["steps"] if "download-artifact" in s.get("uses", "")
        ]
        self.assertEqual(
            "l9-assurance-observations-shadow-nightly-*-${{ github.run_attempt }}",
            download["with"]["pattern"],
        )
        self.assertNotIn("github-token", download["with"])
        self.assertNotIn("run-id", download["with"])


FULL_RUN = FIXTURES / "full-suite-49263986485-1"
FULL_PLAN = FIXTURES / "plan-full-suite-49263986485.json"
FULL_RUN_ID = "49263986485"
GITHUB_DOT = "Quantum-L9/.github"  # receipt verdict pass
WEBSITE_BOT = "Quantum-L9/Website-Bot"  # receipt verdict fail
HARNESS = "Quantum-L9/l9-harness"  # receipt verdict incomplete


def decision_controls(status: str, unknown: str | None = None) -> list[dict[str, Any]]:
    control: dict[str, Any] = {
        "controlId": "L9.CI.TESTS",
        "status": status,
        "reasons": [{"code": f"CONTROL_{status.upper()}"}],
    }
    if unknown:
        control["unknownCategory"] = unknown
    return [
        control,
        {"controlId": "L9.CI.SDK_VALIDATION", "status": "indeterminate",
         "unknownCategory": "missing-evidence", "reasons": [{"code": "CONTROL_EVIDENCE_MISSING"}]},
    ]  # fmt: skip


class FullSuiteJoinCase(unittest.TestCase):
    """CICV-A2 full-suite join. REHEARSAL: the receipts under
    tests/fixtures/nightly-shadow/full-suite-49263986485-1 are the genuine
    Analyze receipts of the natural full-suite run 49263986485 (digests in
    SOURCE.json). The SDK projector, Harness and Assurance are replaced by
    runners that keep their documented contracts (exit codes, output files);
    real-tool operation is witnessed only by a natural hosted run (CICV-M4)."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="l9-shadow-join-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.receipts = self.tmp / "receipts"
        shutil.copytree(
            FULL_RUN, self.receipts, ignore=shutil.ignore_patterns("SOURCE.json")
        )
        self.matrix = json.loads(FULL_PLAN.read_text(encoding="utf-8"))
        self.projector = shadow.Projector("l9-ci", "c" * 64, FULL_RUN_ID)

    def receipt_path(self, repository: str) -> Path:
        for path in self.receipts.glob("*/l9-core-analyze-receipt.json"):
            if json.loads(path.read_text())["repository"] == repository:
                return path
        raise AssertionError(repository)

    def evaluate(self, tools: FakeTools, run_id: str = FULL_RUN_ID) -> dict[str, Any]:
        receipts = shadow.receipts_by_subject(self.receipts, run_id, "1")
        return shadow.evaluate(self.matrix, Path("/nonexistent"), "1", "assurance",
                               "harness", self.tmp / "out", tools, source="full-suite",
                               receipts=receipts, projector=self.projector)  # fmt: skip

    def record(self, result: dict[str, Any], repository: str) -> dict[str, Any]:
        [found] = [r for r in result["subjects"] if r.get("repository") == repository]
        return found

    def tools(
        self, status: str, unknown: str | None = None, **faults: Any
    ) -> FakeTools:
        return FakeTools(verdict="indeterminate",
                         controls=decision_controls(status, unknown), **faults)  # fmt: skip


class FullSuiteFixtureTests(FullSuiteJoinCase):
    def test_the_receipts_are_the_ones_github_served(self) -> None:
        source = json.loads((FULL_RUN / "SOURCE.json").read_text(encoding="utf-8"))
        self.assertEqual((49263986485, 1), (source["run_id"], source["run_attempt"]))
        verdicts = {}
        for name, entry in source["artifacts"].items():
            for member, digest in entry["files"].items():
                data = (FULL_RUN / name / member).read_bytes()
                self.assertEqual(
                    digest, "sha256:" + hashlib.sha256(data).hexdigest(), member
                )
                receipt = json.loads(data)
                verdicts[receipt["repository"]] = receipt["verdict"]["result"]
        self.assertEqual(
            {GITHUB_DOT: "pass", WEBSITE_BOT: "fail", HARNESS: "incomplete"}, verdicts
        )

    def test_the_plan_is_the_receipts_subjects(self) -> None:
        receipts = shadow.receipts_by_subject(self.receipts, FULL_RUN_ID, "1")
        planned = {
            (leg["repository"], leg["revision"]) for leg in self.matrix["include"]
        }
        self.assertEqual(planned, set(receipts))
        self.assertEqual(
            {GITHUB_DOT: "pass", WEBSITE_BOT: "fail", HARNESS: "incomplete"},
            {key[0]: receipt.verdict for key, receipt in receipts.items()},
        )


class FullSuiteProjectionTests(FullSuiteJoinCase):
    def test_each_planned_receipt_is_projected_in_shadow_mode(self) -> None:
        tools = self.tools("pass")
        result = self.evaluate(tools)
        self.assertEqual(3, len(tools.projections))
        calls = [args for exe, args in tools.calls if exe == "l9-ci"]
        for args in calls:
            value = dict(zip(args, list(args[1:]) + [""]))
            self.assertEqual(("observation", "project-tests"), args[:2])
            self.assertEqual("shadow", value["--mode"])
            self.assertEqual(FULL_RUN_ID, value["--run-id"])
            self.assertEqual("1", value["--attempt"])
            self.assertEqual("c" * 64, value["--configuration-digest"])
            self.assertNotIn("--status", args)
        for record in result["subjects"]:
            self.assertEqual("projected", record["projection"]["status"])
        observations = self.tmp / "out" / "observations"
        self.assertEqual(
            sorted(f"l9-assurance-observations-shadow-fullsuite-{leg['slug']}-1"
                   for leg in self.matrix["include"]),
            sorted(path.name for path in observations.iterdir()),
        )  # fmt: skip

    def test_a_refused_receipt_is_invalid_evidence(self) -> None:
        for code in (5, 6):
            with self.subTest(exit=code):
                result = self.evaluate(self.tools("pass", project=code))
                record = self.record(result, GITHUB_DOT)
                self.assertEqual("invalid-evidence", record["category"])
                self.assertEqual("refused", record["projection"]["status"])
                self.assertFalse(
                    (self.tmp / "out" / "observations"
                     / "l9-assurance-observations-shadow-fullsuite-quantum-l9-github-1").exists()
                )  # fmt: skip

    def test_any_other_projector_exit_is_a_malfunction(self) -> None:
        for code in (1, 2, 7, 127):
            with self.subTest(exit=code):
                result = self.evaluate(self.tools("pass", project=code))
                self.assertEqual(3, result["counts"]["malfunction"])


class FullSuiteComparisonTests(FullSuiteJoinCase):
    def test_a_control_pass_over_a_pass_receipt_is_agreement(self) -> None:
        record = self.record(self.evaluate(self.tools("pass")), GITHUB_DOT)
        self.assertEqual("agreement", record["category"])
        self.assertEqual(
            {"control": "L9.CI.TESTS", "controlStatus": "pass",
             "receiptVerdict": "pass", "status": "agreement"},
            record["comparison"],
        )  # fmt: skip

    def test_a_control_fail_over_a_fail_receipt_is_agreement(self) -> None:
        record = self.record(self.evaluate(self.tools("fail")), WEBSITE_BOT)
        self.assertEqual("agreement", record["category"])

    def test_a_control_pass_over_a_receipt_that_is_not_pass_is_disagreement(
        self,
    ) -> None:
        result = self.evaluate(self.tools("pass"))
        for repository in (WEBSITE_BOT, HARNESS):
            with self.subTest(repository=repository):
                record = self.record(result, repository)
                self.assertEqual("disagreement", record["category"])
                self.assertEqual("disagreement", record["comparison"]["status"])

    def test_a_control_fail_over_a_pass_receipt_is_disagreement(self) -> None:
        record = self.record(self.evaluate(self.tools("fail")), GITHUB_DOT)
        self.assertEqual("disagreement", record["category"])

    def test_the_whole_profile_verdict_is_not_what_is_compared(self) -> None:
        # The profile is indeterminate (no SDK-validation evidence in this run);
        # the comparison is made at L9.CI.TESTS alone.
        record = self.record(self.evaluate(self.tools("pass")), GITHUB_DOT)
        self.assertEqual("indeterminate", record["verdict"])
        self.assertEqual("agreement", record["category"])

    def test_an_undecided_control_keeps_its_evidence_category(self) -> None:
        cases = {
            "inconclusive-evidence": "environment-uncertainty",
            "missing-evidence": "missing-evidence",
        }
        for category, unknown in cases.items():
            with self.subTest(unknown=unknown):
                record = self.record(
                    self.evaluate(self.tools("indeterminate", unknown)), HARNESS
                )
                self.assertEqual(category, record["category"])
                self.assertEqual("not_comparable", record["comparison"]["status"])
                self.assertEqual("incomplete", record["comparison"]["receiptVerdict"])
                self.assertIn("L9.CI.TESTS", record["detail"])
                self.assertNotIn("L9.CI.SDK_VALIDATION", record["detail"])

    def test_a_status_with_no_receipt_counterpart_is_not_comparable(self) -> None:
        record = self.record(self.evaluate(self.tools("conditional")), GITHUB_DOT)
        self.assertEqual("not-comparable", record["category"])

    def test_a_decision_without_the_tests_control_is_a_malfunction(self) -> None:
        tools = FakeTools(
            verdict="indeterminate", controls=decision_controls("pass")[1:]
        )
        result = self.evaluate(tools)
        self.assertEqual(3, result["counts"]["malfunction"])


class FullSuiteNegativeControlTests(FullSuiteJoinCase):
    def test_no_receipt_for_the_subject_is_missing_evidence(self) -> None:
        shutil.rmtree(self.receipt_path(GITHUB_DOT).parent)
        record = self.record(self.evaluate(self.tools("pass")), GITHUB_DOT)
        self.assertEqual(("missing-evidence", shadow.NO_RECEIPT),
                         (record["category"], record["detail"]))  # fmt: skip

    def drift(self, **revisions: str) -> tuple[Path, dict[str, Any]]:
        """Rewrite the .github receipt's revisions; return it and the plan's."""
        path = self.receipt_path(GITHUB_DOT)
        receipt = json.loads(path.read_text())
        receipt.update(revisions)
        path.write_text(json.dumps(receipt))
        [leg] = [
            entry
            for entry in self.matrix["include"]
            if entry["repository"] == GITHUB_DOT
        ]
        return path, leg

    def test_a_receipt_for_another_revision_is_drift_naming_both(self) -> None:
        # CICV-M34 A-c: the leg tested a head the plan did not name. That is
        # not-comparable, never missing or invalid, and names both SHAs.
        other = "f" * 40
        path, leg = self.drift(requested_revision=other, tested_revision=other)
        tools = self.tools("pass")
        record = self.record(self.evaluate(tools), GITHUB_DOT)
        self.assertEqual("not-comparable", record["category"])
        self.assertIn(leg["revision"], record["detail"])
        self.assertIn(other, record["detail"])
        self.assertEqual(
            {"status": "not_comparable", "reason": "revision drift",
             "plannedRevision": leg["revision"],
             "receiptRevisions": [{"requested": other, "tested": other}]},
            record["comparison"],
        )  # fmt: skip
        self.assertNotIn(str(path), tools.projections)

    def test_a_receipt_that_tested_another_revision_is_drift(self) -> None:
        # Asked for the planned revision but tested another: the SDK would
        # refuse it; the shadow names the drift before projecting anything.
        other = "e" * 40
        path, leg = self.drift(tested_revision=other)
        tools = self.tools("pass")
        record = self.record(self.evaluate(tools), GITHUB_DOT)
        self.assertEqual("not-comparable", record["category"])
        self.assertEqual(
            [{"requested": leg["revision"], "tested": other}],
            record["comparison"]["receiptRevisions"],
        )
        self.assertNotIn(str(path), tools.projections)

    def test_a_receipt_with_no_tested_revision_is_drift(self) -> None:
        path, leg = self.drift(tested_revision=None)
        record = self.record(self.evaluate(self.tools("pass")), GITHUB_DOT)
        self.assertEqual("not-comparable", record["category"])
        self.assertEqual(
            [{"requested": leg["revision"], "tested": None}],
            record["comparison"]["receiptRevisions"],
        )

    def test_drift_never_reaches_another_subject(self) -> None:
        self.drift(requested_revision="f" * 40, tested_revision="f" * 40)
        result = self.evaluate(self.tools("pass"))
        for repository in (WEBSITE_BOT, HARNESS):
            with self.subTest(repository=repository):
                record = self.record(result, repository)
                self.assertEqual("projected", record["projection"]["status"])
                self.assertEqual("disagreement", record["category"])
        self.assertEqual(1, result["counts"]["not-comparable"])

    def test_another_runs_or_attempts_receipt_is_ignored(self) -> None:
        self.assertEqual({}, shadow.receipts_by_subject(self.receipts, "1", "1"))
        self.assertEqual(
            {}, shadow.receipts_by_subject(self.receipts, FULL_RUN_ID, "2")
        )

    def test_two_receipts_for_one_subject_are_neither_authoritative(self) -> None:
        source = self.receipt_path(GITHUB_DOT)
        twin = self.receipts / "twin"
        twin.mkdir()
        shutil.copyfile(source, twin / source.name)
        record = self.record(self.evaluate(self.tools("pass")), GITHUB_DOT)
        self.assertEqual(("missing-evidence", shadow.TWO_RECEIPTS),
                         (record["category"], record["detail"]))  # fmt: skip

    def test_an_unreadable_or_foreign_receipt_is_not_a_receipt(self) -> None:
        path, other = self.receipt_path(GITHUB_DOT), self.receipt_path(HARNESS)
        path.write_text("{not json")
        foreign = json.loads(other.read_text())
        foreign["schema"] = "l9.core-analyze-receipt/v3"
        other.write_text(json.dumps(foreign))
        receipts = shadow.receipts_by_subject(self.receipts, FULL_RUN_ID, "1")
        self.assertEqual({WEBSITE_BOT}, {repository for repository, _ in receipts})

    def test_receipts_and_the_sdk_are_for_and_only_for_the_full_suite(self) -> None:
        receipts = shadow.receipts_by_subject(self.receipts, FULL_RUN_ID, "1")
        for source, extra in (
            ("full-suite", {"receipts": receipts}),
            ("full-suite", {"projector": self.projector}),
            ("nightly", {"receipts": receipts}),
            ("nightly", {"projector": self.projector}),
        ):
            tools = FakeTools()
            with self.subTest(source=source, extra=sorted(extra)):
                with self.assertRaises(shadow.InputError):
                    shadow.evaluate(self.matrix, self.tmp, "1", "a", "h",
                                    self.tmp / "o", tools, source=source,
                                    **extra)  # fmt: skip


class FullSuiteCommandLineTests(FullSuiteJoinCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = unittest.mock.patch.dict("os.environ", {"RUNNER_TEMP": str(self.tmp)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plan = self.tmp / "plan.json"
        shutil.copyfile(FULL_PLAN, self.plan)
        self.full = ["--source", "full-suite", "--receipts", str(self.receipts),
                     "--run-id", FULL_RUN_ID, "--project-with", "/nonexistent/l9-ci",
                     "--configuration-digest", "c" * 64]  # fmt: skip

    def main(self, *extra: str) -> int:
        return shadow.main(["--plan", str(self.plan), "--attempt", "1",
                            "--assurance", "/nonexistent/a", "--harness", "/nonexistent/h",
                            "--output", str(self.tmp / "out"), *extra])  # fmt: skip

    def test_the_full_suite_needs_every_binding(self) -> None:
        for index in range(2, len(self.full), 2):
            with self.subTest(missing=self.full[index]):
                partial = self.full[:index] + self.full[index + 2 :]
                self.assertEqual(2, self.main(*partial))
        for name, bad in (("--run-id", "0x1"), ("--configuration-digest", "C" * 64)):
            with self.subTest(bad=name):
                args = list(self.full)
                args[args.index(name) + 1] = bad
                self.assertEqual(2, self.main(*args))
        self.assertEqual(2, self.main(*self.full, "--artifacts", str(self.tmp)))

    def test_the_sink_refuses_the_full_suites_arguments(self) -> None:
        artifacts = ["--artifacts", str(self.tmp)]
        for index in range(2, len(self.full), 2):
            with self.subTest(argument=self.full[index]):
                self.assertEqual(
                    2, self.main(*artifacts, *self.full[index : index + 2])
                )
        self.assertEqual(2, self.main())  # the sink needs --artifacts

    def test_a_projector_that_cannot_run_is_a_malfunction(self) -> None:
        self.assertEqual(3, self.main(*self.full))
        result = json.loads((self.tmp / "out" / "shadow.json").read_text())
        self.assertEqual("full-suite", result["source"])
        self.assertEqual(3, result["counts"]["malfunction"])
        for record in result["subjects"]:
            self.assertEqual(
                ("malfunction", 127),
                (record["projection"]["status"], record["projection"]["exit"]),
            )


def shadow_pins() -> tuple[str, str]:
    sys.path.insert(0, str(ROOT / "tools"))
    import nightly_sink

    return nightly_sink.SHADOW_ASSURANCE, nightly_sink.SHADOW_HARNESS


if __name__ == "__main__":
    unittest.main()

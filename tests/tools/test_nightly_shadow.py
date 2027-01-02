"""The nightly sink's shadow evaluation (CICV-A2).

REHEARSAL. The fixtures under tests/fixtures/nightly-shadow are genuine: the
observation artifacts of three legs of the natural nightly sink run 49089340838
(attempt 1), byte for byte, with the digests GitHub reported recorded in
SOURCE.json. The evaluator and Harness are replaced by a runner that keeps
their documented contracts (exit codes, output files). Real-tool operation is
witnessed only by a natural hosted sink run (CTO ANSWER CICV-M4).
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from collections.abc import Sequence
from datetime import datetime, timezone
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
sys.path.insert(0, str(ROOT / "tools"))

import revision_decision  # noqa: E402


def as_decided(
    controls: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(controlResults, unknowns) as Assurance writes them.

    A test names a control's ``unknown`` category; a real decision never does. Its
    closed control result holds ``unknownRefs``, and the category is in the
    decision's ``unknowns`` (0 of 399 results of the 2026-12-22 nightlies carried
    a category; all 255 undecided ones were joined by reference)."""

    results, unknowns = [], []
    for control in controls:
        result = {key: value for key, value in control.items() if key != "unknown"}
        if "unknown" in control:
            ident = "unknown_" + control["controlId"].lower().replace(".", "_")
            result["unknownRefs"] = [ident]
            unknowns.append({"unknownId": ident, "category": control["unknown"]})
        results.append(result)
    return results, unknowns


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
            results, unknowns = as_decided(
                self.faults.get(
                    "controls",
                    [
                        {
                            "controlId": "SDK_VALIDATION",
                            "status": "pass",
                            "reasons": [{"code": "CONTROL_REQUIREMENT_SATISFIED"}],
                        }
                    ],
                )
            )
            decision = {
                "verdict": verdict,
                "decisionId": "d",
                "controlResults": results,
                "unknowns": unknowns,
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
        "unknown": "missing-evidence",
        "reasons": [{"code": "CONTROL_EVIDENCE_MISSING"}],
    }
    ERRORED = {
        "controlId": "LINT",
        "status": "indeterminate",
        "unknown": "environment-uncertainty",
        "reasons": [{"code": "CONTROL_EVIDENCE_ERROR"}],
    }

    def test_a_control_takes_its_category_from_the_decisions_unknowns(self) -> None:
        def entry(ident: str, category: str) -> dict[str, str]:
            return {"unknownId": ident, "category": category}

        missing = entry("a", "missing-evidence")
        uncertain = entry("b", "environment-uncertainty")
        cases: list[tuple[list[str], Any, str | None]] = [
            (["a"], [missing, uncertain], "missing-evidence"),
            (["b"], [missing, uncertain], "environment-uncertainty"),
            (["a", "b"], [uncertain, missing],
             "environment-uncertainty+missing-evidence"),
            # A reference to nothing is unknown: never missing evidence.
            (["gone"], [missing], "unknown"),
            (["a"], None, "unknown"),
            ([], [missing], None),
        ]  # fmt: skip
        for refs, unknowns, expected in cases:
            with self.subTest(refs=refs, unknowns=unknowns):
                item = {"controlId": "X", "status": "indeterminate", "reasons": [],
                        "unknownRefs": refs}  # fmt: skip
                control = shadow._control(item, unknowns)
                self.assertEqual(expected, control.get("unknownCategory"))
                category = shadow.indeterminate_outcome({"X": control}).category
                only_missing = expected == "missing-evidence"
                self.assertEqual(
                    "missing-evidence" if only_missing else "inconclusive-evidence",
                    category,
                )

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
            if name == "public_targets":
                # Waits for it to read its names back too, whatever it concluded
                # (AGENTS.md §111).
                self.assertTrue(job["if"].startswith("always() && "))
                continue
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
        control["unknown"] = unknown
    return [
        control,
        {"controlId": "L9.CI.SDK_VALIDATION", "status": "indeterminate",
         "unknown": "missing-evidence", "reasons": [{"code": "CONTROL_EVIDENCE_MISSING"}]},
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


PR_WORKFLOW = ROOT / ".github" / "workflows" / "pr-receipt-shadow.yml"
CORE = "Quantum-L9/l9-ci-core"
#: Genuine org-ci.yml pull_request runs of l9-ci-core and their receipt verdict.
PR_RUNS = {
    "50154782022": "incomplete",  # pull request 677: green job
    "50399899413": "fail",  # pull request 690: measured failure
    "50400291270": "incomplete",  # pull request 694: green job
}
PR_INCOMPLETE, PR_FAILED = "50400291270", "50399899413"
#: What the released Assurance decides for an incomplete green run and for a
#: measured failure (real-tool replay, docs/campaigns/connect-intelligence).
EVIDENCE_ERROR = [{"controlId": "L9.CI.TESTS", "status": "indeterminate",
                   "reasons": [{"code": "CONTROL_EVIDENCE_ERROR"}]}]  # fmt: skip
POSITIVE_FAILURE = [{"controlId": "L9.CI.TESTS", "status": "fail",
                     "reasons": [{"code": "CONTROL_POSITIVE_FAILURE"}]}]  # fmt: skip


def pr_fixture(run_id: str) -> Path:
    return FIXTURES / f"pr-receipt-{run_id}-1"


class PullRequestReceiptCase(unittest.TestCase):
    """CONNECT-INTELLIGENCE WP4. REHEARSAL: the receipts under
    tests/fixtures/nightly-shadow/pr-receipt-<run>-1 are the genuine Analyze
    receipts of three natural org-ci.yml pull_request runs of l9-ci-core
    (digests and the runs' times in SOURCE.json). The SDK projector, Harness
    and Assurance are replaced by runners that keep their documented contracts;
    their real operation on these same receipts is recorded in
    docs/campaigns/connect-intelligence/WP4-PR-RECEIPT-REPLAY.md."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="l9-shadow-pr-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def source(self, run_id: str) -> dict[str, Any]:
        return json.loads((pr_fixture(run_id) / "SOURCE.json").read_text("utf-8"))

    def receipts(self, run_id: str) -> Path:
        target = self.tmp / f"receipts-{run_id}"
        if not target.exists():
            shutil.copytree(pr_fixture(run_id), target,
                            ignore=shutil.ignore_patterns("SOURCE.json"))  # fmt: skip
        return target

    def receipt_path(self, run_id: str) -> Path:
        [path] = self.receipts(run_id).glob("*/l9-core-analyze-receipt.json")
        return path

    def merge_revision(self, run_id: str) -> str:
        return json.loads(self.receipt_path(run_id).read_text())["tested_revision"]

    def rewrite(self, run_id: str, **fields: Any) -> None:
        path = self.receipt_path(run_id)
        receipt = json.loads(path.read_text())
        receipt.update(fields)
        path.write_text(json.dumps(receipt))

    def evaluate(
        self,
        run_id: str,
        tools: FakeTools,
        revision: str | None = None,
        read_run: str | None = None,
        attempt: str = "1",
        out: str = "out",
    ) -> dict[str, Any]:
        source = self.source(run_id)
        receipts = shadow.receipts_by_subject(
            self.receipts(run_id), read_run or run_id, attempt
        )
        projector = shadow.Projector("l9-ci", "c" * 64, read_run or run_id,
                                     source["started_at"], source["completed_at"])  # fmt: skip
        matrix = {"include": [{"repository": CORE, "slug": "l9-ci-core",
                               "revision": revision or self.merge_revision(run_id)}]}  # fmt: skip
        result = shadow.evaluate(matrix, Path("/nonexistent"), attempt, "assurance",
                                 "harness", self.tmp / out, tools, source="pr-receipt",
                                 receipts=receipts, projector=projector)  # fmt: skip
        [record] = result["subjects"]
        return record

    def tools(self, controls: list[dict[str, Any]], **faults: Any) -> FakeTools:
        return FakeTools(verdict="indeterminate", controls=controls, **faults)


class PullRequestReceiptFixtureTests(PullRequestReceiptCase):
    def test_the_receipts_are_the_ones_github_served(self) -> None:
        for run_id, verdict in PR_RUNS.items():
            with self.subTest(run=run_id):
                source = self.source(run_id)
                self.assertEqual(
                    (int(run_id), 1), (source["run_id"], source["run_attempt"])
                )
                [(name, entry)] = source["artifacts"].items()
                self.assertEqual(
                    f"l9-core-analyze-receipt-{run_id}-1-org-semgrep", name
                )
                data = (
                    pr_fixture(run_id) / name / "l9-core-analyze-receipt.json"
                ).read_bytes()
                self.assertEqual(entry["files"]["l9-core-analyze-receipt.json"],
                                 "sha256:" + hashlib.sha256(data).hexdigest())  # fmt: skip
                receipt = json.loads(data)
                self.assertEqual(verdict, receipt["verdict"]["result"])
                self.assertEqual(
                    receipt["requested_revision"], receipt["tested_revision"]
                )
                # A pull request is tested at its merge commit, not its head.
                self.assertNotEqual(source["run_head_sha"], receipt["tested_revision"])

    def test_a_green_job_is_not_a_passing_receipt(self) -> None:
        for run_id in ("50154782022", PR_INCOMPLETE):
            source = self.source(run_id)
            receipt = json.loads(self.receipt_path(run_id).read_text())
            self.assertEqual("success", source["run_conclusion"])
            self.assertEqual("incomplete", receipt["verdict"]["result"])
            self.assertFalse(receipt["completeness"]["complete"])


class PullRequestReceiptDecisionTests(PullRequestReceiptCase):
    def test_an_incomplete_green_run_routes_to_qualification_coverage(self) -> None:
        tools = self.tools(EVIDENCE_ERROR)
        record = self.evaluate(PR_INCOMPLETE, tools)
        self.assertEqual("inconclusive-evidence", record["category"])
        self.assertIn("CONTROL_EVIDENCE_ERROR", record["detail"])
        self.assertEqual("incomplete", record["comparison"]["receiptVerdict"])
        self.assertEqual(shadow.ROUTING["inconclusive-evidence"], record["routing"])
        self.assertIn("qualification coverage", record["routing"])

    def test_a_measured_failure_routes_to_diagnosis(self) -> None:
        record = self.evaluate(PR_FAILED, self.tools(POSITIVE_FAILURE))
        self.assertEqual("agreement", record["category"])
        self.assertEqual(shadow.ROUTING["agreement"]["fail"], record["routing"])
        self.assertIn("diagnose", record["routing"])

    def test_a_complete_passing_run_is_recognized(self) -> None:
        self.rewrite(PR_INCOMPLETE, verdict={"result": "pass"})
        record = self.evaluate(PR_INCOMPLETE, self.tools(decision_controls("pass")))
        self.assertEqual("agreement", record["category"])
        self.assertEqual(shadow.ROUTING["agreement"]["pass"], record["routing"])

    def test_a_pass_over_a_receipt_that_is_not_pass_is_never_agreement(self) -> None:
        record = self.evaluate(PR_INCOMPLETE, self.tools(decision_controls("pass")))
        self.assertEqual("disagreement", record["category"])
        self.assertEqual(shadow.ROUTING["disagreement"], record["routing"])

    def test_a_leg_with_no_verdict_is_not_comparable(self) -> None:
        # A cancelled leg's receipt records no verdict.
        self.rewrite(PR_FAILED, verdict=None)
        record = self.evaluate(PR_FAILED, self.tools(POSITIVE_FAILURE))
        self.assertEqual("not-comparable", record["category"])
        self.assertEqual(shadow.ROUTING["not-comparable"], record["routing"])

    def test_a_status_that_is_neither_pass_nor_fail_decides_nothing(self) -> None:
        # Unknown counts, a skipped phase and an empty selection are the SDK's
        # and Assurance's to tell apart; here none of them is a pass.
        for status in ("skipped", "not-applicable", "conditional", "error"):
            with self.subTest(status=status):
                record = self.evaluate(PR_INCOMPLETE,
                                       self.tools(decision_controls(status)), out=status)  # fmt: skip
                self.assertEqual("not-comparable", record["category"])
                self.assertNotIn("demonstrated", record["routing"])

    def test_every_category_has_a_routing_and_none_is_a_merge_signal(self) -> None:
        self.assertEqual(set(shadow.CATEGORIES), set(shadow.ROUTING))
        for category in shadow.CATEGORIES:
            for verdict in ("pass", "fail", "incomplete", None):
                text = shadow.routing({"category": category,
                                       "comparison": {"receiptVerdict": verdict}})  # fmt: skip
                self.assertTrue(text)
                for forbidden in ("merge", "rerun", "ready"):
                    self.assertNotIn(forbidden, text)
        # Only an agreement on a passing receipt says the tests are demonstrated.
        self.assertNotIn("demonstrated", shadow.routing(
            {"category": "agreement", "comparison": {"receiptVerdict": "incomplete"}}))  # fmt: skip


class PullRequestReceiptBindingTests(PullRequestReceiptCase):
    def test_the_observation_carries_the_runs_own_times_and_subject(self) -> None:
        tools = self.tools(EVIDENCE_ERROR)
        record = self.evaluate(PR_INCOMPLETE, tools)
        source = self.source(PR_INCOMPLETE)
        [args] = [args for exe, args in tools.calls if exe == "l9-ci"]
        value = dict(zip(args, list(args[1:]) + [""]))
        self.assertEqual(("observation", "project-tests"), args[:2])
        self.assertEqual("shadow", value["--mode"])
        self.assertEqual(CORE, value["--repository"])
        self.assertEqual(self.merge_revision(PR_INCOMPLETE), value["--revision"])
        self.assertEqual(PR_INCOMPLETE, value["--run-id"])
        self.assertEqual(source["started_at"], value["--started-at"])
        self.assertEqual(source["completed_at"], value["--completed-at"])
        self.assertEqual(source["completed_at"], record["evaluationTime"])
        self.assertNotIn("--status", args)
        [directory] = (self.tmp / "out" / "observations").iterdir()
        self.assertEqual(
            "l9-assurance-observations-shadow-prreceipt-l9-ci-core-1", directory.name
        )

    def test_replaying_the_same_receipt_is_byte_identical(self) -> None:
        with unittest.mock.patch.object(
            shadow, "utc_now", side_effect=AssertionError("the wall clock was read")
        ):
            self.evaluate(PR_INCOMPLETE, self.tools(EVIDENCE_ERROR), out="one")
            self.evaluate(PR_INCOMPLETE, self.tools(EVIDENCE_ERROR), out="two")
        self.assertEqual((self.tmp / "one" / "shadow.json").read_bytes(),
                         (self.tmp / "two" / "shadow.json").read_bytes())  # fmt: skip

    def test_the_branch_head_is_never_relabelled_as_the_tested_revision(self) -> None:
        tools = self.tools(EVIDENCE_ERROR)
        head = self.source(PR_INCOMPLETE)["run_head_sha"]
        record = self.evaluate(PR_INCOMPLETE, tools, revision=head)
        self.assertEqual("not-comparable", record["category"])
        self.assertEqual("revision drift", record["comparison"]["reason"])
        self.assertEqual(head, record["comparison"]["plannedRevision"])
        self.assertEqual([{"requested": self.merge_revision(PR_INCOMPLETE),
                           "tested": self.merge_revision(PR_INCOMPLETE)}],
                         record["comparison"]["receiptRevisions"])  # fmt: skip
        self.assertEqual([], tools.calls)
        self.assertNotIn("demonstrated", record["routing"])

    def test_a_receipt_edited_to_another_tested_revision_is_drift(self) -> None:
        self.rewrite(PR_FAILED, tested_revision="f" * 40)
        tools = self.tools(POSITIVE_FAILURE)
        record = self.evaluate(PR_FAILED, tools,
                               revision=json.loads(self.receipt_path(PR_FAILED).read_text())["requested_revision"])  # fmt: skip
        self.assertEqual("not-comparable", record["category"])
        self.assertEqual([], tools.calls)

    def test_another_runs_or_attempts_receipt_is_no_evidence(self) -> None:
        for name, kwargs in (
            ("run", {"read_run": "50400291271"}),
            ("attempt", {"attempt": "2"}),
        ):
            with self.subTest(other=name):
                tools = self.tools(EVIDENCE_ERROR)
                record = self.evaluate(PR_INCOMPLETE, tools, out=name, **kwargs)
                self.assertEqual("missing-evidence", record["category"])
                self.assertEqual(shadow.NO_RECEIPT, record["detail"])
                self.assertEqual([], tools.calls)

    def test_a_receipt_that_is_no_longer_a_receipt_is_no_evidence(self) -> None:
        revision = self.merge_revision(PR_INCOMPLETE)
        self.receipt_path(PR_INCOMPLETE).write_text(
            '{"schema": "l9.core-analyze-receipt/v4"'
        )
        record = self.evaluate(
            PR_INCOMPLETE, self.tools(EVIDENCE_ERROR), revision=revision
        )
        self.assertEqual("missing-evidence", record["category"])

    def test_two_receipts_for_the_subject_are_neither_authoritative(self) -> None:
        revision = self.merge_revision(PR_INCOMPLETE)
        source = self.receipt_path(PR_INCOMPLETE).parent
        shutil.copytree(source, source.with_name(source.name + "-again"))
        tools = self.tools(EVIDENCE_ERROR)
        record = self.evaluate(PR_INCOMPLETE, tools, revision=revision)
        self.assertEqual(("missing-evidence", shadow.TWO_RECEIPTS),
                         (record["category"], record["detail"]))  # fmt: skip
        self.assertEqual([], tools.calls)

    def test_a_receipt_the_sdk_refuses_is_refused_qualification(self) -> None:
        # The SDK checks the receipt's schema and raw report digests; a
        # tampered receipt exits 5 or 6.
        for code in (5, 6):
            with self.subTest(exit=code):
                record = self.evaluate(PR_INCOMPLETE,
                                       self.tools(EVIDENCE_ERROR, project=code), out=str(code))  # fmt: skip
                self.assertEqual("invalid-evidence", record["category"])
                self.assertEqual(shadow.ROUTING["invalid-evidence"], record["routing"])
                self.assertFalse((self.tmp / str(code) / "observations").exists()
                                 and any((self.tmp / str(code) / "observations").iterdir()))  # fmt: skip

    def test_a_tool_failure_is_a_malfunction_not_a_statement(self) -> None:
        for fault in ({"project": 1}, {"collect": 3}, {"replay": 1}, {"admit": 1},
                      {"evaluate": 2}, {"nondeterministic": True}, {"unverified": True}):  # fmt: skip
            with self.subTest(fault=fault):
                record = self.evaluate(PR_FAILED, self.tools(POSITIVE_FAILURE, **fault),
                                       out="-".join(fault))  # fmt: skip
                self.assertEqual("malfunction", record["category"])
                self.assertEqual(shadow.ROUTING["malfunction"], record["routing"])

    def test_other_sources_carry_no_routing(self) -> None:
        receipts = shadow.receipts_by_subject(FULL_RUN, FULL_RUN_ID, "1")
        result = shadow.evaluate(json.loads(FULL_PLAN.read_text()), Path("/nonexistent"),
                                 "1", "assurance", "harness", self.tmp / "full",
                                 FakeTools(verdict="indeterminate", controls=decision_controls("pass")),
                                 source="full-suite", receipts=receipts,
                                 projector=shadow.Projector("l9-ci", "c" * 64, FULL_RUN_ID))  # fmt: skip
        for record in result["subjects"]:
            self.assertNotIn("routing", record)
        self.assertNotIn("Routing", shadow.summary(result, "success"))


class PullRequestReceiptCommandLineTests(PullRequestReceiptCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = unittest.mock.patch.dict("os.environ", {"RUNNER_TEMP": str(self.tmp)})
        patcher.start()
        self.addCleanup(patcher.stop)
        source = self.source(PR_INCOMPLETE)
        self.bound = ["--source", "pr-receipt",
                      "--receipts", str(self.receipts(PR_INCOMPLETE)),
                      "--run-id", PR_INCOMPLETE, "--project-with", "/nonexistent/l9-ci",
                      "--configuration-digest", "c" * 64, "--repository", CORE,
                      "--revision", self.merge_revision(PR_INCOMPLETE),
                      "--started-at", source["started_at"],
                      "--completed-at", source["completed_at"]]  # fmt: skip

    def main(self, *extra: str) -> int:
        return shadow.main(["--attempt", "1", "--assurance", "/nonexistent/a",
                            "--harness", "/nonexistent/h",
                            "--output", str(self.tmp / "out"),
                            "--summary", str(self.tmp / "summary.md"), *extra])  # fmt: skip

    def test_it_needs_every_binding(self) -> None:
        for index in range(2, len(self.bound), 2):
            with self.subTest(missing=self.bound[index]):
                self.assertEqual(
                    2, self.main(*self.bound[:index], *self.bound[index + 2 :])
                )

    def test_it_refuses_a_plan_artifacts_and_unordered_or_local_times(self) -> None:
        plan = self.tmp / "plan.json"
        plan.write_text('{"include": []}')
        self.assertEqual(2, self.main(*self.bound, "--plan", str(plan)))
        self.assertEqual(2, self.main(*self.bound, "--artifacts", str(self.tmp)))
        for name, bad in (("--started-at", "2026-12-18T23:59:59Z"),
                          ("--completed-at", "2026-12-18T22:23:01+00:00"),
                          ("--started-at", "yesterday"), ("--run-id", "0x1"),
                          ("--revision", "aa960c44"), ("--repository", "l9-ci-core")):  # fmt: skip
            with self.subTest(bad=(name, bad)):
                args = list(self.bound)
                args[args.index(name) + 1] = bad
                self.assertEqual(2, self.main(*args))
        self.assertFalse((self.tmp / "out").exists())

    def test_the_other_sources_refuse_its_arguments(self) -> None:
        plan = self.tmp / "plan.json"
        plan.write_text('{"include": []}')
        for index in range(len(self.bound) - 8, len(self.bound), 2):
            with self.subTest(argument=self.bound[index]):
                self.assertEqual(2, self.main("--plan", str(plan), "--artifacts",
                                              str(self.tmp), *self.bound[index : index + 2]))  # fmt: skip
        self.assertEqual(2, self.main("--artifacts", str(self.tmp)))  # no --plan

    def test_the_summary_names_the_routing_and_a_malfunction_exits_3(self) -> None:
        self.assertEqual(3, self.main(*self.bound))  # the projector cannot run
        result = json.loads((self.tmp / "out" / "shadow.json").read_text())
        self.assertEqual("pr-receipt", result["source"])
        [record] = result["subjects"]
        self.assertEqual(("quantum-l9-l9-ci-core", CORE, "malfunction"),
                         (record["slug"], record["repository"], record["category"]))  # fmt: skip
        text = (self.tmp / "summary.md").read_text()
        self.assertIn("never the run's verdict", text)
        self.assertIn("no rerun, merge signal or readiness override", text)
        self.assertIn(shadow.ROUTING["malfunction"], text)


class BindRunTests(unittest.TestCase):
    """The run and revision a pull-request receipt is bound to, from GitHub's
    record of run 50400291270 (pull request 694) and git's record of the merge
    commit it tested."""

    BASE = "27bea12404dfe01e0f2a15f86597dffde380510e"
    HEAD = "aa960c4403ca5917506f36fecdbfb894d36ab28a"
    MERGE = "e5157104031623a42cab1053212eb6e82aa0cdb1"

    def run_record(self, **changes: Any) -> dict[str, Any]:
        record = {"path": ".github/workflows/org-ci.yml", "status": "completed",
                  "conclusion": "success", "event": "pull_request",
                  "head_sha": self.HEAD, "run_attempt": 1,
                  "run_started_at": "2026-12-18T22:18:54Z",
                  "updated_at": "2026-12-18T22:23:01Z"}  # fmt: skip
        record.update(changes)
        return record

    def test_a_pull_request_run_binds_its_merge_commit(self) -> None:
        bound = shadow.bind_run(self.run_record(), self.MERGE,
                                [self.MERGE, self.BASE, self.HEAD])  # fmt: skip
        self.assertEqual({"attempt": "1", "started-at": "2026-12-18T22:18:54Z",
                          "completed-at": "2026-12-18T22:23:01Z",
                          "conclusion": "success", "revision": self.MERGE}, bound)  # fmt: skip
        source = json.loads((pr_fixture(PR_INCOMPLETE) / "SOURCE.json").read_text())
        self.assertEqual((source["started_at"], source["completed_at"], source["run_head_sha"]),
                         (bound["started-at"], bound["completed-at"], self.HEAD))  # fmt: skip

    def test_a_pull_request_run_binds_when_head_sha_is_the_merge_commit(self) -> None:
        # GitHub reports a pull-request run's head_sha as the tested merge
        # commit (run 53188206777, first hosted dispatch 2027-01-02): the
        # revision is the head itself and a merge commit.
        run = self.run_record(head_sha=self.MERGE)
        bound = shadow.bind_run(run, self.MERGE, [self.MERGE, self.BASE, self.HEAD])  # fmt: skip
        self.assertEqual(self.MERGE, bound["revision"])
        # The identity form still refuses a non-merge head and a wrong base.
        with self.assertRaises(shadow.InputError):
            shadow.bind_run(run, self.MERGE, [self.MERGE, self.BASE])
        with self.assertRaises(shadow.InputError):
            shadow.bind_run(self.run_record(), self.HEAD, [self.HEAD, self.BASE])  # fmt: skip

    def test_a_revision_the_run_did_not_test_is_refused(self) -> None:
        for name, revision, parents in (
            ("the branch head", self.HEAD, [self.HEAD, self.BASE]),
            ("a merge of another head", self.MERGE, [self.MERGE, self.BASE, "f" * 40]),
            ("parents of another commit", self.MERGE, [self.BASE, self.HEAD]),
            ("an octopus", self.MERGE, [self.MERGE, self.BASE, self.HEAD, "f" * 40]),
            ("a short sha", self.MERGE[:8], [self.MERGE[:8], self.BASE, self.HEAD]),
            ("no parents", self.MERGE, []),
        ):
            record = self.run_record()
            with self.subTest(name), self.assertRaises(shadow.InputError):
                shadow.bind_run(record, revision, parents)

    def test_a_merge_group_run_binds_its_own_head(self) -> None:
        run = self.run_record(event="merge_group", head_sha=self.MERGE)
        self.assertEqual(
            self.MERGE,
            shadow.bind_run(run, self.MERGE, [self.MERGE, self.BASE])["revision"],
        )
        with self.assertRaises(shadow.InputError):
            shadow.bind_run(run, self.HEAD, [self.HEAD, self.BASE])

    def test_a_run_that_is_not_a_completed_org_ci_run_is_refused(self) -> None:
        for change in ({"path": ".github/workflows/self-ci.yml"}, {"status": "in_progress"},
                       {"event": "push"}, {"event": "workflow_dispatch"}, {"run_attempt": None},
                       {"run_started_at": None}, {"updated_at": "2026-12-18T22:00:00Z"},
                       {"conclusion": "success\nrevision=x"}, {"head_sha": "aa960c44"}):  # fmt: skip
            record = self.run_record(**change)
            parents = [self.MERGE, self.BASE, self.HEAD]
            with self.subTest(change=change), self.assertRaises(shadow.InputError):
                shadow.bind_run(record, self.MERGE, parents)

    def test_the_command_prints_step_outputs_or_exits_2(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="l9-bind-run-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "run.json").write_text(json.dumps(self.run_record()))
        good = ["--run", str(tmp / "run.json"), "--revision", self.MERGE,
                "--parents", f"{self.MERGE} {self.BASE} {self.HEAD}"]  # fmt: skip

        def command(
            args: list[str], temp: Path = tmp
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, "-I", str(TOOL), "bind-run", *args],
                                  capture_output=True, text=True, check=False,
                                  env={"RUNNER_TEMP": str(temp)})  # fmt: skip

        done = command(good)
        self.assertEqual(0, done.returncode, done.stdout)
        self.assertIn("attempt=1\n", done.stdout)
        self.assertIn(f"revision={self.MERGE}\n", done.stdout)
        done = command(good[:-1] + [f"{self.HEAD} {self.BASE}"])
        self.assertEqual(2, done.returncode)
        self.assertNotIn("attempt=", done.stdout)
        # The run file is read only from inside the runner's temporary directory.
        elsewhere = Path(tempfile.mkdtemp(prefix="l9-bind-run-other-"))
        self.addCleanup(shutil.rmtree, elsewhere, True)
        done = command(good, temp=elsewhere)
        self.assertEqual(2, done.returncode)
        self.assertIn("lies outside", done.stdout)
        self.assertNotIn("attempt=", done.stdout)
        (tmp / "run.json").write_text("[]")
        with unittest.mock.patch.dict("os.environ", {"RUNNER_TEMP": str(tmp)}):
            self.assertEqual(2, shadow.main(["bind-run", *good]))


class PullRequestReceiptWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = PR_WORKFLOW.read_text(encoding="utf-8")
        self.workflow = yaml.safe_load(self.text)
        self.job = self.workflow["jobs"]["shadow"]

    def step(self, needle: str) -> dict[str, Any]:
        [found] = [
            s
            for s in self.job["steps"]
            if needle in (s.get("name") or s.get("uses", ""))
        ]
        return found

    def test_it_is_manual_advisory_and_read_only(self) -> None:
        # PyYAML reads the key `on` as True.
        self.assertEqual(["workflow_dispatch"], list(self.workflow[True]))
        self.assertEqual(["shadow"], list(self.workflow["jobs"]))
        self.assertEqual({"contents": "read"}, self.workflow["permissions"])
        self.assertEqual(
            {"contents": "read", "actions": "read"}, self.job["permissions"]
        )
        self.assertEqual("github.repository == 'Quantum-L9/l9-ci-core'", self.job["if"])
        for forbidden in ("pull-requests:", "checks:", "statuses:", "issues:",
                          "gh pr ", "gh run rerun", "pytest", "semgrep "):  # fmt: skip
            self.assertNotIn(forbidden, self.text)

    def test_no_other_workflow_calls_or_needs_it(self) -> None:
        for path in sorted(PR_WORKFLOW.parent.glob("*.yml")):
            if path != PR_WORKFLOW:
                self.assertNotIn(
                    PR_WORKFLOW.name, path.read_text(encoding="utf-8"), path.name
                )

    def test_inputs_reach_the_shell_only_through_the_environment(self) -> None:
        for step in self.job["steps"]:
            self.assertNotIn("${{ inputs.", step.get("run", ""), step.get("name"))
        bind = self.step("Bind the run")
        self.assertIn("nightly_shadow.py bind-run", bind["run"])
        self.assertIn('git rev-list --parents -n 1 "${REVISION}"', bind["run"])

    def test_the_tools_are_the_nightly_shadows_pins(self) -> None:
        pins = self.step("Read the nightly shadow's tool pins")
        self.assertIn("nightly_sink.read_shadow_pins()", pins["run"])
        self.assertEqual("${{ steps.pins.outputs.assurance }}",
                         self.step("released evaluator")["with"]["ref"])  # fmt: skip
        self.assertEqual("${{ steps.pins.outputs.harness }}",
                         self.step("Check out Harness")["with"]["ref"])  # fmt: skip
        self.assertIn("nightly_sink.read_shadow_sdk()", pins["run"])
        # No second copy of a pin for the converge engine to miss.
        self.assertNotRegex(
            self.text,
            r"(?m)^\s+(L9_ASSURANCE_RELEASE|L9_HARNESS_PIN|L9_SHADOW_SDK_REVISION"
            r"|sdk-revision): [0-9a-f]{40}",
        )
        for step in self.job["steps"]:
            if "uses" in step and not step["uses"].startswith("./"):
                self.assertRegex(step["uses"], r"@[0-9a-f]{40}$")
        nightly = yaml.safe_load(FULL_SUITE_WORKFLOW.read_text(encoding="utf-8"))
        [sdk] = [s for s in nightly["jobs"]["shadow"]["steps"] if s.get("id") == "sdk"]
        own = dict(self.step("Provision the admitted SDK")["with"])
        self.assertEqual("${{ steps.pins.outputs.sdk }}", own["sdk-revision"])
        self.assertEqual({**sdk["with"], "sdk-revision": own["sdk-revision"]}, own)

    def test_it_reads_one_receipt_of_the_named_run(self) -> None:
        download = self.step("Download that run")
        self.assertEqual(
            "l9-core-analyze-receipt-${{ steps.run.outputs.run-id }}-"
            "${{ steps.run.outputs.attempt }}-${{ steps.run.outputs.matrix-id }}",
            download["with"]["pattern"],
        )
        self.assertEqual("${{ steps.run.outputs.run-id }}", download["with"]["run-id"])
        self.assertEqual("${{ github.token }}", download["with"]["github-token"])
        evaluate = self.step("Evaluate in shadow")
        self.assertIn("--source pr-receipt", evaluate["run"])
        self.assertIn('--repository "${GITHUB_REPOSITORY}"', evaluate["run"])
        self.assertEqual(
            "${{ steps.run.outputs.revision }}", evaluate["env"]["REVISION"]
        )


FULL_SUITE_WORKFLOW = ROOT / ".github" / "workflows" / "nightly-full-suite.yml"


def shadow_pins() -> tuple[str, str]:
    sys.path.insert(0, str(ROOT / "tools"))
    import nightly_sink

    return nightly_sink.read_shadow_pins()


class RevisionDecisionTests(unittest.TestCase):
    """One decision per revision (docs/revision-decision.md). Harness and Assurance
    are the contract-keeping runners above; the pinned tools were run over a real
    night (docs/revision-decision.md, What it says today)."""

    SLUG = "quantum-l9-gate-sdk"
    REPO = "Quantum-L9/Gate_SDK"
    REVISION = "a" * 40
    OTHER = "b" * 40

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="l9-revision-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.findings = self.tmp / "findings"
        self.tests = self.tmp / "tests"
        self.leg = {"repository": self.REPO, "slug": self.SLUG}
        self.put_findings()
        self.put_tests()

    def observe(self, path: Path, revision: str, repository: str = "") -> None:
        owner, name = (repository or self.REPO).split("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {
            "subject": {
                "repository": {"owner": owner, "name": name},
                "revision": {"commit": revision},
            },
            "execution": {"completedAt": "2026-12-22T10:00:00Z"},
        }
        path.write_text(json.dumps(body), encoding="utf-8")

    def put_findings(self, revision: str = REVISION, attempt: int = 1) -> Path:
        name = f"l9-assurance-observations-shadow-nightly-{self.SLUG}-{attempt}"
        for file in ("mandatory-findings.json", "sdk-validation.json"):
            self.observe(self.findings / name / file, revision)
        return self.findings / name

    def put_tests(self, revision: str = REVISION) -> Path:
        name = f"{shadow.SOURCES['full-suite']}{self.SLUG}-1"
        self.observe(self.tests / name / "tests.json", revision)
        return self.tests / name

    def decide(
        self,
        tools: FakeTools | None = None,
        lookup: str = "found",
        listed: list[str] | None = None,
    ) -> dict[str, Any]:
        """``listed`` defaults to the artifacts that were downloaded."""
        if listed is None and self.findings.is_dir():
            listed = sorted(p.name for p in self.findings.iterdir())
        return self.decide_listed(tools, lookup, listed or [])

    def decide_listed(
        self, tools: FakeTools | None, lookup: str, listed: list[str] | None
    ) -> dict[str, Any]:
        self.tools = tools or FakeTools(verdict="pass")
        out = Path(tempfile.mkdtemp(dir=self.tmp))
        matrix = {"include": [{**self.leg, "revision": self.REVISION}]}
        result = revision_decision.decide(
            matrix, self.findings, self.tests, "7" if lookup == "found" else "",
            "assurance", "harness", out, self.tools, lookup=lookup, listed=listed,
        )  # fmt: skip
        self.result, self.summary = result, revision_decision.summary(result)
        written = json.loads((out / "decisions.json").read_text(encoding="utf-8"))
        self.assertEqual(result, written)
        self.assertEqual(1, sum(result["counts"].values()))
        [record] = result["subjects"]
        self.assertEqual(1, result["counts"][record["state"]])
        self.assertIn(record["reason"], self.summary)
        self.record_dir = out / "subjects" / self.SLUG
        return dict(record)

    def test_one_revision_is_judged_once_over_both_evidence_sets(self) -> None:
        record = self.decide()
        self.assertEqual("proven", record["state"])
        self.assertEqual(
            {"mandatory-findings.json", "sdk-validation.json", "tests.json"},
            set(record["observations"]),
        )
        # Byte for byte, and one decision (evaluated twice to prove replay).
        [source] = self.tests.glob("*/tests.json")
        copied = self.record_dir / "evidence" / "tests.json"
        self.assertEqual(source.read_bytes(), copied.read_bytes())
        self.assertEqual(2, self.tools.evaluations)

    def test_different_revisions_are_never_combined(self) -> None:
        for findings, tests in (
            (self.OTHER, self.REVISION),
            (self.REVISION, self.OTHER),
            (self.OTHER, self.OTHER),
        ):
            with self.subTest(findings=findings[:1], tests=tests[:1]):
                self.put_findings(findings)
                self.put_tests(tests)
                record = self.decide()
                self.assertEqual("not-proven", record["state"])
                self.assertIn(self.OTHER, record["reason"])
                self.assertNotIn("verdict", record)
                self.assertEqual(0, self.tools.evaluations)
                self.assertFalse((self.record_dir / "evidence").exists())

    def test_one_stray_observation_spoils_the_set(self) -> None:
        directory = self.put_findings()
        self.observe(directory / "repository-metadata.json", self.OTHER)
        record = self.decide()
        self.assertEqual("not-proven", record["state"])
        self.assertIn("never combined", record["reason"])
        self.observe(directory / "repository-metadata.json", self.REVISION, "Q/Other")
        self.assertIn("another repository", self.decide()["reason"])

    def test_missing_or_unreadable_evidence_is_not_proven(self) -> None:
        directory = self.put_findings()
        (directory / "sdk-validation.json").write_text("{}", encoding="utf-8")
        self.assertIn("unreadable", self.decide()["reason"])
        shutil.rmtree(self.findings)
        record = self.decide()
        self.assertEqual("not-proven", record["state"])
        self.assertIn("no findings evidence", record["reason"])
        self.put_findings()
        shutil.rmtree(self.tests)
        self.assertIn("no test evidence", self.decide()["reason"])

    def test_the_verdict_maps_to_three_states_and_names_every_gap(self) -> None:
        def control(name: str, status: str, unknown: str = "") -> dict[str, Any]:
            found: dict[str, Any] = {"controlId": name, "status": status}
            return {**found, "unknown": unknown} if unknown else found

        lint = control("L9.CI.LINT", "indeterminate", "missing-evidence")
        failed = control("L9.CI.TESTS", "fail")
        passed = control("L9.CI.SDK_VALIDATION", "pass")
        record = self.decide(
            FakeTools(verdict="indeterminate", controls=[passed, lint])
        )
        self.assertEqual("not-proven", record["state"])
        self.assertEqual("undecided: L9.CI.LINT (missing-evidence)", record["reason"])
        record = self.decide(FakeTools(verdict="fail", controls=[failed, lint]))
        self.assertEqual("failed", record["state"])
        self.assertEqual(
            "failed: L9.CI.TESTS (fail); undecided: L9.CI.LINT (missing-evidence)",
            record["reason"],
        )

    def test_a_tool_that_does_not_finish_proves_nothing(self) -> None:
        for fault in ({"admit": 3}, {"rejected": 1}, {"nondeterministic": True},
                      {"unverified": True}, {"collect": 10}):  # fmt: skip
            with self.subTest(fault=fault):
                record = self.decide(FakeTools(verdict="pass", **fault))
                self.assertEqual("not-proven", record["state"])

    def test_the_newest_attempt_of_a_leg_is_its_evidence(self) -> None:
        self.put_findings(self.OTHER, attempt=1)
        self.put_findings(self.REVISION, attempt=12)
        self.assertEqual("proven", self.decide()["state"])

    def test_the_nights_findings_run_is_a_recent_scheduled_run_of_main(self) -> None:
        now = datetime(2026, 12, 22, 10, 30, tzinfo=timezone.utc)
        good = {
            "id": 5,
            "path": ".github/workflows/nightly-sink.yml",
            "event": "schedule",
            "status": "completed",
            "conclusion": "failure",
            "head_branch": "main",
            "created_at": "2026-12-22T08:50:20Z",
        }
        older = {**good, "id": 9, "created_at": "2026-12-21T10:50:20Z"}
        find = revision_decision.findings_run
        self.assertEqual("5", find({"workflow_runs": [older, good]}, now))
        for field, value in (
            ("path", ".github/workflows/other.yml"),
            ("event", "workflow_dispatch"),
            ("status", "in_progress"),
            ("head_branch", "other"),
            ("created_at", "2026-12-21T08:50:20Z"),
            ("created_at", "2026-12-22T11:00:00Z"),
            ("created_at", None),
        ):
            with self.subTest(field=field, value=value):
                self.assertEqual(
                    "", find({"workflow_runs": [{**good, field: value}]}, now)
                )
        self.assertEqual("", find({"workflow_runs": []}, now))

    def main(self, *argv: str) -> str:
        out = io.StringIO()
        with (
            unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.tmp)}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            revision_decision.main(argv)
        return out.getvalue()

    def test_a_failed_lookup_is_not_a_night_without_a_run(self) -> None:
        listing = self.tmp / "runs.json"
        for body, lookup in (
            ("not json", "failed"),
            ("{}", "failed"),  # what the step leaves when the request failed
            ('{"message": "Forbidden", "status": "403"}', "failed"),
            ("[]", "failed"),
            ('{"total_count": 0, "workflow_runs": []}', "none"),
        ):
            with self.subTest(body=body):
                listing.write_text(body, encoding="utf-8")
                self.assertEqual(
                    f"run-id=\nlookup={lookup}\n",
                    self.main("findings-run", "--runs", str(listing)),
                )

    def test_a_failed_lookup_is_named_as_one(self) -> None:
        shutil.rmtree(self.findings)
        record = self.decide(lookup="failed")
        self.assertEqual("not-proven", record["state"])
        self.assertIn("could not be looked up", record["reason"])
        self.assertEqual("failed", self.result["findingsLookup"])
        self.assertIn("Findings run: unknown, the lookup failed", self.summary)
        for absence in ("none in the last 24 hours", "no findings evidence"):
            self.assertNotIn(absence, self.summary)
        # A night without a run is still said to be one.
        self.assertIn("no findings evidence", self.decide(lookup="none")["reason"])
        self.assertEqual("none", self.result["findingsLookup"])
        self.assertIn("none in the last 24 hours", self.summary)

    @staticmethod
    def pages(*names: str) -> list[dict[str, Any]]:
        """A sink run's listing: a full first page, then ``names`` on the second."""
        first = [{"name": f"bandit-{n}"} for n in range(100)]
        second = [{"name": name} for name in names]
        total = len(first) + len(second)
        return [{"total_count": total, "artifacts": p} for p in (first, second)]

    def test_the_second_page_of_the_findings_artifacts_is_read(self) -> None:
        name = f"l9-assurance-observations-shadow-nightly-{self.SLUG}-1"
        pages = self.pages(name, "l9-instance-bundles-nightly-x-1")
        self.assertEqual([name], revision_decision.listed_findings(pages))
        for broken in (pages[:1], [], {}, [{}], [{"artifacts": None}], None):
            with self.subTest(broken=str(broken)[:20]), self.assertRaises(ValueError):
                revision_decision.listed_findings(broken)

    def test_an_incomplete_download_is_not_an_absence(self) -> None:
        name = self.put_findings().name
        self.assertEqual("proven", self.decide(listed=[name])["state"])
        self.assertIn("Findings artifacts: 1 of 1 downloaded", self.summary)
        # A newer attempt that was not downloaded is not replaced by an older one.
        newer = name.removesuffix("1") + "2"
        record = self.decide(listed=[name, newer])
        self.assertEqual("not-proven", record["state"])
        self.assertIn(f"{newer} is listed but was not downloaded", record["reason"])
        self.assertEqual(
            {"listed": 2, "downloaded": 1}, self.result["findingsArtifacts"]
        )
        shutil.rmtree(self.findings)
        reason = self.decide(listed=[name])["reason"]
        self.assertIn(f"{name} is listed but was not downloaded", reason)
        self.assertNotIn("no findings evidence", self.summary)

    def test_an_incomplete_listing_is_not_an_absence(self) -> None:
        # What was downloaded is still evidence; what was not is unknown.
        self.assertEqual("proven", self.decide_listed(None, "found", None)["state"])
        shutil.rmtree(self.findings)
        record = self.decide_listed(None, "found", None)
        self.assertIn("could not be listed in full", record["reason"])
        self.assertIsNone(self.result["findingsArtifacts"])
        self.assertIn("Findings artifacts: unknown", self.summary)
        self.assertNotIn("no findings evidence", self.summary)

    def test_the_command_reads_the_listing_the_step_wrote(self) -> None:
        shutil.rmtree(self.findings)
        plan, listing = self.tmp / "plan.json", self.tmp / "artifacts.json"
        leg = {**self.leg, "revision": self.REVISION}
        plan.write_text(json.dumps({"include": [leg]}), encoding="utf-8")
        name = f"l9-assurance-observations-shadow-nightly-{self.SLUG}-1"
        for body, reason in (
            (self.pages(name), f"{name} is listed but was not downloaded"),
            (self.pages("other"), "no findings evidence"),
            (self.pages(name)[:1], "could not be listed in full"),
            ([], "could not be listed in full"),
        ):
            with self.subTest(reason=reason):
                listing.write_text(json.dumps(body), encoding="utf-8")
                text = self.main(
                    "decide", "--plan", str(plan), "--findings", str(self.findings),
                    "--tests", str(self.tests), "--assurance", "a", "--harness", "h",
                    "--output", str(self.tmp / "out"), "--findings-run", "7",
                    "--findings-lookup", "found", "--findings-artifacts", str(listing),
                    "--summary", str(self.tmp / "summary.md"),
                )  # fmt: skip
                self.assertIn(reason, text)


if __name__ == "__main__":
    unittest.main()

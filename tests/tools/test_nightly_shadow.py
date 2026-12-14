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

    def __call__(
        self, executable: str, args: Sequence[str]
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((executable, tuple(args)))
        value = dict(zip(args[::1], list(args[1:]) + [""]))

        def done(code: int, stdout: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess([executable, *args], code, stdout, "")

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


def shadow_pins() -> tuple[str, str]:
    sys.path.insert(0, str(ROOT / "tools"))
    import nightly_sink

    return nightly_sink.SHADOW_ASSURANCE, nightly_sink.SHADOW_HARNESS


if __name__ == "__main__":
    unittest.main()

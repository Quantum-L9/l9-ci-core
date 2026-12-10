"""Shadow Assurance evidence producers in the central Semgrep scan (CORE-OBS-SHADOW).

central-semgrep.yml (and its renders: the nightly sink and the promotion canary's
scan leg) projects three l9.assurance observations with the SDK's own projectors
(`l9-ci observation project-*`). Shadow: never a gate, never on a consumer pull
request. Missing evidence is a declared absence, never a pass. The three bind the
same revision, run, attempt and configuration digest.

The behaviour tests execute the projector steps' own `run:` scripts with bash,
against a recording fake `l9-ci`; the fixture test validates observations that
those same scripts emitted with the real SDK against the SDK's observation schema.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
SCAN = WORKFLOWS / "central-semgrep.yml"
RENDERS = {
    WORKFLOWS / "nightly-sink.yml": "sink",
    WORKFLOWS / "promotion-canary.yml": "scan",
}
COMPATIBILITY = ROOT / ".l9" / "sdk-compatibility.yaml"
FIXTURES = ROOT / "tests" / "fixtures" / "assurance-observations"
SCHEMA_SHA256 = "219cbd11edb958e09578d0450469acdd85c357d18ca1de9356cd270290c56b6a"

PROJECTORS = {
    "obs_findings": (
        "l9.mandatory-findings",
        "project-mandatory-findings",
        "mandatory-findings.json",
    ),
    "obs_validation": (
        "l9.sdk-validation",
        "project-sdk-validation",
        "sdk-validation.json",
    ),
    "obs_metadata": (
        "l9.repository-metadata",
        "project-repository-metadata",
        "repository-metadata.json",
    ),
}
BUNDLE_PROJECTORS = ("obs_findings", "obs_validation")
CLI_PATHS = tuple(f"observation {command}" for _, command, _ in PROJECTORS.values())
BINDING = (
    "--repository",
    "--revision",
    "--configuration-digest",
    "--run-id",
    "--attempt",
)
DIGEST = "e67d23e7820c49a8051dac2831f38290f5e72f66c8db5079eeb60d82f14894c0"

FAKE_L9_CI = """\
#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
record = {"args": args}
if "--repository-root" in args:
    import subprocess
    root = args[args.index("--repository-root") + 1]
    def git(*a):
        return subprocess.run(["git", "-C", root, *a], capture_output=True, text=True).stdout.strip()
    record["root_head"] = git("rev-parse", "HEAD")
    record["root_dirty"] = git("status", "--porcelain")
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(record) + "\\n")
code = int(os.environ.get("FAKE_EXIT", "0"))
if code == 0:
    out = pathlib.Path(args[args.index("--output") + 1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("{}", encoding="utf-8")
sys.exit(code)
"""


def job_steps(path: Path, job: str | None = None) -> list[dict[str, Any]]:
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    if job is None:
        [only] = jobs.values()
        return list(only["steps"])
    return list(jobs[job]["steps"])


def projector_steps(steps: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {step["id"]: step for step in steps if step.get("id") in PROJECTORS}


class Harness(unittest.TestCase):
    """Runs one projector step's own script the way the runner would."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="obs-shadow-"))
        self.fake = self.tmp / "l9-ci"
        self.fake.write_text(FAKE_L9_CI, encoding="utf-8")
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IEXEC)
        self.log = self.tmp / "calls.jsonl"
        self.summary = self.tmp / "summary.md"
        self.bundle = self.tmp / "finding-bundle.json"
        self.bundle.write_text("{}", encoding="utf-8")
        self.out = self.tmp / "observations"
        self.revision = self.commit_fixture_repository()
        self.steps = projector_steps(job_steps(SCAN))

    def run_step(
        self, step_id: str, **overrides: str
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "FAKE_LOG": str(self.log),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "L9_CI": str(self.fake),
            "SDK_OUTCOME": "success",
            "BUNDLE_RUN": "success",
            "BUNDLE_VALIDATE": "success",
            "BUNDLE": str(self.bundle),
            "OBS_DIR": str(self.out),
            "OBS_REPOSITORY": "Quantum-L9/example",
            "OBS_REVISION": self.revision,
            "RUNNER_TEMP": str(self.runner_temp),
            "OBS_RUN_ID": "4242",
            "OBS_ATTEMPT": "2",
            "OBS_DIGEST": DIGEST,
        }
        env.update(overrides)
        # The step's shell is bash -e (GitHub's default for `run:` on Linux).
        return subprocess.run(
            [
                "bash",
                "--noprofile",
                "--norc",
                "-e",
                "-o",
                "pipefail",
                "-c",
                self.steps[step_id]["run"],
            ],
            env=env,
            cwd=self.tmp,
            capture_output=True,
            text=True,
            check=False,
        )

    def commit_fixture_repository(self) -> str:
        """The step's working directory is a checkout at OBS_REVISION."""
        self.runner_temp = self.tmp / "runner-temp"
        self.runner_temp.mkdir()

        self.git("init", "--quiet")
        (self.tmp / "app.py").write_text("print('ok')\n", encoding="utf-8")
        # The fixture adopts the SDK manifest contract (l9-ci-sdk ADR 0009) by
        # tracking MANIFEST.md. Only an adopting repository is projected.
        (self.tmp / "MANIFEST.md").write_text("# Manifest\n", encoding="utf-8")
        self.git("add", "--", "app.py", "MANIFEST.md")
        return self.commit("fixture")

    def git(self, *args: str) -> str:
        # Fixed dates: a commit (so OBS_REVISION) is identical in every setUp,
        # whatever second the test runs in.
        fixed = "2026-12-05T00:00:00+00:00"
        env = {
            **os.environ,
            "GIT_AUTHOR_DATE": fixed,
            "GIT_COMMITTER_DATE": fixed,
        }
        return subprocess.run(
            ["git", "-C", str(self.tmp), *args],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        ).stdout.strip()

    def commit(self, message: str) -> str:
        self.git(
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@invalid",
            "commit",
            "--quiet",
            "-m",
            message,
        )
        return self.git("rev-parse", "HEAD")

    def records(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
        ]

    def calls(self) -> list[list[str]]:
        return [record["args"] for record in self.records()]


class ProjectorStepsTests(unittest.TestCase):
    def test_the_scan_and_both_renders_carry_the_same_three_steps(self) -> None:
        scan = projector_steps(job_steps(SCAN))
        self.assertEqual(set(PROJECTORS), set(scan))
        for path, job in RENDERS.items():
            with self.subTest(render=path.name):
                rendered = projector_steps(job_steps(path, job))
                self.assertEqual(set(PROJECTORS), set(rendered))
                for step_id in PROJECTORS:
                    self.assertEqual(
                        scan[step_id]["run"], rendered[step_id]["run"], step_id
                    )
                    self.assertEqual(
                        scan[step_id]["if"], rendered[step_id]["if"], step_id
                    )

    def test_each_step_calls_its_sdk_projector_and_asserts_no_status(self) -> None:
        for step_id, (_, command, _) in PROJECTORS.items():
            run = projector_steps(job_steps(SCAN))[step_id]["run"]
            with self.subTest(step=step_id):
                self.assertIn(f"observation {command}", run)
                self.assertNotIn("observation build", run)
                self.assertNotIn("--status", run)
                self.assertIn("--mode shadow", run)

    def test_the_three_bind_identical_revision_run_attempt_and_digest(self) -> None:
        for path, job in ((SCAN, None), *RENDERS.items()):
            steps = projector_steps(job_steps(path, job))
            with self.subTest(workflow=path.name):
                for key in (
                    "OBS_REPOSITORY",
                    "OBS_REVISION",
                    "OBS_RUN_ID",
                    "OBS_ATTEMPT",
                    "OBS_DIGEST",
                ):
                    values = {steps[s]["env"][key] for s in PROJECTORS}
                    self.assertEqual(1, len(values), f"{key} differs: {values}")
                env = steps["obs_findings"]["env"]
                self.assertIn("github.run_id", env["OBS_RUN_ID"])
                self.assertIn("github.run_attempt", env["OBS_ATTEMPT"])
                self.assertIn("governance-digest", env["OBS_DIGEST"])
        scan_env = projector_steps(job_steps(SCAN))["obs_findings"]["env"]
        self.assertEqual("${{ github.sha }}", scan_env["OBS_REVISION"])
        self.assertEqual("${{ github.repository }}", scan_env["OBS_REPOSITORY"])

    def test_shadow_never_gates(self) -> None:
        """No step or job reads the projectors; the scan never runs on a PR."""
        for path, job in ((SCAN, None), *RENDERS.items()):
            text = path.read_text(encoding="utf-8")
            with self.subTest(workflow=path.name):
                self.assertIsNone(
                    re.search(r"steps\.obs_(findings|validation|metadata)\b", text),
                    "a step reads a shadow projector's outcome or outputs",
                )
                for step in projector_steps(job_steps(path, job)).values():
                    self.assertTrue(step["if"].startswith("always()"), step["id"])
        on = yaml.safe_load(SCAN.read_text(encoding="utf-8"))[True]
        self.assertEqual(
            {"workflow_call"}, set(on), "central-semgrep never runs on a pull request"
        )
        [upload] = [
            s
            for s in job_steps(SCAN)
            if s.get("name") == "Upload assurance observations (shadow)"
        ]
        self.assertEqual("ignore", upload["with"]["if-no-files-found"])
        names = [s.get("name") or s.get("id") for s in job_steps(SCAN)]
        self.assertLess(
            names.index("Upload assurance observations (shadow)"),
            names.index("Enforce central mode on SDK technical gate"),
        )

    def test_the_bundle_projectors_wait_on_the_bundle_and_validate_steps(self) -> None:
        steps = job_steps(SCAN)
        ids = {s.get("id") for s in steps}
        self.assertLessEqual({"bundle_run", "bundle_validate"}, ids)
        for step_id in BUNDLE_PROJECTORS:
            env = projector_steps(steps)[step_id]["env"]
            self.assertEqual("${{ steps.bundle_run.outcome }}", env["BUNDLE_RUN"])
            self.assertEqual(
                "${{ steps.bundle_validate.outcome }}", env["BUNDLE_VALIDATE"]
            )


class MissingEvidenceTests(Harness):
    """Missing evidence is no observation and an `evidence absent` line, never a pass."""

    def assert_absent(
        self, step_id: str, result: subprocess.CompletedProcess[str]
    ) -> None:
        check = PROJECTORS[step_id][0]
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(f"evidence absent: {check}", result.stdout)
        self.assertEqual([], self.calls(), "no projector may run")
        self.assertFalse(
            self.out.exists() and any(self.out.iterdir()), "no observation"
        )
        summary = self.summary.read_text(encoding="utf-8")
        self.assertIn("evidence absent", summary)
        self.assertNotIn("pass", summary.lower())

    def test_a_missing_or_unvalidated_bundle_emits_nothing(self) -> None:
        cases = {
            "bundle step skipped": {"BUNDLE_RUN": "skipped"},
            "bundle step failed": {"BUNDLE_RUN": "failure"},
            "validate step skipped": {"BUNDLE_VALIDATE": "skipped"},
            "validate step failed": {"BUNDLE_VALIDATE": "failure"},
            "bundle step never ran": {"BUNDLE_RUN": ""},
            "bundle file missing": {"BUNDLE": str(self.tmp / "absent.json")},
        }
        for step_id in BUNDLE_PROJECTORS:
            for name, overrides in cases.items():
                with self.subTest(step=step_id, case=name):
                    self.setUp()
                    self.assert_absent(step_id, self.run_step(step_id, **overrides))

    def test_an_empty_bundle_emits_nothing(self) -> None:
        self.bundle.write_text("", encoding="utf-8")
        for step_id in BUNDLE_PROJECTORS:
            with self.subTest(step=step_id):
                self.assert_absent(step_id, self.run_step(step_id))

    def test_no_sdk_or_no_digest_emits_nothing(self) -> None:
        for step_id in PROJECTORS:
            for name, overrides in {
                "sdk not provisioned": {"SDK_OUTCOME": "failure"},
                "sdk executable empty": {"L9_CI": ""},
                "digest missing": {"OBS_DIGEST": ""},
                "digest not sha256 hex": {"OBS_DIGEST": "sha256:" + DIGEST},
            }.items():
                with self.subTest(step=step_id, case=name):
                    self.setUp()
                    self.assert_absent(step_id, self.run_step(step_id, **overrides))


class PresentEvidenceTests(Harness):
    def test_each_projector_runs_once_with_the_shared_binding(self) -> None:
        bindings = []
        for step_id, (check, command, file_name) in PROJECTORS.items():
            self.setUp()
            result = self.run_step(step_id)
            with self.subTest(step=step_id):
                self.assertEqual(0, result.returncode, result.stderr)
                [call] = self.calls()
                self.assertEqual(["observation", command], call[:2])
                self.assertEqual(
                    str(self.out / file_name), call[call.index("--output") + 1]
                )
                self.assertEqual("shadow", call[call.index("--mode") + 1])
                if step_id in BUNDLE_PROJECTORS:
                    self.assertEqual(str(self.bundle), call[call.index("--input") + 1])
                self.assertIn(
                    f"`{check}`: observation emitted",
                    self.summary.read_text(encoding="utf-8"),
                )
                bindings.append(tuple(call[call.index(flag) + 1] for flag in BINDING))
        self.assertEqual(1, len(set(bindings)), bindings)
        self.assertEqual(
            ("Quantum-L9/example", self.revision, DIGEST, "4242", "2"), bindings[0]
        )

    def test_metadata_measures_a_clean_checkout_of_the_revision(self) -> None:
        """#434 canary run 47471030477: the scan has already written the SDK
        and its runtime files into the checkout, and the SDK projector refuses
        a dirty tree. The step hands it a clean checkout of exactly
        OBS_REVISION and removes it afterwards."""
        runtime = self.tmp / ".l9" / "runtime"
        runtime.mkdir(parents=True)
        (runtime / "sdk-files").write_text("x", encoding="utf-8")
        (self.tmp / "app.py").write_text("print('changed')\n", encoding="utf-8")
        result = self.run_step("obs_metadata")
        self.assertEqual(0, result.returncode, result.stderr)
        [record] = self.records()
        root = record["args"][record["args"].index("--repository-root") + 1]
        self.assertNotEqual(".", root)
        self.assertTrue(root.startswith(str(self.runner_temp)), root)
        self.assertEqual(self.revision, record["root_head"])
        self.assertEqual("", record["root_dirty"], "handed a dirty tree")
        self.assertEqual([], list(self.runner_temp.iterdir()), "checkout left behind")

    def test_a_projector_error_is_a_declared_absence(self) -> None:
        """CTO ruling (#434): a projector error never fails the step (later
        steps' implicit success() must not depend on a shadow observation),
        yet it is never a pass: no observation, and the reason is logged."""
        for step_id, (check, _, file_name) in PROJECTORS.items():
            with self.subTest(step=step_id):
                self.setUp()
                self.out.mkdir(parents=True)
                (self.out / file_name).write_text("partial", encoding="utf-8")
                result = self.run_step(step_id, FAKE_EXIT="5")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn(
                    f"evidence absent: {check} (projector failed (exit 5))",
                    result.stdout,
                )
                self.assertFalse((self.out / file_name).exists(), "partial output")
                self.assertNotIn("observation emitted", self.summary_text())

    def test_metadata_without_a_clean_checkout_is_a_declared_absence(self) -> None:
        result = self.run_step("obs_metadata", OBS_REVISION="b" * 40)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(
            "evidence absent: l9.repository-metadata (revision not in the checkout)",
            result.stdout,
        )
        self.assertEqual([], self.calls(), "no projector may run")
        self.assertEqual([], list(self.runner_temp.iterdir()), "checkout left behind")

    def test_metadata_for_a_repository_without_a_manifest_is_a_declared_absence(
        self,
    ) -> None:
        """The SDK manifest contract is opt-in (l9-ci-sdk ADR 0009): a
        repository adopts it by tracking MANIFEST.md. The canary projected
        l9.repository-metadata for l9-ci-core, which tracks none, and the SDK
        reported `failed` for a contract the repository never adopted
        (l9-assurance#62 shadow parity, run 48216578608). A repository with no
        tracked manifest gets no observation and a declared absence. That is
        never a pass: Assurance reads it as indeterminate."""
        self.git("rm", "--quiet", "--cached", "--", "MANIFEST.md")
        revision = self.commit("no manifest")
        result = self.run_step("obs_metadata", OBS_REVISION=revision)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(
            "evidence absent: l9.repository-metadata (repository does not track "
            "MANIFEST.md; SDK manifest contract not adopted)",
            result.stdout,
        )
        self.assertEqual([], self.calls(), "no projector may run")
        self.assertFalse((self.out / "repository-metadata.json").exists())
        self.assertNotIn("observation emitted", self.summary_text())
        self.assertEqual([], list(self.runner_temp.iterdir()), "checkout left behind")

    def test_metadata_does_not_wait_on_the_bundle(self) -> None:
        """Ruling (2): repository metadata is projected from the tree."""
        result = self.run_step(
            "obs_metadata", BUNDLE_RUN="failure", BUNDLE_VALIDATE="skipped"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        [call] = self.calls()
        self.assertEqual(["observation", "project-repository-metadata"], call[:2])
        env = projector_steps(job_steps(SCAN))["obs_metadata"]["env"]
        self.assertNotIn("BUNDLE_RUN", env)
        self.assertNotIn("BUNDLE_VALIDATE", env)

    def summary_text(self) -> str:
        if not self.summary.exists():
            return ""
        return self.summary.read_text(encoding="utf-8")


class RealBundleFixtureTests(unittest.TestCase):
    """Observations the steps emitted with the real SDK 7de738e9, on a real bundle."""

    schema = json.loads(
        (FIXTURES / "observation.schema.json").read_text(encoding="utf-8")
    )

    def test_the_schema_copy_is_the_sdk_revisions_file(self) -> None:
        digest = hashlib.sha256(
            (FIXTURES / "observation.schema.json").read_bytes()
        ).hexdigest()
        self.assertEqual(SCHEMA_SHA256, digest)

    def test_the_three_observations_validate_against_the_sdk_schema(self) -> None:
        validator_class = jsonschema.validators.validator_for(self.schema)
        validator_class.check_schema(self.schema)
        validator = validator_class(
            self.schema, format_checker=jsonschema.FormatChecker()
        )
        for check, _, file_name in PROJECTORS.values():
            document = json.loads((FIXTURES / file_name).read_text(encoding="utf-8"))
            with self.subTest(observation=file_name):
                self.assertEqual(
                    [], [e.message for e in validator.iter_errors(document)]
                )
                self.assertEqual(check, document["check"]["id"])
                self.assertEqual("shadow", document["check"]["mode"])

    def test_the_observations_share_the_bundles_revision_and_one_binding(self) -> None:
        bundle = json.loads(
            (FIXTURES / "finding-bundle.json").read_text(encoding="utf-8")
        )
        documents = [
            json.loads((FIXTURES / f).read_text(encoding="utf-8"))
            for _, _, f in PROJECTORS.values()
        ]
        keys = {
            (
                d["subject"]["revision"]["commit"],
                d["execution"]["runId"],
                d["execution"]["attempt"],
                d["check"]["configurationDigest"]["value"],
            )
            for d in documents
        }
        self.assertEqual(1, len(keys), keys)
        [(commit, _, _, _)] = keys
        self.assertEqual(bundle["snapshot"]["revision"], commit)
        findings = json.loads(
            (FIXTURES / "mandatory-findings.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(bundle["findings"]), findings["summary"]["findingCount"])


class CompatibilityTests(unittest.TestCase):
    def test_the_observation_paths_are_required_cli_paths(self) -> None:
        data = yaml.safe_load(COMPATIBILITY.read_text(encoding="utf-8"))
        default = data["default"]["revision"]
        entries = {entry["revision"]: entry for entry in data["supported"]}
        for revision in (default, "e9407b71054eca7d2c1c2fdef9e63e6dbf268a02"):
            with self.subTest(revision=revision):
                for path in CLI_PATHS:
                    self.assertIn(path, entries[revision]["required_cli_paths"])


# --- Auditor findings (CORE-OBS-SHADOW, independent auditor; builder must not edit) ---
SHADOW_STEP_NAMES = ("Upload assurance observations (shadow)",)


class AuditorShadowNeverGatesTests(Harness):
    """A shadow projector's outcome must not decide whether a gate step runs.

    Contract: "no gate reads their result". A step with no explicit status
    function in its ``if`` carries an implicit ``success()``, which is false
    once any earlier step failed. Placed after the projectors, such a step is
    skipped whenever a projector fails, so a shadow observation decides whether
    "Enforce central mode on SDK technical gate" runs at all.
    """

    def test_no_gate_step_after_a_projector_reads_its_outcome_implicitly(self) -> None:
        failing = []
        for step_id in PROJECTORS:
            self.setUp()
            if self.run_step(step_id, FAKE_EXIT="5").returncode != 0:
                failing.append(step_id)
        if not failing:
            return  # a projector error never fails its step: nothing downstream can read it
        for path, job in ((SCAN, None), *RENDERS.items()):
            steps = job_steps(path, job)
            first = min(i for i, s in enumerate(steps) if s.get("id") in PROJECTORS)
            for step in steps[first:]:
                if (
                    step.get("id") in PROJECTORS
                    or step.get("name") in SHADOW_STEP_NAMES
                ):
                    continue
                condition = str(step.get("if", ""))
                with self.subTest(
                    workflow=path.name, step=step.get("name") or step.get("id")
                ):
                    self.assertRegex(
                        condition,
                        r"\b(always|cancelled|failure)\(\)",
                        "this step runs after the shadow projectors under an implicit "
                        "success(), so a failing projector skips it: the shadow "
                        "observation gates it",
                    )


class AuditorProjectorErrorIsDeclaredAbsenceTests(Harness):
    """CTO ruling (#434): continue-on-error is dropped; each projector step
    exits 0 itself on a projector error, with an "evidence absent" log line."""

    def test_a_projector_error_exits_zero_with_evidence_absent(self) -> None:
        for step_id in PROJECTORS:
            with self.subTest(step=step_id):
                self.setUp()
                result = self.run_step(step_id, FAKE_EXIT="5")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("evidence absent", result.stdout)
                self.assertNotIn(
                    "observation emitted",
                    self.summary.read_text(encoding="utf-8")
                    if self.summary.exists()
                    else "",
                )
                self.assertEqual(1, len(self.calls()), "the projector ran once")


if __name__ == "__main__":
    unittest.main()

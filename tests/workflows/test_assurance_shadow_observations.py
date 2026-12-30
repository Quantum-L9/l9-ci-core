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

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import target_visibility  # noqa: E402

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
                    # The same condition, behind the leg's own refusal of a
                    # target that may not run here (AGENTS.md §111).
                    self.assertEqual(
                        scan[step_id]["if"],
                        rendered[step_id]["if"].replace(
                            f" && {target_visibility.LEG_PASSED}", "", 1
                        ),
                        step_id,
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


# --- tools/leg_evidence.py: what a leg shows about lint and the Gate SDK --------

LEG_SPEC = importlib.util.spec_from_file_location(
    "leg_evidence", ROOT / "tools/leg_evidence.py"
)
assert LEG_SPEC
assert LEG_SPEC.loader
leg = importlib.util.module_from_spec(LEG_SPEC)
sys.modules["leg_evidence"] = leg
LEG_SPEC.loader.exec_module(leg)

LEG_SCHEMA = json.loads((ROOT / ".l9/core-leg-evidence.schema.json").read_text("utf-8"))
LEG_REVISION = "a" * 40
LEG_RELEASE = ("v1.3.4", "5" * 40)
LEG_LOCK = (
    '[[package]]\nname = "constellation-node-sdk"\nversion = "{v}"\n'
    'source = {{ git = "https://github.com/Quantum-L9/Gate_SDK.git?tag=v1#{c}" }}\n'
)
LEG_DECLARES = '[project]\nname = "x"\ndependencies = ["constellation-node-sdk"]\n'


class LegCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.workspace = self.root / "consumer"
        self.workspace.mkdir()
        self.receipt = self.root / "receipt"
        self.receipt.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.git("init", "-q")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.workspace, check=True)

    def files(self, **contents: str) -> None:
        self.write({k.replace("__", "/"): v for k, v in contents.items()})

    def write(self, contents: dict[str, str]) -> None:
        for name, text in contents.items():
            path = self.workspace / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            self.git("add", "--", name)

    def commit(self) -> None:
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")

    def tool(self, name: str, code: int) -> None:
        path = self.bin / name
        path.write_text(
            '#!/bin/sh\nfor last; do :; done\n[ "$last" = --version ] && exit 0\n'
            f"echo {name} \"$PWD\" >> '{self.root}/ran'\nexit {code}\n"
        )
        path.chmod(0o755)

    def lint(self, recipe: str, **contents: str) -> dict[str, Any]:
        self.write(
            {"Makefile": "check:\n" + "".join(f"\t{x}\n" for x in recipe.split("\n"))}
        )
        self.files(**contents)
        self.commit()
        path = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {"PATH": path}):
            return dict(leg.lint_facts(self.workspace))


class LegLintTests(LegCase):
    def test_lint_and_types_are_recorded_apart(self) -> None:
        self.tool("ruff", 0)
        self.tool("mypy", 1)
        facts = self.lint("@ruff check .\n@ruff format --check .\n@mypy src")
        self.assertEqual("known", facts["status"])
        self.assertEqual([0, 0], [c["exit"] for c in facts["commands"]])
        self.assertEqual(["mypy src"], facts["not_lint"])
        self.assertNotIn("mypy", (self.root / "ran").read_text("utf-8"))
        self.assertIs(False, facts["workspace_changed"])

    def test_a_lint_failure_is_recorded_whatever_the_types_do(self) -> None:
        self.tool("ruff", 1)
        self.assertEqual(
            [1], [c["exit"] for c in self.lint("ruff check .\nmypy .")["commands"]]
        )

    def test_a_failure_the_recipe_ignores_is_still_a_failure(self) -> None:
        self.tool("ruff", 1)
        self.assertEqual(
            [1], [c["exit"] for c in self.lint("-ruff check .")["commands"]]
        )

    def test_a_subdirectory_is_kept(self) -> None:
        # Constellation.Gate: from the root the same command exits 1 or 2.
        self.tool("ruff", 0)
        facts = self.lint("@cd gate && ruff check src && mypy src", gate__a="x")
        self.assertEqual(["gate"], [c["cwd"] for c in facts["commands"]])
        self.assertIn(f"{self.workspace}/gate", (self.root / "ran").read_text("utf-8"))

    def test_a_package_script_is_resolved(self) -> None:
        self.tool("eslint", 0)
        scripts = {"scripts": {"lint": "npm run js && tsc --noEmit", "js": "eslint ."}}
        self.write({"package.json": json.dumps(scripts)})
        facts = self.lint("npm run lint")
        self.assertEqual([["eslint", "."]], [c["argv"] for c in facts["commands"]])
        self.assertEqual(["tsc --noEmit"], facts["not_lint"])

    def test_a_linter_that_cannot_be_isolated_is_unmeasured(self) -> None:
        for recipe in (
            "ruff check . || true",
            "if true; then ruff check .; fi",
            'bash -c "ruff check ."',
            "git ls-files | xargs ruff check",
        ):
            with self.subTest(recipe=recipe):
                self.setUp()
                facts = self.lint(recipe)
                self.assertEqual("unknown", facts["status"])
                self.assertIn("ruff runs inside", facts["reason"])

    def test_every_way_to_call_a_linter_is_run_or_unmeasured(self) -> None:
        scripts = {"package.json": json.dumps({"scripts": {"lint": "eslint ."}})}
        nested = {"web/package.json": scripts["package.json"]}
        for recipe, files, expected in (
            ("uv run --group dev ruff check .", {}, [(".", "ruff")]),
            ("uv run --extra x --python 3.12 ruff check .", {}, [(".", "ruff")]),
            ("uvx ruff check .", {}, [(".", "ruff")]),
            ("poetry run ruff check .", {}, [(".", "ruff")]),
            ("python3 -I -m ruff check .", {}, [(".", "ruff")]),
            ("timeout 60 ruff check .", {}, [(".", "ruff")]),
            ("pnpm exec eslint .", {}, [(".", "eslint")]),
            ("npx eslint@9 .", {}, [(".", "eslint")]),
            ("npx --yes @biomejs/biome@2.5.8 ci .", {}, [(".", "biome")]),
            ("npx -p @biomejs/biome biome ci .", {}, [(".", "biome")]),
            ("command ruff check .", {}, [(".", "ruff")]),
            ("pnpm lint", scripts, [(".", "eslint")]),
            ("yarn lint", scripts, [(".", "eslint")]),
            ("npm run --silent lint", scripts, [(".", "eslint")]),
            ("npm --prefix web run lint", nested, [("web", "eslint")]),
            ("cd web && npm run lint", nested, [("web", "eslint")]),
            # Whatever is not followed is named as the reason, never left out.
            ("ruff check --fix .", {}, None),
            ("pre-commit run ruff", {}, None),
            ("npm run lint --workspace web", scripts, None),
            ("npm run absent", scripts, None),
            ('sh -c "npm run lint"', scripts, None),
            ("npm run lint || true", scripts, None),
            ("make lint || true", {}, None),
            ("(cd web && ruff check .)", nested, None),
            ("npm it", scripts, None),
            ("yarn workspace web lint", nested, None),
            ("yarn turbo run lint", scripts, None),
            ("npm exec -p eslint -- tsc", {}, None),
            ("npx --call='eslint .'", {}, None),
            ("python3 -mruff check .", {}, None),
            ("node node_modules/eslint/bin/eslint.js .", {}, None),
            ("docker run ghcr.io/astral-sh/ruff:0.14 check .", {}, None),
            ("turbo run lint", scripts, None),
            ("bun run lint", scripts, None),
            # `ci` is what biome does here, not an install.
            ("pnpm dlx @biomejs/biome ci .", {}, None),
            ("npm --prefix web exec biome ci .", nested, None),
            ("biome --colors=off ci .", {}, None),
            ("docker run node biome ci .", {}, None),
            ("npx -c 'biome ci .'", {}, None),
            ("command -p ruff check .", {}, None),
            ("ruff check *.py", {}, None),
            ('ruff check "$HOME"', {}, None),
        ):
            with self.subTest(recipe=recipe):
                self.setUp()
                self.write(files)
                recipe = recipe.replace("$", "$$")
                with mock.patch.object(leg, "_run_lint", self.named):
                    facts = self.lint(f"ruff check first\n{recipe}")
                if expected is None:
                    self.assertEqual("unknown", facts["status"])
                    self.assertTrue(facts["reason"])
                    self.assertEqual([], facts["commands"])
                else:
                    self.assertEqual("known", facts["status"], facts["reason"])
                    self.assertEqual(
                        [(".", "ruff"), *expected],
                        [(c["cwd"], c["tool"]) for c in facts["commands"]],
                    )

    def test_whatever_stands_before_a_linter_never_hides_it(self) -> None:
        calls = ("ruff check .", "make lint", "npm run lint", "pre-commit run", "tox")
        for around in (
            "env -u FOO {}", "nice {}", "time {}", "command -p {}", "eval {}",
            "corepack {}", "bash -c '{}'", "bash -ec '{}'", "bash -lc '{}'",
            "sh -ec '{}'", "docker compose run --rm app {}", "{} || true", "({})",
        ):  # fmt: skip
            for call in calls:
                with self.subTest(recipe := around.format(call)):
                    with self.assertRaises(leg.Unmeasured):
                        list(
                            leg._Check(self.workspace)._line(recipe, ".", 0, False, [])
                        )

    def test_a_ci_command_that_fails_is_recorded_beside_one_that_passes(self) -> None:
        self.tool("ruff", 0)
        self.tool("npx", 2)
        facts = self.lint("ruff check .\nnpx --yes @biomejs/biome@2.5.8 ci .")
        self.assertEqual(
            [("ruff", 0), ("biome", 2)],
            [(c["tool"], c["exit"]) for c in facts["commands"]],
        )

    def test_a_linter_behind_the_shell_builtin_command_is_run(self) -> None:
        self.tool("ruff", 1)
        self.assertEqual(
            [1], [c["exit"] for c in self.lint("A=1 command ruff check .")["commands"]]
        )

    @staticmethod
    def named(tool: str, where: str, argv: list[str], _: Path) -> dict[str, Any]:
        return {"tool": tool, "cwd": where, "argv": argv}

    def test_a_linter_that_is_only_installed_or_asked_its_version_is_not_run(
        self,
    ) -> None:
        for recipe in (
            "pip install ruff",
            "python3 -m pip install ruff",
            "uv tool install ruff",
            "npm install --save-dev eslint",
            "ruff --version",
            "ruff version",
            "npx --yes eslint --version",
            "command -v ruff",
            "bun install",
            "npm exec tsc",
            "yarn tsc --noEmit",
            "python3 -m pip install ruff pre-commit",
            "npm audit --omit=dev",
            "rm -rf .venv/bin/ruff",
        ):
            with self.subTest(recipe=recipe):
                self.setUp()
                facts = self.lint(recipe)
                self.assertEqual(("known", []), (facts["status"], facts["commands"]))
                self.assertEqual([recipe], facts["not_lint"])

    def test_a_sub_make_keeps_its_folder_however_it_is_called(self) -> None:
        web = "check: lint\nlint:\n\truff check src\n"
        for name, head, recipe in (
            ("recursive", "", "$(MAKE) -C web check"),
            ("after cd", "", "cd web && $(MAKE) check"),
            ("no directory printed", "", "$(MAKE) --no-print-directory -C web lint"),
            ("never printed", "MAKEFLAGS += --no-print-directory\n",
             "$(MAKE) -C web lint"),
            ("a make of its own", "", "make -C web lint"),
            ("two at once", "", "$(MAKE) -C web lint && make -C web lint"),
        ):  # fmt: skip
            with self.subTest(name):
                self.setUp()
                self.tool("ruff", 0)
                self.write({"web/Makefile": web, "web/src/a.py": ""})
                self.write({"Makefile": f"{head}check:\n\truff check .\n\t{recipe}\n"})
                self.commit()
                path = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
                with mock.patch.dict(os.environ, {"PATH": path}):
                    facts = leg.lint_facts(self.workspace)
                self.assertEqual("known", facts["status"], facts["reason"])
                found = [(c["cwd"], c["argv"][-1]) for c in facts["commands"]]
                self.assertEqual((".", "."), found[0])
                self.assertEqual({("web", "src")}, set(found[1:]))
                self.assertEqual(2 if name == "two at once" else 1, len(found) - 1)

    def test_a_second_make_in_a_shell_construct_is_unmeasured(self) -> None:
        # The dry run starts only the first one, so it shows only that one.
        self.write({"Makefile": "check:\n\t$(MAKE) types || make lint\n"
                    "types:\n\tmypy app\nlint:\n\truff check .\n"})  # fmt: skip
        facts = leg.lint_facts(self.workspace)
        self.assertEqual("unknown", facts["status"])
        self.assertIn("make runs inside a shell construct", facts["reason"])

    def test_a_sub_make_in_the_same_folder_is_read_once(self) -> None:
        # Enrichment.Inference.Engine: the recipe hides the folder, and make's own
        # dry run still prints what the sub-make runs.
        self.tool("ruff", 0)
        self.write({"Makefile": "check:\n\truff check .\n"
                    "\t$(MAKE) --no-print-directory types\n\tpython3 tools/x.py\n"
                    "types:\n\tmypy app\n\tpython3 tools/ratchet.py\n"})  # fmt: skip
        self.commit()
        path = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {"PATH": path}):
            facts = leg.lint_facts(self.workspace)
        self.assertEqual(1, len(facts["commands"]))
        self.assertEqual(
            ["mypy app", "python3 tools/ratchet.py", "python3 tools/x.py"],
            facts["not_lint"],
        )

    def test_a_make_that_calls_itself_is_unmeasured(self) -> None:
        facts = self.lint("ruff check .\nmake check")
        self.assertEqual("unknown", facts["status"])
        self.assertIn("make", facts["reason"])

    def test_a_linter_that_cannot_start_has_no_exit_code(self) -> None:
        # `python -m ruff` exits 1 without ruff, the code ruff uses for findings.
        venv = self.workspace / ".venv/bin"
        venv.mkdir(parents=True)
        (venv / "python").symlink_to(sys.executable)
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            facts = self.lint(".venv/bin/python -I -m prettier --check .")
        self.assertEqual("known", facts["status"])
        self.assertEqual([None], [c["exit"] for c in facts["commands"]])
        self.assertIn("could not start", error.getvalue())

    def test_no_check_target_is_unmeasured_and_no_linter_is_an_empty_list(self) -> None:
        self.assertEqual([], self.lint("mypy .")["commands"])
        (self.workspace / "Makefile").write_text("all:\n")
        self.assertEqual("unknown", leg.lint_facts(self.workspace)["status"])

    def test_a_changed_workspace_is_named(self) -> None:
        self.tool("ruff", 1)
        self.lint("ruff check .")
        (self.workspace / "left-by-a-test.py").write_text("x")
        self.assertIs(True, leg._changed(self.workspace))

    def test_a_tool_that_is_missing_has_no_exit_code(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            facts = self.lint("./missing/prettier --check .")
        self.assertEqual([None], [c["exit"] for c in facts["commands"]])

    def test_only_commands_that_check_are_lint(self) -> None:
        for line, tool in (
            (".venv/bin/ruff check .", "ruff"),
            ("python3 -m ruff format --check .", "ruff"),
            ("uv run --frozen ruff check .", "ruff"),
            ("A=1 npx biome ci .", "biome"),
            ("ruff format .", None),
            ("ruff check . --fix", None),
            ("biome check --write .", None),
            ("eslint . --fix", None),
            ("pip install ruff", None),
        ):
            with self.subTest(line=line):
                self.assertEqual(tool, leg.lint_tool(line.split()))


class LegDependencyTests(LegCase):
    def status(self, **contents: str) -> dict[str, Any]:
        self.files(**contents)
        return dict(leg.dependency_facts(self.workspace))

    def test_every_way_to_declare_it(self) -> None:
        for text in (
            LEG_DECLARES,
            '[project.optional-dependencies]\nx = ["constellation_node_sdk==1.3.4"]\n',
            '[dependency-groups]\ndev = ["Constellation-Node-SDK>=1"]\n',
            '[tool.poetry.dependencies]\nconstellation-node-sdk = "1.3.4"\n',
        ):
            with self.subTest(text=text):
                self.write({"pyproject.toml": text})
                self.assertEqual(
                    "declared", leg.dependency_facts(self.workspace)["status"]
                )
        self.write(
            {"pyproject.toml": "", "requirements.txt": "constellation-node-sdk\n"}
        )
        self.assertEqual("declared", leg.dependency_facts(self.workspace)["status"])

    def test_a_copy_is_not_a_dependency(self) -> None:
        self.write({
            "tests/fixtures/pyproject.toml": LEG_DECLARES,
            "specimens/a/requirements.txt": "constellation-node-sdk\n",
            "pyproject.toml": '[project]\nname = "x"\ndependencies = ["constellation-node-sdk-extra"]\n',
        })  # fmt: skip
        self.assertEqual("none", leg.dependency_facts(self.workspace)["status"])

    def test_an_unreadable_manifest_is_never_none(self) -> None:
        facts = self.status(**{"pyproject.toml": "[project\n"})
        self.assertEqual("unreadable", facts["status"])
        self.assertIn("pyproject.toml", facts["reason"])

    def test_the_sdk_itself_defines_it(self) -> None:
        facts = self.status(
            **{"pyproject.toml": '[project]\nname = "constellation-node-sdk"\n'}
        )
        self.assertEqual("defines", facts["status"])

    def locked(self, requirement: str, lock: str | None = None) -> dict[str, Any]:
        (self.workspace / "uv.lock").unlink(missing_ok=True)
        if lock is not None:
            (self.workspace / "uv.lock").write_text(lock)
        entry = {"path": "pyproject.toml", "requirement": requirement}
        return dict(leg.locked_facts(self.workspace, [entry]))

    def test_the_lock_wins_and_an_exact_pin_stands_in_for_one(self) -> None:
        name = "constellation-node-sdk"
        got = self.locked(name, LEG_LOCK.format(v="1.3.3", c="c" * 40))
        self.assertEqual(("1.3.3", "c" * 40), (got["version"], got["commit"]))
        self.assertEqual("1.3.4", self.locked(f"{name}==1.3.4")["version"])
        self.assertEqual(
            "1.3.4", self.locked(f"{name} @ git+https://x@v1.3.4")["version"]
        )
        self.assertEqual(
            "d" * 40, self.locked(f"{name} @ git+https://x@{'d' * 40}")["commit"]
        )

    def test_a_lock_of_another_shape_is_unknown_not_a_crash(self) -> None:
        got = self.locked("constellation-node-sdk", 'package = ["a"]\n')
        self.assertIsNone(got["version"])
        self.assertIn("uv.lock is unreadable", got["reason"])

    def test_a_floating_reference_is_not_a_version(self) -> None:
        for requirement in (
            "constellation-node-sdk @ git+https://x@v1",
            "constellation-node-sdk>=1.3.4",
        ):
            got = self.locked(requirement)
            self.assertEqual((None, None), (got["version"], got["commit"]))
            self.assertIn("no exact pin", got["reason"])

    def test_a_release_that_was_not_read_is_unknown(self) -> None:
        for tag, commit in (("", ""), ("v1", "5" * 40), ("v1.3.4", "x")):
            self.assertIsNone(leg.release_facts(tag, commit)["version"])
        self.assertEqual("1.3.4", leg.release_facts(*LEG_RELEASE)["version"])


class LegPacketTestTests(LegCase):
    def session(self, items: list[str], root: str = "", **outcomes: Any) -> None:
        line = {
            "schema": "l9.analyze-pytest-session/v2", "role": "session",
            "rootdir": str(self.workspace / root), "items": items,
            "collection_errors": outcomes.pop("collection_errors", 0),
            "outcomes": {"failed": [], "errored": [], "skipped": [],
                         "unreported": [], **outcomes},
        }  # fmt: skip
        with (self.receipt / "pytest-sessions-test.jsonl").open("a") as out:
            out.write(json.dumps(line) + "\n")

    def facts(self) -> dict[str, Any]:
        self.write({
            "g/tests/test_a.py": "from constellation_node_sdk import TransportPacket\n",
            "g/tests/test_b.py": "    import constellation_node_sdk.x\n",
            "g/tests/test_c.py": "# constellation_node_sdk is not imported\n",
        })  # fmt: skip
        return dict(leg.packet_test_facts(self.workspace, self.receipt))

    def test_only_tests_that_import_the_sdk_count(self) -> None:
        self.session(
            ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_c.py::x"],
            "g", failed=["tests/test_c.py::x"], skipped=["tests/test_a.py::two"],
        )  # fmt: skip
        facts = self.facts()
        self.assertEqual(
            ("known", 1, 0, 1, ["g/tests/test_b.py"]),
            tuple(
                facts[k]
                for k in ("status", "executed", "failed", "skipped", "files_not_run")
            ),
        )

    def test_a_failure_or_error_counts(self) -> None:
        self.session(["tests/test_a.py::one", "tests/test_b.py::x"], "g",
                     failed=["tests/test_a.py::one"], errored=["tests/test_b.py::x"])  # fmt: skip
        self.assertEqual(2, self.facts()["failed"])

    def test_no_session_or_a_partial_one_is_unknown(self) -> None:
        self.assertEqual("unknown", self.facts()["status"])
        self.session(["tests/test_a.py::one"], "g", collection_errors=1)
        self.assertIn("no full outcome list", self.facts()["reason"])

    def test_a_test_that_never_ran_is_not_counted_as_run(self) -> None:
        # pytest -x, pytest.exit() and --collect-only list what they did not reach.
        items = ["tests/test_a.py::one", "tests/test_b.py::x"]
        self.session(items, "g", unreported=items)
        facts = self.facts()
        self.assertEqual(("unknown", 0), (facts["status"], facts["executed"]))
        self.assertIn("never ran", facts["reason"])
        self.assertEqual(
            ["g/tests/test_a.py", "g/tests/test_b.py"], facts["files_not_run"]
        )

    def test_a_partial_run_counts_only_what_ran(self) -> None:
        items = ["tests/test_a.py::one", "tests/test_b.py::x"]
        self.session(items, "g", unreported=items[1:])
        facts = self.facts()
        self.assertEqual(("unknown", 1), (facts["status"], facts["executed"]))
        # What failed did fail, however the session ended.
        self.session(items, "g", failed=items[:1], unreported=items[1:])
        facts = self.facts()
        self.assertEqual(("known", 1, 1), tuple(
            facts[k] for k in ("status", "executed", "failed")))  # fmt: skip

    def test_a_session_that_only_collects_hides_no_run(self) -> None:
        # Two sessions of the real 2026-12-22 nightly only collected.
        items = ["tests/test_a.py::one", "tests/test_b.py::x"]
        self.session(items, "g", unreported=items)
        self.session(items, "g")
        facts = self.facts()
        self.assertEqual(
            ("known", 2, []),
            tuple(facts[k] for k in ("status", "executed", "files_not_run")),
        )

    def test_a_session_without_the_unreported_list_is_unknown(self) -> None:
        self.session(["tests/test_a.py::one"], "g", unreported=None)
        self.assertIn("no full outcome list", self.facts()["reason"])


class LegDocumentTests(LegCase):
    def test_the_document_matches_its_schema_and_names_no_machine_path(self) -> None:
        self.tool("ruff", 0)
        self.write(
            {
                "pyproject.toml": LEG_DECLARES,
                "uv.lock": LEG_LOCK.format(v="1.3.4", c="5" * 40),
            }
        )
        self.lint(f"{self.workspace}/../bin/ruff check .")
        output = self.root / "out/leg-evidence.json"
        with contextlib.redirect_stdout(io.StringIO()):
            code = leg.main(["record", "--workspace", str(self.workspace),
                "--receipt", str(self.receipt), "--repository", "Quantum-L9/x",
                "--revision", LEG_REVISION, "--run-id", "7", "--attempt", "1",
                "--release-tag", LEG_RELEASE[0], "--release-commit", LEG_RELEASE[1],
                "--output", str(output)])  # fmt: skip
        self.assertEqual(0, code)
        text = output.read_text("utf-8")
        document = json.loads(text)
        jsonschema.Draft202012Validator(LEG_SCHEMA).validate(document)
        self.assertNotIn(str(self.workspace), text)
        self.assertEqual("1.3.4", document["gate_sdk"]["locked"]["version"])

    def test_a_repository_without_the_sdk_still_has_a_whole_document(self) -> None:
        facts = leg.gate_sdk_facts(self.workspace, self.receipt)
        self.assertEqual("none", facts["dependency"]["status"])
        schema = LEG_SCHEMA["properties"]["gate_sdk"]
        jsonschema.Draft202012Validator(schema).validate(facts)


class LegProjectTests(LegCase):
    def run_project(self, sdk: str) -> tuple[str, list[str]]:
        plan = {
            "include": [
                {
                    "repository": "Quantum-L9/x",
                    "revision": LEG_REVISION,
                    "slug": "quantum-l9-x",
                }
            ]
        }
        evidence = self.root / "evidence/l9-core-leg-evidence-7-1-a"
        evidence.mkdir(parents=True, exist_ok=True)
        document = {
            "repository": "Quantum-L9/x",
            "revision": LEG_REVISION,
            "run_id": "7",
            "run_attempt": 1,
        }
        (evidence / leg.FILE).write_text(json.dumps(document))
        (self.root / "plan.json").write_text(json.dumps(plan))
        tool = self.bin / "l9-ci"
        tool.write_text("#!/bin/sh\n" + sdk)
        tool.chmod(0o755)
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}),
            contextlib.redirect_stdout(out),
        ):
            code = leg.main(["project", "--plan", str(self.root / "plan.json"),
                "--evidence", str(self.root / "evidence"), "--sdk", str(tool),
                "--observations", str(self.root / "observations"),
                "--configuration-digest", "c" * 64])  # fmt: skip
        self.assertEqual(0, code)
        found = sorted(str(p.relative_to(self.root / "observations"))
                       for p in (self.root / "observations").rglob("*.json"))  # fmt: skip
        return out.getvalue(), found

    def test_an_sdk_without_the_projector_projects_nothing(self) -> None:
        text, found = self.run_project("exit 2\n")
        self.assertIn("cannot project it yet", text)
        self.assertEqual([], found)

    def test_one_observation_per_check_beside_the_tests_one(self) -> None:
        write = 'while [ $# -gt 0 ]; do [ "$1" = --output ] && echo "{}" > "$2"; shift; done\n'
        text, found = self.run_project(write)
        self.assertIn("3 projected, 0 refused", text)
        directory = "l9-assurance-observations-shadow-fullsuite-quantum-l9-x-1"
        self.assertEqual(
            [
                f"{directory}/{n}.observation.json"
                for n in ("gate-sdk-alignment", "lint", "transport-packet")
            ],
            found,
        )

    def test_a_refusal_is_named_and_leaves_no_file(self) -> None:
        text, found = self.run_project(
            '[ "$3" = --help ] || { echo no >&2; exit 5; }\n'
        )
        self.assertIn("quantum-l9-x l9.lint refused: no", text)
        self.assertEqual([], found)


if __name__ == "__main__":
    unittest.main()

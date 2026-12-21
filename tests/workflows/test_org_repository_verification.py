"""Contract tests for central repository verification in the org runtime."""

from __future__ import annotations

import importlib.util
import os
import re
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from tests.core_pin import CORE_PIN

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_FIXTURE = (
    ROOT / "tests" / "fixtures" / "repository-registry" / "repository_registry.yaml"
)
WORKFLOW = ROOT / ".github" / "workflows" / "org-ci.yml"
ACTION = ROOT / ".github" / "actions" / "run-repository-verification" / "action.yml"
RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"
PIN = CORE_PIN
# The mocked V1 tests below only need the classifier to route to the V1
# runtime; the bounded V1 executor is covered end to end by
# tests/repo_execution/test_legacy_v1.py.
V1_CONTRACT = '{"schema_version": 1}\n'


def _load_runner():
    spec = importlib.util.spec_from_file_location("l9_repository_verify_action", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The live registry read is network I/O; pin it to the checked-in copy of
    # Quantum-L9/.github semantics/repository_registry.yaml (example consumers
    # are not members, so these cases keep migration semantics).
    module.fetch_registry = REGISTRY_FIXTURE.read_text
    return module


class OrgRepositoryVerificationTests(unittest.TestCase):
    def test_org_workflow_uses_immutable_core_action_pin(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        expected = (
            f"Quantum-L9/l9-ci-core/.github/actions/run-repository-verification@{PIN}"
        )
        self.assertIn(expected, text)
        self.assertRegex(PIN, re.compile(r"^[0-9a-f]{40}$"))
        self.assertNotIn("run-repository-verification@main", text)

    def test_repository_verification_result_channel_reaches_the_summary(self) -> None:
        """The result travels as a step output, never continue-on-error, so the
        summary and the enforce step after it always run."""
        text = WORKFLOW.read_text(encoding="utf-8")
        verify = text.index("id: repository_verify")
        summary = text.index("name: Write central CI summary")
        enforce = text.index("name: Enforce repository verification")
        self.assertLess(verify, summary)
        self.assertLess(summary, enforce)
        self.assertNotIn("continue-on-error", text[verify:enforce])
        runner = RUNNER.read_text(encoding="utf-8")
        self.assertIn('status="fail"', runner)

    def test_every_profile_enforces_repository_verification(self) -> None:
        """A contract failure fails nightly, release, and supply_chain too.

        Finding advisories stay on the technical-gate step. This step is the
        contract failure, and AGENTS.md §9 keeps that fatal on every profile.
        """
        text = WORKFLOW.read_text(encoding="utf-8")
        enforce = text.index("name: Enforce repository verification")
        step = text[enforce : text.index("- name:", enforce + 1)]
        self.assertIn("if: always()", step)
        self.assertNotIn("profile ==", step)
        self.assertIn("steps.repository_verify.outputs.status", step)
        self.assertIn("steps.repository_verify.outputs.contract-mode", step)

    def test_enforcement_accepts_absence_only_in_migration_mode(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        enforce = text.index("name: Enforce repository verification")
        step = text[enforce : text.index("- name:", enforce + 1)]
        self.assertIn('"${REPOSITORY_VERIFY_MODE}:${REPOSITORY_VERIFY_STATUS}"', step)
        self.assertIn("migration:pass|migration:not_applicable|required:pass) ;;", step)
        self.assertIn("exit 1", step)

    def test_summary_reports_repository_verification(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("Repository verification:", text)
        self.assertIn("steps.repository_verify.outputs.status", text)

    def test_action_uses_pinned_core_runtime_not_consumer_runtime_module(self) -> None:
        text = RUNNER.read_text(encoding="utf-8")
        self.assertIn("CORE_ROOT = Path(__file__).resolve().parents[3]", text)
        self.assertIn('CORE_TOOLS = CORE_ROOT / "tools"', text)
        self.assertIn("from l9_repo.__main__ import RepositoryWorkflow", text)
        self.assertNotIn('workspace / "tools" / "l9_repo"', text)

    def test_absent_contract_is_not_applicable(self) -> None:
        runner = _load_runner()
        with (
            tempfile.TemporaryDirectory() as tmp,
            tempfile.NamedTemporaryFile() as output,
        ):
            env = {
                "L9_REPOSITORY_WORKSPACE": tmp,
                "GITHUB_OUTPUT": output.name,
                # These cases assert migration semantics. Name an unenrolled
                # consumer explicitly: in organization CI the step inherits
                # L9_REPOSITORY_IDENTITY=Quantum-L9/l9-ci-core, which the
                # bundled policy enrols in required mode (AGENTS.md §16).
                "L9_REPOSITORY_IDENTITY": "Quantum-L9/example-consumer",
                # Not a change under review: CI's own pull_request event must
                # not reach the contract-removal check (P0 C.1 G1).
                "GITHUB_EVENT_NAME": "",
                "L9_VERIFICATION_EVENT": "",
            }
            with unittest.mock.patch.dict(os.environ, env, clear=False):
                self.assertEqual(0, runner.main())
            text = Path(output.name).read_text(encoding="utf-8")
            self.assertIn("present=false", text)
            self.assertIn("status=not_applicable", text)

    def test_present_contract_runs_setup_validate_check_test_in_order(self) -> None:
        runner = _load_runner()
        calls: list[str] = []

        class FakeWorkflow:
            def __init__(self, workspace: Path) -> None:
                self.workspace = workspace

            def setup(self) -> None:
                calls.append("setup")

            def validate(self) -> None:
                calls.append("validate")

            def check(self) -> None:
                calls.append("check")

            def test(self) -> None:
                calls.append("test")

        with (
            tempfile.TemporaryDirectory() as tmp,
            tempfile.NamedTemporaryFile() as output,
        ):
            root = Path(tmp)
            (root / ".l9").mkdir()
            (root / ".l9" / "repo-workflow.json").write_text(
                V1_CONTRACT, encoding="utf-8"
            )
            env = {
                "L9_REPOSITORY_WORKSPACE": tmp,
                "GITHUB_OUTPUT": output.name,
                # These cases assert migration semantics. Name an unenrolled
                # consumer explicitly: in organization CI the step inherits
                # L9_REPOSITORY_IDENTITY=Quantum-L9/l9-ci-core, which the
                # bundled policy enrols in required mode (AGENTS.md §16).
                "L9_REPOSITORY_IDENTITY": "Quantum-L9/example-consumer",
            }
            with (
                unittest.mock.patch.dict(os.environ, env, clear=False),
                unittest.mock.patch.object(runner, "RepositoryWorkflow", FakeWorkflow),
            ):
                self.assertEqual(0, runner.main())
            self.assertEqual(["setup", "validate", "check", "test"], calls)
            text = Path(output.name).read_text(encoding="utf-8")
            self.assertIn("present=true", text)
            self.assertIn("status=pass", text)

    def test_failed_contract_emits_typed_failure_for_later_enforcement(self) -> None:
        runner = _load_runner()

        class FailingWorkflow:
            def __init__(self, workspace: Path) -> None:
                self.workspace = workspace

            def setup(self) -> None:
                raise RuntimeError("expected repository failure")

        with (
            tempfile.TemporaryDirectory() as tmp,
            tempfile.NamedTemporaryFile() as output,
        ):
            root = Path(tmp)
            (root / ".l9").mkdir()
            (root / ".l9" / "repo-workflow.json").write_text(
                V1_CONTRACT, encoding="utf-8"
            )
            env = {
                "L9_REPOSITORY_WORKSPACE": tmp,
                "GITHUB_OUTPUT": output.name,
                # These cases assert migration semantics. Name an unenrolled
                # consumer explicitly: in organization CI the step inherits
                # L9_REPOSITORY_IDENTITY=Quantum-L9/l9-ci-core, which the
                # bundled policy enrols in required mode (AGENTS.md §16).
                "L9_REPOSITORY_IDENTITY": "Quantum-L9/example-consumer",
            }
            with (
                unittest.mock.patch.dict(os.environ, env, clear=False),
                unittest.mock.patch.object(
                    runner, "RepositoryWorkflow", FailingWorkflow
                ),
            ):
                self.assertEqual(0, runner.main())
            text = Path(output.name).read_text(encoding="utf-8")
            self.assertIn("present=true", text)
            self.assertIn("status=fail", text)

    def test_composite_action_exposes_presence_and_status(self) -> None:
        text = ACTION.read_text(encoding="utf-8")
        self.assertIn("present:", text)
        self.assertIn("status:", text)
        self.assertIn("github.action_path", text)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
USES = re.compile(r"^\s*uses:\s*([^#\s]+)", re.MULTILINE)
FULL_SHA_REF = re.compile(r"^[^@]+@[0-9a-fA-F]{40}$")
# Toolchain installer is the only floating Core ref. Analysis/SDK stay SHA-pinned.
INSTALLER_V2 = "Quantum-L9/l9-ci-core/.github/actions/install-consumer-ci@v2"


class ExternalActionPinTests(unittest.TestCase):
    def test_external_actions_use_full_commit_shas(self) -> None:
        violations: list[str] = []
        for workflow in (ROOT / ".github").rglob("*.yml"):
            text = workflow.read_text(encoding="utf-8")
            for reference in USES.findall(text):
                if reference.startswith("./"):
                    continue
                if reference.startswith("$/"):
                    # Self-repository reference (AGENTS.md §58): no @ref, and
                    # never inside an action definition (§8 leaf rule).
                    if (
                        "@" in reference
                        or ".." in reference
                        or not reference.startswith("$/.github/actions/")
                        or workflow.name == "action.yml"
                    ):
                        violations.append(f"{workflow.relative_to(ROOT)}:{reference}")
                    continue
                if reference == INSTALLER_V2:
                    continue
                if not FULL_SHA_REF.fullmatch(reference):
                    violations.append(f"{workflow.relative_to(ROOT)}:{reference}")
        self.assertEqual([], violations)


class Pin2SelfReferenceTests(unittest.TestCase):
    """Operator decision M14 PIN-2 (b): the repository-wide pin scan run over
    a temporary tree accepts `$/x`, refuses `$/x@ref` and a `$/` edge inside a
    composite action, and still refuses unpinned and floating references."""

    SELF = "$/.github/actions/resolve-governance"

    def scan(self, relative: str, uses: str) -> bool:
        import sys  # noqa: PLC0415
        import tempfile  # noqa: PLC0415

        module = sys.modules[__name__]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / relative
            target.parent.mkdir(parents=True)
            target.write_text(
                f"steps:\n  - name: step\n    uses: {uses}\n", encoding="utf-8"
            )
            saved = module.ROOT
            module.ROOT = Path(tmp)
            try:
                result = unittest.TestResult()
                ExternalActionPinTests(
                    "test_external_actions_use_full_commit_shas"
                ).run(result)
            finally:
                module.ROOT = saved
        return result.wasSuccessful()

    def test_self_reference_in_a_workflow_is_accepted(self) -> None:
        self.assertTrue(self.scan(".github/workflows/org-ci.yml", self.SELF))

    def test_self_reference_with_a_ref_is_refused(self) -> None:
        for ref in ("a" * 40, "main"):
            with self.subTest(ref=ref):
                self.assertFalse(
                    self.scan(".github/workflows/org-ci.yml", f"{self.SELF}@{ref}")
                )

    def test_self_reference_in_a_composite_action_is_refused(self) -> None:
        self.assertFalse(self.scan(".github/actions/leaf/action.yml", self.SELF))

    def test_unpinned_floating_and_core_main_are_still_refused(self) -> None:
        for spec in (
            "actions/checkout",
            "actions/checkout@v4",
            "Quantum-L9/l9-ci-core/.github/actions/resolve-governance@main",
        ):
            with self.subTest(spec=spec):
                self.assertFalse(self.scan(".github/workflows/ci.yml", spec))


if __name__ == "__main__":
    unittest.main()

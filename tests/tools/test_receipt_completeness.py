"""Collection completeness of the Analyze receipt (CTO REMEDIATE 449, #447).

The receipt must prove that the run collected every test the tested revision
defines in the selected scope, from a set the run cannot narrow: the expected
test identities are derived from the source tree at the tested revision
(``tools/expected_tests.py``), never from the report's own collection.

The witness is the counterexample the receipt has to reject: eight modules,
each with one passing and one failing test, and a run whose collection was
restricted to the passing functions. Its own report is spotless (8 collected,
8 passed, 0 deselected, exit 0) while it silently omits eight regressions.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.tools.test_analyze_receipt import WriterCase, git, session

MODULES = 8


def commit(workspace: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(workspace, "add", ".")
    git(workspace, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
        "-m", "tests")  # fmt: skip
    return git(workspace, "rev-parse", "HEAD")


def eight_modules() -> dict[str, str]:
    body = "def test_pass():\n    assert True\n\n\ndef test_fail():\n    assert False\n"
    return {f"tests/test_m{index}.py": body for index in range(MODULES)}


def passing_ids() -> list[str]:
    return [f"tests/test_m{index}.py::test_pass" for index in range(MODULES)]


class WitnessTests(WriterCase):
    """Failing first: before the fix the receipt passed this run."""

    def restricted_run(self) -> dict[str, Any]:
        self.head = commit(self.workspace, eight_modules())
        self.write_report(
            [
                session(
                    selected=MODULES,
                    passed=MODULES,
                    deselected=0,
                    exitstatus=0,
                    items=passing_ids(),
                    rootdir=str(self.workspace),
                )
            ]
        )
        return self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head)

    def test_a_collection_restricted_to_passing_tests_is_never_pass(self) -> None:
        receipt = self.restricted_run()
        self.assertNotEqual(
            "pass", receipt["verdict"]["result"], json.dumps(receipt["verdict"])
        )

    def test_the_eight_omitted_regressions_are_named(self) -> None:
        receipt = self.restricted_run()
        completeness = receipt["completeness"]
        self.assertEqual("incomplete", completeness["status"])
        self.assertEqual((16, 8, 8), (completeness["expected"], completeness["collected"], completeness["missing"]))  # fmt: skip
        self.assertEqual(
            sorted(f"tests/test_m{index}.py::test_fail" for index in range(MODULES)),
            completeness["missing_sample"],
        )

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

import contextlib
import copy
import io
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

from tests.tools.test_analyze_receipt import (
    WriterCase,
    git,
    last_phase_counts,
    receipt_tool,
    session,
)

expected_tests = receipt_tool.expected_tests
ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / ".github/actions/run-repository-verification/pytest_report"
HAS_PYTEST = importlib.util.find_spec("pytest") is not None

MODULES = 8


def commit(workspace: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(workspace, "add", ".")
    git(workspace, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
        "--allow-empty", "-m", "tests")  # fmt: skip
    return git(workspace, "rev-parse", "HEAD")


def eight_modules() -> dict[str, str]:
    body = "def test_pass():\n    assert True\n\n\ndef test_fail():\n    assert False\n"
    return {f"tests/test_m{index}.py": body for index in range(MODULES)}


def passing_ids() -> list[str]:
    return [f"tests/test_m{index}.py::test_pass" for index in range(MODULES)]


class CopiedWriterCase(WriterCase):
    """``WriterCase``'s fixture with ``DECLARED`` as Core's test roots, built
    once per class. Every test gets its own copy, so it may change anything."""

    DECLARED: tuple[str, ...] = ()
    built: WriterCase

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.built = built = WriterCase()
        WriterCase.setUp(built)
        cls.addClassCleanup(built.doCleanups)
        built.core_sha = declare_roots(
            built.core, {"Quantum-L9/Consumer": list(cls.DECLARED)}
        )
        built.blob = git(
            built.core, "rev-parse", f"{built.core_sha}:.github/workflows/org-ci.yml"
        )

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        built, self.temp = self.built, Path(self.directory.name)
        shutil.copytree(built.temp, self.temp, dirs_exist_ok=True)
        for name in ("workspace", "runner_temp", "report", "out", "event", "core"):
            path = getattr(built, name).relative_to(built.temp)
            setattr(self, name, self.temp / path)
        self.head, self.core_sha, self.blob = built.head, built.core_sha, built.blob


class WitnessTests(CopiedWriterCase):
    """Failing first: before the fix the receipt passed this run."""

    DECLARED = ("tests/**",)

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
        # v4: a full run that misses tests is unscoped and not complete.
        self.assertEqual(("unscoped", False), (completeness["status"], completeness["complete"]))  # fmt: skip
        self.assertEqual((16, 8, 8), (completeness["expected"], completeness["collected"], completeness["missing"]))  # fmt: skip
        self.assertEqual(
            sorted(f"tests/test_m{index}.py::test_fail" for index in range(MODULES)),
            completeness["missing_sample"],
        )


class CompletenessCase(CopiedWriterCase):
    """A committed tree and a test-phase report naming the collected ids.

    Core declares the whole consumer tree as its test root unless a test
    declares otherwise.
    """

    ROOTS: tuple[str, ...] = ("**",)
    DECLARED = ROOTS

    def run_with(
        self,
        files: dict[str, str],
        items: list[str],
        *,
        rootdir: Path | None = None,
        scope: dict[str, Any] | None = None,
        **overrides: str,
    ) -> dict[str, Any]:
        self.head = commit(self.workspace, files)
        line = session(selected=len(items), passed=len(items), items=items,
                       rootdir=str(rootdir or self.workspace))  # fmt: skip
        self.write_report([line], scope)
        env = {"RECEIPT_REVISION": self.head, "GITHUB_SHA": self.head, **overrides}
        return self.build(**env)

    def fresh(self, files: dict[str, str]) -> tuple[Path, str]:
        """A new repository holding only ``files``."""
        self.repositories = getattr(self, "repositories", 0) + 1
        repository = self.temp / f"repo{self.repositories}"
        repository.mkdir()
        git(repository, "init", "-q")
        return repository, commit(repository, files)

    def expected(self, files: dict[str, str], root: str = "") -> set[str]:
        repository, head = self.fresh(files)
        return set(
            expected_tests.derive(repository, head, roots=self.ROOTS, root=root).tests
        )


class CompleteRunTests(CompletenessCase):
    def test_a_whole_collection_passes_with_every_obligation(self) -> None:
        files = eight_modules()
        everything = passing_ids() + [i.replace("pass", "fail") for i in passing_ids()]
        receipt = self.run_with(files, everything)
        self.assertEqual("pass", receipt["verdict"]["result"])
        self.assertEqual(
            ("unscoped", True, 16, 16, 0),
            tuple(receipt["completeness"][k] for k in ("status", "complete", "expected", "collected", "missing")),
        )  # fmt: skip
        self.assertEqual(
            {"satisfied"}, {row["status"] for row in receipt["obligations"]}
        )
        attached = json.loads((self.out / "expected-tests.json").read_text())
        self.assertEqual(self.head, attached["revision"])
        self.assertEqual(16, len(attached["tests"]))
        self.assertEqual([], attached["missing"])
        self.assertEqual(
            "expected-tests.json", receipt["raw_report"]["expected_tests"]["file"]
        )

    def test_the_write_summary_names_the_completeness(self) -> None:
        self.head = commit(self.workspace, eight_modules())
        self.write_report([session(selected=8, passed=8, items=passing_ids(),
                                   rootdir=str(self.workspace))])  # fmt: skip
        env = self.env(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head)
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt_tool.main(
                    ["write", "--out", str(self.out), "--core", str(self.core)]
                )
        self.assertEqual(0, code)
        self.assertIn(
            "completeness unscoped: 8 of 16 expected test(s) collected, 8 missing",
            out.getvalue(),
        )
        self.assertIn("verdict incomplete", out.getvalue())

    def test_parametrized_items_count_as_their_test(self) -> None:
        files = {
            "tests/test_p.py": "import pytest\n\n@pytest.mark.parametrize('x', [1, 2])\ndef test_x(x):\n    pass\n"
        }
        receipt = self.run_with(
            files, ["tests/test_p.py::test_x[1]", "tests/test_p.py::test_x[2]"]
        )
        self.assertEqual(("unscoped", True), (receipt["completeness"]["status"], receipt["completeness"]["complete"]))  # fmt: skip

    def test_extra_collected_items_do_not_hide_a_missing_test(self) -> None:
        receipt = self.run_with(
            {"tests/test_a.py": "def test_a():\n    pass\n\ndef test_b():\n    pass\n"},
            ["tests/test_a.py::test_a", "tests/test_a.py::test_doc[extra]"],
        )
        self.assertEqual(
            ["tests/test_a.py::test_b"], receipt["completeness"]["missing_sample"]
        )

    def test_a_failed_job_is_fail_whatever_the_completeness(self) -> None:
        receipt = self.run_with(
            eight_modules(), passing_ids(), RECEIPT_JOB_STATUS="failure"
        )
        self.assertEqual("fail", receipt["verdict"]["result"])
        cancelled = self.build(RECEIPT_JOB_STATUS="cancelled", RECEIPT_REVISION=self.head,
                               GITHUB_SHA=self.head)  # fmt: skip
        self.assertEqual("cancelled", cancelled["verdict"]["result"])

    def test_the_missing_sample_is_bounded(self) -> None:
        body = "".join(f"def test_{n}():\n    pass\n\n" for n in range(70))
        receipt = self.run_with(
            {"tests/test_many.py": body}, ["tests/test_many.py::test_0"]
        )
        self.assertEqual((69, 50), (receipt["completeness"]["missing"], len(receipt["completeness"]["missing_sample"])))  # fmt: skip


class ScopeTests(CompletenessCase):
    def scoped(self, paths: Any) -> dict[str, Any]:
        return {"phase": "test", "action": "scoped", "scope_mode": "on", "reason": "r",
                "selected_files": 1, "selected_paths": paths, "total_files": 8,
                "report": "plugin", "phase_status": "pass"}  # fmt: skip

    def test_a_scoped_run_that_ran_its_selection_is_complete_scoped(self) -> None:
        # CCVC L3: a scoped run is judged against its own selection. Every
        # selected test ran, so it is complete_scoped and passes; it is no
        # longer "incomplete" for being scoped.
        both = ["tests/test_m0.py::test_pass", "tests/test_m0.py::test_fail"]
        receipt = self.run_with(
            eight_modules(), both, scope=self.scoped(["tests/test_m0.py"])
        )
        completeness = receipt["completeness"]
        self.assertEqual(("complete_scoped", True, 2, 0), (completeness["status"], completeness["complete"], completeness["expected"], completeness["missing"]))  # fmt: skip
        self.assertIsNone(completeness["reason"])
        self.assertEqual([], completeness["uncovered_roots"])
        self.assertEqual("pass", receipt["verdict"]["result"])
        self.assertIsNone(receipt["verdict"]["omission_gate"])

    def test_a_scoped_run_still_names_a_restricted_file(self) -> None:
        receipt = self.run_with(eight_modules(), ["tests/test_m0.py::test_pass"],
                                scope=self.scoped(["tests/test_m0.py"]))  # fmt: skip
        self.assertEqual(
            ["tests/test_m0.py::test_fail"], receipt["completeness"]["missing_sample"]
        )
        self.assertEqual("omitted", receipt["completeness"]["status"])

    def test_an_authoritative_selection_that_omitted_a_test_fails(self) -> None:
        # CCVC L3 / F-001: the selection named tests/test_m0.py and its
        # test_fail never ran. The record is authoritative, so the job fails.
        scope = {**self.scoped(["tests/test_m0.py"]), "selection": "authoritative"}
        receipt = self.run_with(eight_modules(), ["tests/test_m0.py::test_pass"], scope=scope)  # fmt: skip
        completeness = receipt["completeness"]
        self.assertEqual(("omitted", False, 2, 1), (completeness["status"], completeness["complete"], completeness["expected"], completeness["missing"]))  # fmt: skip
        self.assertEqual("1 selected test(s) not collected", completeness["reason"])
        self.assertEqual("authoritative", receipt["selected_suite"]["selection"])
        self.assertEqual(("fail", "fails"), (receipt["verdict"]["result"], receipt["verdict"]["omission_gate"]))  # fmt: skip
        self.assertEqual([], receipt_tool.validate(receipt))

    def test_an_older_record_that_omitted_a_test_is_reported_not_failed(self) -> None:
        # A record without selection: authoritative comes from a verification
        # action that predates the selector and cannot add a test.
        receipt = self.run_with(eight_modules(), ["tests/test_m0.py::test_pass"],
                                scope=self.scoped(["tests/test_m0.py"]))  # fmt: skip
        self.assertIsNone(receipt["selected_suite"]["selection"])
        self.assertEqual(("incomplete", "reported"), (receipt["verdict"]["result"], receipt["verdict"]["omission_gate"]))  # fmt: skip

    def test_write_exits_non_zero_on_an_authoritative_omission(self) -> None:
        # The receipt step fails the job, after writing the receipt.
        self.head = commit(self.workspace, eight_modules())
        scope = {**self.scoped(["tests/test_m0.py"]), "selection": "authoritative"}
        self.write_report([session(selected=1, passed=1, items=["tests/test_m0.py::test_pass"],
                                   rootdir=str(self.workspace))], scope)  # fmt: skip
        env = self.env(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head)
        for selection, code in (("authoritative", 1), (None, 0)):
            with self.subTest(selection=selection):
                record = {**scope, "selection": selection}
                self.write_report([session(selected=1, passed=1, items=["tests/test_m0.py::test_pass"],
                                           rootdir=str(self.workspace))], record)  # fmt: skip
                with unittest.mock.patch.dict(os.environ, env, clear=True):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        result = receipt_tool.main(
                            ["write", "--out", str(self.out), "--core", str(self.core)]
                        )
                self.assertEqual(code, result, out.getvalue())
                written = json.loads((self.out / receipt_tool.RECEIPT_FILE).read_text())
                self.assertEqual("omitted", written["completeness"]["status"])
                if code:
                    self.assertIn(
                        "the selected test set was not run: 1 selected test(s) not "
                        "collected (tests/test_m0.py::test_fail)",
                        out.getvalue(),
                    )

    def test_an_authoritative_complete_scoped_run_passes(self) -> None:
        both = ["tests/test_m0.py::test_pass", "tests/test_m0.py::test_fail"]
        scope = {**self.scoped(["tests/test_m0.py"]), "selection": "authoritative"}
        receipt = self.run_with(eight_modules(), both, scope=scope)
        self.assertEqual("complete_scoped", receipt["completeness"]["status"])
        self.assertEqual(("pass", None), (receipt["verdict"]["result"], receipt["verdict"]["omission_gate"]))  # fmt: skip

    def test_xdist_group_ids_are_collected_not_omitted(self) -> None:
        # CCVC L4 finding: Cursor-Governance runs test-fast with
        # --dist=loadgroup, and its xdist_group-marked tests reach the report as
        # "<nodeid>@<group>". A correct selection must stay complete_scoped.
        both = ["tests/test_m0.py::test_pass@grp", "tests/test_m0.py::test_fail@grp"]
        scope = {**self.scoped(["tests/test_m0.py"]), "selection": "authoritative"}
        receipt = self.run_with(eight_modules(), both, scope=scope)
        completeness = receipt["completeness"]
        self.assertEqual(("complete_scoped", 2, 0), (completeness["status"], completeness["collected"], completeness["missing"]))  # fmt: skip
        self.assertEqual(("pass", None), (receipt["verdict"]["result"], receipt["verdict"]["omission_gate"]))  # fmt: skip

    def test_a_scoped_run_without_its_file_list_is_unknown(self) -> None:
        receipt = self.run_with(eight_modules(), passing_ids(), scope=self.scoped(None))
        self.assertEqual("unknown", receipt["completeness"]["status"])
        self.assertIn(
            "no list of selected test files", receipt["completeness"]["reason"]
        )
        self.assertEqual("incomplete", receipt["verdict"]["result"])

    def test_a_scope_that_selects_nothing_expects_nothing(self) -> None:
        # CCVC L3: the selection is the expected set; an empty selection (the
        # scope skipped the phase) expects nothing and is complete_scoped.
        scope = {**self.scoped([]), "action": "none", "selected_files": 0,
                 "selection": "authoritative"}  # fmt: skip
        receipt = self.run_with(eight_modules(), [], scope=scope)
        completeness = receipt["completeness"]
        self.assertEqual(("complete_scoped", True, 0, 0, 0), (completeness["status"], completeness["complete"], completeness["expected"], completeness["collected"], completeness["missing"]))  # fmt: skip
        self.assertIsNone(receipt["verdict"]["omission_gate"])


class UnknownCompletenessTests(CompletenessCase):
    def assertUnknown(self, receipt: dict[str, Any], fragment: str) -> None:
        self.assertEqual("unknown", receipt["completeness"]["status"])
        self.assertIn(fragment, receipt["completeness"]["reason"])
        self.assertNotEqual("pass", receipt["verdict"]["result"])
        self.assertIsNone(receipt["raw_report"]["expected_tests"])

    def test_a_report_without_identities_is_unknown(self) -> None:
        self.head = commit(self.workspace, eight_modules())
        self.write_report([session(selected=8, passed=8)])  # a v1 line: no items
        self.assertUnknown(self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head),
                           "no test identities")  # fmt: skip

    def test_undeclared_or_unreadable_roots_are_unknown(self) -> None:
        for roots, fragment in (
            ({"Quantum-L9/Other": ["tests/**"]}, "no declared test roots for Quantum-L9/Consumer"),
            ({"Quantum-L9/Consumer": ["tests/**", 3]}, "no declared test roots"),
        ):  # fmt: skip
            with self.subTest(fragment=fragment):
                self.core_sha = declare_roots(self.core, roots)
                receipt = self.run_with(eight_modules(), passing_ids())
                self.assertUnknown(receipt, fragment)
        (self.core / ".l9/pr-classes.json").write_text("{", encoding="utf-8")
        self.core_sha = commit(self.core, {})
        self.assertUnknown(self.run_with(eight_modules(), passing_ids()), "is not JSON")
        receipt = receipt_tool.build(
            self.env(RECEIPT_REVISION=self.head), self.out, None
        )
        self.assertEqual("unknown", receipt["completeness"]["complete"])
        self.assertIn("no Core checkout", receipt["completeness"]["reason"])

    def test_a_rootdir_outside_the_workspace_is_unknown(self) -> None:
        receipt = self.run_with(eight_modules(), passing_ids(), rootdir=self.temp)
        self.assertUnknown(receipt, "outside the workspace")

    def test_a_session_rootdir_outside_the_workspace_among_several_is_unknown(
        self,
    ) -> None:
        # Several rootdirs are measured (MultiRootdirTests); one outside the
        # workspace still is not.
        self.head = commit(self.workspace, eight_modules())
        self.write_report([session(items=passing_ids(), rootdir=str(self.workspace)),
                           session(items=[], rootdir=str(self.temp))])  # fmt: skip
        self.assertUnknown(
            self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head),
            "outside the workspace",
        )

    def test_a_session_that_names_no_rootdir_is_unknown(self) -> None:
        self.head = commit(self.workspace, eight_modules())
        self.write_report([session(items=passing_ids(), rootdir=str(self.workspace)),
                           session(items=[], rootdir=None)])  # fmt: skip
        self.assertUnknown(
            self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head),
            "names no pytest rootdir",
        )

    def test_a_test_file_that_does_not_parse_is_unknown(self) -> None:
        receipt = self.run_with({"tests/test_bad.py": "def test_x(:\n"}, [])
        self.assertUnknown(receipt, "does not parse")

    def test_a_revision_with_no_test_is_unknown_not_complete(self) -> None:
        receipt = self.run_with({"src/app.py": "X = 1\n"}, ["src/app.py::doc"])
        self.assertUnknown(receipt, "defines no test")

    def test_no_tested_revision_is_unknown(self) -> None:
        self.write_report([session(items=[], rootdir=str(self.workspace))])
        broken = self.temp / "not-a-repo"
        broken.mkdir()
        self.assertUnknown(
            self.build(RECEIPT_WORKSPACE=str(broken)), "no tested revision"
        )

    def test_a_test_phase_with_no_report_is_unknown(self) -> None:
        self.head = commit(self.workspace, eight_modules())
        self.write_scope({"phase": "test", "action": "full", "scope_mode": "off", "reason": "",
                          "selected_files": None, "total_files": None, "report": "plugin",
                          "phase_status": "pass"})  # fmt: skip
        self.assertUnknown(
            self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head),
            "no structured report",
        )

    def test_a_report_with_no_controlling_session_is_unknown(self) -> None:
        self.head = commit(self.workspace, eight_modules())
        self.write_report(
            [session(role="worker", items=[], rootdir=str(self.workspace))]
        )
        self.assertUnknown(
            self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head),
            "no pytest session was recorded",
        )


class DerivationTests(CompletenessCase):
    def test_pytest_and_unittest_shapes(self) -> None:
        source = textwrap.dedent(
            """
            import unittest
            import pytest

            def test_function(): pass
            async def test_async(): pass
            def helper(): pass

            @pytest.fixture
            def test_fixture(): pass

            def test_off(): pass
            test_off.__test__ = False

            class TestPlain:
                def test_method(self): pass
                def helper(self): pass
                class TestInner:
                    def test_deep(self): pass

            class TestWithInit:
                def __init__(self): pass
                def test_never(self): pass

            class TestTurnedOff:
                __test__ = False
                def test_never(self): pass

            class Cases(unittest.TestCase):
                def test_case(self): pass

            class MoreCases(Cases):
                def test_more(self): pass

            class NotATest:
                def test_never(self): pass
            """
        )
        self.assertEqual(
            {
                "tests/test_shapes.py::test_function",
                "tests/test_shapes.py::test_async",
                "tests/test_shapes.py::TestPlain::test_method",
                "tests/test_shapes.py::TestPlain::TestInner::test_deep",
                "tests/test_shapes.py::Cases::test_case",
                "tests/test_shapes.py::MoreCases::test_more",
            },
            self.expected({"tests/test_shapes.py": source}),
        )

    def test_a_module_turned_off_defines_nothing(self) -> None:
        files = {"tests/test_off.py": "__test__ = False\n\ndef test_x():\n    pass\n"}
        self.assertEqual(set(), self.expected(files))

    def test_default_files_and_norecursedirs(self) -> None:
        body = "def test_x():\n    pass\n"
        files = {"a/test_one.py": body, "b/two_test.py": body, "c/check.py": body,
                 "venv/test_venv.py": body, ".hidden/test_h.py": body,
                 "build/test_b.py": body, "c/test_data.txt": body}  # fmt: skip
        self.assertEqual(
            {"a/test_one.py::test_x", "b/two_test.py::test_x"}, self.expected(files)
        )

    def test_a_declared_dot_directory_is_not_dropped_by_the_defaults(self) -> None:
        """Quantum-L9/.github declares `.claude/skills/l9-projection-admission/tests/**`:
        the default `.*` norecursedir must not empty a root the repository named."""
        body = "import unittest\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n"
        files = {
            ".claude/skills/s/tests/test_a.py": body,
            ".claude/skills/s/tests/.cache/test_c.py": body,
            ".claude/skills/s/tests/build/test_b.py": body,
            ".claude/other/test_o.py": body,
            ".hidden/test_h.py": body,
        }
        repository, head = self.fresh(files)
        derived = expected_tests.derive(
            repository, head, roots=(".claude/skills/s/tests/**",)
        )
        # Below the literal prefix the defaults still apply.
        self.assertEqual(
            {".claude/skills/s/tests/test_a.py::T::test_x"}, set(derived.tests)
        )
        # A broad root names no dot directory: `.claude` and `.hidden` stay dropped.
        self.assertEqual(set(), self.expected(files))

    def test_configuration_only_widens_what_counts_as_a_test(self) -> None:
        body = "def check_x():\n    pass\n\ndef test_y():\n    pass\n"
        files = {
            "pyproject.toml": textwrap.dedent(
                """
                [tool.pytest.ini_options]
                testpaths = ["suite"]
                norecursedirs = ["other"]
                python_files = ["check_*.py"]
                python_functions = ["check_"]
                """
            ),
            "suite/check_a.py": body,
            "other/check_b.py": body,
            "suite/test_c.py": body,
        }
        # testpaths and norecursedirs narrow a run, never the expected set;
        # the added file and function patterns widen it beside pytest's own.
        self.assertEqual(
            {f"{path}::{name}" for path in ("suite/check_a.py", "other/check_b.py", "suite/test_c.py")
             for name in ("check_x", "test_y")},
            self.expected(files),
        )  # fmt: skip

    def test_pytest_ini_wins_and_class_globs_are_honoured(self) -> None:
        body = "class CheckThing:\n    def test_a(self):\n        pass\n\n    def spec_b(self):\n        pass\n"
        files = {
            "pytest.ini": "[pytest]\npython_classes = Check*\n",
            "pyproject.toml": "[tool.pytest.ini_options]\npython_functions = ['spec_']\n",
            "pkg1/tests/test_a.py": body,
        }
        self.assertEqual(
            {"pkg1/tests/test_a.py::CheckThing::test_a"}, self.expected(files)
        )

    def test_setup_cfg_and_tox_ini(self) -> None:
        body = "def test_x():\n    pass\n\ndef spec_y():\n    pass\n"
        files = {"setup.cfg": "[metadata]\nname = x\n", "tox.ini": "[pytest]\npython_functions = spec_\n",
                 "t/test_a.py": body}  # fmt: skip
        self.assertEqual(
            {"t/test_a.py::test_x", "t/test_a.py::spec_y"}, self.expected(files)
        )
        files["setup.cfg"] = "[tool:pytest]\npython_files = *_spec.py\n"
        files["t/b_spec.py"] = body
        del files["tox.ini"]
        self.assertEqual(
            {"t/test_a.py::test_x", "t/b_spec.py::test_x"}, self.expected(files)
        )

    def test_native_pytest_toml_table(self) -> None:
        files = {"pyproject.toml": "[tool.pytest]\npython_functions = ['spec_']\n",
                 "t/test_a.py": "def spec_x():\n    pass\n"}  # fmt: skip
        self.assertEqual({"t/test_a.py::spec_x"}, self.expected(files))

    def test_declared_roots_bound_the_expected_files(self) -> None:
        body = "def test_x():\n    pass\n"
        files = {"tests/unit/test_a.py": body, "tests/integration/test_b.py": body,
                 "scripts/test_c.py": body}  # fmt: skip
        repository, head = self.fresh(files)
        derived = expected_tests.derive(repository, head, roots=["tests/**"])
        self.assertEqual({"tests/unit/test_a.py::test_x", "tests/integration/test_b.py::test_x"},
                         set(derived.tests))  # fmt: skip
        self.assertEqual(["tests/**"], derived.rules.as_dict()["declared_roots"])
        with self.assertRaisesRegex(
            expected_tests.DerivationError, "no declared test roots"
        ):
            expected_tests.derive(repository, head, roots=[])
        for bad in ("/abs/**", "a\\b", ""):
            with (
                self.subTest(glob=bad),
                self.assertRaises(expected_tests.DerivationError),
            ):
                expected_tests.derive(repository, head, roots=[bad])

    def test_root_globs_read_as_pr_class_reads_them(self) -> None:
        match = expected_tests.in_roots
        self.assertTrue(match("tests/a/test_x.py", ["tests/**"]))
        self.assertTrue(match("pkg/tests/test_x.py", ["**/tests/**"]))
        self.assertTrue(match("test_x.py", ["**/test_*.py"]))
        self.assertFalse(match("tests/a/test_x.py", ["tests/*"]))
        self.assertTrue(match("tests/a/test_x.py", ["tests/?/test_x.py"]))
        self.assertFalse(match("src/x.py", ["tests/**"]))

    def test_a_rootdir_below_the_workspace(self) -> None:
        files = {"svc/pytest.ini": "[pytest]\ntestpaths = tests\n",
                 "svc/tests/test_a.py": "def test_x():\n    pass\n",
                 "tests/test_root.py": "def test_y():\n    pass\n"}  # fmt: skip
        self.assertEqual({"tests/test_a.py::test_x"}, self.expected(files, root="svc"))
        receipt = self.run_with(
            files, ["tests/test_a.py::test_x"], rootdir=self.workspace / "svc"
        )
        self.assertEqual(("unscoped", True), (receipt["completeness"]["status"], receipt["completeness"]["complete"]))  # fmt: skip

    def test_only_the_committed_tree_is_read(self) -> None:
        head = commit(self.workspace, {"tests/test_a.py": "def test_x():\n    pass\n"})
        (self.workspace / "tests/test_b.py").write_text("def test_y():\n    pass\n")
        self.assertEqual({"tests/test_a.py::test_x"},
                         set(expected_tests.derive(self.workspace, head, roots=self.ROOTS).tests))  # fmt: skip

    def test_unreadable_configuration_cannot_be_derived(self) -> None:
        for files, fragment in (
            ({"pyproject.toml": "[tool.pytest.ini_options\n"}, "not valid TOML"),
            ({"pytest.ini": "no section header\n"}, "not readable"),
            ({"pyproject.toml": "[tool]\npytest = 1\n"}, "not a table"),
            ({"pytest.ini": "[pytest]\n", "pyproject.toml": ""}, None),
        ):
            with self.subTest(fragment=fragment):
                repository, head = self.fresh(files)
                if fragment is None:
                    expected_tests.derive(repository, head, roots=self.ROOTS)
                    continue
                with self.assertRaisesRegex(expected_tests.DerivationError, fragment):
                    expected_tests.derive(repository, head, roots=self.ROOTS)

    def test_an_unknown_revision_cannot_be_derived(self) -> None:
        with self.assertRaises(expected_tests.DerivationError):
            expected_tests.derive(self.workspace, "f" * 40, roots=self.ROOTS)

    def test_identity_drops_only_the_parametrization(self) -> None:
        self.assertEqual("a.py::T::t", expected_tests.identity("a.py::T::t[x-[y]]"))
        self.assertEqual("a.py::t", expected_tests.identity("a.py::t"))

    def test_identity_drops_an_xdist_group_suffix(self) -> None:
        # CCVC L4: under --dist=loadgroup pytest-xdist reports an
        # xdist_group-marked item as "<nodeid>@<group>". It names the same test.
        for nodeid, test in (
            ("a.py::t@grp", "a.py::t"),
            ("a.py::T::t@g_1", "a.py::T::t"),
            ("a.py::t[1-2]@grp", "a.py::t"),
            ("a.py::t[a@b]", "a.py::t"),
            ("a.py::t[a@b]@grp", "a.py::t"),
        ):
            with self.subTest(nodeid=nodeid):
                self.assertEqual(test, expected_tests.identity(nodeid))


class ValidatorTests(CompletenessCase):
    def receipt(self) -> dict[str, Any]:
        everything = passing_ids() + [i.replace("pass", "fail") for i in passing_ids()]
        return self.run_with(eight_modules(), everything)

    def test_a_pass_that_is_not_complete_is_invalid(self) -> None:
        receipt = self.receipt()
        for mutate, fragment in (
            (lambda r: r["obligations"][3].update(status="unknown"), "pass only when"),
            (lambda r: r["completeness"].update(status="unscoped", complete=False, missing=1, collected=15, reason="1 expected test(s) not collected"), "pass only when"),
            (lambda r: r["completeness"].update(missing=3), "collected + missing"),
            (lambda r: r["completeness"].update(status="unknown"), "unknown needs"),
            (lambda r: r["completeness"].update(expected=None), "known needs"),
            (lambda r: r["completeness"].update(missing=1, collected=15), "exactly when"),
            (lambda r: r["obligations"].pop(), "obligations must list"),
            (lambda r: r["obligations"][0].update(id="tests_passed"), "id must be revision_bound"),
            (lambda r: r["completeness"].update(missing_sample=[1]), "missing_sample"),
            (lambda r: r["completeness"].update(partial=True), "exactly when"),
            (lambda r: r["completeness"].update(scope="scoped"), "unscoped is a full run"),
            (lambda r: r["completeness"].update(status="complete_scoped"), "complete_scoped is a scoped run"),
            (lambda r: r["completeness"].update(status="omitted", complete=False), "omitted is a scoped run"),
            (lambda r: r["verdict"].update(omission_gate="fails"), "omission_gate"),
            (lambda r: r["completeness"].update(uncovered_roots=["tests/**"]), "exactly when"),
            (lambda r: r["completeness"].update(complete="unknown"), "exactly when"),
            (lambda r: r["completeness"].update(partial=None), "needs its counts and partial"),
            (lambda r: r["completeness"].update(declared_roots=None), "declared roots"),
            (lambda r: r["completeness"].update(status="unknown", expected=None, collected=None, missing=None), "complete is unknown"),
            (lambda r: r["completeness"].update(empty_roots=[1]), "empty_roots"),
        ):  # fmt: skip
            with self.subTest(fragment=fragment):
                broken = copy.deepcopy(receipt)
                mutate(broken)
                self.assertTrue(
                    any(
                        fragment in problem for problem in receipt_tool.validate(broken)
                    ),
                    receipt_tool.validate(broken),
                )

    def test_the_schema_refuses_a_pass_with_an_unsatisfied_obligation(self) -> None:
        import jsonschema

        from tests.tools.test_analyze_receipt import SCHEMA

        broken = copy.deepcopy(self.receipt())
        broken["obligations"][4]["status"] = "unknown"
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(broken, SCHEMA)


# Exception (rules/95): the end-to-end witness needs real pytest, which Core's CI
# interpreter does not install (requirements-ci.txt); WitnessTests above prove
# the same counterexample there from the report shape the plugin writes. This
# class runs wherever pytest exists. Removal trigger: pytest in Core's CI lock.
@unittest.skipUnless(HAS_PYTEST, "pytest is not installed in this interpreter")
class RealPytestWitnessTests(CompletenessCase):
    def test_real_pytest_restricted_to_passing_tests_is_rejected(self) -> None:
        self.head = commit(self.workspace, eight_modules())
        sessions = self.report / receipt_tool.phase_report_file("test")
        env = {**os.environ, "PYTEST_PLUGINS": "l9_analyze_report",
               "PYTHONPATH": str(PLUGIN_DIR), "L9_ANALYZE_REPORT": str(sessions)}  # fmt: skip
        env.pop("L9_ANALYZE_REPORT_OWNER", None)
        env.pop("PYTEST_ADDOPTS", None)
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *passing_ids()],
            cwd=self.workspace, env=env, capture_output=True, text=True, check=False,
        )  # fmt: skip
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
        self.write_scope({"phase": "test", "action": "full", "scope_mode": "off", "reason": "",
                          "selected_files": None, "total_files": None, "report": "plugin",
                          "phase_status": "pass"})  # fmt: skip
        receipt = self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head)
        counts = receipt["phases"][-1]["counts"]
        self.assertEqual(
            (8, 8, 0), (counts["executed"], counts["passed"], counts["deselected"])
        )
        self.assertEqual(("unscoped", False, 8), (receipt["completeness"]["status"], receipt["completeness"]["complete"], receipt["completeness"]["missing"]))  # fmt: skip
        self.assertEqual("incomplete", receipt["verdict"]["result"])


def _load_runner() -> Any:
    path = ROOT / ".github/actions/run-repository-verification/run.py"
    spec = importlib.util.spec_from_file_location("l9_verify_for_empty_selection", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


runner = _load_runner()


class EmptySelectionTests(CompletenessCase):
    """#575 (CICV-M34 A-d, CTO HANDOFF CICV-M38): runner to receipt.

    The repository verification runner itself plans the phases, records the
    scope decision and skips the test phase; the receipt is built from exactly
    what it wrote. An authoritative empty selection (the scope tool selected
    no test) must be receipt v4's `pass` with scope `none`, `executed: 0` and
    every obligation satisfied, the test phase truthfully `not_run`. An
    omitted, interrupted or failed verification must never be that."""

    FAIL_IF_RUN = [sys.executable, "-c", "raise SystemExit(3)"]

    def setUp(self) -> None:
        super().setUp()
        patcher = unittest.mock.patch.dict(
            os.environ,
            {"RUNNER_TEMP": str(self.runner_temp),
             "GITHUB_STEP_SUMMARY": str(self.temp / "summary.md")},
        )  # fmt: skip
        patcher.start()
        self.addCleanup(patcher.stop)
        runner.reset_analyze_report()
        self.head = commit(self.workspace, eight_modules())

    def verify(self, scope: dict[str, Any], *, earlier_fails: bool = False) -> None:
        """The runner's ledger and test phase, as run_v2 drives them."""
        ledger = runner.PhaseLedger(["setup", "validate", "check", "test"])
        try:
            for phase in ("setup", "validate", "check"):
                record = ledger.record(phase)
                command = (
                    self.FAIL_IF_RUN
                    if earlier_fails
                    else [sys.executable, "-c", "pass"]
                )
                runner.run_reported_phase(
                    phase,
                    lambda p=phase, c=command: runner.run_phase(p, c, self.workspace),
                    record,
                    self.workspace,
                )
                ledger.write()
            record = ledger.record("test")
            record.update(scope)
            runner.run_reported_test_phase(
                "test", self.FAIL_IF_RUN, self.workspace, None,
                (str(scope["action"]), ""), record,
            )  # fmt: skip
        finally:
            ledger.write()

    def authoritative_none(self) -> dict[str, Any]:
        return {"action": "none", "scope_mode": "on", "selection": "authoritative",
                "reason": "no affected tests", "selected_files": 0, "total_files": 8,
                "selected_paths": []}  # fmt: skip

    def receipt(self, **overrides: str) -> dict[str, Any]:
        return self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head, **overrides)

    def test_an_authoritative_empty_selection_is_v4_pass_with_nothing_run(self) -> None:
        self.verify(self.authoritative_none())
        receipt = self.receipt()
        final = receipt["phases"][-1]
        self.assertEqual(("test", "not_run"), (final["phase"], final["status"]))
        counts = final["counts"]
        self.assertEqual("known", counts["status"])
        self.assertEqual(
            (0, 0, 0, 0, 0),
            tuple(counts[k] for k in ("collected", "executed", "passed", "failed", "errored")),
        )  # fmt: skip
        self.assertEqual(
            ("none", "authoritative"),
            (receipt["selected_suite"]["action"], receipt["selected_suite"]["selection"]),
        )  # fmt: skip
        completeness = receipt["completeness"]
        self.assertEqual(
            ("complete_scoped", True, "none", 0, 0, 0),
            tuple(completeness[k] for k in ("status", "complete", "scope", "expected", "collected", "missing")),
        )  # fmt: skip
        obligations = {row["id"]: row for row in receipt["obligations"]}
        self.assertEqual({"satisfied"}, {row["status"] for row in obligations.values()})
        self.assertIn(
            "authoritative empty selection", obligations["tests_passed"]["detail"]
        )
        self.assertEqual(("pass", None), (receipt["verdict"]["result"], receipt["verdict"]["omission_gate"]))  # fmt: skip

    def test_a_none_the_selector_did_not_decide_is_never_pass(self) -> None:
        # Omitted: a `none` with no authoritative selection (an older selector)
        # ran nothing nobody proved should run nothing.
        scope = {**self.authoritative_none()}
        del scope["selection"]
        self.verify(scope)
        receipt = self.receipt()
        self.assertEqual("unknown", receipt["phases"][-1]["counts"]["status"])
        self.assertEqual("incomplete", receipt["verdict"]["result"])

    def test_an_interrupted_verification_is_never_an_empty_selection(self) -> None:
        self.verify(self.authoritative_none())
        receipt = self.receipt(RECEIPT_JOB_STATUS="cancelled")
        self.assertEqual("cancelled", receipt["verdict"]["result"])
        tests_passed = {r["id"]: r["status"] for r in receipt["obligations"]}[
            "tests_passed"
        ]
        self.assertNotEqual("satisfied", tests_passed)

    def test_a_failed_verification_is_never_an_empty_selection(self) -> None:
        # The job failed, though the selection was empty: fail, never pass.
        self.verify(self.authoritative_none())
        receipt = self.receipt(
            RECEIPT_JOB_STATUS="failure", RECEIPT_VERIFY_STATUS="fail"
        )
        self.assertEqual("fail", receipt["verdict"]["result"])

    def test_a_test_phase_never_reached_is_never_an_empty_selection(self) -> None:
        # An earlier phase failed: the runner stops, the test phase stays the
        # ledger's not_run with no scope decision, and the job fails.
        scope = self.authoritative_none()
        with self.assertRaises(runner.PhaseError):
            self.verify(scope, earlier_fails=True)
        receipt = self.receipt(
            RECEIPT_JOB_STATUS="failure", RECEIPT_VERIFY_STATUS="fail"
        )
        final = receipt["phases"][-1]
        self.assertEqual("not_run", final["status"])
        self.assertEqual("unknown", final["counts"]["status"])
        self.assertEqual("fail", receipt["verdict"]["result"])


def declare_roots(core: Path, roots: dict[str, list[str]]) -> str:
    """Core's .l9/pr-classes.json declaring ``test_roots``; the new Core sha."""
    data = {"schema": "l9.pr-classes/v1", "kill_switch": False, "repositories": {
        name: {"mode": "shadow", "docs_allowlist": [], "code_docs": [], "test_roots": globs}
        for name, globs in roots.items()}}  # fmt: skip
    (core / ".l9").mkdir(exist_ok=True)
    (core / ".l9/pr-classes.json").write_text(json.dumps(data), encoding="utf-8")
    return commit(core, {})


class DeclaredRootsWitnessTests(CompletenessCase):
    """PEC-CORE-5, failing first: a full command over a subset reads complete.

    The run's own configuration cannot vouch for its own coverage; Core's
    ``test_roots`` (.l9/pr-classes.json) are the independent declaration.
    """

    UNIT = {"tests/unit/test_a.py": "def test_a():\n    pass\n",
            "tests/integration/test_b.py": "def test_b():\n    pass\n"}  # fmt: skip

    def declared(self, roots: list[str]) -> dict[str, str]:
        self.core_sha = declare_roots(self.core, {"Quantum-L9/Consumer": roots})
        self.blob = git(
            self.core, "rev-parse", f"{self.core_sha}:.github/workflows/org-ci.yml"
        )
        return {"CORE_SHA": self.core_sha}

    def test_narrowed_testpaths_never_read_complete(self) -> None:
        env = self.declared(["tests/**"])
        files = {**self.UNIT, "pytest.ini": "[pytest]\ntestpaths = tests/unit\n"}
        receipt = self.run_with(files, ["tests/unit/test_a.py::test_a"], **env)
        self.assertNotEqual("pass", receipt["verdict"]["result"])
        self.assertIs(False, receipt["completeness"]["complete"])
        self.assertEqual(
            ["tests/integration/test_b.py::test_b"],
            receipt["completeness"]["missing_sample"],
        )

    def test_a_subset_command_leaves_a_declared_root_uncovered(self) -> None:
        env = self.declared(["tests/unit/**", "tests/integration/**", "**/conftest.py"])
        receipt = self.run_with(self.UNIT, ["tests/unit/test_a.py::test_a"], **env)
        self.assertNotEqual("pass", receipt["verdict"]["result"])
        completeness = receipt["completeness"]
        self.assertIs(False, completeness["complete"])
        self.assertEqual(["tests/integration/**"], completeness["uncovered_roots"])
        # A declared root with no test at the revision is reported, not uncovered.
        self.assertEqual(["**/conftest.py"], completeness["empty_roots"])
        self.assertIn("contributed no collected test", completeness["reason"])

    def test_without_declared_roots_complete_is_unknown_never_true(self) -> None:
        env = self.declared([])
        receipt = self.run_with(self.UNIT, ["tests/unit/test_a.py::test_a",
                                            "tests/integration/test_b.py::test_b"], **env)  # fmt: skip
        self.assertNotEqual("pass", receipt["verdict"]["result"])
        self.assertEqual("unknown", receipt["completeness"]["complete"])
        self.assertIn("declared test roots", receipt["completeness"]["reason"])


class DeclaredTestPhaseTests(CompletenessCase):
    """A repository whose suite runs in an earlier phase declares it.

    Foundation (Quantum-L9/.github) runs its projection-admission suite with
    unittest in ``make validate``; its ``make test`` runs no Python session.
    ``test_phase`` in Core's .l9/pr-classes.json names the phase whose sessions
    measure completeness and whose counts ``tests_passed`` reads. Without the
    key, the final phase measures, exactly as before.
    """

    def declared(self, test_phase: object | None) -> dict[str, str]:
        entry: dict[str, Any] = {"mode": "off", "test_roots": ["**"]}
        if test_phase is not None:
            entry["test_phase"] = test_phase
        data = {"schema": "l9.pr-classes/v1", "kill_switch": False,
                "repositories": {"Quantum-L9/Consumer": entry}}  # fmt: skip
        (self.core / ".l9/pr-classes.json").write_text(
            json.dumps(data), encoding="utf-8"
        )
        self.core_sha = commit(self.core, {})
        self.blob = git(
            self.core, "rev-parse", f"{self.core_sha}:.github/workflows/org-ci.yml"
        )
        return {"CORE_SHA": self.core_sha}

    def every_id(self) -> list[str]:
        return passing_ids() + [i.replace("pass", "fail") for i in passing_ids()]

    def run_validate(
        self,
        items: list[str],
        test_phase: object | None = "validate",
        *,
        validate: dict[str, Any] | None = None,
        scope: dict[str, Any] | None = None,
        **overrides: str,
    ) -> dict[str, Any]:
        env = self.declared(test_phase)
        self.head = commit(self.workspace, eight_modules())
        fields = {"selected": len(items), "passed": len(items), "items": items,
                  "rootdir": str(self.workspace), **(validate or {})}  # fmt: skip
        line = session(**fields)
        self.write_sessions("validate", [line])
        self.write_scope(scope or {"phase": "test", "action": "full", "scope_mode": "off",
                                   "reason": "scope off", "selected_files": None,
                                   "total_files": None, "report": "plugin",
                                   "phase_status": "pass"})  # fmt: skip
        return self.build(
            RECEIPT_REVISION=self.head, GITHUB_SHA=self.head, **env, **overrides
        )

    def test_the_declared_phase_measures_a_whole_collection(self) -> None:
        receipt = self.run_validate(self.every_id())
        completeness = receipt["completeness"]
        self.assertEqual(
            ("unscoped", True, "validate", "full", 16, 0),
            tuple(completeness[k] for k in ("status", "complete", "phase", "scope", "expected", "missing")),
        )  # fmt: skip
        self.assertEqual(
            {"satisfied"}, {row["status"] for row in receipt["obligations"]}
        )
        self.assertEqual("pass", receipt["verdict"]["result"])

    def test_a_subset_in_the_declared_phase_is_incomplete(self) -> None:
        receipt = self.run_validate(passing_ids())
        self.assertIs(False, receipt["completeness"]["complete"])
        self.assertEqual(8, receipt["completeness"]["missing"])
        self.assertNotEqual("pass", receipt["verdict"]["result"])

    def test_a_failure_in_the_declared_phase_fails_the_receipt(self) -> None:
        receipt = self.run_validate(
            self.every_id(), validate={"passed": 15, "failed": 1, "exitstatus": 1}
        )
        passed = {r["id"]: r["status"] for r in receipt["obligations"]}["tests_passed"]
        self.assertEqual("unsatisfied", passed)
        self.assertEqual("fail", receipt["verdict"]["result"])

    def test_a_failed_final_phase_still_fails_the_receipt(self) -> None:
        receipt = self.run_validate(
            self.every_id(),
            scope={"phase": "test", "action": "full", "scope_mode": "off",
                   "reason": "scope off", "selected_files": None, "total_files": None,
                   "report": "plugin", "phase_status": "fail"},
        )  # fmt: skip
        passed = {r["id"]: r["status"] for r in receipt["obligations"]}["tests_passed"]
        self.assertEqual("unsatisfied", passed)
        self.assertNotEqual("pass", receipt["verdict"]["result"])

    def test_a_scoped_final_phase_does_not_scope_the_declared_phase(self) -> None:
        receipt = self.run_validate(
            self.every_id(),
            scope={"phase": "test", "action": "scoped", "scope_mode": "on",
                   "reason": "scoped", "selected_paths": [], "selected_files": 0,
                   "total_files": 8, "report": "plugin", "phase_status": "pass"},
        )  # fmt: skip
        self.assertEqual("full", receipt["completeness"]["scope"])
        self.assertEqual(16, receipt["completeness"]["expected"])
        self.assertEqual(("unscoped", True), (receipt["completeness"]["status"], receipt["completeness"]["complete"]))  # fmt: skip

    def test_an_unplanned_declared_phase_is_unknown_never_complete(self) -> None:
        receipt = self.run_validate(self.every_id(), "lint")
        self.assertEqual("unknown", receipt["completeness"]["complete"])
        self.assertIn(
            "'lint' is not a planned phase", receipt["completeness"]["reason"]
        )
        self.assertNotEqual("pass", receipt["verdict"]["result"])

    def test_a_malformed_declaration_is_unknown_never_complete(self) -> None:
        receipt = self.run_validate(self.every_id(), "Validate")
        self.assertEqual("unknown", receipt["completeness"]["complete"])
        self.assertIn("is not a phase name", receipt["completeness"]["reason"])
        self.assertNotEqual("pass", receipt["verdict"]["result"])

    def test_without_a_declaration_the_final_phase_measures(self) -> None:
        receipt = self.run_validate(self.every_id(), None)
        self.assertEqual("test", receipt["completeness"]["phase"])
        self.assertNotEqual("complete", receipt["completeness"]["status"])
        self.assertNotEqual("pass", receipt["verdict"]["result"])


class MultiRootdirTests(CompletenessCase):
    """A test phase whose pytest sessions run from several rootdirs (a nested
    project, as Cursor-Governance's `peer_execution`; CICV-M34 A-b). Each
    session's node ids are relative to its own rootdir; the receipt measures
    them, and the tests each rootdir's own configuration expects, in one
    workspace-relative id space."""

    TEST = "def test_x():\n    assert True\n"
    #: The outer project and a nested one, each with a same-named test file.
    FILES = {
        "tests/test_a.py": TEST,
        "sub/pytest.ini": "[pytest]\n",
        "sub/tests/test_a.py": TEST,
    }

    def run_sessions(
        self, files: dict[str, str], sessions: list[tuple[str, list[str]]]
    ) -> dict[str, Any]:
        """``sessions`` is ``(rootdir relative to the workspace, ids)``."""
        self.head = commit(self.workspace, files)
        lines = [
            session(selected=len(ids), passed=len(ids), items=ids,
                    rootdir=str(self.workspace / root) if root else str(self.workspace))
            for root, ids in sessions
        ]  # fmt: skip
        self.write_report(lines)
        return self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head)

    def attached(self) -> dict[str, Any]:
        return json.loads((self.out / "expected-tests.json").read_text())

    def completeness(self, receipt: dict[str, Any]) -> tuple[Any, ...]:
        c = receipt["completeness"]
        return c["status"], c["complete"], c["expected"], c["collected"], c["missing"]

    def test_two_rootdirs_are_measured_in_workspace_relative_ids(self) -> None:
        receipt = self.run_sessions(
            self.FILES,
            [("", ["tests/test_a.py::test_x"]), ("sub", ["tests/test_a.py::test_x"])],
        )
        self.assertEqual(("unscoped", True, 2, 2, 0), self.completeness(receipt))
        self.assertEqual("pass", receipt["verdict"]["result"])
        attached = self.attached()
        self.assertEqual("", attached["root"])
        self.assertEqual(
            ["sub/tests/test_a.py::test_x", "tests/test_a.py::test_x"],
            attached["tests"],
        )
        self.assertEqual(
            ["", "sub"], [entry["root"] for entry in attached["session_roots"]]
        )

    def test_a_nested_test_is_one_expected_test_whichever_session_collects_it(
        self,
    ) -> None:
        # Both configurations expect the nested file's test; in workspace ids it
        # is one test. No session collected it, so it is the one missing.
        receipt = self.run_sessions(
            self.FILES, [("", ["tests/test_a.py::test_x"]), ("sub", [])]
        )
        self.assertEqual(("unscoped", False, 2, 1, 1), self.completeness(receipt))
        self.assertEqual(
            ["sub/tests/test_a.py::test_x"], receipt["completeness"]["missing_sample"]
        )
        self.assertNotEqual("pass", receipt["verdict"]["result"])

    def test_same_named_files_in_different_rootdirs_stay_distinct(self) -> None:
        # The outer session's id for its own file must not satisfy the nested
        # file's expectation, though both read `tests/test_a.py::test_x`.
        receipt = self.run_sessions(
            self.FILES, [("", []), ("sub", ["tests/test_a.py::test_x"])]
        )
        self.assertEqual(
            ["tests/test_a.py::test_x"], receipt["completeness"]["missing_sample"]
        )

    def test_duplicate_sessions_of_one_rootdir_are_merged(self) -> None:
        # Two sessions from one rootdir (as a phase with two pytest runs) are
        # one session root: their collections are united, never compared apart.
        files = {"tests/test_a.py": self.TEST, "tests/test_b.py": self.TEST}
        receipt = self.run_sessions(
            files,
            [("", ["tests/test_a.py::test_x"]), ("", ["tests/test_b.py::test_x"])],
        )
        self.assertEqual(("unscoped", True, 2, 2, 0), self.completeness(receipt))
        self.assertNotIn("session_roots", self.attached())

    def test_parametrized_ids_in_a_nested_rootdir_name_their_test(self) -> None:
        files = {
            **self.FILES,
            "sub/tests/test_p.py": (
                "import pytest\n\n\n@pytest.mark.parametrize('v', [1, 2])\n"
                "def test_p(v):\n    assert v\n"
            ),
        }
        receipt = self.run_sessions(
            files,
            [
                ("", ["tests/test_a.py::test_x"]),
                ("sub", ["tests/test_a.py::test_x", "tests/test_p.py::test_p[1]",
                         "tests/test_p.py::test_p[2]"]),
            ],
        )  # fmt: skip
        self.assertEqual(("unscoped", True, 3, 3, 0), self.completeness(receipt))

    def test_each_rootdir_reads_its_own_collection_rules(self) -> None:
        # The nested project's pytest.ini adds a file pattern the outer one
        # does not have: its `check_*.py` tests are expected there only.
        files = {
            **self.FILES,
            "sub/pytest.ini": "[pytest]\npython_files = test_*.py check_*.py\n",
            "sub/tests/check_c.py": self.TEST,
            "tests/check_c.py": self.TEST,
        }
        receipt = self.run_sessions(
            files,
            [
                ("", ["tests/test_a.py::test_x"]),
                ("sub", ["tests/test_a.py::test_x", "tests/check_c.py::test_x"]),
            ],
        )
        self.assertEqual(("unscoped", True, 3, 3, 0), self.completeness(receipt))
        rules = {e["root"]: e["rules"] for e in self.attached()["session_roots"]}
        self.assertIn("check_*.py", rules["sub"]["python_files"])
        self.assertNotIn("check_*.py", rules[""]["python_files"])

    def test_an_outer_configuration_still_widens_a_nested_projects_files(
        self,
    ) -> None:
        # Codex P1 on #586: the outer rootdir collects `check_*.py`, the nested
        # one does not. A nested project must never narrow the expected set: the
        # outer rules still expect `sub/tests/check_regression.py`'s test, so a
        # run that collects neither it nor anything else there is not complete.
        files = {
            "pytest.ini": "[pytest]\npython_files = test_*.py check_*.py\n",
            "tests/test_a.py": self.TEST,
            "sub/pytest.ini": "[pytest]\n",
            "sub/tests/test_a.py": self.TEST,
            "sub/tests/check_regression.py": "def test_regression():\n    assert True\n",
        }
        receipt = self.run_sessions(
            files,
            [("", ["tests/test_a.py::test_x"]), ("sub", ["tests/test_a.py::test_x"])],
        )
        self.assertEqual(("unscoped", False, 3, 2, 1), self.completeness(receipt))
        self.assertEqual(
            ["sub/tests/check_regression.py::test_regression"],
            receipt["completeness"]["missing_sample"],
        )
        self.assertNotEqual("pass", receipt["verdict"]["result"])

    def test_sibling_rootdirs_expect_nothing_outside_them(self) -> None:
        # Without a session at the workspace root, a test file under neither
        # rootdir was never collectable by this phase; a single session never
        # expects a file outside its rootdir either.
        files = {
            "a/pytest.ini": "[pytest]\n",
            "a/tests/test_a.py": self.TEST,
            "b/pytest.ini": "[pytest]\n",
            "b/tests/test_a.py": self.TEST,
            "c/tests/test_a.py": self.TEST,
        }
        receipt = self.run_sessions(
            files,
            [("a", ["tests/test_a.py::test_x"]), ("b", ["tests/test_a.py::test_x"])],
        )
        self.assertEqual(("unscoped", True, 2, 2, 0), self.completeness(receipt))
        self.assertEqual(
            ["a/tests/test_a.py::test_x", "b/tests/test_a.py::test_x"],
            self.attached()["tests"],
        )

    def test_one_rootdir_keeps_its_own_relative_ids(self) -> None:
        # The single-rootdir record is unchanged: ids relative to that rootdir.
        receipt = self.run_sessions(self.FILES, [("sub", ["tests/test_a.py::test_x"])])
        self.assertEqual(("unscoped", True, 1, 1, 0), self.completeness(receipt))
        attached = self.attached()
        self.assertEqual("sub", attached["root"])
        self.assertEqual(["tests/test_a.py::test_x"], attached["tests"])
        self.assertNotIn("session_roots", attached)


class JudgedCase(CompletenessCase):
    """A Core declaration, a committed tree, one session line, the receipt it
    yields and ``enforce``'s judgement of it."""

    FILES: dict[str, str] = {}
    WHY = "needs a live Neo4j; runs in the integration job"

    def declared(self, entry: dict[str, Any]) -> dict[str, str]:
        data = {"schema": "l9.pr-classes/v1", "kill_switch": False,
                "repositories": {"Quantum-L9/Consumer": {"mode": "off", **entry}}}  # fmt: skip
        (self.core / ".l9").mkdir(exist_ok=True)
        (self.core / ".l9/pr-classes.json").write_text(
            json.dumps(data), encoding="utf-8"
        )
        self.core_sha = commit(self.core, {})
        self.blob = git(
            self.core, "rev-parse", f"{self.core_sha}:.github/workflows/org-ci.yml"
        )
        return {"CORE_SHA": self.core_sha}

    def excluding(self, paths: list[str]) -> dict[str, str]:
        return self.declared({"test_roots": ["tests/**"],
                              "test_exclusions": [{"paths": paths, "why": self.WHY}]})  # fmt: skip

    #: The scope record the run wrote; ``None`` is an unscoped run.
    scope: dict[str, Any] | None = None

    def judged(
        self, items: list[str], env: dict[str, str], **fields: Any
    ) -> tuple[dict[str, Any], bool, list[str]]:
        self.head = commit(self.workspace, self.FILES)
        line = session(**{"selected": len(items), "passed": len(items), "items": items,
                          "rootdir": str(self.workspace), **fields})  # fmt: skip
        self.write_report([line], self.scope)
        receipt = self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head, **env)
        (self.out / receipt_tool.RECEIPT_FILE).write_text(
            json.dumps(receipt), encoding="utf-8"
        )
        accepted, lines = receipt_tool.enforce(self.out)
        return receipt, accepted, lines


class DeclaredExclusionTests(JudgedCase):
    """CI-RECEIPT-INTEGRITY: a repository that deliberately leaves tests out of
    its suite declares them (``test_exclusions`` in Core's .l9/pr-classes.json).

    The receipt names the declaration and still reads incomplete: an excluded
    test is never counted as passed. ``enforce`` lets such a leg stand green
    only when every missing test is declared; an undeclared shortfall, an
    unknown completeness or a failure keeps it red.
    """

    FILES = {
        "tests/unit/test_a.py": "def test_a():\n    pass\n",
        "tests/integration/test_b.py": "def test_b():\n    pass\n\n\ndef test_c():\n    pass\n",
    }
    UNIT = ["tests/unit/test_a.py::test_a"]

    def test_a_declared_exclusion_is_named_and_never_counted_as_passed(self) -> None:
        receipt, accepted, lines = self.judged(
            self.UNIT, self.excluding(["tests/integration/**"]), deselected=2
        )
        completeness = receipt["completeness"]
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual((False, 3, 1, 2), (completeness["complete"], completeness["expected"],
                                            completeness["collected"], completeness["missing"]))  # fmt: skip
        self.assertIn(
            "declared exclusions: 2 under tests/integration/**", completeness["reason"]
        )
        self.assertIn(self.WHY, completeness["reason"])
        self.assertIn("none undeclared", completeness["reason"])
        attached = json.loads(
            (self.out / "expected-tests.json").read_text(encoding="utf-8")
        )
        self.assertEqual([], attached["undeclared_missing"])
        self.assertEqual(2, attached["exclusions"][0]["missing"])
        self.assertEqual(1, last_phase_counts(receipt)["passed"])
        self.assertTrue(accepted, lines)
        self.assertIn("declared exclusions only", lines[0])

    def test_an_undeclared_shortfall_is_not_green(self) -> None:
        receipt, accepted, lines = self.judged(
            self.UNIT, self.excluding(["tests/other/**"])
        )
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertIn("2 undeclared", receipt["completeness"]["reason"])
        self.assertFalse(accepted)
        self.assertIn("fall under no declared exclusion", " ".join(lines))

    def test_without_exclusions_a_shortfall_is_not_green(self) -> None:
        env = self.declared({"test_roots": ["tests/**"]})
        _, accepted, _ = self.judged(self.UNIT, env)
        self.assertFalse(accepted)

    def test_a_partly_declared_shortfall_is_not_green(self) -> None:
        env = self.excluding(["tests/integration/test_b.py"])
        self.FILES = {**self.FILES, "tests/e2e/test_d.py": "def test_d():\n    pass\n"}
        receipt, accepted, lines = self.judged(self.UNIT, env)
        self.assertEqual(3, receipt["completeness"]["missing"])
        self.assertFalse(accepted)
        self.assertIn(
            "1 missing test(s) fall under no declared exclusion", " ".join(lines)
        )

    def test_a_run_that_stopped_early_is_not_green(self) -> None:
        _, accepted, lines = self.judged(
            self.UNIT, self.excluding(["tests/integration/**"]), passed=0
        )
        self.assertFalse(accepted)
        self.assertIn("stopped before running every collected test", " ".join(lines))

    def test_a_failing_test_is_never_green(self) -> None:
        receipt, accepted, _ = self.judged(
            self.UNIT, self.excluding(["tests/integration/**"]),
            passed=0, failed=1, exitstatus=1,
        )  # fmt: skip
        self.assertEqual("fail", receipt["verdict"]["result"])
        self.assertFalse(accepted)

    def test_unknown_completeness_is_not_green(self) -> None:
        env = self.declared({"test_roots": ["tests/**"]})
        self.head = commit(self.workspace, self.FILES)
        self.write_scope({"phase": "test", "action": "full", "scope_mode": "off",
                          "reason": "scope off", "selected_files": None, "total_files": None,
                          "report": "plugin", "phase_status": "pass"})  # fmt: skip
        receipt = self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head, **env)
        (self.out / receipt_tool.RECEIPT_FILE).write_text(
            json.dumps(receipt), encoding="utf-8"
        )
        self.assertEqual("unknown", receipt["completeness"]["status"])
        accepted, lines = receipt_tool.enforce(self.out)
        self.assertFalse(accepted, lines)

    def test_a_complete_run_is_green(self) -> None:
        _, accepted, lines = self.judged(
            [*self.UNIT, "tests/integration/test_b.py::test_b",
             "tests/integration/test_b.py::test_c"],
            self.excluding(["tests/integration/**"]),
        )  # fmt: skip
        self.assertTrue(accepted, lines)
        self.assertIn("receipt pass", lines[0])

    def scoped_to(self, *paths: str) -> None:
        self.scope = {"phase": "test", "action": "scoped", "scope_mode": "on",
                      "reason": "r", "selected_paths": list(paths),
                      "selected_files": len(paths), "total_files": 9,
                      "selection": "authoritative", "report": "plugin",
                      "phase_status": "pass"}  # fmt: skip

    MIXED = "tests/integration/test_b.py"

    def test_a_scoped_run_does_not_owe_what_the_suite_leaves_out(self) -> None:
        # docs/pr-test-scope.md, 2027-01-01: a selected file holds a test the
        # repository's own suite deselects. Core declares it; the run is whole.
        self.scoped_to("tests/unit/test_a.py", self.MIXED)
        receipt, accepted, lines = self.judged(
            [*self.UNIT, f"{self.MIXED}::test_b"], self.excluding([self.MIXED]),
            deselected=1,
        )  # fmt: skip
        completeness = receipt["completeness"]
        self.assertEqual(
            ("complete_scoped", True, 2, 2, 0),
            tuple(
                completeness[key]
                for key in ("status", "complete", "expected", "collected", "missing")
            ),
        )
        self.assertIn("1 under tests/integration/test_b.py", completeness["reason"])
        self.assertIn(self.WHY, completeness["reason"])
        self.assertIsNone(receipt["verdict"]["omission_gate"])
        self.assertEqual([], receipt_tool.validate(receipt))
        self.assertTrue(accepted, lines)
        attached = json.loads(
            (self.out / "expected-tests.json").read_text(encoding="utf-8")
        )
        self.assertEqual(1, attached["exclusions"][0]["missing"])

    def test_no_exclusion_excuses_a_test_of_an_always_run_file(self) -> None:
        for listed, status in (([self.MIXED], "omitted"), ([], "complete_scoped")):
            with self.subTest(listed=listed):
                self.scoped_to("tests/unit/test_a.py", self.MIXED)
                self.scope["always_run"] = listed
                receipt, accepted, _ = self.judged(
                    [*self.UNIT, f"{self.MIXED}::test_b"],
                    self.excluding([self.MIXED]),
                    deselected=1,
                )
                self.assertEqual(status, receipt["completeness"]["status"])
                self.assertEqual(not listed, accepted)
                self.assertEqual([], receipt_tool.validate(receipt))

    def test_any_other_missing_test_still_fails_a_scoped_run(self) -> None:
        for paths in ([self.MIXED], ["tests/e2e/**"]):
            with self.subTest(paths=paths):
                self.scoped_to("tests/unit/test_a.py", self.MIXED)
                receipt, _, _ = self.judged(
                    [f"{self.MIXED}::test_b"], self.excluding(paths), deselected=1
                )
                self.assertEqual("omitted", receipt["completeness"]["status"])
                self.assertIn(
                    "tests/unit/test_a.py::test_a",
                    receipt["completeness"]["missing_sample"],
                )
                self.assertEqual("fails", receipt["verdict"]["omission_gate"])
                self.assertEqual("fail", receipt["verdict"]["result"])
                self.assertEqual([], receipt_tool.validate(receipt))

    def test_a_tampered_expected_record_is_not_green(self) -> None:
        self.judged(self.UNIT, self.excluding(["tests/integration/**"]))
        path = self.out / "expected-tests.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["undeclared_missing"] = []
        path.write_text(json.dumps(document) + " ", encoding="utf-8")
        accepted, lines = receipt_tool.enforce(self.out)
        self.assertFalse(accepted)
        self.assertIn("does not match the receipt's sha256", " ".join(lines))

    def test_a_reused_leg_is_green_only_with_its_proving_run(self) -> None:
        env = self.declared({"test_roots": ["tests/**"]})
        self.head = commit(self.workspace, self.FILES)
        receipt = self.build(RECEIPT_REVISION=self.head, GITHUB_SHA=self.head,
                             RECEIPT_VERIFY_OUTCOME="skipped", RECEIPT_VERIFY_STATUS="",
                             **env)  # fmt: skip
        self.out.mkdir(exist_ok=True)
        (self.out / receipt_tool.RECEIPT_FILE).write_text(
            json.dumps(receipt), encoding="utf-8"
        )
        self.assertFalse(receipt_tool.enforce(self.out)[0])
        key = {"reused_from": {"run_id": 123, "receipt_sha256": "a" * 64}}
        (self.out / receipt_tool.REUSE_KEY_FILE).write_text(
            json.dumps(key), encoding="utf-8"
        )
        accepted, lines = receipt_tool.enforce(self.out)
        self.assertTrue(accepted, lines)
        self.assertIn("run 123", lines[0])

    def test_a_malformed_declaration_honours_nothing(self) -> None:
        env = self.declared({"test_roots": ["tests/**"],
                             "test_exclusions": [{"paths": ["tests/integration/**"]}]})  # fmt: skip
        receipt, accepted, _ = self.judged(self.UNIT, env)
        self.assertIn("malformed", receipt["completeness"]["reason"])
        self.assertFalse(accepted)


class EnforceCliTests(CompletenessCase):
    def test_an_unreadable_receipt_exits_one(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            code = receipt_tool.main(["enforce", str(self.temp / "nowhere")])
        self.assertEqual(1, code)
        self.assertIn("::error title=Analyze receipt::", printed.getvalue())


class FileRunnerTests(JudgedCase):
    """CI-RECEIPT-INTEGRITY: a ``node-test`` or ``vitest`` repository is
    measured by file. The expected set is every file under the declared roots
    (which name the runner's own test files); a file is collected when any test
    from it ran (its session line says ``runner``)."""

    FILES = {
        "tests/unit/a.test.ts": "test('a', () => {})\n",
        "tests/unit/b.test.ts": "test('b', () => {})\n",
        "tests/unit/helper.ts": "export const x = 1\n",
        "tests/unit/node_modules/c.test.ts": "vendored\n",
        "tests/live/d.test.ts": "test('d', () => {})\n",
    }

    def node(self, **entry: Any) -> dict[str, str]:
        return self.declared({"test_roots": ["tests/**/*.test.ts"],
                              "test_runner": "node-test", **entry})  # fmt: skip

    def test_every_test_file_ran_is_complete(self) -> None:
        receipt, accepted, lines = self.judged(
            ["tests/unit/a.test.ts::a", "tests/unit/b.test.ts::group::b",
             "tests/live/d.test.ts::d"], self.node(), runner="node-test")  # fmt: skip
        completeness = receipt["completeness"]
        self.assertEqual(("unscoped", True, 3, 3, 0), tuple(completeness[k] for k in (
            "status", "complete", "expected", "collected", "missing")))  # fmt: skip
        self.assertEqual("pass", receipt["verdict"]["result"])
        self.assertTrue(accepted, lines)

    def test_a_file_that_ran_nothing_is_missing(self) -> None:
        receipt, accepted, _ = self.judged(
            ["tests/unit/a.test.ts::a", "tests/live/d.test.ts::d"], self.node(),
            runner="node-test")  # fmt: skip
        self.assertEqual(
            ["tests/unit/b.test.ts"], receipt["completeness"]["missing_sample"]
        )
        self.assertFalse(accepted)

    def test_a_declared_exclusion_covers_a_file(self) -> None:
        env = self.node(
            test_exclusions=[{"paths": ["tests/live/**"], "why": "live services"}]
        )
        receipt, accepted, lines = self.judged(
            ["tests/unit/a.test.ts::a", "tests/unit/b.test.ts::b"],
            env,
            runner="node-test",
        )
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertTrue(accepted, lines)

    def test_an_unknown_runner_leaves_completeness_unknown(self) -> None:
        env = self.declared(
            {"test_roots": ["tests/**/*.test.ts"], "test_runner": "jest"}
        )
        receipt, accepted, _ = self.judged(
            ["tests/unit/a.test.ts::a"], env, runner="jest"
        )
        self.assertEqual("unknown", receipt["completeness"]["status"])
        self.assertIn("test_runner", receipt["completeness"]["reason"])
        self.assertFalse(accepted)

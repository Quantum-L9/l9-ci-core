"""CORE-DESELECT: a test file the pull-request scope deselects whole is not imported,
also when the consumer's command names it (docs/pr-test-scope.md, 2026-12-31).

``ArgumentTests`` call the plugin's hook with a stand-in for pytest's config. The other
classes run real pytest on a real suite, with the argsfile ``tools/pr_test_scope.py``
writes. "Before" is the same command without the plugin.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / ".github/actions/run-repository-verification/pytest_report"
HAS_XDIST = importlib.util.find_spec("xdist") is not None
PYTEST = importlib.metadata.version("pytest")
# Below pytest 9 the plugin leaves the arguments alone; ArgumentTests prove that side in
# Core's CI, which installs 9.1.1 (requirements-repo-runtime.txt), so nothing skips there.
ORDER_FREE = int(PYTEST.split(".")[0]) >= 9
needs_pytest_9 = unittest.skipUnless(
    ORDER_FREE, f"the plugin does not act on pytest {PYTEST}"
)


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


plugin = _load("l9_analyze_report_deselected", PLUGIN_DIR / "l9_analyze_report.py")
scope = _load("l9_pr_test_scope_deselected", ROOT / "tools" / "pr_test_scope.py")

# Every module says that it was imported.
SUITE = """
from pathlib import Path

import pytest

Path(__file__).with_suffix(".imported").touch()


class TestGroup:
    def test_method(self):
        pass


@pytest.mark.parametrize("value", ["a", "b::c", "d[e]"])
def test_each(value):
    pass


def test_plain():
    pass
"""
SELECTED = ["tests/test_on.py", "tests/sub/test_on_too.py"]
DESELECTED = [
    "tests/other/test_far.py",
    "tests/sub/test_beside.py",
    "tests/test_off.py",
]


class SuiteCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.root = self.base / "consumer"
        for name in SELECTED + DESELECTED:
            self.write(name, SUITE)
        self.write("pytest.ini", "[pytest]\naddopts = --import-mode=importlib\n")
        self.sessions = self.base / "sessions.jsonl"
        self.argsfile = scope.write_argsfile(
            self.root,
            {"selected": SELECTED, "ignored": DESELECTED, "no_cov": False},
            self.base / "scope",
        )

    def write(self, name: str, text: str) -> None:
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text, encoding="utf-8")


class ArgumentTests(SuiteCase):
    def arguments(self, *args: str, scoped: bool = True, **changes: Any) -> list[str]:
        """What the hook leaves of ``args`` in the phase's own pytest."""

        option = types.SimpleNamespace(deselect=list(DESELECTED), pyargs=False)
        config = types.SimpleNamespace(
            args=list(args),
            option=option,
            rootpath=self.root,
            invocation_params=types.SimpleNamespace(dir=self.root),
            pluginmanager=types.SimpleNamespace(
                hasplugin=lambda _name: False, register=lambda _plugin, _name: None
            ),
        )
        owner = changes.pop("owner", None)
        running = changes.pop("pytest", types.SimpleNamespace(version_tuple=(9, 0, 0)))
        addopts = changes.pop("addopts", f"-q @{self.argsfile}")
        for name, value in changes.items():
            setattr(option if hasattr(option, name) else config, name, value)
        environ = {plugin.REPORT_ENV: str(self.sessions)}
        if scoped:
            environ[plugin.SCOPE_ENV] = addopts
        with (
            unittest.mock.patch.dict(os.environ, environ),
            unittest.mock.patch.dict(sys.modules, {"pytest": running}),
        ):
            for name in (plugin.OWNER_ENV, *(() if scoped else (plugin.SCOPE_ENV,))):
                os.environ.pop(name, None)
            if owner is not None:
                os.environ[plugin.OWNER_ENV] = owner
            self.addCleanup(setattr, plugin, "_RECORDER", None)
            plugin.pytest_configure(config)
        return config.args

    def test_a_named_file_that_is_deselected_whole_leaves_the_arguments(self) -> None:
        off = "tests/test_off.py"
        named = [off, off, f"./{off}", str(self.root / off), f"{off}::TestGroup",
                 f"{off}::TestGroup::test_method", f"{off}::test_each[b::c]"]  # fmt: skip
        self.assertEqual(SELECTED, self.arguments(*named, *SELECTED))
        worker = {"testrunuid": "u"}
        self.assertEqual(
            SELECTED, self.arguments(*named, *SELECTED, workerinput=worker)
        )

    def test_only_a_pytest_whose_collection_ignores_the_order_is_changed(self) -> None:
        args = ["tests/test_off.py", "tests/test_on.py::test_plain"]
        for version, left in (
            ((8, 2, 2), args),
            ((8, 4, 2), args),
            ((9, 0, 0, "rc1"), args[1:]),
            ((9, 0, 0), args[1:]),
            ((10, 0, 0), args[1:]),
            (("9", "0"), args),
            ((), args),
        ):
            with self.subTest(version):
                running = types.SimpleNamespace(version_tuple=version)
                self.assertEqual(left, self.arguments(*args, pytest=running))
        # No version to read, and no pytest to ask (``None`` makes the import fail).
        for running in (types.SimpleNamespace(), None):
            with self.subTest(running):
                self.assertEqual(args, self.arguments(*args, pytest=running))

    def test_a_file_outside_the_root_does_not_stop_the_others(self) -> None:
        outside = self.base / "test_off.py"
        outside.write_text("", encoding="utf-8")
        args = [str(outside), "tests/test_off.py", "tests/test_on.py"]
        self.assertEqual([args[0], args[2]], self.arguments(*args))

    def test_a_deselected_file_that_is_gone_stays_for_pytest_to_report(self) -> None:
        (self.root / "tests/test_off.py").unlink()
        args = ["tests/test_off.py", "tests/sub/test_beside.py", "tests/test_on.py"]
        self.assertEqual([args[0], args[2]], self.arguments(*args))

    def test_the_command_may_run_below_the_root(self) -> None:
        inner = types.SimpleNamespace(dir=self.root / "tests")
        self.assertEqual(
            ["test_on.py"],
            self.arguments("test_on.py", "test_off.py", invocation_params=inner),
        )

    def test_everything_else_stays(self) -> None:
        for args in (
            ["tests", "tests/sub", "tests/test_on.py::test_plain"],
            [
                "tests/test_gone.py",
                "tests/test_on.py",
            ],  # pytest reports what is missing
            ["tests/test_on.py", str(self.base / "tests/test_off.py")],
        ):
            with self.subTest(args):
                self.assertEqual(args, self.arguments(*args))

    def test_a_command_of_deselected_files_only_is_not_emptied(self) -> None:
        # pytest without arguments would collect the whole of its testpaths.
        self.assertEqual(DESELECTED, self.arguments(*DESELECTED))

    def test_nothing_changes_where_the_scope_does_not_reach(self) -> None:
        args = [*SELECTED, *DESELECTED]
        other = self.base / "own.args"
        other.write_text("--deselect=tests/test_off.py\n", encoding="utf-8")
        for name, left in {
            "no scope": self.arguments(*args, scoped=False),
            "pytest did not take the option": self.arguments(*args, deselect=None),
            "module names": self.arguments(*args, pyargs=True),
            "a pytest a test started": self.arguments(*args, owner="1"),
            "node ids from another root": self.arguments(*args, rootpath=self.base),
        }.items():
            with self.subTest(name):
                self.assertEqual(args, left)
        for value in (
            f"@{other}",  # an argsfile of the repository's own
            f"-{self.argsfile}",  # the scope's file, but not as an argsfile
            f"@{self.base}/gone/l9-pr-test-scope.args",
            "'",
        ):
            with self.subTest(value):
                self.assertEqual(args, self.arguments(*args, addopts=value))

    def test_the_names_are_those_the_scope_and_the_runner_use(self) -> None:
        runner = (PLUGIN_DIR.parent / "run.py").read_text(encoding="utf-8")
        self.assertEqual(scope.ARGSFILE_NAME, plugin.SCOPE_ARGSFILE)
        self.assertIn(f'TEST_SCOPE_ENV = "{plugin.SCOPE_ENV}"', runner)


class RealPytestTests(SuiteCase):
    def pytest(
        self, *args: str, loaded: bool = True, scoped: bool = True
    ) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PYTHONPATH": str(PLUGIN_DIR),
               "L9_ANALYZE_REPORT": str(self.sessions), "PYTHONDONTWRITEBYTECODE": "1"}  # fmt: skip
        for name in ("L9_ANALYZE_REPORT_OWNER", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_XDIST_WORKER"):  # fmt: skip
            env.pop(name, None)
        if loaded:
            env["PYTEST_PLUGINS"] = "l9_analyze_report"
        if scoped:
            env["PYTEST_ADDOPTS"] = f"@{self.argsfile}"
        self.sessions.unlink(missing_ok=True)
        for mark in self.root.rglob("*.imported"):
            mark.unlink()
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
            cwd=self.root, env=env, capture_output=True, text=True, check=False,
        )  # fmt: skip

    def collected(self, *args: str, **how: bool) -> list[str]:
        result = self.pytest("--collect-only", *args, **how)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return [line for line in result.stdout.splitlines() if "::" in line]

    def imported(self) -> list[str]:
        marks = self.root.rglob("*.imported")
        return sorted(
            m.with_suffix(".py").relative_to(self.root).as_posix() for m in marks
        )

    @needs_pytest_9
    def test_a_deselected_file_the_command_names_is_not_imported(self) -> None:
        self.collected(*SELECTED, *DESELECTED, loaded=False)
        self.assertEqual(sorted(SELECTED + DESELECTED), self.imported())  # before
        self.collected(*SELECTED, *DESELECTED)
        self.assertEqual(sorted(SELECTED), self.imported())

    def test_the_same_tests_are_collected_in_the_same_order(self) -> None:
        off, on = "tests/test_off.py", "tests/test_on.py"
        for args in (
            [off],
            [on, off, "tests/sub/test_beside.py", "tests/other/test_far.py"],
            [f"{off}::test_plain", f"{on}::test_plain"],
            [f"{off}::TestGroup", f"{on}::TestGroup::test_method"],
            [
                f"{off}::test_each[a]",
                f"{off}::test_each[b::c]",
                f"{on}::test_each[d[e]]",
            ],
            ["tests"],
            ["tests/sub", off],
            ["tests/other", "tests/sub/test_beside.py"],
            [off, off, on, on],
            ["--keep-duplicates", off, off, "tests/sub", on],
        ):
            with self.subTest(args):
                before = self.collected(*args, loaded=False)
                # pytest 8 itself loses tests in some of these orders, with or without us.
                self.assertGreaterEqual(len(before), 10 if ORDER_FREE else 1)
                self.assertEqual(before, self.collected(*args))

    @needs_pytest_9
    def test_a_file_that_is_deselected_in_part_is_imported(self) -> None:
        skipped = "tests/test_on.py::test_plain"
        args = ["--deselect", skipped, *SELECTED, *DESELECTED]
        before = self.collected(*args, loaded=False)
        self.assertNotIn(skipped, before)
        self.assertIn("tests/test_on.py::TestGroup::test_method", before)
        self.assertEqual(before, self.collected(*args))
        self.assertEqual(sorted(SELECTED), self.imported())

    def test_a_failing_test_of_a_selected_file_named_by_node_id_is_not_lost(
        self,
    ) -> None:
        # On pytest 8 taking test_off.py out would collect test_plain alone and exit 0.
        self.write(
            "tests/test_on.py", SUITE + "\n\ndef test_broken():\n    assert False\n"
        )
        args = ["tests/test_off.py", "tests/test_on.py::test_plain"]
        name = "tests/test_on.py::test_broken"
        self.assertIn(name, self.collected(*args, loaded=False))
        self.assertIn(name, self.collected(*args))
        result = self.pytest(*args)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)

    def test_an_import_error_in_a_selected_file_still_fails_the_run(self) -> None:
        self.write("tests/test_on.py", "import l9_absent_module\n")
        result = self.pytest(*SELECTED, *DESELECTED)
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertIn("l9_absent_module", result.stdout)

    @needs_pytest_9
    def test_an_import_error_in_a_deselected_file_is_left_to_the_whole_suite(
        self,
    ) -> None:
        self.write("tests/test_off.py", "import l9_absent_module\n")
        args = [*SELECTED, *DESELECTED]
        self.assertEqual(2, self.pytest(*args, loaded=False).returncode)  # before
        self.assertEqual(0, self.pytest(*args).returncode)
        whole = self.pytest(*args, scoped=False)  # the nightly's run has no scope
        self.assertEqual(2, whole.returncode, whole.stdout + whole.stderr)
        self.assertIn("l9_absent_module", whole.stdout)

    def test_without_the_scope_every_named_file_is_imported_and_run(self) -> None:
        args = [*SELECTED, *DESELECTED]
        before = self.collected(*args, loaded=False, scoped=False)
        self.assertEqual(25, len(before))
        self.assertEqual(before, self.collected(*args, scoped=False))
        self.assertEqual(sorted(args), self.imported())

    # Exception (rules/95): Core's CI installs pytest without pytest-xdist
    # (requirements-repo-runtime.txt); ArgumentTests prove the worker's part there.
    # Removal trigger: pytest-xdist in that file.
    @needs_pytest_9
    @unittest.skipUnless(HAS_XDIST, "pytest-xdist is not installed in this interpreter")
    def test_under_xdist_the_workers_leave_the_file_out_too(self) -> None:
        args = [*SELECTED, *DESELECTED, "tests/sub"]
        before = self.collected(*args, loaded=False)
        result = self.pytest("-n", "2", *args)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(sorted(SELECTED), self.imported())
        lines = [json.loads(x) for x in self.sessions.read_text().splitlines()]
        [session] = [line for line in lines if line["role"] == "session"]
        self.assertEqual(sorted(before), session["items"])
        self.assertEqual(len(before), session["passed"])


if __name__ == "__main__":
    unittest.main()

"""Documentation is never generic code-quality scope (AGENTS.md §67).

Quantum-L9/.github ADR-0021: every repository excludes the root ``docs/`` tree
from linting, formatting, type checking, conflict-marker detection and test
discovery. Core realizes it in the stamped presets and in the central checks.

The witnesses are the defects that turned documentation into failing CI in
Cursor-Governance (merge-queue ejections of #1733, main red before #1807):
archived Python with invalid syntax, duplicate module names, test-shaped
examples, and prose dividers. Each case runs the real tool against the bytes
``stamp`` writes, and proves both halves: the witness under ``docs/`` passes,
and the same defect in executable source, or in a nested ``docs/`` package,
still fails.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from l9_repo.stamp import (  # noqa: E402
    DOCUMENTATION_EXCLUDE,
    PRE_COMMIT_PATH,
    PRESETS_DIR,
    render_file,
)

ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"

BAD_SYNTAX = "def broken(:\n"
BAD_TYPES = 'value: int = "text"\n'
UNUSED_IMPORT = "import os\n"
FAILING_TEST = "def test_example() -> None:\n    assert False\n"
PASSING_TEST = "def test_ok() -> None:\n    assert True\n"


def _resolve(name: str) -> list[str] | None:
    """The lock-pinned tool through the interpreter, else the one on PATH."""
    if importlib.util.find_spec(name) is not None:
        return [sys.executable, "-m", name]
    found = shutil.which(name)
    return None if found is None else [found]


def _tool(name: str) -> list[str]:
    argv = _resolve(name)
    if argv is None:
        raise AssertionError(
            f"{name} is not installed; install requirements-repo-runtime.txt"
        )
    return argv


# A real ruff, mypy and pytest must run for these cases to mean anything.
#
# Where they run: self-ci.yml's `Unit tests` and `Repository contract` jobs both
# install requirements-repo-runtime.txt (which pins all three) before the
# suite, so these cases execute on every Core pull request.
#
# Why the guard exists: Phase 4 release validation
# (.github/actions/validate-release/validate_release.py) runs this same suite
# on the runner's bare system python3, which carries none of them. That is the
# one real condition this skip covers, the same one
# tests/tools/test_check_toolchain_versions.py names; it is not a CI-wide
# exemption.
REQUIRES_REAL_TOOLCHAIN = unittest.skipUnless(
    all(_resolve(name) is not None for name in ("ruff", "mypy", "pytest")),
    "ruff/mypy/pytest are not installed in this interpreter (Phase 4 release "
    "validation's bare python3); self-ci.yml's Unit tests and Repository "
    "contract jobs install them and run these cases",
)


class _Workspace(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        for relative in ("ruff.toml", "mypy.ini", "pytest.ini", PRE_COMMIT_PATH):
            (self.root / relative).write_bytes(render_file(relative))

    def write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def run_tool(self, *argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(argv),
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )


@REQUIRES_REAL_TOOLCHAIN
class RuffPresetTests(_Workspace):
    def test_documentation_is_neither_linted_nor_formatted(self) -> None:
        self.write(
            {
                "docs/examples/bad_syntax.py": BAD_SYNTAX,
                "docs/archive/unused.py": UNUSED_IMPORT,
                "src/pkg/__init__.py": "",
            }
        )
        ruff = _tool("ruff")
        for argv in (
            [*ruff, "check", "."],
            [*ruff, "format", "--check", "."],
            # pre-commit passes each changed file explicitly
            [*ruff, "check", "docs/examples/bad_syntax.py", "docs/archive/unused.py"],
            [*ruff, "format", "--check", "docs/examples/bad_syntax.py"],
        ):
            with self.subTest(argv=argv[len(ruff) :]):
                result = self.run_tool(*argv)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_the_same_defects_in_code_still_fail(self) -> None:
        self.write(
            {
                "docs/examples/bad_syntax.py": BAD_SYNTAX,
                "src/app.py": UNUSED_IMPORT,
                "src/pkg/docs/helper.py": BAD_SYNTAX,
            }
        )
        result = self.run_tool(*_tool("ruff"), "check", ".")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        output = result.stdout + result.stderr
        self.assertIn("src/app.py", output)
        self.assertIn("src/pkg/docs/helper.py", output)
        self.assertNotIn("docs/examples", output)


@REQUIRES_REAL_TOOLCHAIN
class MypyPresetTests(_Workspace):
    def test_duplicate_documentation_modules_never_stop_type_checking(self) -> None:
        self.write(
            {
                "docs/archive/a/mod.py": BAD_TYPES,
                "docs/archive/b/mod.py": BAD_TYPES,
                "src/ok.py": "value: int = 1\n",
            }
        )
        result = self.run_tool(*_tool("mypy"), ".")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_type_errors_in_code_still_fail(self) -> None:
        self.write(
            {
                "docs/archive/a/mod.py": BAD_TYPES,
                "docs/archive/b/mod.py": BAD_TYPES,
                "src/bad.py": BAD_TYPES,
                "src/pkg/docs/helper.py": BAD_TYPES,
            }
        )
        result = self.run_tool(*_tool("mypy"), ".")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("src/bad.py", result.stdout)
        self.assertIn("helper.py", result.stdout)
        self.assertNotIn("Duplicate module", result.stdout)


@REQUIRES_REAL_TOOLCHAIN
class PytestPresetTests(_Workspace):
    def test_documentation_examples_are_never_collected(self) -> None:
        # No tests/ directory: testpaths matches nothing and pytest falls back
        # to the invocation directory, the discovery path that reaches docs/.
        self.write(
            {
                "docs/examples/test_example.py": FAILING_TEST,
                "src/test_unit.py": PASSING_TEST,
            }
        )
        result = self.run_tool(*_tool("pytest"), "-q", "-p", "no:cacheprovider")
        output = result.stdout + result.stderr
        self.assertEqual(0, result.returncode, output)
        self.assertIn("1 passed", output)

    def test_failing_tests_outside_documentation_still_fail(self) -> None:
        self.write(
            {
                "docs/examples/test_example.py": PASSING_TEST,
                "tests/docs/test_nested.py": FAILING_TEST,
            }
        )
        result = self.run_tool(*_tool("pytest"), "-q", "-p", "no:cacheprovider")
        output = result.stdout + result.stderr
        self.assertEqual(1, result.returncode, output)
        self.assertIn("tests/docs/test_nested.py", output)


class PreCommitExcludeTests(unittest.TestCase):
    """pre-commit ``re.search``-es the top-level ``exclude`` on every path."""

    def test_every_hook_skips_documentation_and_nothing_else(self) -> None:
        document = yaml.safe_load(render_file(PRE_COMMIT_PATH))
        self.assertEqual(DOCUMENTATION_EXCLUDE, document["exclude"])
        pattern = re.compile(document["exclude"])
        for path in ("docs/a.py", "docs/archive/x/mod.py"):
            self.assertIsNotNone(pattern.search(path), path)
        for path in ("src/docs/a.py", "tests/docs/test_x.py", "docsite/a.py", "a.py"):
            self.assertIsNone(pattern.search(path), path)


# One dogfood tree for DOCS-OUT (Quantum-L9/.github ADR-0021): a root docs/
# holding malformed YAML, a header-less YAML file and a Python syntax error.
# Every stamped code-quality surface must skip all of it, and the very same
# files outside docs/ must still fail.
MALFORMED_YAML = "---\nkey: [1,2\n"
HEADERLESS_YAML = "key: value\n"
DOGFOOD = {
    "malformed.yaml": MALFORMED_YAML,
    "headerless.yml": HEADERLESS_YAML,
    "bad_syntax.py": BAD_SYNTAX,
    "test_dogfood.py": FAILING_TEST,
}


@REQUIRES_REAL_TOOLCHAIN
class DocsDogfoodTests(_Workspace):
    def _tree(self, prefix: str) -> list[str]:
        files = {f"{prefix}/{name}": text for name, text in DOGFOOD.items()}
        self.write(files)
        return sorted(files)

    def test_every_stamped_surface_skips_the_documentation_tree(self) -> None:
        paths = self._tree("docs/dogfood")
        self.write({"src/ok.py": "value: int = 1\n", "tests/test_ok.py": PASSING_TEST})
        ruff, mypy, pytest = _tool("ruff"), _tool("mypy"), _tool("pytest")
        python = [p for p in paths if p.endswith(".py")]
        for argv in (
            [*ruff, "check", "."],
            [*ruff, "format", "--check", "."],
            [*ruff, "check", *python],
            [*mypy, "."],
            [*pytest, "-q", "-p", "no:cacheprovider", "."],
        ):
            with self.subTest(argv=argv):
                result = self.run_tool(*argv)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        exclude = re.compile(yaml.safe_load(render_file(PRE_COMMIT_PATH))["exclude"])
        for path in paths:
            self.assertIsNotNone(exclude.search(path), path)

    def test_the_same_files_outside_documentation_still_fail(self) -> None:
        paths = self._tree("src/dogfood")
        ruff, mypy, pytest = _tool("ruff"), _tool("mypy"), _tool("pytest")
        for argv in (
            [*ruff, "check", "."],
            [*mypy, "."],
            [*pytest, "-q", "-p", "no:cacheprovider", "."],
        ):
            with self.subTest(argv=argv):
                result = self.run_tool(*argv)
                self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertIn("src/dogfood", result.stdout + result.stderr)
        exclude = re.compile(yaml.safe_load(render_file(PRE_COMMIT_PATH))["exclude"])
        for path in paths:
            self.assertIsNone(exclude.search(path), path)


class YamllintReferencePresetTests(unittest.TestCase):
    """The yamllint preset is a reference a repository may adopt. Core neither
    locks nor runs yamllint (AGENTS.md section 26), so these tests hold what
    the file says and what it would ignore; they do not run yamllint.
    """

    PRESET = ROOT / "presets" / "yaml" / ".yamllint.yml"

    def setUp(self) -> None:
        self.text = self.PRESET.read_text(encoding="utf-8")
        self.config = yaml.safe_load(self.text)

    def test_it_claims_no_core_ownership(self) -> None:
        header = self.text.split("extends:", 1)[0]
        self.assertNotIn("Core-owned", header)
        self.assertNotIn("Do not edit", header)
        self.assertIn("Core does not lock or run yamllint", header)
        ownership = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertRegex(
            ownership, r"\| actionlint, markdownlint, yamllint \| not locked \|"
        )

    def test_nothing_stamps_or_runs_it(self) -> None:
        for path in (ROOT / ".github" / "workflows").glob("*.yml"):
            self.assertNotIn("yamllint", path.read_text(encoding="utf-8"), path.name)
        for path in (ROOT / "tools" / "l9_repo").rglob("*.py"):
            self.assertNotIn(".yamllint", path.read_text(encoding="utf-8"), path.name)

    def test_only_the_root_documentation_tree_is_ignored(self) -> None:
        ignored = self.config["ignore"].split()
        self.assertIn(
            "/docs/", ignored, "root-anchored: a nested docs/ is still linted"
        )
        self.assertNotIn("docs/", ignored)
        self.assertEqual("default", self.config["extends"])
        self.assertEqual("enable", self.config["rules"]["key-duplicates"])


class EverySurfaceCarriesTheExclusionTests(unittest.TestCase):
    """Drift guard: no generic code-quality surface Core owns drops it."""

    def test_the_stamped_presets(self) -> None:
        ruff = (PRESETS_DIR / "python-tooling" / "ruff.toml").read_text("utf-8")
        self.assertIn('extend-exclude = ["docs/**"]', ruff)
        self.assertIn("force-exclude = true", ruff)
        mypy = (PRESETS_DIR / "python-tooling" / "mypy.ini").read_text("utf-8")
        self.assertIn("exclude = ^docs/", mypy)
        pytest_ini = (PRESETS_DIR / "python-tooling" / "pytest.ini").read_text("utf-8")
        self.assertIn("addopts = --ignore=docs", pytest_ini)
        biome = json.loads(
            (PRESETS_DIR / "typescript" / "biome.json").read_text("utf-8")
        )
        self.assertIn("!docs/**", biome["files"]["includes"])
        ignore = (PRESETS_DIR / "typescript" / ".biomeignore").read_text("utf-8")
        self.assertIn("docs/", ignore.splitlines())

    def test_the_central_checks(self) -> None:
        jobs = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))["jobs"]
        [scope] = [s for s in jobs["scanners"]["steps"] if s.get("id") == "biome_scope"]
        self.assertIn("':(exclude)docs/**'", scope["run"])
        self.assertIn("grep -zvx 'docs'", scope["run"])
        runner = RUNNER.read_text(encoding="utf-8")
        self.assertIn('_DOCUMENTATION = "docs"', runner)
        self.assertIn("if _is_documentation(relative):", runner)


if __name__ == "__main__":
    unittest.main()

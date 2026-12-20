"""PR-TEST-SCOPE: which of a consumer's pytest files a change can affect.

Every case builds a real git repository: a base commit, then the change, and
asks ``tools/pr_test_scope.py`` for the decision between the two.
"""

from __future__ import annotations

import importlib.util
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "pr_test_scope.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("l9_pr_test_scope", TOOL)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scope = _load_tool()


def _pytest_version() -> tuple[int, ...]:
    try:
        import pytest  # noqa: PLC0415
    except ImportError:
        return ()
    return tuple(int(part) for part in pytest.__version__.split(".")[:2])


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


# A small consumer: a package, its tests, a conftest, data a test reads.
BASE_FILES = {
    "pkg/__init__.py": "",
    "pkg/core.py": "def value():\n    return 1\n",
    "pkg/helper.py": "from pkg.core import value\n\ndef double():\n"
    "    return value() * 2\n",
    "pkg/other.py": "def other():\n    return 3\n",
    "pkg/sub/__init__.py": "",
    "pkg/sub/leaf.py": "from ..core import value\n\ndef leaf():\n    return value()\n",
    "tests/__init__.py": "",
    "tests/test_helper.py": "from pkg.helper import double\n\n"
    "def test_double():\n    assert double() == 2\n",
    "tests/test_other.py": "from pkg.other import other\n\n"
    "def test_other():\n    assert other() == 3\n",
    "tests/test_leaf.py": "from pkg.sub import leaf\n\n"
    "def test_leaf():\n    assert leaf.leaf() == 1\n",
    "tests/test_data.py": "from pathlib import Path\n\n"
    "DATA = Path(__file__).parent / 'data' / 'table.yaml'\n\n"
    "def test_data():\n    assert DATA.read_text()\n",
    "tests/data/table.yaml": "a: 1\n",
    "integration/conftest.py": "from pkg.other import other\n",
    "integration/test_flow.py": "def test_flow():\n    assert True\n",
    "config/unread.yaml": "b: 2\n",
    "docs/guide.md": "# Guide\n",
    "Makefile": "test:\n\tpython -m pytest tests --cov=pkg\n",
}


class ScopeRepository:
    def __init__(self, root: Path) -> None:
        self.root = root
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "test@example.invalid")
        git(root, "config", "user.name", "test")
        self.write(BASE_FILES)
        self.base = self.commit("base")

    def write(self, files: dict[str, str | None]) -> None:
        for relative, text in files.items():
            path = self.root / relative
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "--allow-empty", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def change(self, files: dict[str, str | None]) -> dict[str, object]:
        self.write(files)
        head = self.commit("change")
        return scope.run(self.root, self.base, head, self.root.parent / "out")


class ScopeDecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "consumer"
        self.root.mkdir()
        self.repo = ScopeRepository(self.root)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_changed_module_selects_its_transitive_importers_only(self) -> None:
        decision = self.repo.change({"pkg/core.py": "def value():\n    return 1\n\n"})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(
            ["tests/test_helper.py", "tests/test_leaf.py"], decision["selected"]
        )
        self.assertIn("tests/test_other.py", decision["ignored"])
        self.assertIn("integration/test_flow.py", decision["ignored"])
        self.assertEqual(5, decision["total"])

    def test_relative_import_reaches_the_changed_module(self) -> None:
        decision = self.repo.change(
            {
                "pkg/sub/leaf.py": "from ..core import value\n\n"
                "def leaf():\n    return value() + 0\n"
            }
        )
        self.assertEqual(["tests/test_leaf.py"], decision["selected"])

    def test_a_changed_test_file_selects_itself(self) -> None:
        decision = self.repo.change(
            {"tests/test_other.py": BASE_FILES["tests/test_other.py"] + "\n"}
        )
        self.assertEqual(["tests/test_other.py"], decision["selected"])

    def test_conftest_importing_a_changed_module_selects_its_directory(self) -> None:
        decision = self.repo.change({"pkg/other.py": "def other():\n    return 3\n\n"})
        self.assertEqual(
            ["integration/test_flow.py", "tests/test_other.py"], decision["selected"]
        )

    def test_conftest_change_runs_the_full_suite(self) -> None:
        decision = self.repo.change({"integration/conftest.py": "import os\n"})
        self.assertEqual("full", decision["mode"])
        self.assertIn("conftest.py", decision["reason"])

    def test_lock_and_make_changes_run_the_full_suite(self) -> None:
        for path in ("uv.lock", "requirements-dev.txt", "ops/make/test.mk", "Repo.mk"):
            with self.subTest(path=path):
                decision = self.repo.change({path: f"# {path}\n"})
                self.assertEqual("full", decision["mode"])
                self.assertIn(path, decision["reason"])

    def test_yaml_named_by_a_test_selects_that_test(self) -> None:
        decision = self.repo.change({"tests/data/table.yaml": "a: 2\n"})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_data.py"], decision["selected"])

    def test_yaml_no_test_names_runs_the_full_suite(self) -> None:
        decision = self.repo.change({"config/unread.yaml": "b: 3\n"})
        self.assertEqual("full", decision["mode"])
        self.assertIn("config/unread.yaml", decision["reason"])

    def test_governed_non_code_files_no_test_names_run_the_full_suite(self) -> None:
        # CI-SCOPE-TIMEOUT: the Cursor-Governance #2002 shape. Two skill
        # manifests and a lane doc outside docs/, none named by a test. The
        # selection stays the full suite (never fewer tests); the analyze job's
        # limit is what must fit it (AnalyzeTimeoutTests below).
        decision = self.repo.change(
            {
                "skills/l9-coding-agent/MANIFEST.md": "# Manifest\n",
                "skills/l9-coding-agent/MANIFEST.yaml": "name: l9-coding-agent\n",
                "governance/lanes/CODING-AGENT.md": "# Lane\n",
            }
        )
        self.assertEqual("full", decision["mode"], decision["reason"])
        self.assertIn("no test names the changed file", decision["reason"])

    def test_docs_only_change_affects_no_test(self) -> None:
        decision = self.repo.change({"docs/guide.md": "# Guide\n\nMore.\n"})
        self.assertEqual("none", decision["mode"], decision["reason"])
        self.assertEqual([], decision["selected"])
        self.assertEqual("", decision["argsfile"])

    def test_a_changed_module_no_test_reaches_runs_the_full_suite(self) -> None:
        # P0 C.1 G3 (known bad): this change used to select no test, and
        # `none` is authoritative, so a behaviour change went untested on the
        # pull request and in the merge queue alike. It now escalates.
        decision = self.repo.change({"pkg/lonely.py": "X = 1\n"})
        self.assertEqual("full", decision["mode"], decision["reason"])
        self.assertIn(
            "no test reaches the changed Python file pkg/lonely.py", decision["reason"]
        )

    def test_an_untested_module_beside_documentation_runs_the_full_suite(self) -> None:
        decision = self.repo.change(
            {"docs/guide.md": "# Guide\n\nMore.\n", "pkg/lonely.py": "X = 1\n"}
        )
        self.assertEqual("full", decision["mode"], decision["reason"])

    def test_deleting_a_module_nothing_imports_selects_no_test(self) -> None:
        # Known good: a deleted file carries no behaviour at the head.
        self.repo.write({"pkg/lonely.py": "X = 1\n"})
        self.repo.base = self.repo.commit("lonely module")
        decision = self.repo.change({"pkg/lonely.py": None})
        self.assertEqual("none", decision["mode"], decision["reason"])

    def test_core_declares_no_python_file_test_irrelevant(self) -> None:
        # Each addition to this list is its own reviewed pull request.
        self.assertEqual((), scope.NON_TEST_RELEVANT)

    def test_a_declared_not_test_relevant_module_keeps_an_empty_selection(
        self,
    ) -> None:
        with unittest.mock.patch.object(scope, "NON_TEST_RELEVANT", ("pkg/lonely.py",)):
            decision = self.repo.change({"pkg/lonely.py": "X = 1\n"})
        self.assertEqual("none", decision["mode"], decision["reason"])

    def test_deleted_module_selects_the_tests_that_still_import_it(self) -> None:
        decision = self.repo.change({"pkg/other.py": None})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertIn("tests/test_other.py", decision["selected"])

    def test_unparseable_changed_module_runs_the_full_suite(self) -> None:
        decision = self.repo.change({"pkg/core.py": "def value(:\n"})
        self.assertEqual("full", decision["mode"])
        self.assertIn("cannot parse", decision["reason"])

    def test_unknown_base_runs_the_full_suite(self) -> None:
        head = git(self.root, "rev-parse", "HEAD")
        decision = scope.run(self.root, "0" * 40, head, self.root.parent / "out")
        self.assertEqual("full", decision["mode"])
        self.assertIn("not in this clone", decision["reason"])

    def test_an_option_shaped_revision_is_refused_before_git_sees_it(self) -> None:
        head = git(self.root, "rev-parse", "HEAD")
        for revision in ("--output=/tmp/x", "-c", "main", head[:12]):
            decision = scope.run(self.root, revision, head, self.root.parent / "out")
            self.assertEqual("full", decision["mode"], revision)
            self.assertIn("not a full commit id or HEAD", decision["reason"])
        decision = scope.run(
            self.root, head, "--upload-pack=x", self.root.parent / "out"
        )
        self.assertEqual("full", decision["mode"])
        self.assertIn("not a full commit id or HEAD", decision["reason"])

    def test_too_many_changed_paths_run_the_full_suite(self) -> None:
        files = {f"data/item_{n}.txt": "x\n" for n in range(scope.MAX_CHANGED + 1)}
        decision = self.repo.change(files)
        self.assertEqual("full", decision["mode"])
        self.assertIn("more than", decision["reason"])

    def test_argsfile_deselects_every_unselected_test_and_disables_coverage(
        self,
    ) -> None:
        decision = self.repo.change({"pkg/other.py": "def other():\n    return 3\n\n"})
        lines = Path(str(decision["argsfile"])).read_text(encoding="utf-8").splitlines()
        self.assertTrue(decision["no_cov"])
        self.assertEqual("--no-cov", lines[-1])
        for path in decision["ignored"]:
            self.assertIn(f"--deselect={path}", lines)
            self.assertIn(f"--ignore={(self.root.resolve() / path).as_posix()}", lines)
        # The selection is positional and absolute, before every option, and
        # no option names a selected file.
        selected = [
            (self.root.resolve() / path).as_posix() for path in decision["selected"]
        ]
        self.assertTrue(selected)
        self.assertEqual(selected, lines[: len(selected)])
        for path in decision["selected"]:
            self.assertFalse(
                any(path in line for line in lines if line.startswith("-"))
            )

    def test_no_cov_only_when_the_repository_uses_pytest_cov(self) -> None:
        self.repo.write({"Makefile": "test:\n\tpython -m pytest tests\n"})
        self.repo.base = self.repo.commit("no coverage")
        decision = self.repo.change({"pkg/other.py": "def other():\n    return 3\n\n"})
        self.assertFalse(decision["no_cov"])
        lines = Path(str(decision["argsfile"])).read_text(encoding="utf-8").splitlines()
        self.assertNotIn("--no-cov", lines)

    def test_an_internal_error_is_the_full_suite(self) -> None:
        original = scope.decide
        scope.decide = lambda *_: 1 / 0
        try:
            decision = scope.run(self.root, self.repo.base, "HEAD", self.root)
        finally:
            scope.decide = original
        self.assertEqual("full", decision["mode"])
        self.assertIn("ZeroDivisionError", decision["reason"])

    def test_cli_prints_one_json_decision_under_isolated_python(self) -> None:
        self.repo.write({"pkg/core.py": "def value():\n    return 1\n\n"})
        head = self.repo.commit("change")
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                str(TOOL),
                "--workspace",
                str(self.root),
                "--base",
                self.repo.base,
                "--head",
                head,
                "--output-dir",
                str(self.root.parent / "cli"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        decision = json.loads(completed.stdout)
        self.assertEqual("scoped", decision["mode"])
        self.assertTrue(Path(decision["argsfile"]).is_file())


# pytest is not part of Core's own unittest environment (requirements-ci.txt);
# the end-to-end case needs a pytest that reads @argsfile (>= 8.2). Where it
# is absent the decision tests above still cover the argsfile's content.
@unittest.skipUnless(
    _pytest_version() >= (8, 2), "needs pytest >= 8.2 (@argsfile) on this runner"
)
class DocsDataShadowTests(unittest.TestCase):
    """CI-SELECTIVE-REUSE L1: documentation data no test names.

    The decision is still the whole suite. ``docs_data`` records what the scope
    would have been, and names what may read the file when something can.
    """

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "consumer"
        self.root.mkdir()
        self.repo = ScopeRepository(self.root)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def _full(self, files: dict[str, str | None]) -> dict[str, object]:
        decision = self.repo.change(files)
        self.assertEqual("full", decision["mode"], decision["reason"])
        self.assertIn("no test names the changed file", decision["reason"])
        return decision

    def test_unread_docs_data_stays_full_and_would_be_none(self) -> None:
        decision = self._full(
            {
                "docs/campaigns/brief/index.json": "{}\n",
                "docs/campaigns/brief/pack.zip": "PK\n",
            }
        )
        record = decision["docs_data"]
        self.assertEqual(
            ["docs/campaigns/brief/index.json", "docs/campaigns/brief/pack.zip"],
            record["paths"],
        )
        self.assertEqual({}, record["readers"])
        self.assertEqual("none", record["would"])
        self.assertEqual(0, record["would_select"])

    def test_docs_data_beside_code_would_be_the_code_scope(self) -> None:
        decision = self._full(
            {
                "docs/notes/table.csv": "a,b\n",
                "pkg/other.py": "def other():\n    return 3\n\n",
            }
        )
        record = decision["docs_data"]
        self.assertEqual("scoped", record["would"])
        # test_other imports it; the integration conftest does too.
        self.assertEqual(2, record["would_select"])

    def test_docs_data_beside_untested_code_would_be_full(self) -> None:
        decision = self._full(
            {"docs/notes/table.csv": "a,b\n", "pkg/lonely.py": "X = 1\n"}
        )
        self.assertEqual("full", decision["docs_data"]["would"])

    def test_a_reader_module_selects_the_tests_that_reach_it(self) -> None:
        self.repo.write(
            {
                "pkg/index.py": "ROOT = 'docs/campaigns'\n",
                "tests/test_index.py": "from pkg.index import ROOT\n\n"
                "def test_root():\n    assert ROOT\n",
            }
        )
        self.repo.base = self.repo.commit("reader")
        decision = self._full({"docs/campaigns/brief/index.json": "{}\n"})
        record = decision["docs_data"]
        self.assertEqual(
            {"docs/campaigns/brief/index.json": ["pkg/index.py"]}, record["readers"]
        )
        self.assertEqual({}, record["runners"])
        self.assertEqual([], record["unreached"])
        self.assertEqual("scoped", record["would"])
        self.assertEqual(1, record["would_select"])

    def test_a_test_naming_the_directory_is_selected(self) -> None:
        self.repo.write(
            {
                "tests/test_campaigns.py": "from pathlib import Path\n\n"
                "def test_all():\n"
                "    assert list(Path('docs/campaigns').rglob('*.json')) is not None\n"
            }
        )
        self.repo.base = self.repo.commit("reader")
        record = self._full({"docs/campaigns/brief/index.json": "{}\n"})["docs_data"]
        self.assertEqual("scoped", record["would"])
        self.assertEqual(1, record["would_select"])

    def test_a_reader_no_test_reaches_would_be_full(self) -> None:
        self.repo.write({"tools/index.py": "ROOT = 'docs/campaigns'\n"})
        self.repo.base = self.repo.commit("reader")
        record = self._full({"docs/campaigns/brief/index.json": "{}\n"})["docs_data"]
        self.assertEqual("full", record["would"])
        self.assertEqual(["docs/campaigns/brief/index.json"], record["unreached"])

    def test_a_glob_over_docs_is_a_reader(self) -> None:
        sources = (
            "PATTERN = 'docs/**/*.json'\n",
            "from pathlib import Path\nFILES = Path('docs').rglob('*.json')\n",
        )
        for index, source in enumerate(sources):
            with self.subTest(source=source):
                self.repo.write({"tools/walk.py": source})
                self.repo.base = self.repo.commit("reader")
                record = self._full(
                    {"docs/campaigns/brief/index.json": f'{{"n": {index}}}\n'}
                )["docs_data"]
                self.assertEqual(
                    ["tools/walk.py"],
                    record["readers"]["docs/campaigns/brief/index.json"],
                )
                self.assertEqual("full", record["would"])

    def test_a_literal_naming_another_file_there_is_not_a_reader(self) -> None:
        self.repo.write({"tools/one.py": "P = 'docs/campaigns/brief/other.json'\n"})
        self.repo.base = self.repo.commit("neighbour")
        record = self._full({"docs/campaigns/brief/index.json": "{}\n"})["docs_data"]
        self.assertEqual({}, record["readers"])
        self.assertEqual("none", record["would"])

    def test_a_runner_file_reference_keeps_the_whole_suite(self) -> None:
        for runner in ("ops/check.sh", ".github/workflows/docs.yml", "ops/make/x.mk"):
            with self.subTest(runner=runner):
                self.repo.write({runner: "biome check docs/campaigns/brief\n"})
                self.repo.base = self.repo.commit("runner")
                record = self._full(
                    {"docs/campaigns/brief/index.json": f'"{runner}"\n'}
                )["docs_data"]
                self.assertIn(
                    runner, record["runners"]["docs/campaigns/brief/index.json"]
                )
                self.assertEqual("full", record["would"])

    def test_records_and_prose_that_mention_the_path_are_not_readers(self) -> None:
        self.repo.write(
            {
                "docs/campaigns/README.md": "See docs/campaigns/brief/index.json\n",
                "NOTES.md": "docs/campaigns/brief is where it lives\n",
                "evidence/run.json": '{"dir": "docs/campaigns/brief"}\n',
            }
        )
        self.repo.base = self.repo.commit("mentions")
        record = self._full({"docs/campaigns/brief/index.json": "{}\n"})["docs_data"]
        self.assertEqual({}, record["readers"])
        self.assertEqual({}, record["runners"])
        self.assertEqual("none", record["would"])

    def test_the_reference_globs_are_core_s(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "l9_pr_class_for_scope", ROOT / "tools" / "pr_class.py"
        )
        assert spec is not None
        assert spec.loader is not None
        pr_class = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = pr_class
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(pr_class)
        self.assertEqual(pr_class.REFERENCE_GLOBS, scope.REFERENCE_GLOBS)

    def test_an_unnamed_file_outside_docs_has_no_record(self) -> None:
        decision = self._full(
            {"docs/notes/table.csv": "a,b\n", "config/unread.yaml": "b: 3\n"}
        )
        self.assertIsNone(decision["docs_data"])
        self.assertIn("config/unread.yaml", decision["reason"])

    def test_python_and_test_directories_under_docs_are_not_candidates(self) -> None:
        self.assertFalse(scope.is_docs_data_candidate("docs/tools/run.py"))
        self.assertFalse(scope.is_docs_data_candidate("docs/tests/data/a.json"))
        self.assertFalse(scope.is_docs_data_candidate("docs"))
        self.assertFalse(scope.is_docs_data_candidate("config/a.json"))
        self.assertTrue(scope.is_docs_data_candidate("docs/a.json"))

    def test_too_many_unnamed_files_are_not_judged(self) -> None:
        files = {
            f"docs/bulk/item-{index}.json": "{}\n"
            for index in range(scope.DOCS_DATA_MAX_PATHS + 1)
        }
        decision = self._full(files)
        self.assertEqual("full", decision["docs_data"]["would"])
        self.assertIn("more than", decision["docs_data"]["reason"])

    def test_a_scoped_or_none_decision_has_no_record(self) -> None:
        decision = self.repo.change({"docs/guide.md": "# Guide\n\nMore.\n"})
        self.assertEqual("none", decision["mode"])
        self.assertIsNone(decision["docs_data"])


class ScopedPytestEndToEndTests(unittest.TestCase):
    """The argsfile, through PYTEST_ADDOPTS, scopes a real pytest run."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "consumer"
        self.root.mkdir()
        self.repo = ScopeRepository(self.root)
        self.repo.write({"Makefile": "test:\n\tpython -m pytest tests\n"})
        self.repo.base = self.repo.commit("no coverage")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def pytest(self, argsfile: str, *paths: str) -> subprocess.CompletedProcess[str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("PYTEST_")
        }
        env["PYTEST_ADDOPTS"] = f"@{argsfile}"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "-o",
                "addopts=",
                *paths,
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    def test_explicitly_listed_unselected_files_are_deselected(self) -> None:
        decision = self.repo.change({"pkg/core.py": "def value():\n    return 1\n\n"})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        # The Makefile style that defeats --ignore: every file named on the
        # command line.
        result = self.pytest(
            str(decision["argsfile"]),
            "tests/test_helper.py",
            "tests/test_other.py",
            "tests/test_leaf.py",
            "tests/test_data.py",
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("2 passed", result.stdout)
        self.assertIn("2 deselected", result.stdout)

    def test_directory_collection_skips_unselected_files(self) -> None:
        decision = self.repo.change({"pkg/core.py": "def value():\n    return 1\n\n"})
        result = self.pytest(str(decision["argsfile"]), "tests", "integration")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("2 passed", result.stdout)
        self.assertNotIn("failed", result.stdout)

    def test_the_selection_is_added_to_a_call_that_names_none_of_it(
        self,
    ) -> None:
        # CCVC L3: the consumer's command line names only an unselected file
        # (its catalog); pytest unions the argsfile's positional selection
        # with it, so the selected files run and the named one is deselected.
        decision = self.repo.change({"pkg/core.py": "def value():\n    return 1\n\n"})
        result = self.pytest(str(decision["argsfile"]), "tests/test_other.py")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"\b2 passed, 1 deselected in [0-9.]+s")

    def test_a_selected_failing_test_outside_the_named_paths_fails_the_run(
        self,
    ) -> None:
        # The F-001 shape: the defect is seen only by a selected test the
        # consumer's command line does not name.
        decision = self.repo.change({"pkg/core.py": "def value():\n    return 2\n"})
        self.assertIn("tests/test_leaf.py", decision["selected"])
        result = self.pytest(str(decision["argsfile"]), "tests/test_other.py")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("FAILED tests/test_leaf.py::test_leaf", result.stdout)
        self.assertIn("FAILED tests/test_helper.py::test_double", result.stdout)

    def test_a_selected_file_the_command_line_also_names_runs_once(self) -> None:
        decision = self.repo.change({"pkg/core.py": "def value():\n    return 1\n\n"})
        result = self.pytest(
            str(decision["argsfile"]), "tests/test_helper.py", "tests/test_leaf.py"
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"\b2 passed in [0-9.]+s")


# CCVC F-006: test-shaped files outside the consumer's pytest discovery scope.
# Each one imports the changed module, so the import graph alone selects it.
EXCLUDED_BY_CONFIG = {
    "docs/examples/test_doc_example.py": "from pkg.core import value\n\n"
    "def test_doc():\n    assert value() == 1\n",
    "pkg/_archived/test_old.py": "from pkg.core import value\n\n"
    "def test_old():\n    assert value() == 1\n",
    "tools/self_test.py": "from pkg.core import value\n\n"
    "def test_self():\n    assert value() == 1\n",
    "legacy/test_legacy.py": "from pkg.core import value\n\n"
    "def test_legacy():\n    assert value() == 1\n",
}
CORE_CHANGE: dict[str, str | None] = {"pkg/core.py": "def value():\n    return 1\n\n"}


class ExecutableScopeTests(unittest.TestCase):
    """Only tests the consumer's own pytest configuration collects are
    candidates (CCVC F-006): ``norecursedirs``, ``addopts`` ``--ignore`` and
    ``--ignore-glob``, and ``python_files``, read from the consumer's
    configuration at the head revision."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "consumer"
        self.root.mkdir()
        self.repo = ScopeRepository(self.root)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def configure(self, files: dict[str, str | None]) -> None:
        self.repo.write({**EXCLUDED_BY_CONFIG, **files})
        self.repo.base = self.repo.commit("configure pytest")

    def excluded(self, decision: dict[str, object]) -> dict[str, str]:
        rows = decision["excluded"]
        assert isinstance(rows, list)
        return {row["path"]: row["reason"] for row in rows}

    def candidates(self, decision: dict[str, object]) -> set[str]:
        selected, ignored = decision["selected"], decision["ignored"]
        assert isinstance(selected, list)
        assert isinstance(ignored, list)
        return set(selected) | set(ignored)

    def test_configured_exclusions_are_never_candidates(self) -> None:
        self.configure(
            {
                "pyproject.toml": "[tool.pytest.ini_options]\n"
                'norecursedirs = ["docs", "_archived", ".git"]\n'
                'addopts = "-q --ignore=tools/self_test.py '
                '--ignore-glob=legacy/*"\n'
            }
        )
        decision = self.repo.change(CORE_CHANGE)
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(
            ["tests/test_helper.py", "tests/test_leaf.py"], decision["selected"]
        )
        self.assertEqual(
            {
                "docs/examples/test_doc_example.py": "norecursedirs docs (docs)",
                "pkg/_archived/test_old.py": "norecursedirs _archived (pkg/_archived)",
                "tools/self_test.py": "--ignore=tools/self_test.py",
                "legacy/test_legacy.py": "--ignore-glob=legacy/*",
            },
            self.excluded(decision),
        )
        self.assertFalse(self.candidates(decision) & set(EXCLUDED_BY_CONFIG))
        # The five executable test files of BASE_FILES, nothing else.
        self.assertEqual(5, decision["total"])
        argsfile = Path(str(decision["argsfile"])).read_text(encoding="utf-8")
        for path in EXCLUDED_BY_CONFIG:
            self.assertNotIn(path, argsfile)
        discovery = decision["discovery"]
        assert isinstance(discovery, dict)
        self.assertEqual("pyproject.toml", discovery["config"])

    def test_without_configuration_pytest_default_norecursedirs_apply(self) -> None:
        self.configure(
            {
                "build/test_built.py": "from pkg.core import value\n\n"
                "def test_built():\n    assert value()\n",
                ".hidden/test_hidden.py": "from pkg.core import value\n\n"
                "def test_hidden():\n    assert value()\n",
            }
        )
        decision = self.repo.change(CORE_CHANGE)
        excluded = self.excluded(decision)
        self.assertEqual(
            {
                "build/test_built.py": "norecursedirs build (build)",
                ".hidden/test_hidden.py": "norecursedirs .* (.hidden)",
            },
            excluded,
        )
        # No configuration excludes these, so they stay candidates and the
        # import graph selects them.
        for path in EXCLUDED_BY_CONFIG:
            self.assertIn(path, decision["selected"])
        discovery = decision["discovery"]
        assert isinstance(discovery, dict)
        self.assertIsNone(discovery["config"])

    def test_testpaths_does_not_narrow_the_candidates(self) -> None:
        # testpaths bounds only an invocation that names no path; the
        # consumer's test target names its own and can run integration/.
        self.configure(
            {"pytest.ini": "[pytest]\ntestpaths = tests\nnorecursedirs = docs\n"}
        )
        decision = self.repo.change(
            {"integration/test_flow.py": "def test_flow():\n    assert 1\n"}
        )
        self.assertEqual(["integration/test_flow.py"], decision["selected"])

    def test_python_files_replaces_the_default_patterns(self) -> None:
        self.configure(
            {
                "setup.cfg": "[tool:pytest]\npython_files = check_*.py\n",
                "tests/check_core.py": "from pkg.core import value\n\n"
                "def test_check():\n    assert value() == 1\n",
            }
        )
        decision = self.repo.change(CORE_CHANGE)
        self.assertEqual(["tests/check_core.py"], decision["selected"])
        self.assertEqual(
            "python_files", self.excluded(decision)["tests/test_helper.py"]
        )

    def test_unreadable_configuration_runs_the_full_suite(self) -> None:
        self.configure({"pyproject.toml": "[tool.pytest.ini_options\nbroken =\n"})
        decision = self.repo.change(CORE_CHANGE)
        self.assertEqual("full", decision["mode"])
        self.assertIn("pytest configuration is unreadable", str(decision["reason"]))


#: Cursor-Governance's shape (CG #2136, run 49613242805): the root conftest
#: evicts Program Execution with a literal ``collect_ignore``, and a test there
#: imports a package (``autonomy``) that shadows another under root collection.
#: Core selected it anyway, and pytest reported "1 selected test(s) not
#: collected" after an ImportError. pytest joins each entry to the conftest's
#: directory and skips that exact path (a directory is not recursed into), as
#: for ``--ignore``; ``collect_ignore_glob`` is fnmatched like
#: ``--ignore-glob`` (_pytest/main.py pytest_ignore_collect).
EVICTED = "environment/program-execution/peer_execution/autonomy/tests/test_cli.py"
CG_CONFTEST = (
    "import pathlib\n\n"
    "collect_ignore = [\n"
    '    "environment/program-execution/peer_execution",\n'
    "    # comment lines inside the literal are fine\n"
    '    "environment/program-execution",\n'
    '    "skills/l9-plan/scripts/self_test.py",\n'
    "]\n"
)
CG_SHAPE = {
    EVICTED: "from pkg.core import value\n\n"
    "CAMPAIGN = 'campaign.json'\n\n"
    "def test_cli():\n    assert value() == 1\n",
    "skills/l9-plan/scripts/self_test.py": "from pkg.core import value\n\n"
    "def test_self():\n    assert value() == 1\n",
}


class CollectIgnoreTests(unittest.TestCase):
    """The root ``conftest.py``'s literal ``collect_ignore`` and
    ``collect_ignore_glob`` exclude candidates as pytest does (CICV MC-A232)."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "consumer"
        self.root.mkdir()
        self.repo = ScopeRepository(self.root)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def configure(self, conftest: str, files: dict[str, str | None]) -> None:
        self.repo.write({"conftest.py": conftest, **files})
        self.repo.base = self.repo.commit("configure collection")

    def decide(self) -> dict[str, object]:
        return self.repo.change(CORE_CHANGE)

    def excluded(self, decision: dict[str, object]) -> dict[str, str]:
        rows = decision["excluded"]
        assert isinstance(rows, list)
        return {row["path"]: row["reason"] for row in rows}

    def test_the_cursor_governance_eviction_is_honoured(self) -> None:
        self.configure(CG_CONFTEST, CG_SHAPE)
        decision = self.decide()
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertNotIn(EVICTED, decision["selected"])
        self.assertNotIn(EVICTED, decision["ignored"])
        self.assertEqual(
            {
                EVICTED: "collect_ignore environment/program-execution/"
                "peer_execution (conftest.py)",
                "skills/l9-plan/scripts/self_test.py": "collect_ignore "
                "skills/l9-plan/scripts/self_test.py (conftest.py)",
            },
            self.excluded(decision),
        )
        argsfile = Path(str(decision["argsfile"])).read_text(encoding="utf-8")
        self.assertNotIn(EVICTED, argsfile)
        discovery = decision["discovery"]
        assert isinstance(discovery, dict)
        self.assertEqual(
            [
                "environment/program-execution/peer_execution",
                "environment/program-execution",
                "skills/l9-plan/scripts/self_test.py",
            ],
            discovery["collect_ignore"],
        )

    def test_collect_ignore_glob_is_honoured(self) -> None:
        self.configure(
            'collect_ignore_glob = ["legacy/*"]\n',
            {
                "legacy/test_legacy.py": "from pkg.core import value\n\n"
                "def test_legacy():\n    assert value() == 1\n"
            },
        )
        decision = self.decide()
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(
            {"legacy/test_legacy.py": "collect_ignore_glob legacy/* (conftest.py)"},
            self.excluded(decision),
        )

    def test_an_annotated_tuple_is_a_literal(self) -> None:
        self.configure(
            'collect_ignore: tuple[str, ...] = ("environment/program-execution",)\n',
            CG_SHAPE,
        )
        decision = self.decide()
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertNotIn(EVICTED, decision["selected"])

    def test_a_non_literal_list_runs_the_full_suite(self) -> None:
        for name, conftest in {
            "append": CG_CONFTEST + 'collect_ignore.append("tests")\n',
            "augmented": CG_CONFTEST + 'collect_ignore += ["tests"]\n',
            "comprehension": 'collect_ignore = [p for p in ("a", "b")]\n',
            "rebound": CG_CONFTEST + 'collect_ignore = ["tests"]\n',
            "call": "collect_ignore = list(('a',))\n",
            "not strings": "collect_ignore = [1]\n",
            "in a function": "def hook():\n    collect_ignore = ['a']\n",
            "deleted": CG_CONFTEST + "del collect_ignore\n",
            "glob read": 'collect_ignore_glob = ["a/*"]\nX = collect_ignore_glob\n',
        }.items():
            with self.subTest(name):
                # A fresh consumer per case: the same change twice is no change.
                self.root = Path(self.directory.name) / name.replace(" ", "-")
                self.root.mkdir()
                self.repo = ScopeRepository(self.root)
                self.configure(conftest, CG_SHAPE)
                decision = self.decide()
                self.assertEqual("full", decision["mode"])
                self.assertIn("conftest.py", str(decision["reason"]))

    def test_an_unparsable_root_conftest_runs_the_full_suite(self) -> None:
        self.configure("collect_ignore = [\n", CG_SHAPE)
        decision = self.decide()
        self.assertEqual("full", decision["mode"])
        self.assertIn("conftest.py is unreadable", str(decision["reason"]))

    def test_a_conftest_without_the_lists_changes_nothing(self) -> None:
        self.configure("import pytest\n", CG_SHAPE)
        decision = self.decide()
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertIn(EVICTED, decision["selected"])


# --- the full phase fits the required Analyze job (CI-SCOPE-TIMEOUT) ----------
#
# An unscoped test phase runs without a phase budget (``run_test_phase``:
# ``full_budget = None`` under ``budget_scoped_only``), so the ``analyze`` job's
# ``timeout-minutes`` is its only bound. Cursor-Governance #2002 (the shape in
# ``test_governed_non_code_files_no_test_names_run_the_full_suite``) fell back
# to the full phase and was cancelled at the old 30-minute limit, twice, at 98%
# with no failure (docs/pr-test-scope.md, amendment 2026-12-11).

ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
SCOPE_DOC = ROOT / "docs" / "pr-test-scope.md"
#: Worst measured Analyze job time, in minutes, for a full test phase
#: (Cursor-Governance run 48744112693, jobs 149843338201 and 149859062990:
#: cancelled at 30:18 with pytest at 98%, extrapolated to ~32 minutes).
MEASURED_WORST_MINUTES = 32
#: Best measured, same shape (run 48740297183, job 149830757477: 24:17 job,
#: pytest 1407 s).
MEASURED_BEST_MINUTES = 24.3
#: Headroom over the worst observation: the observed spread between the two.
MARGIN = MEASURED_WORST_MINUTES / MEASURED_BEST_MINUTES
#: A limit beyond this is not justified by the measurements.
CEILING_MINUTES = 60


def analyze_timeout() -> int:
    import yaml  # noqa: PLC0415

    workflow = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
    return int(workflow["jobs"]["analyze"]["timeout-minutes"])


class AnalyzeTimeoutTests(unittest.TestCase):
    def test_limit_covers_the_worst_full_phase_with_margin(self) -> None:
        floor = math.ceil(MEASURED_WORST_MINUTES * MARGIN)
        self.assertGreaterEqual(
            analyze_timeout(),
            floor,
            f"the analyze job must allow the measured full phase "
            f"({MEASURED_WORST_MINUTES} min) plus margin ({floor} min)",
        )

    def test_the_old_limit_is_inside_the_measured_range(self) -> None:
        # The defect: 30 lies between the best and worst measured full phase,
        # so a rerun could not reliably pass.
        self.assertLess(MEASURED_BEST_MINUTES, 30)
        self.assertGreater(MEASURED_WORST_MINUTES, 30)

    def test_limit_is_not_raised_beyond_the_measurements(self) -> None:
        self.assertLessEqual(analyze_timeout(), CEILING_MINUTES)

    def test_the_measurements_are_recorded_with_their_runs(self) -> None:
        text = SCOPE_DOC.read_text(encoding="utf-8")
        for evidence in (
            "48744112693",
            "149859062990",
            "48740297183",
            "149830757477",
            f"timeout-minutes: {analyze_timeout()}",
        ):
            self.assertIn(evidence, text)


class TreeDiffTests(unittest.TestCase):
    """RECEIPT-REUSE R2: ``--tree-diff`` diffs two trees exactly.

    The base here is a pull request's earlier merge commit. It shares the
    pull request's own commit with the new merge commit. A diff from their
    merge base can therefore count the pull request's change again, so R2
    must diff tree to tree.
    """

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "consumer"
        self.root.mkdir()
        self.repo = ScopeRepository(self.root)
        main0 = self.repo.base
        git(self.root, "checkout", "-q", "-b", "feature")
        self.repo.write({"pkg/helper.py": BASE_FILES["pkg/helper.py"] + "# a\n"})
        feature = self.repo.commit("pull request change")
        git(self.root, "checkout", "-q", "--detach", main0)
        git(self.root, "merge", "-q", "--no-ff", "-m", "merge 1", feature)
        self.first = git(self.root, "rev-parse", "HEAD")
        git(self.root, "checkout", "-q", "main")
        self.repo.write({"pkg/other.py": BASE_FILES["pkg/other.py"] + "# b\n"})
        main1 = self.repo.commit("main moves")
        git(self.root, "checkout", "-q", "--detach", main1)
        git(self.root, "merge", "-q", "--no-ff", "-m", "merge 2", feature)
        self.second = git(self.root, "rev-parse", "HEAD")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_tree_diff_is_two_dot_even_with_a_merge_base(self) -> None:
        spec = scope._diff_spec(self.root, self.first, self.second, tree_diff=True)
        self.assertEqual(spec, f"{self.first}..{self.second}")

    def test_default_is_unchanged_three_dot(self) -> None:
        spec = scope._diff_spec(self.root, self.first, self.second)
        self.assertEqual(spec, f"{self.first}...{self.second}")

    def test_tree_diff_lists_only_what_main_changed(self) -> None:
        self.assertEqual(
            scope.changed_paths(self.root, self.first, self.second, tree_diff=True),
            ["pkg/other.py"],
        )

    def test_tree_diff_selects_only_the_tests_main_changed(self) -> None:
        decision = scope.run(
            self.root, self.first, self.second, self.root.parent / "out", tree_diff=True
        )
        self.assertEqual(decision["mode"], "scoped", decision["reason"])
        self.assertIn("tests/test_other.py", decision["selected"])
        self.assertNotIn("tests/test_helper.py", decision["selected"])

    def test_cli_flag_reaches_the_decision(self) -> None:
        out = io.StringIO()
        with unittest.mock.patch("sys.stdout", out):
            scope.main(
                [
                    "--workspace",
                    str(self.root),
                    "--base",
                    self.first,
                    "--head",
                    self.second,
                    "--output-dir",
                    str(self.root.parent / "out"),
                    "--tree-diff",
                ]
            )
        decision = json.loads(out.getvalue())
        self.assertNotIn("tests/test_helper.py", decision["selected"])


if __name__ == "__main__":
    unittest.main()

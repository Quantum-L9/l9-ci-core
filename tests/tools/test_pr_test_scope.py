"""PR-TEST-SCOPE: which of a consumer's pytest files a change can affect.

Every case builds a real git repository: a base commit, then the change, and
asks ``tools/pr_test_scope.py`` for the decision between the two.
"""

from __future__ import annotations

import contextlib
import fnmatch
import importlib.util
import io
import json
import math
import os
import shutil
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
    # Throwaway commits: never signed, whatever the developer's git signs, and no
    # background maintenance that could still hold a lock while a test copies them.
    settings = ("-c", "commit.gpgsign=false", "-c", "maintenance.auto=false")
    return subprocess.run(
        ["git", *settings, "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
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

    def copy(self, root: Path) -> ScopeRepository:
        """An independent repository at ``root`` with this one's history."""
        shutil.copytree(self.root, root)
        clone = object.__new__(ScopeRepository)
        clone.root, clone.base = root, self.base
        return clone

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


class ConsumerCase(unittest.TestCase):
    """The base consumer, built once per class; every test changes its own copy."""

    built: ScopeRepository

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name) / "consumer"
        root.mkdir()
        cls.built = ScopeRepository(root)
        cls.extend(cls.built)

    @classmethod
    def extend(cls, repo: ScopeRepository) -> None:
        """History every test of the class starts from, beyond the base."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "consumer"
        self.repo = self.built.copy(self.root)


class ScopeDecisionTests(ConsumerCase):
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

    def test_data_the_product_loads_selects_the_tests_of_that_code_too(self) -> None:
        # One test names the file; another breaks when it changes, through the
        # module that loads it, and names nothing (l9-graphiti-memory 93ea56b).
        self.repo.write(
            {
                "pkg/resources/grants.yaml": "g: 1\n",
                "pkg/loader.py": "from pathlib import Path\n\n"
                "GRANTS = Path(__file__).parent / 'resources' / 'grants.yaml'\n",
                "tests/test_loader.py": "from pkg.loader import GRANTS\n\n"
                "def test_grants():\n    assert GRANTS.read_text() == 'g: 1\\n'\n",
                "tests/test_named.py": "def test_named():\n    assert 'grants.yaml'\n",
            }
        )
        self.repo.base = self.repo.commit("a product that loads data")
        decision = self.repo.change({"pkg/resources/grants.yaml": "g: 2\n"})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(
            ["tests/test_loader.py", "tests/test_named.py"], decision["selected"]
        )

    def test_a_shared_file_name_is_read_by_the_code_that_names_its_place(self) -> None:
        reader = "from pathlib import Path\n\nTEXT = {}\n"
        self.repo.write(
            {
                "pkg/a/__init__.py": "",
                "pkg/a/spec.yaml": "a: 1\n",
                "pkg/b/spec.yaml": "b: 1\n",
                "pkg/a/beside.py": reader.format("Path(__file__).parent / 'spec.yaml'"),
                "pkg/by_name.py": reader.format("Path('pkg') / 'a' / 'spec.yaml'"),
                "pkg/elsewhere.py": reader.format("Path('pkg') / 'b' / 'spec.yaml'"),
                "tests/test_beside.py": "from pkg.a import beside\n",
                "tests/test_by_name.py": "from pkg import by_name\n",
                "tests/test_elsewhere.py": "from pkg import elsewhere\n",
                "tests/test_named.py": "NAME = 'pkg/a/spec.yaml'\n",
            }
        )
        self.repo.base = self.repo.commit("two files of one name")
        decision = self.repo.change({"pkg/a/spec.yaml": "a: 2\n"})
        self.assertEqual(
            ["tests/test_beside.py", "tests/test_by_name.py", "tests/test_named.py"],
            decision["selected"],
        )

    def test_a_shared_file_name_is_read_by_every_way_to_name_its_place(self) -> None:
        # The folder sits inside a longer path, above the file, or in a glob.
        kept = {
            "full_path": "open('config/prod/eu/settings.yaml')",
            "path_from_code": "HERE / 'prod/eu/settings.yaml'",
            "short_path": "ROOT.joinpath('eu/settings.yaml')",
            "folder_above": "(ROOT / 'config/prod').rglob('settings.yaml')",
            "glob": "ROOT.glob('config/*/eu/settings.yaml')",
            "open_glob": "ROOT.rglob('*/settings.yaml')",
        }
        dropped = {
            "bare_name": "HERE / 'settings.yaml'",
            "another_path": "open('config/dev/us/settings.yaml')",
            "another_glob": "ROOT.glob('config/dev/*/settings.yaml')",
        }
        files = {
            "config/prod/eu/settings.yaml": "a: 1\n",
            "config/dev/us/settings.yaml": "b: 1\n",
            "tests/test_named.py": "NAME = 'config/prod/eu/settings.yaml'\n",
        }
        for name, code in {**kept, **dropped}.items():
            files[f"pkg/{name}.py"] = f"def read(ROOT, HERE):\n    return {code}\n"
            files[f"tests/test_{name}.py"] = f"from pkg import {name}\n"
        self.repo.write(files)
        self.repo.base = self.repo.commit("nine ways to name a file")
        decision = self.repo.change({"config/prod/eu/settings.yaml": "a: 2\n"})
        self.assertEqual(
            sorted(["tests/test_named.py", *(f"tests/test_{n}.py" for n in kept)]),
            decision["selected"],
        )

    def test_a_test_that_loads_the_reading_script_by_its_path_is_selected(self) -> None:
        # How Core tests its actions: nothing imports them.
        self.repo.write(
            {
                "action/modes.yaml": "m: 1\n",
                "action/resolve.py": "from pathlib import Path\n\n"
                "MODES = Path(__file__).parent / 'modes.yaml'\n",
                "tests/test_named.py": "NAME = 'modes.yaml'\n",
                "tests/test_by_path.py": "SCRIPT = 'action/resolve.py'\n",
                "tests/test_by_parts.py": "PARTS = ('action', 'resolve.py')\n",
                "tests/test_another.py": "SCRIPT = 'other/not_resolve.py'\n",
            }
        )
        self.repo.base = self.repo.commit("a script no module imports")
        decision = self.repo.change({"action/modes.yaml": "m: 2\n"})
        self.assertEqual(
            ["tests/test_by_parts.py", "tests/test_by_path.py", "tests/test_named.py"],
            decision["selected"],
        )

    #: A script nothing imports, which imports ``lib``, and how a file names it.
    SCRIPT = {"tools/run.py": "import lib\n", "tools/lib.py": "VALUE = 1\n"}
    LOADS = "SCRIPT = 'tools/run.py'\n"

    def test_a_script_loaded_by_path_is_followed_to_what_it_imports(self) -> None:
        self.repo.write({**self.SCRIPT, "tests/test_script.py": self.LOADS})
        self.repo.base = self.repo.commit("a script its test loads by path")
        decision = self.repo.change({"tools/lib.py": "VALUE = 2\n"})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_script.py"], decision["selected"])

    def test_a_helper_that_loads_a_script_speaks_for_its_tests(self) -> None:
        self.repo.write(
            {
                **self.SCRIPT,
                "tests/loader.py": self.LOADS,
                "tests/test_script.py": "from tests import loader\n",
            }
        )
        self.repo.base = self.repo.commit("a helper loads the script")
        for path in self.SCRIPT:
            with self.subTest(path=path):
                decision = self.repo.change({path: f"import lib  # {path}\n"})
                self.assertIn("tests/test_script.py", decision["selected"])

    def test_an_unreached_module_is_unclear_whatever_else_changed(self) -> None:
        self.repo.write({"tools/alone.py": "VALUE = 1\n"})
        self.repo.base = self.repo.commit("a module no test reaches")
        decision = self.repo.change(
            {"tools/alone.py": "VALUE = 2\n", "pkg/other.py": "def other(): ...\n"}
        )
        self.assertEqual("full", decision["mode"])
        self.assertIn("tools/alone.py", str(decision["reason"]))

    def test_a_make_list_selects_the_tests_that_read_it_too(self) -> None:
        listing = "PATHS := \\\n\ttests/test_other.py"
        self.repo.write(
            {
                "Repo.mk": listing + "\n",
                "tests/test_listing.py": "LIST = 'Repo.mk'\n",
            }
        )
        self.repo.base = self.repo.commit("a test reads the list")
        self.repo.write({"Repo.mk": listing + " \\\n\ttests/test_leaf.py\n"})
        head = self.repo.commit("list one more test")
        decision = scope.run(
            self.repo.root,
            self.repo.base,
            head,
            self.repo.root.parent / "out",
            relaxed=True,
        )
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertIn("tests/test_leaf.py", decision["selected"])
        self.assertIn("tests/test_listing.py", decision["selected"])

    def test_a_folder_joined_beside_a_glob_reads_the_files_in_it(self) -> None:
        self.repo.write(
            {
                "pkg/resources/one.yaml": "a: 1\n",
                "pkg/loader.py": "from pathlib import Path\n\n"
                "ALL = (Path(__file__).parent / 'resources').glob('*.yaml')\n",
                "pkg/others.py": "from pathlib import Path\n\n"
                "ALL = (Path(__file__).parent / 'resources').glob('*.json')\n",
                "tests/test_loader.py": "from pkg.loader import ALL\n",
                "tests/test_others.py": "from pkg.others import ALL\n",
                "tests/test_named.py": "NAME = 'one.yaml'\n",
            }
        )
        self.repo.base = self.repo.commit("a loader of a whole folder")
        decision = self.repo.change({"pkg/resources/one.yaml": "a: 2\n"})
        self.assertEqual(
            ["tests/test_loader.py", "tests/test_named.py"], decision["selected"]
        )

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
        ignores = [line.partition("=")[2] for line in lines if "--ignore" in line]
        for path in decision["ignored"]:
            full = (self.root.resolve() / path).as_posix()
            self.assertTrue(any(fnmatch.fnmatchcase(full, one) for one in ignores))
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

    def test_a_full_decision_says_whether_the_repository_uses_pytest_cov(self) -> None:
        # Core turns coverage off for a catalog it stops at its ceiling.
        for text, expected in (("addopts = '--cov=.'\n", True), ("\n", False)):
            with (
                self.subTest(expected=expected),
                tempfile.TemporaryDirectory() as directory,
            ):
                workspace = Path(directory)
                (workspace / "pyproject.toml").write_text(text, encoding="utf-8")
                decision = scope.run(workspace, "", "", workspace / "out")
                self.assertEqual("full", decision["mode"])
                self.assertIs(expected, decision["no_cov"])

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
class ShadowRecordTests(ConsumerCase):
    """CI-SELECTIVE-REUSE L1: three reasons for the whole suite, re-judged.

    The decision and its reason never change. ``shadow`` records what the
    scope would have been.
    """

    DATA = "docs/campaigns/brief/index.json"

    def setUp(self) -> None:
        super().setUp()
        self.serial = 0

    def given(self, files: dict[str, str | None]) -> None:
        """Files that are part of the base, not of the change."""

        self.repo.write(files)
        self.repo.base = self.repo.commit("given")

    def full(self, files: dict[str, str | None], reason: str) -> dict[str, object]:
        decision = self.repo.change(files)
        self.assertEqual("full", decision["mode"], decision["reason"])
        self.assertIn(reason, decision["reason"])
        return decision

    def data(self, files: dict[str, str | None] | None = None) -> dict[str, object]:
        self.serial += 1
        change = {self.DATA: f'{{"n": {self.serial}}}\n', **(files or {})}
        record = self.full(change, "no test names the changed file")["shadow"]
        self.assertIsInstance(record, dict)
        return record

    # --- documentation data ---------------------------------------------------

    def test_unread_docs_data_would_select_nothing(self) -> None:
        record = self.data({"docs/campaigns/brief/pack.zip": "PK\n"})
        self.assertEqual(["unnamed_files"], record["causes"])
        self.assertEqual(
            [self.DATA, "docs/campaigns/brief/pack.zip"], sorted(record["paths"])
        )
        self.assertEqual({}, record["readers"])
        self.assertEqual(("none", 0), (record["would"], record["would_select"]))

    def test_docs_data_beside_code_would_be_the_code_scope(self) -> None:
        record = self.data({"pkg/other.py": "def other():\n    return 3\n\n"})
        # test_other imports it; the integration conftest does too.
        self.assertEqual(("scoped", 2), (record["would"], record["would_select"]))

    def test_docs_data_beside_untested_code_would_be_full(self) -> None:
        record = self.data({"pkg/lonely.py": "X = 1\n"})
        self.assertEqual("full", record["would"])
        self.assertIn("pkg/lonely.py", record["reason"])

    def test_a_reader_module_selects_the_tests_that_reach_it(self) -> None:
        self.given(
            {
                "pkg/index.py": "ROOT = 'docs/campaigns'\n",
                "tests/test_index.py": "from pkg.index import ROOT\n\n"
                "def test_root():\n    assert ROOT\n",
            }
        )
        record = self.data()
        self.assertEqual({self.DATA: ["pkg/index.py"]}, record["readers"])
        self.assertEqual(("scoped", 1), (record["would"], record["would_select"]))
        self.assertEqual(["tests/test_index.py"], record["would_paths"])

    def test_a_test_naming_the_directory_is_selected(self) -> None:
        self.given(
            {
                "tests/test_campaigns.py": "from pathlib import Path\n\n"
                "def test_all():\n"
                "    assert list(Path('docs/campaigns').rglob('*.json')) is not None\n"
            }
        )
        record = self.data()
        self.assertEqual(("scoped", 1), (record["would"], record["would_select"]))

    def test_a_reader_no_test_reaches_would_be_full(self) -> None:
        self.given({"tools/index.py": "ROOT = 'docs/campaigns'\n"})
        record = self.data()
        self.assertEqual("full", record["would"])
        self.assertIn("no test reaches tools/index.py", record["reason"])

    def test_a_glob_over_docs_is_a_reader(self) -> None:
        sources = (
            "PATTERN = 'docs/**/*.json'\n",
            "from pathlib import Path\nFILES = Path('docs').rglob('*.json')\n",
        )
        for source in sources:
            with self.subTest(source=source):
                self.given({"tools/walk.py": source})
                record = self.data()
                self.assertEqual("full", record["would"])
                self.assertIn("tools/walk.py", record["reason"])

    def test_a_literal_naming_another_file_there_is_not_a_reader(self) -> None:
        self.given({"tools/one.py": "P = 'docs/campaigns/brief/other.json'\n"})
        record = self.data()
        self.assertEqual({}, record["readers"])
        self.assertEqual("none", record["would"])

    def test_a_make_file_that_names_the_data_keeps_the_whole_suite(self) -> None:
        self.given({"ops/make/x.mk": "check:\n\tbiome check docs/campaigns/brief\n"})
        record = self.data()
        self.assertEqual("full", record["would"])
        self.assertIn(f"ops/make/x.mk names {self.DATA}", record["reason"])

    def test_a_script_or_workflow_is_followed_through_the_tests_naming_it(self) -> None:
        for runner in ("ops/check.sh", ".github/workflows/docs.yml"):
            with self.subTest(runner=runner):
                self.given({runner: "biome check docs/campaigns/brief\n"})
                # Named by no Python file: no test runs it.
                self.assertEqual("none", self.data()["would"])
                self.given(
                    {
                        "tests/test_runner.py": "def test_it():\n"
                        f"    assert open({runner!r}).read()\n"
                    }
                )
                record = self.data()
                self.assertEqual(
                    {self.DATA: ["tests/test_runner.py"]}, record["readers"]
                )
                self.assertEqual(
                    ("scoped", 1), (record["would"], record["would_select"])
                )
                self.given({runner: None, "tests/test_runner.py": None})

    def test_records_and_prose_that_mention_the_path_are_not_readers(self) -> None:
        self.given(
            {
                "docs/campaigns/README.md": f"See {self.DATA}\n",
                "docs/campaigns/tool.py": "ROOT = 'docs/campaigns'\n",
                "NOTES.md": "docs/campaigns/brief is where it lives\n",
                "evidence/run.json": '{"dir": "docs/campaigns/brief"}\n',
            }
        )
        record = self.data()
        self.assertEqual({}, record["readers"])
        self.assertEqual("none", record["would"])

    def test_too_many_paths_are_not_followed(self) -> None:
        files = {
            f"docs/bulk/item-{index}.json": "{}\n"
            for index in range(scope.DOCS_DATA_MAX_PATHS + 1)
        }
        record = self.full(files, "no test names the changed file")["shadow"]
        self.assertEqual("full", record["would"])
        self.assertIn("more than", record["reason"])

    def test_an_unnamed_file_outside_docs_is_followed_too(self) -> None:
        # A skill's reference page, a configuration record: the rule does not
        # depend on the directory's name.
        decision = self.full(
            {"skills/audit/references/lane.md": "# Lane\n"},
            "no test names the changed file skills/audit/references/lane.md",
        )
        self.assertEqual(("none", 0), (decision["shadow"]["would"], 0))
        self.given(
            {
                "pkg/pages.py": "PAGES = 'skills/audit/references'\n",
                "tests/test_pages.py": "from pkg.pages import PAGES\n\n"
                "def test_pages():\n    assert PAGES\n",
            }
        )
        record = self.full(
            {"skills/audit/references/lane.md": "# Lane\n\nMore.\n"},
            "no test names the changed file",
        )["shadow"]
        self.assertEqual(("scoped", 1), (record["would"], record["would_select"]))

    def test_what_is_never_followed_has_no_record(self) -> None:
        for path in (
            "README.txt",  # at the root: no directory to be read through
            "tests/data/other.yaml",  # inside a test directory
            "ops/check.sh",  # a runner file itself
            ".github/actions/x/action.yml",
        ):
            with self.subTest(path=path):
                self.assertFalse(scope.is_docs_data_candidate(path))
        self.given({"ops/check.sh": "true\n"})
        decision = self.full({"ops/check.sh": "false\n"}, "ops/check.sh")
        self.assertIsNone(decision["shadow"])

    def test_python_and_test_directories_under_docs_are_not_candidates(self) -> None:
        self.assertFalse(scope.is_docs_data_candidate("docs/tools/run.py"))
        self.assertFalse(scope.is_docs_data_candidate("docs/tests/data/a.json"))
        self.assertFalse(scope.is_docs_data_candidate("docs"))
        self.assertTrue(scope.is_docs_data_candidate("config/a.json"))
        self.assertTrue(scope.is_docs_data_candidate("docs/a.json"))

    def test_a_scoped_or_none_decision_has_no_record(self) -> None:
        decision = self.repo.change({"docs/guide.md": "# Guide\n\nMore.\n"})
        self.assertEqual("none", decision["mode"])
        self.assertIsNone(decision["shadow"])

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

    # --- Make files that list test paths ---------------------------------------

    MAKE = "PATHS := \\\n\ttests/test_helper.py \\\n\ttests/test_other.py\n"

    def make_record(self, text: str, extra: dict[str, str] | None = None):
        self.given({"Repo.mk": self.MAKE + "test:\n\tpytest $(PATHS)\n"})
        decision = self.full(
            {"Repo.mk": text + "test:\n\tpytest $(PATHS)\n", **(extra or {})},
            "a change to Repo.mk can change every test",
        )
        return decision["shadow"]

    def test_a_listed_test_path_would_select_that_test(self) -> None:
        record = self.make_record(self.MAKE + "PATHS += tests/test_leaf.py\n")
        self.assertEqual(["make_paths"], record["causes"])
        self.assertEqual(1, record["listed"])
        self.assertEqual(("scoped", 1), (record["would"], record["would_select"]))

    def test_a_listed_directory_would_select_its_tests(self) -> None:
        record = self.make_record(self.MAKE + "PATHS += integration\n")
        self.assertEqual(("scoped", 1), (record["would"], record["would_select"]))

    def test_a_removed_list_line_and_a_comment_are_a_list_too(self) -> None:
        text = "# the fast paths\nPATHS := \\\n\ttests/test_helper.py\n"
        record = self.make_record(text)
        # The removed line's test and the rewritten line's test: both listed.
        self.assertEqual(("scoped", 2), (record["would"], record["would_select"]))

    def test_a_recipe_or_other_word_is_more_than_a_list(self) -> None:
        for text in (
            self.MAKE + "lint:\n\truff check .\n",
            self.MAKE + "PATHS += $(EXTRA)\n",
            self.MAKE + "PATHS += pkg/core.py\n",
            self.MAKE + "FLAGS := -x\n",
        ):
            with self.subTest(text=text):
                record = self.make_record(text)
                self.assertEqual("full", record["would"])
                self.assertIn("more than a list of test paths", record["reason"])

    def test_a_list_change_beside_code_would_add_the_code_scope(self) -> None:
        record = self.make_record(
            self.MAKE + "PATHS += tests/test_leaf.py\n",
            {"pkg/other.py": "def other():\n    return 3\n\n"},
        )
        self.assertEqual(("scoped", 3), (record["would"], record["would_select"]))

    def test_another_forcing_file_has_no_record(self) -> None:
        decision = self.full(
            {"Repo.mk": "X := 1\n", "uv.lock": "# lock\n"}, "can change every test"
        )
        self.assertIsNone(decision["shadow"])

    # --- paths added in a test directory ----------------------------------------

    def test_an_added_test_file_would_select_itself(self) -> None:
        decision = self.full(
            {"tests/test_new.py": "def test_new():\n    assert True\n"},
            "adding tests/test_new.py can change which tests CI collects",
        )
        record = decision["shadow"]
        self.assertEqual(["added_paths"], record["causes"])
        self.assertEqual(("scoped", 1), (record["would"], record["would_select"]))

    def test_a_guard_that_globs_the_test_tree_is_selected_too(self) -> None:
        self.given(
            {
                "tests/test_guard.py": "from pathlib import Path\n\n"
                "def test_every_test_is_listed():\n"
                "    assert list(Path('tests').rglob('test_*.py'))\n"
            }
        )
        decision = self.full(
            {"tests/test_new.py": "def test_new():\n    assert True\n"},
            "adding tests/test_new.py",
        )
        record = decision["shadow"]
        self.assertEqual(
            {"tests/test_new.py": ["tests/test_guard.py"]}, record["readers"]
        )
        self.assertEqual(("scoped", 2), (record["would"], record["would_select"]))

    def test_a_guard_that_lists_the_whole_tree_is_selected_too(self) -> None:
        # Cursor-Governance 6b01b849: the coverage guard finds test files with
        # `git ls-files`, naming no directory at all.
        self.given(
            {
                "checks/test_coverage_guard.py": "import subprocess\n\n"
                "PATTERNS = ('test_*.py', '*_test.py')\n\n"
                "def test_every_test_runs():\n"
                "    assert subprocess.run(['git', 'ls-files']).returncode == 0\n"
            }
        )
        decision = self.full(
            {"tests/test_new.py": "def test_new():\n    assert True\n"},
            "adding tests/test_new.py",
        )
        record = decision["shadow"]
        self.assertEqual(
            {"tests/test_new.py": ["checks/test_coverage_guard.py"]}, record["readers"]
        )
        self.assertEqual(("scoped", 2), (record["would"], record["would_select"]))

    def test_a_tree_listing_without_a_matching_glob_is_no_reader(self) -> None:
        self.given(
            {
                "checks/test_lister.py": "import subprocess\n\n"
                "PATTERN = '*.yaml'\n\n"
                "def test_lists():\n"
                "    assert subprocess.run(['git', 'ls-files']).returncode == 0\n"
            }
        )
        decision = self.full(
            {"tests/test_new.py": "def test_new():\n    assert True\n"},
            "adding tests/test_new.py",
        )
        self.assertEqual({}, decision["shadow"]["readers"])

    def test_added_test_data_follows_its_readers(self) -> None:
        decision = self.full(
            {"tests/data/extra.yaml": "c: 3\n"}, "adding tests/data/extra.yaml"
        )
        record = decision["shadow"]
        # tests/test_data.py builds a path from 'data' and a file name: it
        # names neither the directory nor this file, so nothing reaches it.
        self.assertEqual(("none", 0), (record["would"], record["would_select"]))

    def test_a_script_no_test_names_is_no_reader(self) -> None:
        # No Python file names the script, so no test runs it.
        self.given({"ops/run.sh": "pytest tests/extra\n"})
        decision = self.full(
            {"tests/extra/test_more.py": "def test_more():\n    assert True\n"},
            "adding tests/extra/test_more.py",
        )
        record = decision["shadow"]
        self.assertEqual(("scoped", 1), (record["would"], record["would_select"]))

    def test_a_script_a_test_names_is_followed_to_that_test(self) -> None:
        self.given(
            {
                "ops/run.sh": "ls tests/extra\n",
                "tests/test_script.py": "import subprocess\n\n"
                "def test_script():\n"
                "    assert subprocess.run(['bash', 'ops/run.sh']).returncode == 0\n",
            }
        )
        decision = self.full(
            {"tests/extra/test_more.py": "def test_more():\n    assert True\n"},
            "adding tests/extra/test_more.py",
        )
        record = decision["shadow"]
        self.assertEqual(
            {"tests/extra/test_more.py": ["tests/test_script.py"]}, record["readers"]
        )
        self.assertEqual(("scoped", 2), (record["would"], record["would_select"]))

    def test_a_make_recipe_that_names_the_path_would_be_full(self) -> None:
        self.given({"ops/make/x.mk": "check:\n\tvalidate tests/extra\n"})
        decision = self.full(
            {"tests/extra/test_more.py": "def test_more():\n    assert True\n"},
            "adding tests/extra/test_more.py",
        )
        self.assertEqual("full", decision["shadow"]["would"])
        self.assertIn("ops/make/x.mk names", decision["shadow"]["reason"])

    def test_a_list_change_with_its_new_test_would_be_scoped(self) -> None:
        # The common pair: a new test file, and the Make line that lists it.
        self.given({"Repo.mk": self.MAKE + "test:\n\tpytest $(PATHS)\n"})
        decision = self.full(
            {
                "Repo.mk": self.MAKE
                + "PATHS += tests/test_new.py\ntest:\n\tpytest $(PATHS)\n",
                "tests/test_new.py": "def test_new():\n    assert True\n",
            },
            "a change to Repo.mk can change every test",
        )
        record = decision["shadow"]
        self.assertEqual(["make_paths", "added_paths"], record["causes"])
        self.assertEqual(("scoped", 1), (record["would"], record["would_select"]))


class RelaxedDecisionTests(ConsumerCase):
    """The relaxed selection as the decision: only when Core asks for it."""

    MAKE = "PATHS := \\\n\ttests/test_helper.py \\\n\ttests/test_other.py\n"

    @classmethod
    def extend(cls, repo: ScopeRepository) -> None:
        repo.write({"Repo.mk": cls.MAKE})
        repo.base = repo.commit("given")

    def setUp(self) -> None:
        super().setUp()
        self.out = self.root.parent / "out"

    def change(self, files: dict[str, str | None], *, relaxed: bool):
        self.repo.write(files)
        head = self.repo.commit("change")
        return scope.run(self.root, self.repo.base, head, self.out, relaxed=relaxed)

    def test_a_listed_test_is_the_decision_when_relaxed(self) -> None:
        files = {"Repo.mk": self.MAKE + "PATHS += tests/test_leaf.py\n"}
        decision = self.change(files, relaxed=True)
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_leaf.py"], decision["selected"])
        self.assertEqual(["make_paths"], decision["relaxed"])
        self.assertIn("relaxed (a change to Repo.mk", decision["reason"])
        self.assertTrue(Path(decision["argsfile"]).is_file())
        self.assertEqual("scoped", decision["shadow"]["would"])

    def test_the_same_change_is_the_whole_suite_when_not_relaxed(self) -> None:
        files = {"Repo.mk": self.MAKE + "PATHS += tests/test_leaf.py\n"}
        decision = self.change(files, relaxed=False)
        self.assertEqual("full", decision["mode"])
        self.assertIsNone(decision["relaxed"])
        self.assertEqual("scoped", decision["shadow"]["would"])

    def test_relaxed_never_narrows_what_the_record_keeps_whole(self) -> None:
        for files in (
            {"Repo.mk": self.MAKE + "lint:\n\truff check .\n"},
            {"uv.lock": "# lock\n"},
            {"tests/conftest.py": "import os\n"},
            {".github/workflows/ci.yml": "on: push\n"},
        ):
            with self.subTest(files=sorted(files)):
                decision = self.change(files, relaxed=True)
                self.assertEqual("full", decision["mode"], decision["reason"])
                self.assertIsNone(decision["relaxed"])

    def test_relaxed_changes_nothing_the_strict_selection_decides(self) -> None:
        decision = self.change(
            {"pkg/core.py": "def value():\n    return 2\n"}, relaxed=True
        )
        self.assertEqual("scoped", decision["mode"])
        self.assertIsNone(decision["relaxed"])
        self.assertIsNone(decision["shadow"])

    def test_the_flag_reaches_the_tool_from_the_command_line(self) -> None:
        self.repo.write({"Repo.mk": self.MAKE + "PATHS += tests/test_leaf.py\n"})
        head = self.repo.commit("change")
        argv = ["--workspace", str(self.root), "--base", self.repo.base, "--head", head]
        argv += ["--output-dir", str(self.out), "--relaxed"]
        with unittest.mock.patch("sys.stdout", new_callable=io.StringIO) as printed:
            self.assertEqual(0, scope.main(argv))
        self.assertEqual("scoped", json.loads(printed.getvalue())["mode"])


class ScopedPytestEndToEndTests(ConsumerCase):
    """The argsfile, through PYTEST_ADDOPTS, scopes a real pytest run."""

    @classmethod
    def extend(cls, repo: ScopeRepository) -> None:
        repo.write({"Makefile": "test:\n\tpython -m pytest tests\n"})
        repo.base = repo.commit("no coverage")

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

    def test_a_listed_folder_under_collect_ignore_runs_its_selected_tests(self) -> None:
        # The far test fails if it runs (Cursor-Governance#2410, run 52071958716).
        self.repo.write(
            {
                "conftest.py": 'collect_ignore = ["evicted"]\n',
                "Makefile": "FAST := evicted\ntest:\n\tpython -m pytest tests $(FAST)\n",
                "evicted/test_near.py": "from pkg.core import value\n\n"
                "def test_near():\n    assert value() == 1\n",
                "evicted/test_far.py": "def test_far():\n    raise AssertionError\n",
            }
        )
        self.repo.base = self.repo.commit("a listed evicted folder")
        decision = self.repo.change({"pkg/core.py": "def value():\n    return 1\n\n"})
        self.assertIn("evicted/test_near.py", decision["selected"])
        result = self.pytest(str(decision["argsfile"]), "tests", "evicted")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("3 passed", result.stdout)

    def test_an_untouched_folder_is_one_option_and_still_skipped_when_named(
        self,
    ) -> None:
        # The far tests fail if they run, and cannot even be imported.
        folders = ("far/", "far/deep/", "tests/odd[1]/")
        far = {
            f"{folder}test_{n}.py": "import no_such_module\n"
            for folder in folders
            for n in range(5)
        }
        self.repo.write(far)
        self.repo.base = self.repo.commit("two far folders")
        decision = self.repo.change({"pkg/core.py": "def value():\n    return 1\n\n"})
        self.assertLessEqual(set(far), set(decision["ignored"]))
        lines = Path(str(decision["argsfile"])).read_text(encoding="utf-8").splitlines()
        about = [x for x in lines if "ignore" in x and ("/far" in x or "/odd" in x)]
        self.assertEqual(2, len(about), about)
        # Each is under a named folder, and one is named itself with its subfolder.
        result = self.pytest(str(decision["argsfile"]), "tests", "far", "far/deep")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("2 passed", result.stdout)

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


class ExecutableScopeTests(ConsumerCase):
    """Only tests the consumer's own pytest configuration collects are
    candidates (CCVC F-006): ``norecursedirs``, ``addopts`` ``--ignore`` and
    ``--ignore-glob``, and ``python_files``, read from the consumer's
    configuration at the head revision."""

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


class CollectIgnoreTests(ConsumerCase):
    """The root ``conftest.py``'s literal ``collect_ignore`` and
    ``collect_ignore_glob`` exclude candidates as pytest does (CICV MC-A232)."""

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

    #: A second evicted suite beside the shadowing one, as in Cursor-Governance.
    LISTED = "environment/program-execution/tests/test_listed.py"
    LISTED_SHAPE = {
        **CG_SHAPE,
        LISTED: "from pkg.core import value\n\n"
        "def test_listed():\n    assert value() == 1\n",
        "environment/program-execution/tests/test_far.py": "def test_far():\n    pass\n",
    }

    def listed(self, make: str) -> dict[str, object]:
        self.configure(CG_CONFTEST, {**self.LISTED_SHAPE, "Repo.mk": make})
        return self.decide()

    def test_an_ignored_path_a_make_file_lists_is_a_candidate(self) -> None:
        # Cursor-Governance#2410, run 52071958716: pytest collects a path its command
        # names whatever collect_ignore says, so 142 unselected files ran.
        for make in (
            "FAST := environment/program-execution/tests\n",
            "FAST := \\\n\ttests \\\n\tenvironment/program-execution/tests/ \\\n",
        ):
            with self.subTest(make):
                self.root = Path(self.directory.name) / f"listed-{len(make)}"
                self.repo = self.built.copy(self.root)
                decision = self.listed(make)
                self.assertEqual("scoped", decision["mode"], decision["reason"])
                self.assertIn(self.LISTED, decision["selected"])
                self.assertIn(
                    "environment/program-execution/tests/test_far.py",
                    decision["ignored"],
                )
                self.assertIn(EVICTED, self.excluded(decision))

    def test_an_entry_below_the_listed_path_still_hides_its_tests(self) -> None:
        decision = self.listed("FAST := environment/program-execution\n")
        self.assertIn(self.LISTED, decision["selected"])
        self.assertIn(EVICTED, self.excluded(decision))

    def test_a_make_line_that_is_not_a_test_list_admits_nothing(self) -> None:
        decision = self.listed(
            "# environment/program-execution/tests\n"
            "lint:\n\truff check environment/program-execution/tests\n"
        )
        self.assertIn(self.LISTED, self.excluded(decision))
        self.assertNotIn(self.LISTED, decision["selected"])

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
                self.repo = self.built.copy(self.root)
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


class TreeDiffTests(ConsumerCase):
    """RECEIPT-REUSE R2: ``--tree-diff`` diffs two trees exactly.

    The base here is a pull request's earlier merge commit. It shares the
    pull request's own commit with the new merge commit. A diff from their
    merge base can therefore count the pull request's change again, so R2
    must diff tree to tree.
    """

    first: str
    second: str

    @classmethod
    def extend(cls, repo: ScopeRepository) -> None:
        main0 = repo.base
        git(repo.root, "checkout", "-q", "-b", "feature")
        repo.write({"pkg/helper.py": BASE_FILES["pkg/helper.py"] + "# a\n"})
        feature = repo.commit("pull request change")
        git(repo.root, "checkout", "-q", "--detach", main0)
        git(repo.root, "merge", "-q", "--no-ff", "-m", "merge 1", feature)
        cls.first = git(repo.root, "rev-parse", "HEAD")
        git(repo.root, "checkout", "-q", "main")
        repo.write({"pkg/other.py": BASE_FILES["pkg/other.py"] + "# b\n"})
        main1 = repo.commit("main moves")
        git(repo.root, "checkout", "-q", "--detach", main1)
        git(repo.root, "merge", "-q", "--no-ff", "-m", "merge 2", feature)
        cls.second = git(repo.root, "rev-parse", "HEAD")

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


class BoundTests(ConsumerCase):
    """``max_files``: a wide or unresolvable selection is cut before anything runs."""

    @classmethod
    def extend(cls, repo: ScopeRepository) -> None:
        # pkg/core.py reaches every one of these; only test_core.py is one step away.
        repo.write(
            {
                **{
                    f"tests/test_far_{number}.py": "from pkg.helper import double\n\n"
                    f"def test_far():\n    assert double() == {number} or True\n"
                    for number in range(6)
                },
                "tests/test_core.py": "from pkg.core import value\n\n"
                "def test_value():\n    assert value()\n",
            }
        )
        repo.base = repo.commit("more tests")

    def bounded(
        self, files: dict[str, str | None], limit: int = 3, **options: bool
    ) -> dict[str, object]:
        self.repo.write(files)
        head = self.repo.commit("change")
        return scope.run(
            self.root,
            self.repo.base,
            head,
            self.root.parent / "out",
            max_files=limit,
            **options,
        )

    CORE = {"pkg/core.py": "def value():\n    return 1\n\n"}

    def test_a_wide_change_keeps_what_is_one_step_away(self) -> None:
        decision = self.bounded(self.CORE)
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_core.py"], decision["selected"])
        self.assertEqual({"limit": 3, "reached": 9, "deferred": 8}, decision["bounded"])
        self.assertIn("8 affected test file(s) left to the nightly", decision["reason"])

    def test_the_argsfile_holds_the_bounded_selection_only(self) -> None:
        decision = self.bounded(self.CORE)
        lines = Path(str(decision["argsfile"])).read_text(encoding="utf-8").splitlines()
        self.assertIn((self.root / "tests/test_core.py").as_posix(), lines)
        self.assertIn("--deselect=tests/test_far_0.py", lines)
        self.assertNotIn((self.root / "tests/test_far_0.py").as_posix(), lines)

    def test_a_selection_within_the_bound_is_untouched(self) -> None:
        self.repo.write(self.CORE)
        head = self.repo.commit("change")
        out = self.root.parent / "out"
        plain = scope.run(self.root, self.repo.base, head, out)
        bounded = scope.run(self.root, self.repo.base, head, out, max_files=9)
        self.assertEqual(plain, bounded)
        self.assertNotIn("bounded", bounded)

    def test_the_proximity_record_changes_nothing_a_run_reads(self) -> None:
        """``--proximity`` is the test-order shadow's (2026-12-29). No run passes it:
        without it the decision and the argsfile are byte for byte what they were, and
        with it only the one key is added."""

        changes: tuple[dict[str, str | None], ...] = (
            self.CORE,
            {"tests/test_far_0.py": "def test_far():\n    assert True\n"},
            {"pyproject.toml": "[project]\nname = 'changed'\n"},
        )
        for files in changes:
            self.repo.write(files)
            head = self.repo.commit("change")
            for limit in ((), ("--max-files", "3")):
                printed, argsfiles = [], []
                for extra in ((), ("--proximity",)):
                    out = self.root.parent / f"out-{len(extra)}"
                    arguments = [
                        "--workspace", str(self.root), "--base", self.repo.base,
                        "--head", head, "--output-dir", str(out), "--relaxed",
                        *limit, *extra,
                    ]  # fmt: skip
                    with contextlib.redirect_stdout(io.StringIO()) as stream:
                        self.assertEqual(0, scope.main(arguments))
                    decision = json.loads(stream.getvalue())
                    target = (
                        Path(decision["argsfile"]) if decision["argsfile"] else None
                    )
                    argsfiles.append(target.read_bytes() if target else b"")
                    decision["argsfile"] = bool(decision["argsfile"])
                    printed.append(decision)
                plain, recorded = printed
                with self.subTest(files=sorted(files), limit=limit):
                    self.assertNotIn("proximity", plain)
                    tiers = recorded.pop("proximity")
                    self.assertEqual(plain, recorded)
                    self.assertEqual(argsfiles[0], argsfiles[1])
                    if plain["mode"] == "scoped":
                        self.assertEqual(plain["selected"], sorted(tiers))
                        self.assertLessEqual(set(tiers.values()), {0, 1, 2})
                    else:
                        self.assertIsNone(tiers)

    def test_proximity_is_the_distance_the_bound_reads(self) -> None:
        self.repo.write(
            {**self.CORE, "tests/test_far_0.py": "from pkg.helper import double\n"}
        )
        head = self.repo.commit("change")
        trace = scope._Trace()
        out = self.root.parent / "out"
        decision = scope.run(self.root, self.repo.base, head, out, trace=trace)
        selected = decision["selected"]
        assert isinstance(selected, list)
        tiers = scope.proximity(self.root, self.repo.base, head, selected, trace)
        self.assertEqual(0, tiers["tests/test_far_0.py"])
        self.assertEqual(1, tiers["tests/test_core.py"])
        self.assertEqual(2, tiers["tests/test_far_1.py"])
        self.assertEqual(decision, scope.run(self.root, self.repo.base, head, out))

    def test_with_no_direct_test_the_nearest_run(self) -> None:
        # Nothing imports leaf's caller directly here: every test is two steps away.
        self.repo.write({"tests/test_core.py": None, "tests/test_leaf.py": None})
        self.repo.base = self.repo.commit("no direct test")
        decision = self.bounded(self.CORE)
        self.assertEqual("scoped", decision["mode"])
        self.assertEqual(3, len(decision["selected"]))  # type: ignore[arg-type]
        self.assertEqual({"limit": 3, "reached": 7, "deferred": 4}, decision["bounded"])

    def test_every_changed_test_comes_before_any_other(self) -> None:
        changed = {
            f"tests/test_far_{number}.py": "def test_far():\n    assert True\n"
            for number in range(3)
        }
        decision = self.bounded({**self.CORE, **changed})
        self.assertEqual(sorted(changed), decision["selected"])

    def test_a_widely_named_file_does_not_take_every_place(self) -> None:
        named = {
            f"tests/test_named_{number}.py": "NAME = 'config/shared.yaml'\n\n"
            "def test_named():\n    assert NAME\n"
            for number in range(6)
        }
        self.repo.write({**named, "config/shared.yaml": "a: 1\n"})
        self.repo.base = self.repo.commit("shared")
        decision = self.bounded(
            {
                "config/shared.yaml": "a: 2\n",
                "pkg/other.py": "def other():\n    return 4\n",
            }
        )
        self.assertIn("tests/test_other.py", decision["selected"])  # type: ignore[arg-type]
        self.assertEqual(3, len(decision["selected"]))  # type: ignore[arg-type]

    def test_a_path_named_in_pieces_is_a_direct_link(self) -> None:
        # Cursor-Governance runs 48200291400 and 48221354770: test_cto_relay_due.py read
        # ROOT / "governance" / "cto-mode" / "MODE.yaml" and was ranked as a bare name.
        pieces = "PATH = ROOT / 'modes' / 'cto' / 'MODE.yaml'\n"
        bare = "NAME = 'MODE.yaml'\n"
        tail = "\ndef test_it():\n    assert True\n"
        self.repo.write(
            {
                "modes/cto/MODE.yaml": "a: 1\n",
                "modes/pec/MODE.yaml": "a: 1\n",
                "tests/test_pieces.py": "from pathlib import Path\n\n"
                f"ROOT = Path()\n{pieces}{tail}",
                **{f"tests/test_bare_{n}.py": bare + tail for n in range(4)},
            }
        )
        self.repo.base = self.repo.commit("modes")
        decision = self.bounded({"modes/cto/MODE.yaml": "a: 2\n"})
        self.assertEqual(["tests/test_pieces.py"], decision["selected"])

    def test_an_unresolvable_change_runs_its_direct_tests(self) -> None:
        # A Makefile edit alone is the whole suite; beside it, the module's own test.
        makefile = BASE_FILES["Makefile"] + "\nother:\n\ttrue\n"
        decision = self.bounded({**self.CORE, "Makefile": makefile})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_core.py"], decision["selected"])
        self.assertEqual(
            {"limit": 1, "reached": None, "deferred": None}, decision["bounded"]
        )
        self.assertIn("can change every test", str(decision["reason"]))
        self.assertIn("every other test left to the nightly", str(decision["reason"]))

    def test_an_unresolvable_change_fills_half_the_places(self) -> None:
        # Cursor-Governance#2410, run 52246740147: 40 loosely related files for one
        # pyproject.toml line, stopped at the ceiling.
        makefile = BASE_FILES["Makefile"] + "\nother:\n\ttrue\n"
        near = {
            f"tests/test_near_{n}.py": "from pkg.core import value\n\n"
            "def test_near():\n    assert value()\n"
            for n in range(8)
        }
        self.repo.write(near)
        self.repo.base = self.repo.commit("near tests")
        decision = self.bounded({**self.CORE, "Makefile": makefile}, limit=6)
        self.assertEqual(3, len(decision["selected"]))
        self.repo.base = self.repo.commit("next")
        again = self.bounded(
            {"pkg/core.py": "def value():\n    return 2 - 1\n"}, limit=6
        )
        self.assertEqual(6, len(again["selected"]))

    #: One test per way of reading or writing a file called like the repository's own.
    ROOT_FILE_TESTS = {
        "tests/test_reads_root.py": "from pathlib import Path\n\n"
        "HERE = Path(__file__).resolve()\nROOT = HERE.parents[1]\n\n\n"
        'def test_it():\n    assert (ROOT / "setup.cfg").exists() or True\n',
        "tests/test_reads_root_inline.py": "from pathlib import Path\n\n\n"
        "def test_it():\n"
        '    assert Path(__file__).parents[1] / "setup.cfg"\n',
        "tests/test_writes_its_own.py": "def test_it(tmp_path):\n"
        '    (tmp_path / "setup.cfg").write_text("")\n',
        "tests/test_reads_a_nested_one.py": "from pathlib import Path\n\n"
        "ROOT = Path(__file__).parents[1]\n\n\n"
        'def test_it():\n    assert ROOT / "template" / "setup.cfg"\n',
        "tests/test_only_says_it.py": 'def test_it():\n    assert "setup.cfg"\n',
    }

    def test_a_root_file_is_read_only_from_the_repositorys_own_tree(self) -> None:
        # Cursor-Governance#2410, run 52472315026: tests that write a pyproject.toml of
        # their own took the places of those that read the repository's.
        self.repo.write({**self.ROOT_FILE_TESTS, "setup.cfg": "[metadata]\n"})
        self.repo.base = self.repo.commit("root file tests")
        decision = self.bounded({"setup.cfg": "[metadata]\nname = x\n"}, limit=20)
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(
            ["tests/test_reads_root.py", "tests/test_reads_root_inline.py"],
            decision["selected"],
        )

    def test_an_unresolvable_change_keeps_every_changed_test(self) -> None:
        makefile = BASE_FILES["Makefile"] + "\nother:\n\ttrue\n"
        changed = {
            f"tests/test_far_{n}.py": "def test_far():\n    assert True\n"
            for n in range(5)
        }
        decision = self.bounded({**changed, "Makefile": makefile}, limit=6)
        self.assertLessEqual(set(changed), set(decision["selected"]))
        self.assertEqual(5, len(decision["selected"]))

    def test_an_added_test_file_runs(self) -> None:
        decision = self.bounded(
            {"tests/test_new.py": "def test_new():\n    assert True\n"}
        )
        self.assertEqual(["tests/test_new.py"], decision["selected"])

    def test_an_unresolvable_change_with_no_direct_test_stays_full(self) -> None:
        decision = self.bounded({"config/unread.yaml": "b: 3\n"})
        self.assertEqual("full", decision["mode"])
        self.assertEqual([], decision["selected"])

    def test_a_bound_that_fails_never_returns_the_wide_selection(self) -> None:
        with unittest.mock.patch.object(scope, "bound", side_effect=ValueError("no")):
            decision = self.bounded(self.CORE)
        self.assertEqual("full", decision["mode"])
        self.assertEqual("", decision["argsfile"])
        self.assertIn("no bound: no", str(decision["reason"]))

    def test_none_stays_none(self) -> None:
        decision = self.bounded({"docs/guide.md": "# Guide 2\n"})
        self.assertEqual("none", decision["mode"], decision["reason"])

    def test_each_file_is_parsed_once_for_both_selections(self) -> None:
        # The strict selection reads every file before it gives this change up.
        scope._parsed.cache_clear()
        self.bounded({"config/unread.yaml": "b: 3\n"}, relaxed=True)
        parsed = scope._parsed.cache_info()
        self.assertGreater(parsed.hits, 0)
        self.assertLessEqual(
            parsed.misses, len(git(self.root, "ls-files", "*.py").splitlines())
        )

    def test_the_cli_refuses_a_bound_below_one(self) -> None:
        with (
            unittest.mock.patch.object(sys, "stderr", io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            scope.main(["--max-files", "0"])


if __name__ == "__main__":
    unittest.main()

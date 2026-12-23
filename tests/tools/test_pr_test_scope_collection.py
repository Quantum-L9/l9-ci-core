"""PR-TEST-SCOPE: a change to what CI collects runs the full suite (L26-SEL-1).

Cursor-Governance #1959 added ``tests/skills/l9_coding_agent/`` (a test and two
fixtures) and changed one skill script. Core's scope (run 48702677672, job
149706035705: "run 17 of 1031 test file(s)") selected the importers of the
script and the new test, and left out the repository's coverage guards
(``tests/ops/scripts/test_required_ci_collects_all_tests.py``,
``test_pr_ci_test_coverage.py``). Those glob the whole test tree and the
workflows: no import reaches them and they name no new file. After the merge,
``main`` failed exactly those two guards (run 48707658645, job 149722793999).

Rule (it only widens selection): an added test file, any added path inside a
``tests``/``test`` directory, or any change to a CI workflow is ``full``.
Collection configuration (``Repo.mk``, ``*.mk``, ``pyproject.toml``,
``pytest.ini``, ``setup.cfg``, ``tox.ini``, ``conftest.py``) was ``full``
already and stays so.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "pr_test_scope.py"


def _load():
    spec = importlib.util.spec_from_file_location("l9_pr_test_scope_collection", TOOL)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scope = _load()


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


GUARD = (
    "from pathlib import Path\n\n"
    "ROOT = Path(__file__).resolve().parents[3]\n\n"
    "def test_every_test_directory_is_collected():\n"
    "    assert sorted(ROOT.glob('tests/**/test_*.py'))\n"
)

#: The base of the CG#1959 shape: the skill script, its existing importer,
#: the coverage guards, and an unrelated test.
BASE = {
    "skills/l9-coding-agent/scripts/verify_canonical_binding.py": "X = 1\n",
    "skills/l9-coding-agent/tests/test_coding_agent_canonical_binding.py": (
        "import sys\nfrom pathlib import Path\n\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))\n"
        "import verify_canonical_binding\n\n"
        "def test_binding():\n    assert verify_canonical_binding.X\n"
    ),
    "tests/ops/scripts/test_required_ci_collects_all_tests.py": GUARD,
    "tests/ops/scripts/test_pr_ci_test_coverage.py": GUARD,
    "tests/unrelated/test_unrelated.py": "def test_u():\n    assert True\n",
    "pkg/__init__.py": "",
    "pkg/mod.py": "Y = 1\n",
    "tests/test_mod.py": "from pkg import mod\n\ndef test_m():\n    assert mod.Y\n",
    "tests/data/table.yaml": "a: 1\n",
    "tests/test_table.py": (
        "from pathlib import Path\n\n"
        "def test_t():\n    assert Path('tests/data/table.yaml')\n"
    ),
}

#: CG#1959's exact changed-path set.
CG_1959 = {
    "docs/campaigns/convergence-12-10/lanes/ADM-CANONICAL-FORM.md": "# lane\n",
    "skills/l9-coding-agent/scripts/verify_canonical_binding.py": "X = 2\n",
    "tests/skills/l9_coding_agent/fixtures/admission_adr/"
    "ADR-046-admission-of-v3.55.0-cumulative-successor-and-f-hist-01-identities.md": (
        "# ADR-046\n"
    ),
    "tests/skills/l9_coding_agent/fixtures/admission_adr/"
    "ADR-047-autonomy-activation-successors-technical-coordination-v2-and-"
    "operating-plane-v3.md": "# ADR-047\n",
    "tests/skills/l9_coding_agent/test_admission_canonical_form.py": (
        "import sys\nfrom pathlib import Path\n\n"
        "ROOT = Path(__file__).resolve().parents[3]\n"
        "sys.path.insert(0, str(ROOT / 'skills' / 'l9-coding-agent' / 'scripts'))\n"
        "import verify_canonical_binding\n\n"
        "def test_form():\n    assert verify_canonical_binding.X\n"
    ),
}

GUARDS = [
    "tests/ops/scripts/test_pr_ci_test_coverage.py",
    "tests/ops/scripts/test_required_ci_collects_all_tests.py",
]


class ScopeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.temp = Path(self.directory.name)
        self.root = self.temp / "consumer"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.email", "t@example.invalid")
        git(self.root, "config", "user.name", "t")
        self.write(BASE)
        self.base = self.commit("base")

    def tearDown(self) -> None:
        self.directory.cleanup()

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
        git(self.root, "commit", "-q", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def change(self, files: dict[str, str | None]) -> dict[str, object]:
        self.write(files)
        head = self.commit("change")
        return scope.run(self.root, self.base, head, self.temp / "out")


class CollectionChangeTests(ScopeCase):
    def test_cg_1959_runs_the_full_suite(self) -> None:
        decision = self.change(CG_1959)
        self.assertEqual("full", decision["mode"], decision["reason"])
        self.assertIn("tests/skills/l9_coding_agent/", decision["reason"])
        self.assertIn("can change which tests CI collects", decision["reason"])

    def test_the_guards_were_out_of_reach_of_the_import_graph(self) -> None:
        # Why the rule is needed: the same change without its added test
        # paths is scoped, and the import graph reaches neither guard.
        decision = self.change(
            {
                "skills/l9-coding-agent/scripts/verify_canonical_binding.py": "X = 2\n",
            }
        )
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        for guard in GUARDS:
            self.assertIn(guard, decision["ignored"])

    def test_an_added_fixture_alone_runs_the_full_suite(self) -> None:
        decision = self.change({"tests/data/new.yaml": "b: 2\n"})
        self.assertEqual("full", decision["mode"], decision["reason"])

    def test_an_added_test_file_outside_a_tests_directory_runs_the_full_suite(
        self,
    ) -> None:
        decision = self.change(
            {"pkg/test_inline.py": "def test_i():\n    assert True\n"}
        )
        self.assertEqual("full", decision["mode"], decision["reason"])

    def test_a_renamed_test_file_runs_the_full_suite(self) -> None:
        git(self.root, "mv", "tests/test_mod.py", "tests/test_mod_renamed.py")
        head = self.commit("rename")
        decision = scope.run(self.root, self.base, head, self.temp / "out")
        self.assertEqual("full", decision["mode"], decision["reason"])

    def test_a_workflow_change_runs_the_full_suite(self) -> None:
        decision = self.change({".github/workflows/ci.yml": "on: pull_request\n"})
        self.assertEqual("full", decision["mode"], decision["reason"])
        self.assertIn(".github/workflows/ci.yml", decision["reason"])

    def test_a_modified_test_file_is_still_scoped(self) -> None:
        decision = self.change({"tests/test_mod.py": BASE["tests/test_mod.py"] + "\n"})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_mod.py"], decision["selected"])

    def test_a_modified_fixture_is_still_scoped(self) -> None:
        decision = self.change({"tests/data/table.yaml": "a: 2\n"})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_table.py"], decision["selected"])

    def test_an_added_module_outside_the_test_tree_is_still_scoped(self) -> None:
        decision = self.change(
            {
                "pkg/extra.py": "Z = 1\n",
                "pkg/mod.py": "from pkg import extra\n\nY = extra.Z\n",
            }
        )
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertEqual(["tests/test_mod.py"], decision["selected"])

    def test_a_deleted_test_file_is_still_scoped(self) -> None:
        decision = self.change({"tests/unrelated/test_unrelated.py": None})
        self.assertNotEqual("full", decision["mode"], decision["reason"])


#: A repository whose tests read workflow files as data, one test per way.
READERS = {
    ".github/workflows/lane.yml": "on: push\n",
    ".github/workflows/org-ci.yml": "on: pull_request\n",
    ".github/workflows/orphan.yaml": "on: push\n",
    ".l9/runs.json": '{"workflow": "lane.yml"}\n',
    "tools/scan.py": (
        "from pathlib import Path\n\n"
        "FOUND = sorted((Path('.github') / 'workflows').glob('*.yml'))\n"
    ),
    "tests/test_by_name.py": "LANE = '.github/workflows/lane.yml'\n",
    "tests/test_by_stem.py": "from pathlib import Path\nLANE = Path('x') / ('lane' + '.yml')\n",
    "tests/test_by_glob.py": "from pathlib import Path\nW = Path('.').rglob('*.y*ml')\n",
    "tests/test_by_data.py": "RUNS = '.l9/runs.json'\n",
    "tests/test_by_import.py": "import sys\nsys.path.insert(0, 'tools')\nimport scan\n",
    "tests/test_by_script.py": "SCRIPT = ['python3', 'tools/scan.py']\n",
    "tests/test_other_workflow.py": "ORG = '.github/workflows/org-ci.yml'\n",
    "tests/test_plain.py": "def test_p():\n    assert True\n",
}  # fmt: skip


#: Ways to reach ``lane.yml`` that the test's own text does not show (F-740-1),
#: and the ones that only look like it. One reason each: a case that two rules
#: catch would hide the loss of either.
INDIRECT = {
    # A script names it, whatever the language, and a script can run a script.
    "tools/check.sh": "yq . .github/workflows/lane.yml\n",
    "tests/test_by_shell.py": "RUN = ['bash', 'tools/check.sh']\n",
    "tools/check.mjs": "readFileSync('.github/workflows/lane.yml');\n",
    "tests/test_by_node.py": "RUN = 'node tools/check.mjs --all'\n",
    "tools/all": "#!/bin/sh\n./tools/check.sh && echo ok\n",
    "tests/test_by_script_of_script.py": "RUN = ['tools/all']\n",
    "tools/module": "#!/bin/sh\npython3 -m tools.scan\n",
    "tests/test_by_module.py": "RUN = ['tools/module']\n",
    ".github/workflows/caller.yml": "uses: a/b/.github/workflows/lane.yml@v1\n",
    "tests/test_by_caller.py": "CALLER = '.github/workflows/caller.yml'\n",
    ".l9/steps.json": '{"files": "other.yml\\nlane.yml"}\n',
    "tests/test_by_escaped_line.py": "STEPS = '.l9/steps.json'\n",
    # A data file or a script holds its directory, or a glob it matches.
    ".l9/directory.json": '{"scan": ".github/workflows"}\n',
    "tests/test_by_data_directory.py": "SCAN = '.l9/directory.json'\n",
    ".l9/directory-glob.json": '{"scan": ".github/workflows/*.yml"}\n',
    "tests/test_by_data_directory_glob.py": "SCAN = '.l9/directory-glob.json'\n",
    ".l9/glob.yaml": "scan: [l*.yml]\n",
    "tests/test_by_data_glob.py": "SCAN = '.l9/glob.yaml'\n",
    "tools/braces.mjs": "globSync('**/*.{yml,yaml}');\n",
    "tests/test_by_brace_glob.py": "RUN = ['node', 'tools/braces.mjs']\n",
    "tools/variable.sh": 'cat ".github/workflows/$1.yml"\n',
    "tests/test_by_variable.py": "RUN = ['bash', 'tools/variable.sh', 'x']\n",
    # The directory is named here and listed in another module or program.
    "helpers.py": "def first(where):\n    return sorted(where.iterdir())[0]\n",
    "tests/test_by_helper.py": (
        "from pathlib import Path\nimport helpers\n\n"
        "def test_h():\n    assert helpers.first(Path('.github/workflows'))\n"
    ),
    "tests/test_by_join.py": (
        "from pathlib import Path\nROOT = Path('.')\n\n"
        "def read(name):\n    return ROOT / '.github' / 'workflows' / name\n"
    ),
    "tests/test_by_part.py": "def read(base, x):\n    return base / 'workflows' / x\n",
    "tests/test_by_copytree.py": (
        "import shutil\n\ndef copy(to):\n    shutil.copytree('.github', to)\n"
    ),
    "tests/test_by_grep.py": "RUN = 'grep -r uses: .github'\n",
    # It lists files, and nothing it holds is a glob the workflow matches.
    "tests/test_by_directory_listing.py": (
        "from pathlib import Path\n"
        "ALL = Path('.github/workflows/org-ci.yml').parent.iterdir()\n"
    ),
    "tests/test_by_bare_glob.py": "from pathlib import Path\nALL = Path('.').rglob('*')\n",
    "tests/test_by_ls_files.py": "RUN = ['git', 'ls-files']\n",
    "tests/test_by_ls_files_command.py": "RUN = 'git ls-files -z'\n",
    # No literal is too long to be read.
    "tests/test_by_long_literal.py": (
        f"SCRIPT = {'#' * 5000 + ' cat .github/workflows/lane.yml | wc'!r}\n"
    ),
    # Not readers: another directory, another repository, a name's look-alike,
    # an identifier pattern, a helper alone, and a record of a script's name.
    "tests/test_not_actions.py": (
        "from pathlib import Path\nROOT = Path('.')\n"
        "ACTION = ROOT / '.github' / 'actions' / 'x' / 'action.yml'\n"
    ),
    "tests/test_not_this_repository.py": "OWNER = 'Quantum-L9/.github'\n",
    "tests/test_not_this_file.py": "OTHER = 'my-lane.yml'\n",
    "tests/test_not_a_file_glob.py": "NAME = '[a-z][a-z0-9.]*'\n",
    "tests/test_not_the_helper.py": "import helpers\n",
    ".l9/scripts.json": '{"script": "tools/check.sh"}\n',
    "tests/test_not_a_record.py": "SCRIPTS = '.l9/scripts.json'\n",
}  # fmt: skip


class FollowWorkflowsTests(ScopeCase):
    """``--follow-workflows``: a changed workflow selects its readers (P2 L-C)."""

    def setUp(self) -> None:
        super().setUp()
        self.write(READERS)
        self.base = self.commit("readers")

    def follow(self, files: dict[str, str | None], **flags: bool) -> dict[str, object]:
        self.write(files)
        head = self.commit("change")
        flags.setdefault("follow_workflows", True)
        return scope.run(self.root, self.base, head, self.root.parent, **flags)

    def test_every_way_to_read_the_workflow_is_selected(self) -> None:
        decision = self.follow({".github/workflows/lane.yml": "on: pull_request\n"})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        selected = decision["selected"]
        for way in ("name", "stem", "glob", "data", "import", "script"):
            self.assertIn(f"tests/test_by_{way}.py", selected)
        self.assertNotIn("tests/test_plain.py", selected)
        self.assertNotIn("tests/test_other_workflow.py", selected)

    def test_a_reader_the_test_does_not_show_is_selected(self) -> None:
        self.write(INDIRECT)
        (self.root / "tools" / "gone.sh").symlink_to("nowhere.sh")
        self.write({"tests/test_by_unreadable.py": "RUN = ['tools/gone.sh']\n"})
        self.base = self.commit("indirect readers")
        decision = self.follow({".github/workflows/lane.yml": "on: pull_request\n"})
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        ways = [*READERS, *INDIRECT, "tests/test_by_unreadable.py"]
        self.assertEqual(
            sorted(path for path in ways if path.startswith("tests/test_by_")),
            decision["selected"],
        )

    def command(self, *flags: str) -> dict[str, object]:
        """The decision the command line prints for a change to ``lane.yml``."""
        self.write({".github/workflows/lane.yml": "on: pull_request\n"})
        head = self.commit("change")
        argv = ["--workspace", str(self.root), "--base", self.base, "--head", head]
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = scope.main([*argv, "--output-dir", str(self.temp), *flags])
        self.assertEqual(0, code)
        return json.loads(printed.getvalue())

    def test_the_command_line_turns_it_on(self) -> None:
        decision = self.command("--follow-workflows")
        self.assertEqual("scoped", decision["mode"], decision["reason"])
        self.assertIn("tests/test_by_name.py", decision["selected"])

    def test_the_command_line_leaves_it_off(self) -> None:
        self.assertEqual("full", self.command()["mode"])

    def test_the_command_line_refuses_it_with_tree_diff(self) -> None:
        printed = io.StringIO()
        with contextlib.redirect_stderr(printed), self.assertRaises(SystemExit) as end:
            self.command("--follow-workflows", "--tree-diff")
        self.assertEqual(2, end.exception.code)
        self.assertIn("does not combine with --tree-diff", printed.getvalue())

    def test_the_shadow_record_follows_the_workflow_too(self) -> None:
        change: dict[str, str | None] = {
            ".github/workflows/lane.yml": "on: x\n",
            "tests/data/new.yaml": "b: 2\n",
        }
        decision = self.follow(change)
        self.assertEqual("full", decision["mode"])
        shadow = decision["shadow"]
        assert isinstance(shadow, dict)
        self.assertEqual("scoped", shadow["would"], shadow)

    def test_it_is_off_unless_asked_for(self) -> None:
        change: dict[str, str | None] = {".github/workflows/lane.yml": "on: x\n"}
        decision = self.follow(change, follow_workflows=False)
        self.assertEqual("full", decision["mode"])
        self.assertIn("can change which tests CI collects", str(decision["reason"]))

    def test_the_workflows_that_run_the_tests_stay_full(self) -> None:
        self.assertEqual(
            {".github/workflows/org-ci.yml", ".github/workflows/self-ci.yml"},
            set(scope.WHOLE_SUITE_WORKFLOWS),
        )
        decision = self.follow(
            {
                ".github/workflows/lane.yml": "on: x\n",
                ".github/workflows/org-ci.yml": "on: y\n",
            }
        )
        self.assertEqual("full", decision["mode"])

    def test_a_workflow_no_test_can_read_is_full(self) -> None:
        self.write({path: None for path in ("tools/scan.py", "tests/test_by_glob.py")})
        self.base = self.commit("no walkers")
        decision = self.follow({".github/workflows/orphan.yaml": "on: x\n"})
        self.assertEqual("full", decision["mode"])
        self.assertIn("no test reaches a reader of", str(decision["reason"]))

    def test_another_forcing_change_is_still_full(self) -> None:
        decision = self.follow(
            {".github/workflows/lane.yml": "on: x\n", "Repo.mk": "x:\n"}
        )
        self.assertEqual("full", decision["mode"])


if __name__ == "__main__":
    unittest.main()

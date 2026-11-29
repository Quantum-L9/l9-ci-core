"""Pull-request expense judge: Node / TypeScript test commands.

The judge's question is language-neutral: on a judged event, is the test
command a bounded nonempty selection or the whole suite? For a Node or
TypeScript repository the evidence is Node's: the runner's own arguments,
the package.json script it resolves to, vitest's config and default
discovery, Node's ``--test`` discovery, and the literal script file. These
fixtures contain no Python suite.

The two make-v1 recipes are copied from SEO-Bot ``main@2cb3838`` and
Website-Bot ``main@0f580c2``. Before the Node classifier both were
``UNKNOWN_SCRIPT make test runs no command the judge can classify``.
A static verdict is not a hosted test receipt.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import pr_expense_guard as guard  # noqa: E402

MAKE_V1 = ROOT / "tools" / "l9_repo" / "facades" / "make-v1.mk"

SEO_BOT_PRELUDE = (
    "NODE22_BIN := $(lastword $(sort $(wildcard "
    "/opt/hostedtoolcache/node/22.*/x64/bin)))\n"
    "ifneq ($(NODE22_BIN),)\n"
    "export PATH := $(NODE22_BIN):$(PATH)\n"
    "endif\n"
    "BIN := node_modules/.bin\n"
)
SEO_BOT_VITEST_CONFIG = (
    'import { defineConfig } from "vitest/config";\n\n'
    "export default defineConfig({\n"
    "  test: {\n"
    '    include: ["tests/**/*.test.ts"],\n'
    "    // Gate 5 lives in `vitest.live.config.ts`.\n"
    '    exclude: ["**/node_modules/**", "**/dist/**", "tests/live/**"],\n'
    '    setupFiles: ["tests/setup/isolated-run-evidence-dir.ts"],\n'
    "  },\n"
    "});\n"
)


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def ts_test(root: Path, relative: str) -> None:
    write(root, relative, "import { it } from 'vitest';\nit('ok', () => {});\n")


def workflow(body: str) -> str:
    return "name: CI\non:\n  pull_request:\njobs:\n" + body


class NodeJudgeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write(self.root, "package.json", json.dumps({"name": "fixture"}))
        ts_test(self.root, "tests/unit/a.test.ts")
        ts_test(self.root, "tests/unit/b.test.ts")
        ts_test(self.root, "tests/api/c.test.ts")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def judge(self) -> guard.GuardDecision:
        return guard.judge(
            self.root,
            event="pull_request",
            scope_resolved=True,
            changed_files=("src/index.ts",),
        )

    def assert_status(self, status: str, detail: str | None = None) -> None:
        decision = self.judge()
        self.assertEqual(status, decision.status, decision.findings)
        self.assertFalse(decision.heavy)
        self.assertFalse(decision.suite_pass)
        self.assertEqual("static", decision.receipt)
        if detail is not None:
            self.assertIn(detail, decision.findings)

    def repo_test(self, recipe: str, prelude: str = "") -> None:
        write(self.root, "Makefile", MAKE_V1.read_text(encoding="utf-8"))
        write(
            self.root,
            "Repo.mk",
            prelude
            + "repo-setup:\n\tnpm ci --no-audit --no-fund --ignore-scripts\n"
            + "repo-validate:\n\tnpm run verify:source\n"
            + "repo-check:\n\t$(BIN)/tsc --noEmit\n"
            + "repo-test:\n\t"
            + recipe
            + "\n",
        )


class ConsumerRegressionTests(NodeJudgeCase):
    def test_seo_bot_make_test_is_its_whole_vitest_suite(self) -> None:
        write(self.root, "vitest.config.ts", SEO_BOT_VITEST_CONFIG)
        ts_test(self.root, "tests/live/d.live.test.ts")
        self.repo_test("$(BIN)/vitest run", prelude=SEO_BOT_PRELUDE)
        self.assert_status(
            "REPO_TEST_FULL", "REPO_TEST_FULL vitest runs every discovered test file"
        )

    def test_seo_bot_live_config_is_its_whole_live_suite(self) -> None:
        write(
            self.root,
            "vitest.live.config.ts",
            'export default { test: { include: ["tests/live/**/*.live.test.ts"] } };\n',
        )
        ts_test(self.root, "tests/live/d.live.test.ts")
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow(
                "  gate5:\n    steps:\n"
                "      - run: node_modules/.bin/vitest run --config "
                "vitest.live.config.ts\n"
            ),
        )
        self.assert_status("FULL_NODE_SUITE")

    def test_website_bot_runner_script_is_unknown(self) -> None:
        write(self.root, "scripts/run-site-factory-tests.mjs", "// runner\n")
        self.repo_test(
            "$(SITE_TESTS) --scope=local",
            prelude="SITE_TESTS := node scripts/run-site-factory-tests.mjs\n",
        )
        self.assert_status(
            "UNKNOWN_SCRIPT",
            "UNKNOWN_SCRIPT node scripts/run-site-factory-tests.mjs decides its "
            "test selection when it runs",
        )


class VitestTests(NodeJudgeCase):
    def test_a_strict_literal_subset_is_bounded(self) -> None:
        for recipe in (
            "node_modules/.bin/vitest run tests/unit",
            "vitest run tests/unit/a.test.ts",
            "vitest run unit",
            "npx vitest run tests/unit",
            "npx --yes vitest run --reporter dot tests/unit",
            "npm exec -- vitest run tests/unit",
            "pnpm exec vitest run --dir tests/unit",
            "CI=1 vitest --run --passWithNoTests --coverage.enabled=false tests/api",
        ):
            with self.subTest(recipe=recipe):
                self.repo_test(recipe)
                self.assert_status("BOUNDED_FAST")

    def test_every_discovered_file_is_the_full_suite(self) -> None:
        for recipe in (
            "vitest",
            "vitest run",
            "vitest run tests",
            "npx vitest run tests/unit tests/api",
            "vitest run -t unit",
        ):
            with self.subTest(recipe=recipe):
                self.repo_test(recipe)
                self.assert_status("REPO_TEST_FULL")

    def test_config_include_and_exclude_decide_the_suite(self) -> None:
        write(
            self.root,
            "vitest.config.ts",
            "export default { test: {\n  include: ['tests/unit/**/*.test.ts'],\n} };\n",
        )
        # tests/unit is the whole configured suite, not a subset of it.
        self.repo_test("vitest run tests/unit")
        self.assert_status("REPO_TEST_FULL")
        self.repo_test("vitest run tests/unit/a.test.ts")
        self.assert_status("BOUNDED_FAST")

    def test_a_config_the_judge_cannot_read_is_unknown(self) -> None:
        for config, detail in (
            (
                "const files = ['a'];\nexport default { test: { include: files } };\n",
                "vitest config vitest.config.ts include is not a literal array",
            ),
            (
                "export default { test: { include: ['x'], coverage: "
                "{ include: ['src'] } } };\n",
                "vitest config vitest.config.ts sets include more than once",
            ),
            (
                "export default { test: { include: ['**/*.?(c|m)ts'] } };\n",
                "vitest config vitest.config.ts glob **/*.?(c|m)ts is unread",
            ),
        ):
            with self.subTest(config=config):
                write(self.root, "vitest.config.ts", config)
                self.repo_test("vitest run tests/unit")
                self.assert_status("UNKNOWN_SCRIPT", f"UNKNOWN_SCRIPT {detail}")

    def test_a_selection_that_is_not_literal_blocks(self) -> None:
        for recipe, detail in (
            ("vitest run $${SELECTION}", None),
            ("vitest run --changed", "unclassified vitest option --changed"),
            ("vitest run --project unit", "unclassified vitest option --project"),
            ("vitest related src/a.ts", "vitest related is not a judged suite run"),
            ("vitest run -c missing.config.ts", None),
            ("npx -c 'vitest run tests/unit'", None),
        ):
            with self.subTest(recipe=recipe):
                self.repo_test(recipe)
                self.assert_status(
                    "UNKNOWN_SCRIPT",
                    None if detail is None else f"UNKNOWN_SCRIPT {detail}",
                )

    def test_a_filter_matching_no_test_file_is_zero(self) -> None:
        self.repo_test("vitest run tests/nothing-here")
        self.assert_status("ZERO_TESTS")

    def test_vitest_in_a_pull_request_workflow_is_judged(self) -> None:
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  test:\n    steps:\n      - run: npx vitest run\n"),
        )
        self.assert_status("FULL_NODE_SUITE")


class PackageScriptTests(NodeJudgeCase):
    def scripts(self, **scripts: str) -> None:
        write(
            self.root,
            "package.json",
            json.dumps({"name": "fixture", "scripts": scripts}),
        )

    def test_npm_test_resolves_to_its_script(self) -> None:
        self.scripts(test="vitest run tests/unit")
        for recipe in ("npm test", "npm run test", "pnpm test", "yarn test"):
            with self.subTest(recipe=recipe):
                self.repo_test(recipe)
                self.assert_status("BOUNDED_FAST")

    def test_a_named_script_resolves_and_nests(self) -> None:
        self.scripts(**{"test:fast": "npm run unit", "unit": "vitest run"})
        self.repo_test("npm run test:fast")
        self.assert_status("REPO_TEST_FULL")

    def test_a_missing_or_recursive_script_is_unknown(self) -> None:
        self.scripts(loop="npm run loop")
        for recipe in ("npm run absent", "npm run loop"):
            with self.subTest(recipe=recipe):
                self.repo_test(recipe)
                self.assert_status("UNKNOWN_SCRIPT")

    def test_install_is_not_a_test_command(self) -> None:
        self.repo_test("npm ci\n\tvitest run tests/unit")
        self.assert_status("BOUNDED_FAST")


class NodeTestRunnerTests(NodeJudgeCase):
    def setUp(self) -> None:
        super().setUp()
        write(self.root, "test/x.test.mjs", "import test from 'node:test';\n")

    def test_every_file_a_glob_matches_is_selected(self) -> None:
        # Node runs every file a supplied glob matches, whatever its name:
        # `foo_test.js` is not a vitest-style `.test.` file and still runs.
        write(self.root, "tests/unit/foo_test.js", "import test from 'node:test';\n")
        write(self.root, "tests/unit/helper.js", "export const a = 1;\n")
        self.repo_test("node --test 'tests/unit/*_test.js'")
        self.assert_status("BOUNDED_FAST")
        self.repo_test("node --test tests/unit/helper.js")
        self.assert_status("BOUNDED_FAST")

    def test_node_test_is_judged_by_node_discovery(self) -> None:
        cases = (
            ("node --import tsx --test tests/unit/a.test.ts", "BOUNDED_FAST"),
            ("tsx --test tests/unit", "BOUNDED_FAST"),
            ("node --import tsx --test 'tests/unit/*.test.ts'", "BOUNDED_FAST"),
            ("node --test", "REPO_TEST_FULL"),
            ("node --test '**/*.test.*' 'test/**'", "REPO_TEST_FULL"),
            ("node --test 'tests/unit/*.spec.ts'", "ZERO_TESTS"),
            ("node --test $${FILES}", "UNKNOWN_SCRIPT"),
            ("node --test 'tests/{unit,api}/*.ts'", "UNKNOWN_SCRIPT"),
        )
        for recipe, status in cases:
            with self.subTest(recipe=recipe):
                self.repo_test(recipe)
                self.assert_status(status)


class NodeScriptTests(NodeJudgeCase):
    def test_an_unknown_node_script_in_the_test_phase_blocks(self) -> None:
        write(self.root, "scripts/anything.mjs", "// runner\n")
        self.repo_test("node scripts/anything.mjs")
        self.assert_status(
            "UNKNOWN_SCRIPT",
            "UNKNOWN_SCRIPT node scripts/anything.mjs decides its test selection "
            "when it runs",
        )

    def test_a_missing_node_script_in_the_test_phase_blocks(self) -> None:
        self.repo_test("tsx scripts/absent.ts")
        self.assert_status(
            "UNKNOWN_SCRIPT",
            "UNKNOWN_SCRIPT node script scripts/absent.ts is not in the revision",
        )

    def test_node_outside_the_test_phase_is_not_a_test_command(self) -> None:
        self.repo_test("node -e 'process.exit(0)'\n\tvitest run tests/unit")
        write(
            self.root,
            ".github/workflows/ci.yml",
            workflow("  build:\n    steps:\n      - run: node scripts/build.mjs\n"),
        )
        self.assert_status("BOUNDED_FAST")


if __name__ == "__main__":
    unittest.main()

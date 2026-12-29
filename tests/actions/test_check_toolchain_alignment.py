"""Advisory consumer toolchain-alignment report.

Fixtures are real excerpts of Cursor-Governance and the cited gate_sdk shapes,
stored with a ``.fixture`` suffix so no tool treats them as live configuration;
each test copies them into a temporary workspace under their real names.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github" / "actions" / "check-toolchain-alignment"
SCRIPT = ACTION / "align.py"
FIXTURES = ROOT / "tests" / "fixtures" / "toolchain-alignment"
REPORT = Path(".l9") / "runtime" / "toolchain-alignment.json"
LOCK = json.loads(
    (
        ROOT / ".github" / "actions" / "install-consumer-ci" / "toolchain-lock.json"
    ).read_text(encoding="utf-8")
)


def load_module():
    spec = importlib.util.spec_from_file_location("align", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


align = load_module()


class WorkspaceCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir()
        self.summary = self.tmp / "summary.md"

    def stage(self, fixture: str) -> None:
        for source in sorted((FIXTURES / fixture).iterdir()):
            name = source.name.removesuffix(".fixture")
            shutil.copy(source, self.workspace / name)

    def write(self, name: str, text: str) -> None:
        (self.workspace / name).write_text(text, encoding="utf-8")

    def run_action(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["GITHUB_WORKSPACE"] = str(self.workspace)
        env["GITHUB_STEP_SUMMARY"] = str(self.summary)
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPT), *args],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )

    def report(self) -> dict[str, object]:
        return json.loads((self.workspace / REPORT).read_text(encoding="utf-8"))

    def findings(self) -> set[tuple[str, int, str, str]]:
        return {
            (item["path"], item["line"], item["tool"], item["class"])
            for item in self.report()["findings"]  # type: ignore[union-attr]
        }


class FixtureTests(WorkspaceCase):
    def test_gate_sdk_shape_reports_ranges_and_pre_commit_drift(self) -> None:
        self.stage("gate-sdk-shape")
        proc = self.run_action()
        self.assertEqual(0, proc.returncode, proc.stderr)
        found = self.findings()
        self.assertIn(("pyproject.toml", 31, "ruff", "range_admits_lock"), found)
        self.assertIn(("pyproject.toml", 27, "mypy", "range_admits_lock"), found)
        self.assertIn((".pre-commit-config.yaml", 14, "ruff", "exact_drift"), found)
        self.assertIn((".pre-commit-config.yaml", 21, "mypy", "exact_drift"), found)
        self.assertEqual("drift", self.report()["status"])
        self.assertIn(
            "::warning file=.pre-commit-config.yaml,line=14::ruff v0.15.20",
            proc.stdout,
        )

    def test_cursor_governance_excerpt_reports_its_pre_commit_drift(self) -> None:
        self.stage("cursor-governance")
        proc = self.run_action()
        self.assertEqual(0, proc.returncode, proc.stderr)
        report = self.report()
        drift = {
            (item["path"], item["tool"], item["declared"])
            for item in report["findings"]  # type: ignore[union-attr]
            if item["class"] == "exact_drift"
        }
        self.assertEqual(
            {
                ("pyproject.toml", "pre-commit", "==4.6.2"),
                ("requirements.txt", "pre-commit", "==4.6.2"),
                ("uv.lock", "pre-commit", "4.6.2"),
                # bandit and pip-audit are Core-owned since AGENTS.md §26
                # (security.yml runs them at the lock version), so the
                # excerpt's own pins are drift from Core's lock.
                ("pyproject.toml", "bandit", "==1.9.4"),
                ("pyproject.toml", "pip-audit", "==2.10.1"),
                # pytest-xdist is Core-owned since 2026-12-29. The excerpt is
                # older than Cursor-Governance's own move to 3.9.0, the
                # version Core locks.
                ("pyproject.toml", "pytest-xdist", "==3.8.0"),
                ("requirements.txt", "pytest-xdist", "==3.8.0"),
            },
            drift,
        )
        matches = {
            (item["path"], item["tool"])
            for item in report["findings"]  # type: ignore[union-attr]
            if item["class"] == "exact_match"
        }
        self.assertIn((".pre-commit-config.yaml", "ruff"), matches)
        self.assertIn(("biome.json", "biome"), matches)
        self.assertIn(("uv.lock", "ruff"), matches)
        # pytest-cov is not pytest; normalised names must not alias.
        tools = {item["tool"] for item in report["findings"]}  # type: ignore[union-attr]
        self.assertNotIn("pytest-cov", tools)

    def test_empty_workspace_is_not_applicable(self) -> None:
        proc = self.run_action()
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual("not_applicable", self.report()["status"])
        self.assertEqual([], self.report()["findings"])

    def test_report_is_deterministic(self) -> None:
        self.stage("cursor-governance")
        self.run_action()
        first = (self.workspace / REPORT).read_bytes()
        self.run_action()
        self.assertEqual(first, (self.workspace / REPORT).read_bytes())
        self.assertNotIn(str(self.workspace), first.decode("utf-8"))


class ClassificationTests(WorkspaceCase):
    def test_pip_in_a_consumer_lock_is_checked(self) -> None:
        """pip is a Core-owned tool: a consumer lock that resolved it (for
        example through pip-audit's pip-api) at another version is drift."""
        pip = LOCK["pip"]
        self.write(
            "uv.lock",
            "version = 1\n\n"
            "[[package]]\n"
            'name = "pip"\n'
            'version = "26.3"\n'
            "\n"
            "[[package]]\n"
            'name = "pip-api"\n'
            'version = "0.0.34"\n',
        )
        self.write("requirements-dev.txt", f"pip=={pip}\n")
        proc = self.run_action()
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual(
            {
                ("requirements-dev.txt", 1, "pip", "exact_match"),
                ("uv.lock", 5, "pip", "exact_drift"),
            },
            self.findings(),
        )
        self.assertEqual("drift", self.report()["status"])
        self.assertIn(
            f"::warning file=uv.lock,line=5::pip 26.3 [exact_drift] — Core lock is {pip}",
            proc.stdout,
        )

    def test_every_class_is_reachable_with_its_line(self) -> None:
        ruff = LOCK["ruff"]
        self.write(
            "requirements-dev.txt",
            "\n".join(
                [
                    f"ruff=={ruff}",  # 1 exact_match
                    "mypy==0.0.1 \\",  # 2 exact_drift
                    "    --hash=sha256:" + "0" * 64,
                    "pytest>=1.0,<99",  # 4 range_admits_lock
                    "semgrep<1.0",  # 5 range_excludes_lock
                    "pre-commit",  # 6 unpinned
                    "ruff @ https://example.invalid/ruff.whl",  # 7 unparseable
                    "requests==2.0.0",  # not a Core-owned tool
                ]
            )
            + "\n",
        )
        proc = self.run_action()
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual(
            {
                ("requirements-dev.txt", 1, "ruff", "exact_match"),
                ("requirements-dev.txt", 2, "mypy", "exact_drift"),
                ("requirements-dev.txt", 4, "pytest", "range_admits_lock"),
                ("requirements-dev.txt", 5, "semgrep", "range_excludes_lock"),
                ("requirements-dev.txt", 6, "pre-commit", "unpinned"),
                ("requirements-dev.txt", 7, "ruff", "unparseable"),
            },
            self.findings(),
        )
        self.assertIn("::notice file=requirements-dev.txt,line=6::", proc.stdout)

    def test_pep440_operators(self) -> None:
        lock = "1.171.0"
        cases = {
            "==1.171.0": "exact_match",
            "==1.170.0": "exact_drift",
            ">=1.100,<2": "range_admits_lock",
            ">=1.100.0,<2.0.0": "range_admits_lock",
            "~=1.171": "range_admits_lock",
            "~=1.170.0": "range_excludes_lock",
            "==1.171.*": "range_admits_lock",
            "!=1.171.0": "range_excludes_lock",
            ">2": "range_excludes_lock",
            "": "unpinned",
            "==latest": "unparseable",
        }
        for spec, expected in cases.items():
            with self.subTest(spec=spec):
                self.assertEqual(expected, align.classify_pep440(spec, lock)[0])

    def test_npm_ranges(self) -> None:
        lock = "2.5.8"
        cases = {
            "2.5.8": "exact_match",
            "=2.5.5": "exact_drift",
            "^2.5.5": "range_admits_lock",
            "^2.6.0": "range_excludes_lock",
            "~2.5.0": "range_admits_lock",
            "~2.4.0": "range_excludes_lock",
            ">=2.0.0 <3.0.0": "range_admits_lock",
            "*": "unpinned",
            "latest": "unpinned",
            "^2.5.5 || ^3": "unparseable",
        }
        for spec, expected in cases.items():
            with self.subTest(spec=spec):
                self.assertEqual(expected, align.classify_npm(spec, lock))

    def test_biome_schema_and_package_json(self) -> None:
        self.write(
            "biome.jsonc",
            '// comment\n{\n  "$schema": "https://biomejs.dev/schemas/2.5.5/schema.json"\n}\n',
        )
        self.write(
            "package.json",
            '{\n  "devDependencies": {\n    "@biomejs/biome": "^2.5.5"\n  }\n}\n',
        )
        self.run_action()
        self.assertEqual(
            {
                ("biome.jsonc", 3, "biome", "exact_drift"),
                ("package.json", 3, "biome", "range_admits_lock"),
            },
            self.findings(),
        )

    def test_pyproject_tables_and_include_groups(self) -> None:
        self.write(
            "pyproject.toml",
            "\n".join(
                [
                    "[project]",
                    'name = "x"',
                    'version = "0"',
                    "",
                    "[dependency-groups]",
                    'lint = ["ruff==0.1.0"]',
                    'dev = [{include-group = "lint"}, "pytest>=1"]',
                    "",
                    "[tool.uv]",
                    'dev-dependencies = ["mypy<1"]',
                ]
            )
            + "\n",
        )
        self.run_action()
        self.assertEqual(
            {
                ("pyproject.toml", 6, "ruff", "exact_drift"),
                ("pyproject.toml", 7, "pytest", "range_admits_lock"),
                ("pyproject.toml", 10, "mypy", "range_excludes_lock"),
            },
            self.findings(),
        )


class MalformedConsumerDataTests(WorkspaceCase):
    """Malformed consumer files are findings; the advisory job never crashes."""

    def assert_unparseable(self, path: str) -> None:
        proc = self.run_action()
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        classes = {
            (item["path"], item["class"])
            for item in self.report()["findings"]  # type: ignore[union-attr]
        }
        self.assertIn((path, "unparseable"), classes)

    def test_pyproject_with_non_table_sections(self) -> None:
        for text in (
            'project = "broken"\n',
            "tool = 1\n",
            '[project]\noptional-dependencies = "x"\n',
            "[tool]\nuv = []\n",
            '[dependency-groups]\ndev = "ruff==0.1.0"\n',
            "dependency-groups = [1]\n",
        ):
            with self.subTest(text=text):
                self.write("pyproject.toml", text)
                self.assert_unparseable("pyproject.toml")

    def test_malformed_tables_do_not_hide_valid_declarations(self) -> None:
        self.write(
            "pyproject.toml",
            'tool = 1\n[dependency-groups]\nlint = ["ruff==0.1.0"]\n',
        )
        self.run_action()
        self.assertEqual(
            {
                ("pyproject.toml", 1, "*", "unparseable"),
                ("pyproject.toml", 3, "ruff", "exact_drift"),
            },
            self.findings(),
        )

    def test_package_json_that_is_not_an_object(self) -> None:
        for text in ("[]\n", '"x"\n', "{not json\n"):
            with self.subTest(text=text):
                self.write("package.json", text)
                self.assert_unparseable("package.json")

    def test_non_utf8_files(self) -> None:
        for name in (
            "requirements.txt",
            "uv.lock",
            ".pre-commit-config.yaml",
            "biome.json",
            "pyproject.toml",
            "package.json",
        ):
            with self.subTest(name=name):
                (self.workspace / name).write_bytes(b"ruff==\xff\xfe\n")
                self.assert_unparseable(name)
                (self.workspace / name).unlink()


class ContainmentTests(WorkspaceCase):
    def test_symlink_out_of_the_workspace_is_never_read(self) -> None:
        outside = self.tmp / "outside.txt"
        outside.write_text("ruff==0.0.1\n", encoding="utf-8")
        (self.workspace / "requirements.txt").symlink_to(outside)
        (self.workspace / "pyproject.toml").symlink_to(outside)
        proc = self.run_action()
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual([], self.report()["findings"])

    def test_symlinked_report_directory_cannot_write_outside(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.workspace / ".l9").symlink_to(outside, target_is_directory=True)
        proc = self.run_action()
        self.assertEqual(2, proc.returncode)
        self.assertEqual([], sorted(outside.rglob("*")))

    def test_output_outside_the_workspace_is_refused(self) -> None:
        proc = self.run_action("--output", "../escape.json")
        self.assertEqual(2, proc.returncode)
        self.assertFalse((self.tmp / "escape.json").exists())

    def test_unreadable_core_lock_is_a_contract_failure(self) -> None:
        copy = self.tmp / "core" / "actions"
        shutil.copytree(ACTION, copy / "check-toolchain-alignment")
        (copy / "install-consumer-ci").mkdir()
        env = dict(os.environ)
        env["GITHUB_WORKSPACE"] = str(self.workspace)
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                str(copy / "check-toolchain-alignment" / "align.py"),
            ],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(3, proc.returncode, proc.stderr)
        self.assertIn("unreadable", proc.stderr)


class SurfaceTests(WorkspaceCase):
    """Interpreter, workflow, uv and gitleaks declarations (L2h)."""

    def put(self, relative: str, text: str) -> None:
        path = self.workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def classes(self) -> set[tuple[str, int, str, str]]:
        proc = self.run_action()
        self.assertEqual(0, proc.returncode, proc.stderr)
        return self.findings()

    def test_requires_python_that_admits_an_older_minor_is_drift(self) -> None:
        self.put(
            "pyproject.toml", '[project]\nname = "x"\nrequires-python = ">=3.11"\n'
        )
        self.assertEqual(
            {("pyproject.toml", 3, "python", "range_admits_older")}, self.classes()
        )
        self.assertIn("range_admits_older", align.DRIFT)

    def test_requires_python_bounded_to_the_locked_minor_is_clean(self) -> None:
        for spec in (">=3.12", ">=3.12,<3.13"):
            with self.subTest(spec=spec):
                self.put(
                    "pyproject.toml",
                    f'[project]\nname = "x"\nrequires-python = "{spec}"\n',
                )
                self.assertEqual(
                    {("pyproject.toml", 3, "python", "range_admits_lock")},
                    self.classes(),
                )

    def test_requires_python_older_minor_behind_an_exclusion_is_drift(self) -> None:
        # One probed sentinel is not enough: each spec still admits an older minor.
        for spec in (">=3.10,!=3.11.*", ">=3.11,!=3.11.99"):
            with self.subTest(spec=spec):
                kind, _ = align.classify_requires_python(spec, LOCK["python"])
                self.assertEqual("range_admits_older", kind)
        for spec in (">=3.12", ">=3.12,<3.13", "~=3.12.0"):
            with self.subTest(spec=spec):
                kind, _ = align.classify_requires_python(spec, LOCK["python"])
                self.assertEqual("range_admits_lock", kind)

    def test_python_version_file(self) -> None:
        self.put(".python-version", "3.11\n")
        self.assertEqual(
            {(".python-version", 1, "python", "exact_drift")}, self.classes()
        )
        self.put(".python-version", LOCK["python"] + "\n")
        self.assertEqual(
            {(".python-version", 1, "python", "exact_match")}, self.classes()
        )

    def test_workflow_python_versions(self) -> None:
        self.put(
            ".github/workflows/ci.yml",
            "\n".join(
                [
                    "jobs:",  # 1
                    "  a:",  # 2
                    "    steps:",  # 3
                    "      - uses: actions/setup-python@" + "0" * 40,  # 4
                    "        with:",  # 5
                    '          python-version: "3.11"',  # 6 drift
                    "      - with:",  # 7
                    "          python-version: ${{ matrix.python }}",  # 8 skipped
                    "env:",  # 9
                    "  PYTHON_VERSION: '3.12'",  # 10 admits the lock
                    "  X: ${{ vars.PY || '3.13' }}",  # 11 not a python key
                    "      - with:",  # 12
                    "          python-version: ${{ vars.PY || '3.10' }}",  # 13
                ]
            )
            + "\n",
        )
        self.assertEqual(
            {
                (".github/workflows/ci.yml", 6, "python", "exact_drift"),
                (".github/workflows/ci.yml", 10, "python", "range_admits_lock"),
                (".github/workflows/ci.yml", 13, "python", "exact_drift"),
            },
            self.classes(),
        )

    def test_workflow_pip_install_pins(self) -> None:
        self.put(
            ".github/workflows/lint.yml",
            "jobs:\n  a:\n    steps:\n"
            f"      - run: pip install ruff=={LOCK['ruff']} mypy==0.0.1 requests==2.0\n"
            "      - run: echo ruff==0.0.1\n",
        )
        self.assertEqual(
            {
                (".github/workflows/lint.yml", 4, "ruff", "exact_match"),
                (".github/workflows/lint.yml", 4, "mypy", "exact_drift"),
            },
            self.classes(),
        )

    def test_setup_uv_and_uv_version_env(self) -> None:
        self.put(
            ".github/workflows/uv.yml",
            "\n".join(
                [
                    "env:",  # 1
                    "  UV_VERSION: 0.0.1",  # 2
                    "jobs:",  # 3
                    "  a:",  # 4
                    "    steps:",  # 5
                    "      - uses: astral-sh/setup-uv@" + "0" * 40,  # 6
                    "        with:",  # 7
                    f"          version: {LOCK['uv']}",  # 8
                    "      - uses: actions/setup-node@" + "0" * 40,  # 9
                    "        with:",  # 10
                    "          version: 9.9.9",  # 11 not uv
                ]
            )
            + "\n",
        )
        found = self.classes()
        self.assertEqual(
            {
                (".github/workflows/uv.yml", 2, "uv", "exact_drift"),
                (".github/workflows/uv.yml", 8, "uv", "exact_match"),
            },
            {f for f in found if f[2] == "uv"},
        )
        self.assertNotIn((".github/workflows/uv.yml", 11, "uv", "exact_drift"), found)

    def test_gitleaks_env_and_release_url(self) -> None:
        RELEASES = "https://github.com/gitleaks/gitleaks/releases/download"
        self.put(
            ".github/workflows/secrets.yml",
            "\n".join(
                [
                    "env:",  # 1
                    "  GITLEAKS_VERSION: 8.18.4",  # 2
                    "jobs:",  # 3
                    "  a:",  # 4
                    "    steps:",  # 5
                    f"      - run: curl -sSL {RELEASES}/v{LOCK['gitleaks']}/x.tar.gz",  # 6
                    f"      - run: curl {RELEASES}/v${{GITLEAKS_VERSION}}/x.tar.gz",  # 7
                ]
            )
            + "\n",
        )
        self.assertEqual(
            {
                (".github/workflows/secrets.yml", 2, "gitleaks", "exact_drift"),
                (".github/workflows/secrets.yml", 6, "gitleaks", "exact_match"),
            },
            self.classes(),
        )

    def test_gitleaks_shell_assignment_in_a_run_block(self) -> None:
        self.put(
            ".github/workflows/scan.yml",
            "\n".join(
                [
                    "jobs:",  # 1
                    "  a:",  # 2
                    "    steps:",  # 3
                    "      - run: |",  # 4
                    '          GITLEAKS_VERSION="8.18.4"',  # 5
                    f"          export GITLEAKS_VERSION={LOCK['gitleaks']}",  # 6
                    '          echo "${GITLEAKS_VERSION}"',  # 7
                ]
            )
            + "\n",
        )
        self.assertEqual(
            {
                (".github/workflows/scan.yml", 5, "gitleaks", "exact_drift"),
                (".github/workflows/scan.yml", 6, "gitleaks", "exact_match"),
            },
            self.classes(),
        )

    def test_nested_bootstrap_requirement_files(self) -> None:
        self.put("tools/deps/uv-bootstrap.txt", "uv==0.0.1\n")
        self.put(".venv/lib/requirements.txt", "ruff==0.0.1\n")
        self.assertEqual(
            {("tools/deps/uv-bootstrap.txt", 1, "uv", "exact_drift")},
            self.classes(),
        )


class MakefileSurfaceTests(SurfaceTests):
    """Tool installs pinned in ``Makefile`` / ``Repo.mk`` recipes (housekeeping H3).

    The two witnesses are the real recipe lines the report missed:
    l9-conformance ``Repo.mk:9`` at ``42dcd69a`` and l9-assurance ``Repo.mk:30``
    at ``42fd8d57``.
    """

    CONFORMANCE = (
        "\t@command -v uv >/dev/null 2>&1 || "
        "python3 -m pip install --only-binary=:all: uv==0.12.1\n"
    )
    ASSURANCE = '\t@"$(BIN)/pip" install --quiet "ruff==0.15.5"\n'

    def test_conformance_uv_pin_in_repo_mk_is_drift(self) -> None:
        self.put("Repo.mk", "repo-setup:\n" + self.CONFORMANCE)
        self.assertEqual({("Repo.mk", 2, "uv", "exact_drift")}, self.classes())
        self.assertEqual("drift", self.report()["status"])

    def test_assurance_ruff_pin_in_repo_mk_turns_aligned_into_drift(self) -> None:
        self.put(
            "pyproject.toml",
            '[project]\nname = "x"\n\n[dependency-groups]\n'
            f'dev = ["ruff=={LOCK["ruff"]}"]\n',
        )
        self.assertEqual({("pyproject.toml", 5, "ruff", "exact_match")}, self.classes())
        self.assertEqual("aligned", self.report()["status"])
        self.put("Repo.mk", "venv:\n" + self.ASSURANCE)
        self.assertEqual(
            {
                ("pyproject.toml", 5, "ruff", "exact_match"),
                ("Repo.mk", 2, "ruff", "exact_drift"),
            },
            self.classes(),
        )
        self.assertEqual("drift", self.report()["status"])

    def test_locked_install_pins_stay_aligned(self) -> None:
        self.put(
            "Makefile",
            "\n".join(
                [
                    "setup:",  # 1
                    f"\tpython3 -m pip install uv=={LOCK['uv']}",  # 2
                    f"\tuv pip install 'ruff=={LOCK['ruff']}' requests==2.0",  # 3
                    f"\tuv tool install pre-commit=={LOCK['pre-commit']}",  # 4
                    f"\tuv tool install mypy@{LOCK['mypy']}",  # 5
                    "\techo ruff==0.0.1",  # 6 not an install
                    "# pip install mypy==0.0.1",  # 7 make comment
                    "\tpip install x  # ruff==0.0.1",  # 8 shell comment
                ]
            )
            + "\n",
        )
        self.assertEqual(
            {
                ("Makefile", 2, "uv", "exact_match"),
                ("Makefile", 3, "ruff", "exact_match"),
                ("Makefile", 4, "pre-commit", "exact_match"),
                ("Makefile", 5, "mypy", "exact_match"),
            },
            self.classes(),
        )
        self.assertEqual("aligned", self.report()["status"])

    def test_uvx_version_pin_is_checked(self) -> None:
        self.put("Makefile", "lint:\n\tuvx ruff@0.0.1 check .\n")
        self.assertEqual({("Makefile", 2, "ruff", "exact_drift")}, self.classes())

    def test_continued_recipe_lines_keep_the_pin_line(self) -> None:
        self.put(
            "Makefile",
            "\n".join(
                [
                    "setup:",  # 1
                    "\tpython3 -m pip install --quiet \\",  # 2
                    "\t\truff==0.0.1 \\",  # 3
                    f"\t\tuv=={LOCK['uv']}",  # 4
                    "\techo done",  # 5
                ]
            )
            + "\n",
        )
        self.assertEqual(
            {
                ("Makefile", 3, "ruff", "exact_drift"),
                ("Makefile", 4, "uv", "exact_match"),
            },
            self.classes(),
        )

    def test_printed_install_examples_are_not_declarations(self) -> None:
        self.put(
            "Makefile",
            "\n".join(
                [
                    "help:",  # 1
                    '\t@echo "pip install ruff==0.0.1"',  # 2
                    "\tprintf 'uvx ruff@0.0.1\\n'",  # 3
                    "\t@echo run: && pip install mypy==0.0.1",  # 4 the install runs
                ]
            )
            + "\n",
        )
        self.assertEqual({("Makefile", 4, "mypy", "exact_drift")}, self.classes())

    def test_only_root_makefile_and_repo_mk_are_read(self) -> None:
        self.put("tools/Makefile", "x:\n\tpip install ruff==0.0.1\n")
        self.put("GNUmakefile", "x:\n\tpip install ruff==0.0.1\n")
        self.assertEqual(set(), self.classes())


class ActionContractTests(unittest.TestCase):
    def test_action_is_a_local_stdlib_leaf(self) -> None:
        action = yaml.safe_load((ACTION / "action.yml").read_text(encoding="utf-8"))
        self.assertEqual("composite", action["runs"]["using"])
        for step in action["runs"]["steps"]:
            self.assertNotIn("uses", step)
        source = SCRIPT.read_text(encoding="utf-8")
        for module in ("yaml", "packaging", "requests", "toml\n"):
            with self.subTest(module=module):
                self.assertNotIn(f"import {module}", source)

    def test_core_data_is_read_from_the_same_pinned_revision(self) -> None:
        self.assertEqual(
            ROOT
            / ".github"
            / "actions"
            / "install-consumer-ci"
            / "toolchain-lock.json",
            align.LOCK_FILE,
        )
        self.assertTrue(align.TOOLS_FILE.is_file())


if __name__ == "__main__":
    unittest.main()

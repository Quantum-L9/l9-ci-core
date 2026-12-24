"""The organization Python lint check (``.github/actions/run-python-lint``).

Drives the real script and the real Ruff (the toolchain lock's, from the test
environment) on Git repositories built here. Only the PyPI install is replaced.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github" / "actions" / "run-python-lint"
WORKFLOW = ROOT / ".github" / "workflows" / "org-python-lint.yml"
LOCK = ROOT / ".github/actions/install-consumer-ci/toolchain-lock.json"
LOCKED = json.loads(LOCK.read_text(encoding="utf-8"))["ruff"]
SPEC = importlib.util.spec_from_file_location("python_lint", ACTION / "python_lint.py")
assert SPEC
assert SPEC.loader
lint = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lint)

try:
    from ruff.__main__ import find_ruff_bin

    RUFF = Path(find_ruff_bin())
except ImportError:  # Phase 4's bare python3
    RUFF = None

GOOD = "x = 1\n"
LINT = "import os\n"  # F401
UGLY = "x = {  'a':1 }\n"  # formatted differently, no lint finding
CONFIG = "[lint]\nselect = ['F']\n"


@unittest.skipIf(RUFF is None, "ruff is not installed in this interpreter")
class LintTests(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.temp = Path(holder.name).resolve()
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        self.installed: list[str] = []

    def git(self, *arguments: str) -> str:
        environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        return subprocess.run(
            ["git", *identity, *arguments],
            cwd=self.repo,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, files: dict[str, str | None]) -> str:
        for name, text in files.items():
            path = self.repo / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def run_check(self, base: str, **overrides: str) -> tuple[int, str]:
        environment = {
            "L9_LINT_EVENT": "merge_group",
            "L9_LINT_REVISION": self.git("rev-parse", "HEAD"),
            "L9_LINT_BASE": base,
            "RUNNER_TEMP": str(self.temp),
            "GITHUB_STEP_SUMMARY": str(self.temp / "summary.md"),
        } | overrides

        def install(version: str, hashes: list[str], temp: Path) -> Path:
            self.installed.append(version)
            return RUFF

        output = io.StringIO()
        with (
            mock.patch.dict(os.environ, environment),
            # The binary under test is the lock's, whatever the pin says.
            mock.patch.object(lint, "install", install),
            contextlib.redirect_stdout(output),
        ):
            code = lint.main([])
        return code, output.getvalue()

    def change(self, before: dict, after: dict, **overrides: str) -> tuple[int, str]:
        base = self.commit(before)
        self.commit(after)
        return self.run_check(base, **overrides)

    # --- what is judged -----------------------------------------------------
    def test_a_bad_changed_file_fails_at_its_line(self) -> None:
        for text, title in ((LINT, "F401"), (UGLY, "unformatted")):
            with self.subTest(title=title):
                code, output = self.change({"a.py": GOOD}, {"a.py": text})
                self.assertEqual(code, 1, output)
                self.assertRegex(output, rf"::error title=[^,]*{title}[^\n]*a\.py")

    def test_an_unchanged_bad_file_does_not_fail(self) -> None:
        code, output = self.change({"old.py": LINT, "a.py": GOOD}, {"a.py": "y = 2\n"})
        self.assertEqual(code, 0, output)
        self.assertIn("pass: 1 file(s) of the changed files", output)

    def test_a_configuration_change_judges_the_whole_tree(self) -> None:
        table = "[tool.ruff.lint]\nselect = ['F']\n"
        for name, text in (("ruff.toml", CONFIG), ("pyproject.toml", table)):
            with self.subTest(name=name):
                code, output = self.change({"old.py": LINT}, {name: text})
                self.assertEqual(code, 1, output)
                self.assertRegex(output, rf"whole tree \([^)]*{name}")
                self.commit({name: None})

    def test_a_pyproject_change_outside_ruff_does_not(self) -> None:
        code, output = self.change(
            {"old.py": LINT, "pyproject.toml": "[tool.ruff]\n"},
            {"pyproject.toml": "[project]\nname = 'x'\n[tool.ruff]\n"},
        )
        self.assertEqual(code, 0, output)
        self.assertIn("not applicable", output)

    def test_a_pin_change_judges_the_whole_tree(self) -> None:
        pin = "requirements-ci.txt"
        code, output = self.change(
            {"old.py": LINT, pin: "ruff==0.16.1\n"}, {pin: "ruff==0.16.6\n"}
        )
        self.assertEqual(code, 1, output)
        self.assertIn("the Ruff pin moved from 0.16.1 to 0.16.6", output)
        self.assertEqual(self.installed, ["0.16.6"])

    def test_no_python_change_is_not_applicable_and_installs_nothing(self) -> None:
        before = {"a.py": LINT, "b.py": LINT}
        after = {"README.md": "x\n", "docs/x.py": LINT, "b.py": None}
        code, output = self.change(before, after)
        self.assertEqual((code, self.installed), (0, []), output)
        self.assertIn("not applicable", output)
        self.assertIn("not applicable", (self.temp / "summary.md").read_text())

    # --- under which configuration -----------------------------------------
    def test_the_repository_configuration_wins_over_the_preset(self) -> None:
        old_typing = "import typing\n\nx: typing.Optional[int] = None\n"  # UP045
        code, output = self.change({}, {"a.py": old_typing})
        self.assertEqual(code, 1, output)
        self.assertIn("Core's preset", output)
        code, output = self.change(
            {"pkg/ruff.toml": CONFIG}, {"pkg/a.py": old_typing + "y = 1\n"}
        )
        self.assertEqual(code, 0, output)
        self.assertIn("the repository's configuration", output)

    def test_the_repository_exclusions_hold(self) -> None:
        code, output = self.change(
            {"ruff.toml": CONFIG + "\n", ".gitkeep": ""},
            {"ruff.toml": "exclude = ['gen']\n" + CONFIG, "gen/a.py": LINT},
        )
        self.assertEqual(code, 0, output)
        self.assertIn("pass: 0 file(s) of the whole tree", output)
        self.assertIn("1 not judged: the configuration excludes them", output)

    def test_an_unusual_name_never_passes_unjudged(self) -> None:
        """Ruff's list was split at every Unicode line break, so these files
        matched nothing in it, dropped out and were counted as passed."""
        for name in ("a\u2028b.py", "a\x0cb.py", "a\nb.py", "a\rb.py", "a\udcffb.py"):
            with self.subTest(name=name):
                code, output = self.change({"ok.py": GOOD}, {name: LINT})
                self.assertEqual(code, 1, output)
                self.commit({name: None})

    def test_a_broken_pyproject_ruff_never_reads_does_not_fail(self) -> None:
        broken = {"docs/t/pyproject.toml": "[tool.ruff\n", "docs/t/x.py": LINT}
        broken["fixtures/bad/pyproject.toml"] = "[tool.ruff\n"
        for config in ({}, {"ruff.toml": f"exclude = ['fixtures']\n{CONFIG}"}):
            with self.subTest(config=config):
                self.commit(broken | config)
                code, output = self.change({"a.py": GOOD}, {"a.py": "y = 2\n"})
                self.assertEqual(code, 0, output)
                self.assertIn("pass: 1 file(s) of the changed files", output)

    def test_only_the_root_docs_is_out_of_scope(self) -> None:
        code, output = self.change({"ruff.toml": CONFIG}, {"src/docs/a.py": LINT})
        self.assertEqual(code, 1, output)

    def test_a_configured_fix_cannot_repair_its_way_to_a_pass(self) -> None:
        for setting in ("fix", "fix-only"):
            with self.subTest(setting=setting):
                self.commit({"ruff.toml": f"{setting} = true\n{CONFIG}", "a.py": GOOD})
                code, output = self.change({}, {"a.py": LINT})
                self.assertEqual(code, 1, output)

    # --- the base ------------------------------------------------------------
    def test_a_stale_event_base_does_not_charge_the_base_branchs_files(self) -> None:
        stale = self.commit({"a.py": GOOD})
        self.git("checkout", "-q", "-b", "feature")
        head = self.commit({"b.py": GOOD})
        self.git("checkout", "-q", "main")
        self.commit({"others.py": LINT})
        self.git("merge", "-q", "--no-ff", "-m", "merge", "feature")
        event = {"L9_LINT_EVENT": "pull_request", "L9_LINT_HEAD": head}
        code, output = self.run_check(stale, **event)
        self.assertEqual(code, 0, output)
        self.assertIn("pass: 1 file(s) of the changed files", output)

    # --- what it cannot judge is a failure ------------------------------------
    def test_an_unusable_base_fails(self) -> None:
        self.commit({"a.py": GOOD})
        for base in ("", "main", "0" * 40):
            with self.subTest(base=base):
                code, output = self.run_check(base)
                self.assertEqual(code, 1, output)
                self.assertIn("::error title=Python lint::could not judge", output)

    def test_an_unreadable_configuration_fails(self) -> None:
        for name in ("ruff.toml", "pyproject.toml"):
            with self.subTest(name=name):
                code, output = self.change({}, {name: "[tool.ruff\n", "a.py": GOOD})
                self.assertEqual(code, 1, output)
                self.assertIn("could not judge", output)
                self.commit({name: None})

    def test_an_unrecorded_version_or_a_failed_install_fails(self) -> None:
        with self.assertRaisesRegex(lint.Undecidable, "no recorded sha256"):
            lint.digests("0.0.1", "")
        failed = subprocess.CompletedProcess([], 1, "", "hash mismatch")
        with mock.patch.object(lint.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(lint.Undecidable, "hash mismatch"):
                lint.install(LOCKED, ["0" * 64], self.temp)

    def test_an_exit_code_that_contradicts_the_output_fails(self) -> None:
        """Ruff 0.16 changed what `format --check` prints; the next change of
        output must read as a failure, never as nothing found."""
        for step in ("check", "format"):
            with self.subTest(step=step):

                def silent(command, *, step=step):
                    if "--show-files" in command:
                        return 0, str(self.repo / "a.py")
                    return (1, "new words\n") if command[1] == step else (0, "")

                self.commit({"a.py": GOOD})
                with mock.patch.object(lint, "run", silent):
                    with self.assertRaises(lint.Undecidable):
                        lint.judge(RUFF, LOCKED, [], ["a.py"])

    def test_the_ownership_record_names_the_step(self) -> None:
        """AGENTS.md section 90: the check is recorded where Ruff's runs are."""
        manifest = json.loads((LOCK.parent / "tool-ownership.json").read_text())
        (ruff,) = [tool for tool in manifest["tools"] if tool["name"] == "ruff"]
        self.assertIn("org-python-lint.yml", [run["workflow"] for run in ruff["runs"]])


class PinTests(unittest.TestCase):
    def test_every_recorded_version_has_both_architectures(self) -> None:
        recorded = json.loads((ACTION / "ruff-hashes.json").read_text())
        self.assertIn(LOCKED, recorded)
        for version, hashes in recorded.items():
            self.assertEqual(len(set(hashes)), 2, version)
            self.assertTrue(all(len(h) == 64 for h in hashes), version)

    def test_the_pin_order_and_forms(self) -> None:
        forms = [
            ("requirements-ci.txt", "mypy==2.3.0\nruff==0.16.1\n"),
            ("uv.lock", '[[package]]\nname = "ruff"\nversion = "0.16.2"\n'),
            ("requirements/dev.lock", "ruff==0.16.3 --hash=sha256:00\n"),
            ("pyproject.toml", "dev = ['ruff==0.16.4']\n"),
            ("Repo.mk", '\t@pip install "ruff==0.16.5"\n'),
            (
                ".pre-commit-config.yaml",
                "- repo: https://github.com/astral-sh/ruff-pre-commit\n  rev: v0.16.6\n",
            ),
        ]
        for index, (name, text) in enumerate(forms):
            tree = lint.Tree.__new__(lint.Tree)
            present = dict(forms[index:])
            tree.files = sorted(present)
            tree.text = present.__getitem__
            self.assertEqual(tree.pin(), (f"0.16.{index + 1}", name), text)

    def test_the_repository_lock_supplies_an_unrecorded_versions_digests(self) -> None:
        wheel = f'{{ url = "u", hash = "sha256:{"a" * 64}" }}'
        lock = f'[[package]]\nname = "ruff"\nversion = "9.9.9"\nwheels = [{wheel}]\n'
        self.assertEqual(lint.digests("9.9.9", lock), ["a" * 64])


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    def test_it_is_read_only_and_runs_on_every_pull_request(self) -> None:
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        triggers = self.workflow[True]
        self.assertEqual(set(triggers), {"pull_request", "merge_group"})
        self.assertEqual(set(triggers["pull_request"]), {"types"})
        (job,) = self.workflow["jobs"].values()
        self.assertEqual(job["name"], "Python lint (central Core)")
        # A skipped job reports success, so nothing here may skip.
        self.assertNotIn("if", job)
        self.assertFalse([step for step in job["steps"] if "if" in step])

    def test_the_action_needs_no_repository_contract(self) -> None:
        source = (ACTION / "python_lint.py").read_text(encoding="utf-8")
        self.assertNotIn("repo-workflow", source)


if __name__ == "__main__":
    unittest.main()

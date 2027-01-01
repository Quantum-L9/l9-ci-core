"""CI-CLASS: diff-derived pull-request classes for org CI (AGENTS.md §59).

Spec: docs/campaigns/ci-core-analyze-01/lanes/CI-CLASS-spec.md. The classifier
is ``tools/pr_class.py``; Core's switch and per-repository policy are
``.l9/pr-classes.json``; every org-ci job runs the same class step.

These tests hold the classifier's refusals (spec section 7), its fail-closed
cases, the kill switch, the CodeQL short-circuit, the lean acceptance of
``Enforce repository verification``, and the off-by-default proof: with the
shipped configuration every org-ci step runs exactly as it did before.
"""

from __future__ import annotations

import copy
import functools
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import pr_class  # noqa: E402

ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
CONFIG = ROOT / ".l9" / "pr-classes.json"
REPO = "Quantum-L9/Example"
JOBS = (
    "scanners",
    "codeql",
    "analyze",
)
LEAN = "steps.pr_class.outputs.lean != 'true'"
SHORT = "steps.pr_class.outputs.codeql != 'short'"


def _git(root: Path, *args: str, stdin: bytes | None = None) -> str:
    # Throwaway commits: never signed, whatever the developer's git signs, and no
    # background maintenance that could still hold a lock while a test copies them.
    settings = ("-c", "commit.gpgsign=false", "-c", "maintenance.auto=false")
    completed = subprocess.run(
        ["git", *settings, "-C", str(root), *args],
        check=True,
        capture_output=True,
        input=stdin,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        },
    )
    return completed.stdout.decode().strip()


class Repo:
    """A throwaway git repository with a base commit."""

    def __init__(self, directory: Path) -> None:
        self.root = directory
        _git(self.root, "init", "-q", "-b", "main")
        self.write("README.md", "# Example\n")
        self.write("src/app.py", "print('app')\n")
        self.base = self.commit("base")

    def copy(self, directory: Path) -> Repo:
        """An independent repository at ``directory`` with this one's history."""
        shutil.copytree(self.root, directory, dirs_exist_ok=True)
        clone = object.__new__(Repo)
        clone.root, clone.base = directory, self.base
        return clone

    def write(self, path: str, text: str, mode: int | None = None) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        if mode is not None:
            target.chmod(mode)

    def commit(self, message: str) -> str:
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "--allow-empty", "-m", message)
        return _git(self.root, "rev-parse", "HEAD")


def write_config(
    directory: Path,
    mode: str = "on",
    *,
    kill_switch: bool = False,
    docs: tuple[str, ...] = ("docs/**", "README.md"),
    code_docs: tuple[str, ...] = (),
    test_roots: tuple[str, ...] = ("tests/**",),
    repository: str = REPO,
) -> Path:
    path = directory / "pr-classes.json"
    path.write_text(
        json.dumps(
            {
                "schema": "l9.pr-classes/v1",
                "kill_switch": kill_switch,
                "repositories": {
                    repository: {
                        "mode": mode,
                        "docs_allowlist": list(docs),
                        "code_docs": list(code_docs),
                        "test_roots": list(test_roots),
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return path


class RepoCase(unittest.TestCase):
    """The base repository, built once per class; every test changes its own copy."""

    built: Repo

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.built = Repo(Path(directory.name))

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = self.built.copy(self.tmp / "repo")


class ClassifierCase(RepoCase):
    def setUp(self) -> None:
        super().setUp()
        self.config = write_config(self.tmp)

    def classify(
        self,
        head: str | None = None,
        *,
        event: str = "pull_request",
        base: str | None = None,
        labels: tuple[str, ...] = (),
        config: Path | None = None,
        repository: str = REPO,
    ) -> pr_class.Result:
        return pr_class.classify(
            self.repo.root,
            config or self.config,
            repository,
            event,
            self.repo.base if base is None else base,
            head or _git(self.repo.root, "rev-parse", "HEAD"),
            labels,
        )

    def assert_full(self, result: pr_class.Result, pr_class_name: str = "code") -> None:
        self.assertEqual(pr_class_name, result.pr_class, result.reason)
        self.assertFalse(result.lean, result.reason)


class DocsClassTests(ClassifierCase):
    def test_a_docs_change_is_docs_and_lean_when_on(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.commit("docs")
        result = self.classify()
        self.assertEqual("docs", result.pr_class)
        self.assertTrue(result.lean)
        self.assertEqual("all paths allowlisted", result.reason)
        self.assertEqual(1, result.count)
        self.assertEqual("short", result.codeql)

    def test_shadow_records_docs_but_runs_in_full(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.commit("docs")
        result = self.classify(config=write_config(self.tmp, "shadow"))
        self.assertEqual("docs", result.pr_class)
        self.assertEqual("shadow", result.mode)
        self.assertFalse(result.lean)
        self.assertEqual("full", result.codeql)
        self.assertIn(
            "would be no analysed-language file changed", result.codeql_reason
        )

    def test_deleting_a_docs_file_is_docs(self) -> None:
        self.repo.write("docs/old.md", "old\n")
        base = self.repo.commit("add")
        (self.repo.root / "docs" / "old.md").unlink()
        self.repo.commit("delete")
        self.assertEqual("docs", self.classify(base=base).pr_class)

    def test_classes_of_non_docs_changes(self) -> None:
        cases = {
            "tests/test_x.py": "tests",
            "uv.lock": "pin",
            "requirements-ci.txt": "pin",
            "package.json": "pin",
            ".github/workflows/ci.yml": "ci",
            "Makefile": "ci",
            "GNUmakefile": "ci",
            "makefile": "ci",
            "tools/GNUmakefile": "ci",
            "Repo.mk": "ci",
            "src/other.py": "code",
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.repo.write(path, f"# {path}\n")
                head = self.repo.commit(path)
                result = self.classify(
                    head, base=_git(self.repo.root, "rev-parse", "HEAD~1")
                )
                self.assertEqual(expected, result.pr_class, result.reason)
                self.assertFalse(result.lean)

    def test_a_mixed_diff_takes_the_strictest_class(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.write("tests/test_x.py", "x = 1\n")
        self.repo.write("uv.lock", "lock\n")
        self.repo.commit("mixed")
        self.assertEqual("pin", self.classify().pr_class)
        self.repo.write(".github/workflows/ci.yml", "on: push\n")
        self.repo.commit("ci")
        self.assertEqual("ci", self.classify().pr_class)
        self.repo.write("src/new.py", "x = 2\n")
        self.repo.commit("code")
        result = self.classify()
        self.assertEqual("code", result.pr_class)
        self.assertEqual("src/new.py", result.decisive)


class AbuseCaseTests(ClassifierCase):
    """Spec section 7: each abuse case and the refusal that holds it."""

    def test_executable_markdown_is_code(self) -> None:
        self.repo.write("docs/run.md", "echo hi\n", mode=0o755)
        self.repo.commit("exec")
        result = self.classify()
        self.assert_full(result)
        self.assertIn("100755", result.reason)

    def test_shebang_markdown_is_code(self) -> None:
        self.repo.write("docs/run.md", "#!/usr/bin/env bash\necho hi\n")
        self.repo.commit("shebang")
        result = self.classify()
        self.assert_full(result)
        self.assertIn("shebang", result.reason)

    def test_markdown_referenced_by_make_or_workflow_is_code(self) -> None:
        for path, text in (
            ("Makefile", "check:\n\tpython3 docs/check.md\n"),
            (
                ".github/workflows/ci.yml",
                "jobs:\n  a:\n    steps:\n      - run: cat docs/check.md\n",
            ),
            ("build/rules.mk", "x:\n\tcat docs/check.md\n"),
            ("GNUmakefile", "check:\n\tcat docs/check.md\n"),
            ("makefile", "check:\n\tcat docs/check.md\n"),
        ):
            with self.subTest(referrer=path):
                with tempfile.TemporaryDirectory() as directory:
                    repo = self.built.copy(Path(directory))
                    repo.write(path, text)
                    base = repo.commit("referrer")
                    repo.write("docs/check.md", "# not docs\n")
                    head = repo.commit("doc")
                    result = pr_class.classify(
                        repo.root, self.config, REPO, "pull_request", base, head
                    )
                    self.assert_full(result)
                    self.assertIn(
                        "named by a workflow, action or make file", result.reason
                    )

    def test_markdown_under_a_python_package_is_code(self) -> None:
        self.repo.write("docs/pkg/__init__.py", "")
        base = self.repo.commit("package")
        self.repo.write("docs/pkg/data.md", "# data\n")
        self.repo.commit("doc")
        result = self.classify(base=base)
        self.assert_full(result)
        self.assertIn("Python package", result.reason)

    def test_declared_code_docs_are_code(self) -> None:
        config = write_config(self.tmp, code_docs=("docs/contracts/**",))
        self.repo.write("docs/contracts/api.md", "# contract\n")
        self.repo.commit("contract")
        result = self.classify(config=config)
        self.assert_full(result)
        self.assertIn("declared code-docs", result.reason)

    def test_core_code_docs_are_code_even_when_allowlisted(self) -> None:
        config = write_config(self.tmp, docs=("**",))
        self.repo.write("generated/out.md", "generated\n")
        self.repo.commit("generated")
        self.assert_full(self.classify(config=config))

    def test_unlisted_docs_path_is_code(self) -> None:
        self.repo.write("notes/idea.md", "# idea\n")
        self.repo.commit("unlisted")
        result = self.classify()
        self.assert_full(result)
        self.assertIn("not on the docs allowlist", result.reason)

    def test_markdown_extension_alone_means_nothing(self) -> None:
        self.repo.write("src/README.md", "# src\n")
        self.repo.commit("md")
        self.assert_full(self.classify())

    # DOC-CLASS (cg-drain-12-16, l9-ci-core #421): the shadow counter's
    # Cursor-Governance mismatches came from allowlisted docs directories
    # holding files that are not documents.

    def test_data_under_a_docs_directory_is_code(self) -> None:
        # Run 48206228780: Biome formatted docs/**/compiler-queue.json and the
        # full run failed; lean would have skipped Biome's verdict on it.
        self.repo.write("docs/handover/compiler-queue.json", '{"a":1}\n')
        self.repo.commit("json")
        result = self.classify()
        self.assert_full(result)
        self.assertEqual(
            "docs/handover/compiler-queue.json: not a documentation file type",
            result.reason,
        )

    def test_non_documents_under_a_docs_directory_are_code(self) -> None:
        # Archives (#2074, #2136), patches (#1945), source, scripts and
        # configuration were all classed docs by a bare docs/** allowlist.
        for path in (
            "docs/briefs/cto-briefs.zip",
            "docs/lanes/rebind.patch",
            "docs/lanes/change.diff",
            "docs/campaign/decisions.json",
            "docs/campaign/state.yaml",
            "docs/campaign/rows.csv",
            "docs/tools/helper.py",
            "docs/tools/run.sh",
            "docs/LICENSE",
        ):
            with self.subTest(path=path):
                self.repo.write(path, "x\n")
                head = self.repo.commit(path)
                result = self.classify(
                    head, base=_git(self.repo.root, "rev-parse", "HEAD~1")
                )
                self.assert_full(result)
                self.assertIn("not a documentation file type", result.reason)

    def test_documents_under_a_docs_directory_stay_docs(self) -> None:
        for path in (
            "docs/guide.md",
            "docs/GUIDE.MD",
            "docs/notes/decisions.txt",
            "docs/manual.rst",
            "docs/manual.adoc",
            "docs/img/flow.png",
            "docs/img/photo.jpeg",
        ):
            with self.subTest(path=path):
                self.repo.write(path, "x\n")
                head = self.repo.commit(path)
                result = self.classify(
                    head, base=_git(self.repo.root, "rev-parse", "HEAD~1")
                )
                self.assertEqual("docs", result.pr_class, result.reason)

    def test_a_document_beside_data_is_code(self) -> None:
        # #2136: Markdown alongside campaign.json, decisions.json and a zip.
        self.repo.write("docs/campaign/STATE.md", "# state\n")
        self.repo.write("docs/campaign/campaign.json", "{}\n")
        self.repo.commit("mixed")
        result = self.classify()
        self.assert_full(result)
        self.assertEqual("docs/campaign/campaign.json", result.decisive)

    def test_rename_code_to_docs_is_code(self) -> None:
        (self.repo.root / "docs").mkdir()
        _git(self.repo.root, "mv", "src/app.py", "docs/app.md")
        self.repo.commit("rename")
        result = self.classify()
        self.assert_full(result)
        self.assertEqual("src/app.py", result.decisive)

    def test_symlink_is_code(self) -> None:
        (self.repo.root / "docs").mkdir()
        (self.repo.root / "docs" / "link.md").symlink_to("../src/app.py")
        self.repo.commit("symlink")
        result = self.classify()
        self.assert_full(result)
        self.assertIn("120000", result.reason)
        self.assertEqual("full", result.codeql)

    def test_submodule_is_code(self) -> None:
        sha = self.repo.base
        _git(
            self.repo.root,
            "update-index",
            "--add",
            "--cacheinfo",
            f"160000,{sha},docs/sub",
        )
        _git(self.repo.root, "commit", "-q", "-m", "submodule")
        result = self.classify()
        self.assert_full(result)
        self.assertIn("160000", result.reason)

    def test_class_is_recomputed_over_full_range(self) -> None:
        self.repo.write("src/late.py", "x = 1\n")
        self.repo.commit("code first")
        self.repo.write("docs/guide.md", "# Guide\n")
        last = self.repo.commit("docs last")
        # The last commit alone is docs; the run's range is not.
        self.assertEqual(
            "docs",
            self.classify(base=_git(self.repo.root, "rev-parse", "HEAD~1")).pr_class,
        )
        self.assert_full(self.classify(last))

    def test_mixed_merge_group_is_code(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.write("src/feature.py", "x = 1\n")
        self.repo.commit("group")
        self.assert_full(self.classify(event="merge_group"))

    def test_an_all_docs_merge_group_is_docs(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.commit("group")
        self.assertEqual("docs", self.classify(event="merge_group").pr_class)

    def test_label_cannot_lower_class(self) -> None:
        self.repo.write("src/feature.py", "x = 1\n")
        self.repo.commit("code")
        result = self.classify(labels=("ci:docs", "docs"))
        self.assert_full(result)
        self.assertTrue(any("ci:docs ignored" in note for note in result.notes))

    def test_label_ci_full_raises_docs_to_code(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.commit("docs")
        result = self.classify(labels=("ci:full",))
        self.assert_full(result)
        self.assertEqual("label ci:full", result.reason)
        self.assertEqual("full", result.codeql)

    def test_unreadable_base_is_code(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.commit("docs")
        for base in ("", "0" * 40, "abc", "f" * 40):
            with self.subTest(base=base):
                result = self.classify(base=base)
                self.assert_full(result)
                self.assertEqual("full", result.codeql)

    def test_classifier_config_change_is_not_docs(self) -> None:
        config = write_config(self.tmp, docs=("**",))
        for path, expected in (
            (".l9/pr-classes.json", "ci"),
            ("tools/pr_class.py", "code"),
        ):
            with self.subTest(path=path):
                self.repo.write(path, "{}\n")
                head = self.repo.commit(path)
                result = self.classify(
                    head,
                    base=_git(self.repo.root, "rev-parse", "HEAD~1"),
                    config=config,
                )
                self.assertEqual(expected, result.pr_class, result.reason)
                self.assertFalse(result.lean)


class BaseFetchTests(unittest.TestCase):
    """CI-CLASS-BASE-FETCH: a base the clone lacks is fetched before classifying.

    Evidence: Cursor-Governance org-ci run 46905272656 (#1372 at bc65e94b), job
    analyze, classed code with "base 3b01d0c9... is not in this clone": the
    analyze checkout holds the merge commit at depth 2, and the event's base
    sha is not its first parent when the base branch moved meanwhile.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        (self.tmp / "origin").mkdir()
        self.origin = Repo(self.tmp / "origin")
        self.origin.write("docs/guide.md", "# Guide\n")
        self.head = self.origin.commit("docs")
        self.clone = self.tmp / "clone"
        _git(
            self.tmp,
            "clone",
            "-q",
            "--depth=1",
            "--no-local",
            f"file://{self.origin.root}",
            str(self.clone),
        )
        self.config = write_config(self.tmp)

    def classify(self) -> pr_class.Result:
        return pr_class.classify(
            self.clone, self.config, REPO, "pull_request", self.origin.base, self.head
        )

    def present(self, sha: str) -> bool:
        return (
            subprocess.run(
                ["git", "-C", str(self.clone), "cat-file", "-e", f"{sha}^{{commit}}"],
                capture_output=True,
                check=False,
            ).returncode
            == 0
        )

    def test_an_absent_base_is_fetched_and_the_diff_classified(self) -> None:
        self.assertFalse(self.present(self.origin.base), "the clone lacks the base")
        result = self.classify()
        self.assertTrue(self.present(self.origin.base), "the base was fetched")
        self.assertEqual("docs", result.pr_class, result.reason)
        self.assertTrue(result.lean)

    def test_a_failed_fetch_is_code_with_the_fetch_exit_as_reason(self) -> None:
        _git(self.clone, "remote", "set-url", "origin", str(self.tmp / "gone"))
        result = self.classify()
        self.assertEqual("code", result.pr_class)
        self.assertFalse(result.lean)
        self.assertRegex(result.reason, r"^base fetch failed: \d+$")
        self.assertEqual(result.reason, result.codeql_reason)

    def test_a_base_origin_does_not_have_is_code(self) -> None:
        result = pr_class.classify(
            self.clone, self.config, REPO, "pull_request", "e" * 40, self.head
        )
        self.assertEqual("code", result.pr_class)
        self.assertRegex(result.reason, r"^base fetch failed: \d+$")

    def test_a_present_base_makes_no_fetch(self) -> None:
        _git(self.clone, "fetch", "-q", "--depth=1", "origin", self.origin.base)
        _git(self.clone, "remote", "set-url", "origin", str(self.tmp / "gone"))
        self.assertEqual("docs", self.classify().pr_class)


class FailClosedTests(ClassifierCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.commit("docs")

    def test_an_unclassed_event_is_code(self) -> None:
        for event in ("push", "workflow_dispatch", "schedule", "nightly", ""):
            with self.subTest(event=event):
                result = self.classify(event=event)
                self.assert_full(result)
                self.assertEqual("full", result.codeql)

    def test_an_empty_diff_is_code(self) -> None:
        head = _git(self.repo.root, "rev-parse", "HEAD")
        result = self.classify(head, base=head)
        self.assert_full(result)
        self.assertEqual("empty diff", result.reason)

    def test_a_head_outside_the_clone_is_code(self) -> None:
        self.assert_full(self.classify("e" * 40))

    def test_a_missing_or_malformed_configuration_is_code(self) -> None:
        bad = {
            "missing": None,
            "not json": "{",
            "wrong schema": {"schema": "x", "kill_switch": False, "repositories": {}},
            "unknown key": {
                "schema": "l9.pr-classes/v1",
                "kill_switch": False,
                "repositories": {},
                "default_mode": "on",
            },
            "kill switch not boolean": {
                "schema": "l9.pr-classes/v1",
                "kill_switch": "no",
                "repositories": {},
            },
            "unknown mode": {
                "schema": "l9.pr-classes/v1",
                "kill_switch": False,
                "repositories": {REPO: {"mode": "lean"}},
            },
            "unknown repository key": {
                "schema": "l9.pr-classes/v1",
                "kill_switch": False,
                "repositories": {REPO: {"mode": "on", "skip": ["codeql"]}},
            },
            "absolute glob": {
                "schema": "l9.pr-classes/v1",
                "kill_switch": False,
                "repositories": {REPO: {"mode": "on", "docs_allowlist": ["/docs/**"]}},
            },
        }
        for name, content in bad.items():
            with self.subTest(case=name):
                path = self.tmp / f"{name}.json"
                if content is not None:
                    path.write_text(
                        content if isinstance(content, str) else json.dumps(content),
                        encoding="utf-8",
                    )
                result = self.classify(config=path)
                self.assert_full(result)
                self.assertEqual("full", result.codeql)

    def test_a_repository_not_opted_in_is_code(self) -> None:
        result = self.classify(repository="Quantum-L9/Other")
        self.assert_full(result)
        self.assertEqual("off", result.mode)
        self.assertEqual("repository not opted in", result.reason)

    def test_mode_off_is_code(self) -> None:
        result = self.classify(config=write_config(self.tmp, "off"))
        self.assert_full(result)
        self.assertEqual("full", result.codeql)

    def test_an_unexpected_error_exits_zero_with_class_code(self) -> None:
        output = self.tmp / "out"
        with (
            unittest.mock.patch.object(
                pr_class, "classify", side_effect=RuntimeError("boom")
            ),
            redirect_stdout(io.StringIO()),
        ):
            status = self.main(output)
        self.assertEqual(0, status)
        written = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual("code", written["class"])
        self.assertEqual("false", written["lean"])
        self.assertEqual("full", written["codeql"])
        self.assertIn("classifier error: RuntimeError", written["reason"])

    def test_a_head_that_is_not_the_runs_own_revision_is_code(self) -> None:
        output = self.tmp / "out"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, self.main(output, GITHUB_SHA="a" * 40))
        written = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual("code", written["class"])
        self.assertIn("not this run's own revision", written["reason"])

    def test_a_missing_or_malformed_payload_is_code(self) -> None:
        for name, text in (("absent", None), ("not json", "{"), ("no pr", "{}")):
            with self.subTest(payload=name):
                output = self.tmp / f"out-{name.replace(' ', '-')}"
                payload = self.tmp / f"event-{name.replace(' ', '-')}.json"
                if text is not None:
                    payload.write_text(text, encoding="utf-8")
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(
                        0, self.main(output, GITHUB_EVENT_PATH=str(payload))
                    )
                self.assertIn("class=code\n", output.read_text())

    def test_the_docs_change_is_docs_through_main(self) -> None:
        output = self.tmp / "out"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, self.main(output))
        self.assertIn("class=docs\n", output.read_text())
        self.assertIn("lean=true\n", output.read_text())

    def main(self, output: Path, **overrides: str) -> int:
        head = _git(self.repo.root, "rev-parse", "HEAD")
        payload = self.tmp / "event.json"
        payload.write_text(
            json.dumps({"pull_request": {"base": {"sha": self.repo.base}}}),
            encoding="utf-8",
        )
        env = {
            "PR_CLASS_JOB": "analyze",
            "REPOSITORY": REPO,
            "EVENT_NAME": "pull_request",
            "REVISION": head,
            "GITHUB_SHA": head,
            "GITHUB_EVENT_PATH": str(payload),
            "PR_CLASS_OUTPUT": str(output),
            **overrides,
        }
        return pr_class.main(env, config=self.config, root=self.repo.root)


class EventPayloadTests(ClassifierCase):
    def test_base_and_labels_come_from_the_event_payload(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        head = self.repo.commit("docs")
        payload = self.tmp / "event.json"
        for labels, expected in (([], "docs"), ([{"name": "ci:full"}], "code")):
            with self.subTest(labels=labels):
                payload.write_text(
                    json.dumps(
                        {
                            "pull_request": {
                                "base": {"sha": self.repo.base},
                                "labels": labels,
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                output = self.tmp / f"out-{expected}"
                with redirect_stdout(io.StringIO()):
                    pr_class.main(
                        {
                            "PR_CLASS_JOB": "codeql",
                            "REPOSITORY": REPO,
                            "EVENT_NAME": "pull_request",
                            "REVISION": head,
                            "GITHUB_SHA": head,
                            "GITHUB_EVENT_PATH": str(payload),
                            "PR_CLASS_OUTPUT": str(output),
                        },
                        config=self.config,
                        root=self.repo.root,
                    )
                self.assertIn(f"class={expected}\n", output.read_text())

    def test_a_merge_group_payload_names_its_base(self) -> None:
        payload = self.tmp / "event.json"
        payload.write_text(
            json.dumps({"merge_group": {"base_sha": "b" * 40}}), encoding="utf-8"
        )
        self.assertEqual(
            ("b" * 40, []), pr_class.event_base_and_labels(payload, "merge_group")
        )

    def test_an_unreadable_payload_refuses(self) -> None:
        with self.assertRaises(pr_class.ClassError):
            pr_class.event_base_and_labels(self.tmp / "absent.json", "pull_request")


class KillSwitchTests(ClassifierCase):
    def test_the_kill_switch_turns_every_repository_to_full(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.commit("docs")
        self.assertTrue(self.classify().lean)
        result = self.classify(config=write_config(self.tmp, "on", kill_switch=True))
        self.assert_full(result)
        self.assertEqual("off", result.mode)
        self.assertEqual("full", result.codeql)
        self.assertIn("kill switch", result.reason)

    def test_the_shipped_configuration_has_four_repositories_on(self) -> None:
        """Core, Cursor-Governance, the SDK and the compiler are `on` (founder,
        2026-12-25), each backed by its promotion receipt; the kill switch is off.
        Every other repository is listed `off`, only to declare the test_roots the
        Analyze receipt reads: an `off` entry never changes classification."""
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        self.assertEqual("l9.pr-classes/v1", config["schema"])
        self.assertIs(False, config["kill_switch"])
        modes = {name: entry["mode"] for name, entry in config["repositories"].items()}
        self.assertEqual(
            {
                "Quantum-L9/Cursor-Governance",
                "Quantum-L9/l9-ci-core",
                "Quantum-L9/l9-ci-sdk",
                "Quantum-L9/l9-semantic-compiler-engine",
            },
            {name for name, mode in modes.items() if mode == "on"},
        )
        self.assertEqual({"off", "on"}, set(modes.values()))
        for name, mode in modes.items():
            if mode == "off":
                with self.subTest(repository=name):
                    roots = config["repositories"][name].get("test_roots")
                    self.assertTrue(roots, f"{name} is listed off without test_roots")
        self.assertIn("Quantum-L9/.github", modes)
        self.assertIn("Quantum-L9/l9-state", modes)
        # 2027-01-01: its first nightly had no declared test root to measure by.
        self.assertIn("Quantum-L9/l9-command-center", modes)
        pr_class.load_config(CONFIG)

    def test_the_shipped_configuration_acts_only_where_it_is_on(self) -> None:
        # Lean is for documentation alone; CodeQL is short without analysed code.
        for path, lean, codeql in (
            ("docs/guide.md", True, "short"),
            ("README.md", False, "short"),
            ("src/app.py", False, "full"),
            (".github/workflows/x.yml", False, "full"),
        ):
            with self.subTest(path=path):
                self.repo.write(path, "changed\n")
                head = self.repo.commit(path)
                base = _git(self.repo.root, "rev-parse", "HEAD~1")
                off = self.classify(head, base=base, config=CONFIG, repository=REPO)
                self.assertEqual(
                    ("off", False, "full"), (off.mode, off.lean, off.codeql)
                )
                for repository in (
                    "Quantum-L9/Cursor-Governance",
                    "Quantum-L9/l9-ci-core",
                    "Quantum-L9/l9-ci-sdk",
                    "Quantum-L9/l9-semantic-compiler-engine",
                ):
                    result = self.classify(
                        head, base=base, config=CONFIG, repository=repository
                    )
                    self.assertEqual(
                        ("on", lean, codeql),
                        (result.mode, result.lean, result.codeql),
                        (repository, path),
                    )

    def test_the_shipped_entries_are_lean_for_unread_documentation_only(self) -> None:
        """A docs path is lean; a declared code-docs path is code (a check reads
        it) and runs in full."""
        cases = (
            ("Quantum-L9/l9-ci-core", "docs/a-new-note.md", "docs", True),
            ("Quantum-L9/l9-ci-core", "AGENTS.md", "code", False),
            ("Quantum-L9/l9-ci-core", "docs/campaigns/x/y.md", "code", False),
            # `make check` formats Core's root Markdown, so it is never docs.
            ("Quantum-L9/l9-ci-core", "ROADMAP.md", "code", False),
            ("Quantum-L9/l9-ci-sdk", "docs/a-new-note.md", "docs", True),
            ("Quantum-L9/l9-ci-sdk", "docs/adr/README.md", "code", False),
            (
                "Quantum-L9/l9-semantic-compiler-engine",
                "docs/a-new-note.md",
                "docs",
                True,
            ),
            (
                "Quantum-L9/l9-semantic-compiler-engine",
                "docs/release/v1/RELEASE-NOTES.md",
                "code",
                False,
            ),
            ("Quantum-L9/Cursor-Governance", "docs/memory/note.md", "docs", True),
            # Shadow opt-in 2 (CG-CODE-DOCS = A): only the built shelf of
            # docs/plans is read by a check; an open plan is docs.
            ("Quantum-L9/Cursor-Governance", "docs/plans/p.plan.md", "docs", True),
            (
                "Quantum-L9/Cursor-Governance",
                "docs/plans/BUILT/p.plan.md",
                "code",
                False,
            ),
            ("Quantum-L9/Cursor-Governance", "CLAUDE.md", "code", False),
        )
        for repository, path, expected, would in cases:
            with self.subTest(repository=repository, path=path):
                repo_dir = self.tmp / f"r-{abs(hash((repository, path)))}"
                repo = self.built.copy(repo_dir)
                repo.write(path, "# changed\n")
                head = repo.commit(path)
                result = pr_class.classify(
                    repo.root, CONFIG, repository, "pull_request", repo.base, head
                )
                self.assertEqual((expected, "on"), (result.pr_class, result.mode))
                self.assertEqual((would, "short"), (result.lean, result.codeql))


class CodeqlShortCircuitTests(ClassifierCase):
    def change(self, path: str, text: str = "x\n") -> pr_class.Result:
        self.repo.write(path, text)
        head = self.repo.commit(path)
        return self.classify(head, base=_git(self.repo.root, "rev-parse", "HEAD~1"))

    def test_a_change_without_an_analysed_language_is_short_in_every_class(
        self,
    ) -> None:
        for path, klass in (
            ("docs/guide.md", "docs"),
            ("notes/plan.txt", "code"),
            ("tests/data.csv", "tests"),
            ("requirements-ci.txt", "pin"),
            (".l9/ci.json", "ci"),
        ):
            with self.subTest(path=path):
                result = self.change(path)
                self.assertEqual(klass, result.pr_class)
                self.assertEqual("short", result.codeql, result.codeql_reason)

    def test_an_analysed_language_file_anywhere_runs_full(self) -> None:
        config = write_config(self.tmp, docs=("docs/**",))
        for path in (
            "docs/conf.py",
            "tests/test_a.py",
            "web/app.ts",
            "lib/x.rb",
            "Gemfile",
            "src/Main.java",
            "src/App.cs",
            "src/lib.rs",
            ".github/workflows/ci.yml",
            ".github/dependabot.yml",
            "actions/setup/action.yml",
        ):
            with self.subTest(path=path):
                self.repo.write(path, "x\n")
                head = self.repo.commit(path)
                result = self.classify(
                    head,
                    base=_git(self.repo.root, "rev-parse", "HEAD~1"),
                    config=config,
                )
                self.assertEqual("full", result.codeql, result.codeql_reason)

    def test_javascript_data_files_count_only_where_javascript_is_analysed(
        self,
    ) -> None:
        self.assertEqual("short", self.change("config/settings.json").codeql)
        self.repo.write("web/app.js", "x\n")
        self.repo.commit("javascript")
        self.assertEqual("full", self.change("config/other.yaml").codeql)

    def test_configuration_files_codeql_queries_read_run_full(self) -> None:
        """Audit of #410: a configuration file a CodeQL query reads is a doubt.

        security-extended ships queries whose subject is a configuration file,
        not source: java/spring-boot-exposed-actuators-config (severity error,
        application.properties), the Android manifest queries
        (AndroidManifest.xml), and cs/web/debug-binary,
        cs/web/directory-browse-enabled and cs/empty-password-in-configuration
        (Web.config). GitHub's docs do not say which of these files the
        build-mode-none extractor indexes (UNKNOWN). Spec section 3a sends
        every doubt to the full CodeQL on head and base. So where the language
        is analysed, a change to only such a file must not take the short
        step: that would drop a new error / high result from the gate.
        """
        cases = (
            ("src/Main.java", "src/main/resources/application.properties"),
            ("src/Main.java", "src/main/resources/application.yml"),
            ("src/Main.java", "app/src/main/AndroidManifest.xml"),
            ("src/Main.java", "pom.xml"),
            ("src/Main.java", "src/main/webapp/WEB-INF/web.xml"),
            ("src/App.cs", "Web.config"),
            ("src/App.cs", "src/App/app.config"),
        )
        for source, path in cases:
            with self.subTest(path=path):
                self.repo.write(source, f"source for {path}\n")
                self.repo.commit(f"source {source}")
                result = self.change(path, f"changed {path}\n")
                self.assertEqual("full", result.codeql, result.codeql_reason)

    def test_deleting_a_python_file_runs_full(self) -> None:
        (self.repo.root / "src" / "app.py").unlink()
        self.repo.commit("delete")
        self.assertEqual("full", self.classify().codeql)

    def test_shadow_and_errors_keep_codeql_full(self) -> None:
        self.repo.write("notes/plan.txt", "x\n")
        self.repo.commit("plan")
        self.assertEqual("short", self.classify().codeql)
        self.assertEqual(
            "full", self.classify(config=write_config(self.tmp, "shadow")).codeql
        )
        self.assertEqual("full", self.classify(base="f" * 40).codeql)


# --- the workflow ------------------------------------------------------------


@functools.cache
def _parsed_workflow() -> dict[str, Any]:
    return yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))


def _workflow() -> dict[str, Any]:
    """org-ci.yml, parsed once; every caller gets its own copy."""

    return copy.deepcopy(_parsed_workflow())


def _class_step(job: dict[str, Any]) -> dict[str, Any]:
    steps = [step for step in job["steps"] if step.get("id") == "pr_class"]
    assert len(steps) == 1, steps
    return steps[0]


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = _workflow()

    def test_every_org_ci_job_runs_one_identical_class_step(self) -> None:
        self.assertEqual(set(JOBS), set(self.workflow["jobs"]))
        bodies = set()
        for name in JOBS:
            step = _class_step(self.workflow["jobs"][name])
            self.assertEqual(name, step["env"]["PR_CLASS_JOB"])
            self.assertNotIn("if", step)
            self.assertNotIn("continue-on-error", step)
            env = {
                key: value
                for key, value in step["env"].items()
                if key != "PR_CLASS_JOB"
            }
            bodies.add((step["name"], step["run"], json.dumps(env, sort_keys=True)))
        self.assertEqual(1, len(bodies))

    def test_the_class_step_reads_core_at_the_workflow_revision(self) -> None:
        step = _class_step(self.workflow["jobs"]["analyze"])
        self.assertEqual("${{ github.workflow_sha }}", step["env"]["CORE_SHA"])
        self.assertIn('"${CORE_SHA}:${file}"', step["run"])
        self.assertIn("tools/pr_class.py .l9/pr-classes.json", step["run"])
        self.assertIn(
            'PR_CLASS_OUTPUT="${out}" timeout "${PR_CLASS_TIMEOUT}" python3 -I "${core}/tools/pr_class.py"',
            step["run"],
        )
        self.assertEqual("${{ github.sha }}", step["env"]["REVISION"])
        # The classifier reads Core's switch beside its own tools/ directory.
        self.assertEqual(ROOT / ".l9" / "pr-classes.json", pr_class.CONFIG)

    def test_no_job_is_skipped_by_its_class(self) -> None:
        for name in JOBS:
            with self.subTest(job=name):
                self.assertNotIn(
                    "pr_class", str(self.workflow["jobs"][name].get("if", ""))
                )

    def test_the_class_step_follows_the_checkout(self) -> None:
        for name in JOBS:
            with self.subTest(job=name):
                steps = self.workflow["jobs"][name]["steps"]
                index = [step.get("id") for step in steps].index("pr_class")
                checkout = [
                    i
                    for i, step in enumerate(steps)
                    if str(step.get("name", "")).startswith("Checkout")
                ]
                self.assertTrue(checkout and checkout[0] < index)

    def test_only_these_steps_are_gated_and_only_upward(self) -> None:
        gated = {
            "codeql": {
                "codeql_scope",
                "codeql_install",
                "codeql_analyze",
                "codeql_verdict",
            },
            "analyze": {
                "receipt_reuse",
                "verification_python",
                "verification_venv",
                "apt_archive_cache_dir",
                "apt_archive_cache",
                "repository_verify",
            },
        }
        # RECEIPT-REUSE (AGENTS.md §76): the reuse step itself runs only where
        # verification would, and the steps that only serve verification also
        # skip when it reused a pass. Both conjuncts only narrow LEAN. The push
        # branch (§78) is Core's own push caller only, and also keeps LEAN.
        reuse_step = (
            LEAN + " && inputs.event == '' && (github.event_name == 'pull_request'"
            " || github.event_name == 'merge_group')"
            " || " + LEAN + " && inputs.event == 'push' && github.event_name == 'push'"
        )
        reused = " && steps.receipt_reuse.outputs.reused != 'true'"
        for name in JOBS:
            steps = self.workflow["jobs"][name]["steps"]
            found = set()
            for step in steps:
                condition = str(step.get("if", ""))
                if "pr_class" not in condition:
                    continue
                if condition == "steps.pr_class.outputs.codeql == 'short'":
                    # A report step: it only writes the summary line.
                    self.assertEqual(
                        {"name", "if", "run"} | ({"env"} if "env" in step else set()),
                        set(step),
                    )
                    continue
                expected = SHORT if name == "codeql" else LEAN
                if step.get("id") in ("codeql_install", "codeql_analyze"):
                    # They also need a language the change touches (AGENTS.md §60).
                    expected += " && steps.codeql_scope.outputs.languages != ''"
                if name == "analyze":
                    expected = (
                        reuse_step
                        if step.get("id") == "receipt_reuse"
                        else LEAN + reused
                    )
                self.assertEqual(expected, condition, (name, step.get("id")))
                found.add(step.get("id"))
            self.assertEqual(gated.get(name, set()), found, name)

    def test_analyze_keeps_its_proofs_on_a_lean_run(self) -> None:
        steps = self.workflow["jobs"]["analyze"]["steps"]
        for step in steps:
            if step.get("id") in {
                "runtime",
                "toolchain",
                "consumer",
                "gov",
            } or step.get("name") in {
                "Refuse a pull-request full-suite fallback",
                "Checkout immutable event revision",
                "Judge pull-request test expense",
                "Validate native push event context",
                "Validate consumer waiver pointers",
                "Write central CI summary",
                "Enforce repository verification",
            }:
                with self.subTest(step=step.get("name") or step.get("id")):
                    self.assertNotIn("pr_class", str(step.get("if", "")))

    def test_analyze_exposes_the_class(self) -> None:
        outputs = self.workflow["jobs"]["analyze"]["outputs"]
        self.assertEqual("${{ steps.pr_class.outputs.class }}", outputs["pr-class"])
        self.assertEqual(
            "${{ steps.pr_class.outputs.reason }}", outputs["pr-class-reason"]
        )


def _step(name: str) -> dict[str, Any]:
    for step in _workflow()["jobs"]["analyze"]["steps"]:
        if step.get("name") == name:
            return step
    raise AssertionError(name)


def _bash(
    script: str, env: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script],
        cwd=cwd,
        env={"PATH": os.environ["PATH"], "HOME": str(cwd), **env},
        capture_output=True,
        text=True,
        check=False,
    )


class EnforceLeanAcceptanceTests(unittest.TestCase):
    """OC `Enforce repository verification` accepts exactly the lean docs path."""

    def run_enforce(self, **values: str) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            env = {
                "RUNNER_TEMP": directory,
                "GITHUB_STEP_SUMMARY": str(Path(directory) / "summary"),
                "REPOSITORY_VERIFY_STATUS": "",
                "REPOSITORY_VERIFY_MODE": "",
                "REPOSITORY_VERIFY_FAILURE": "",
                **values,
            }
            return _bash(
                _step("Enforce repository verification")["run"], env, Path(directory)
            )

    def test_a_lean_docs_run_is_class_not_applicable(self) -> None:
        completed = self.run_enforce(
            PR_CLASS="docs", PR_CLASS_LEAN="true", REPOSITORY_VERIFY_OUTCOME="skipped"
        )
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
        self.assertIn("class:not_applicable", completed.stdout)

    def test_nothing_else_reaches_the_lean_branch(self) -> None:
        refused = (
            # non-docs classes, even if a lean output were forged
            {
                "PR_CLASS": "code",
                "PR_CLASS_LEAN": "true",
                "REPOSITORY_VERIFY_OUTCOME": "skipped",
            },
            {
                "PR_CLASS": "tests",
                "PR_CLASS_LEAN": "true",
                "REPOSITORY_VERIFY_OUTCOME": "skipped",
            },
            # docs, but not lean (shadow or off)
            {
                "PR_CLASS": "docs",
                "PR_CLASS_LEAN": "false",
                "REPOSITORY_VERIFY_OUTCOME": "skipped",
            },
            # docs and lean, but verification ran or failed
            {
                "PR_CLASS": "docs",
                "PR_CLASS_LEAN": "true",
                "REPOSITORY_VERIFY_OUTCOME": "failure",
            },
            {
                "PR_CLASS": "docs",
                "PR_CLASS_LEAN": "true",
                "REPOSITORY_VERIFY_OUTCOME": "skipped",
                "REPOSITORY_VERIFY_STATUS": "fail",
            },
            # no class at all: the class step never ran
            {},
        )
        for values in refused:
            with self.subTest(values=values):
                completed = self.run_enforce(**values)
                self.assertNotEqual(0, completed.returncode)
                self.assertNotIn("class:not_applicable", completed.stdout)

    def test_a_verified_run_is_judged_as_before(self) -> None:
        for klass, lean in (("code", "false"), ("docs", "false"), ("", "")):
            with self.subTest(klass=klass):
                completed = self.run_enforce(
                    PR_CLASS=klass,
                    PR_CLASS_LEAN=lean,
                    REPOSITORY_VERIFY_OUTCOME="success",
                    REPOSITORY_VERIFY_STATUS="pass",
                    REPOSITORY_VERIFY_MODE="required",
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertNotIn("class:not_applicable", completed.stdout)


class ClassStepExecutionTests(RepoCase):
    """The class step itself, run with a git that serves Core from this tree."""

    def setUp(self) -> None:
        super().setUp()
        self.repo.write("docs/guide.md", "# Guide\n")
        self.head = self.repo.commit("docs")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()

    def shim(
        self,
        *,
        fetch_fails: bool = False,
        fetch_hangs: bool = False,
        config: Path = CONFIG,
    ) -> None:
        """A git that answers Core's fetch and blob reads from this checkout,
        and records every call it receives against the Core checkout."""

        self.calls = self.tmp / "core-git-calls.log"
        fetch = "sleep 30; exit 0" if fetch_hangs else f"exit {1 if fetch_fails else 0}"

        real = subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        )
        script = self.bin / "git"
        script.write_text(
            "#!/usr/bin/env bash\n"
            f'REAL="{real.stdout.strip()}"\n'
            'if [ "$1" = "-C" ] && [[ "$2" == *l9-ci-core-pr-class ]]; then\n'
            "  shift 2\n"
            f'  echo "$*" >> "{self.calls}"\n'
            '  case "$*" in\n'
            f'    *" fetch "*|fetch*) {fetch} ;;\n'
            "    remote*) exit 0 ;;\n"
            '    cat-file\\ blob\\ *:tools/pr_class.py) cat "'
            + str(ROOT / "tools" / "pr_class.py")
            + '"; exit ;;\n'
            '    cat-file\\ blob\\ *:.l9/pr-classes.json) cat "'
            + str(config)
            + '"; exit ;;\n'
            "  esac\n"
            "  exit 1\n"
            "fi\n"
            'exec "$REAL" "$@"\n',
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def run_step(
        self, event: str = "pull_request", **overrides: str
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
        payload = self.tmp / "event.json"
        payload.write_text(
            json.dumps(
                {"pull_request": {"base": {"sha": self.repo.base}, "labels": []}}
            ),
            encoding="utf-8",
        )
        output = self.tmp / "github_output"
        output.write_text("", encoding="utf-8")
        step = _class_step(_workflow()["jobs"]["analyze"])
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "PR_CLASS_JOB": "analyze",
            "CORE_SHA": "c" * 40,
            "REPOSITORY": REPO,
            "EVENT_NAME": event,
            "REVISION": self.head,
            "GITHUB_SHA": self.head,
            "GITHUB_EVENT_PATH": str(payload),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(self.tmp / "summary"),
            "RUNNER_TEMP": str(self.tmp / "runner"),
            "PR_CLASS_REPOSITORIES": step["env"]["PR_CLASS_REPOSITORIES"],
            "PR_CLASS_TIMEOUT": step["env"]["PR_CLASS_TIMEOUT"],
            **overrides,
        }
        (self.tmp / "runner").mkdir(exist_ok=True)
        completed = subprocess.run(
            ["bash", "-c", step["run"]],
            cwd=self.repo.root,
            env={"HOME": str(self.tmp), **env},
            capture_output=True,
            text=True,
            check=False,
        )
        values = {}
        for line in output.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            values[key] = value
        return completed, values

    def test_the_shipped_configuration_runs_every_step_as_before(self) -> None:
        """Off by default: class code, lean false, CodeQL full, exit 0. Every
        gate added to org-ci.yml is `lean != 'true'`, `codeql != 'short'` or a
        report step on their negation, so each step's condition reduces to its
        condition before CI-CLASS (WorkflowTests), and no step's outcome moves."""

        self.shim()
        for event in ("pull_request", "merge_group", "push", "workflow_dispatch"):
            with self.subTest(event=event):
                completed, values = self.run_step(event)
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual("code", values.get("class"), completed.stdout)
                self.assertEqual("false", values.get("lean"))
                self.assertEqual("full", values.get("codeql"))

    def core_calls(self) -> list[str]:
        if not self.calls.exists():
            return []
        return self.calls.read_text(encoding="utf-8").splitlines()

    def test_a_repository_not_opted_in_makes_no_network_step(self) -> None:
        """REMEDIATE item 1: off pays nothing. The shipped list is empty, so
        every consumer today is class code without touching Core."""

        self.shim(config=write_config(self.tmp))
        for event in ("pull_request", "merge_group"):
            with self.subTest(event=event):
                completed, values = self.run_step(event)
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual("code", values.get("class"))
                self.assertEqual("off", values.get("mode"))
                self.assertEqual("false", values.get("lean"))
                self.assertEqual("full", values.get("codeql"))
                self.assertEqual("repository not opted in", values.get("reason"))
                self.assertEqual([], self.core_calls())
                self.assertNotIn("::warning", completed.stdout)
                self.assertFalse((self.tmp / "runner" / "l9-ci-core-pr-class").exists())

    def test_an_unclassed_event_makes_no_network_step(self) -> None:
        self.shim(config=write_config(self.tmp))
        for event in ("push", "workflow_dispatch", "schedule"):
            with self.subTest(event=event):
                completed, values = self.run_step(event, PR_CLASS_REPOSITORIES=REPO)
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual("code", values.get("class"))
                self.assertEqual(f"event {event} is not classed", values.get("reason"))
                self.assertEqual([], self.core_calls())

    def test_a_hanging_fetch_times_out_to_the_full_body(self) -> None:
        """REMEDIATE item 1: a stalled fetch never reaches the job's timeout."""

        self.shim(fetch_hangs=True, config=write_config(self.tmp))
        completed, values = self.run_step(
            PR_CLASS_REPOSITORIES=REPO, PR_CLASS_TIMEOUT="1"
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("code", values.get("class"))
        self.assertEqual("false", values.get("lean"))
        self.assertEqual("full", values.get("codeql"))
        self.assertEqual("Core fetch timed out after 1 s", values.get("reason"))
        self.assertIn("::warning title=CI-CLASS::", completed.stdout)
        self.assertIn("timed out after 1 s", completed.stdout)

    def test_the_fetch_is_bounded_and_aborts_a_stalled_transfer(self) -> None:
        run = _class_step(_workflow()["jobs"]["analyze"])["run"]
        self.assertIn('timeout "${PR_CLASS_TIMEOUT}" git -C "${core}"', run)
        self.assertIn("http.lowSpeedLimit 1000", run)
        self.assertIn("http.lowSpeedTime 20", run)
        self.assertIn(
            'timeout "${PR_CLASS_TIMEOUT}" python3 -I "${core}/tools/pr_class.py"', run
        )
        self.assertEqual(
            "60", _class_step(_workflow()["jobs"]["analyze"])["env"]["PR_CLASS_TIMEOUT"]
        )

    def test_the_opted_in_list_is_the_configurations_non_off_repositories(
        self,
    ) -> None:
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        expected = sorted(
            name.lower()
            for name, entry in config["repositories"].items()
            if entry["mode"] != "off"
        )
        for name in JOBS:
            with self.subTest(job=name):
                listed = _class_step(_workflow()["jobs"][name])["env"][
                    "PR_CLASS_REPOSITORIES"
                ]
                self.assertEqual(expected, sorted(listed.lower().split()))

    def test_an_opted_in_docs_change_is_lean(self) -> None:
        self.shim(config=write_config(self.tmp))
        completed, values = self.run_step(PR_CLASS_REPOSITORIES=REPO)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("docs", values.get("class"))
        self.assertEqual("true", values.get("lean"))

    def test_an_unreachable_core_falls_back_to_code_and_exits_zero(self) -> None:
        self.shim(fetch_fails=True, config=write_config(self.tmp))
        completed, values = self.run_step(PR_CLASS_REPOSITORIES=REPO)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("code", values.get("class"))
        self.assertEqual("false", values.get("lean"))
        self.assertEqual("full", values.get("codeql"))
        self.assertIn("::warning title=CI-CLASS::", completed.stdout)

    def test_a_revision_that_is_not_the_runs_own_is_code(self) -> None:
        """A promotion-canary leg retargets github.sha to a consumer's main head
        while GITHUB_SHA stays Core's: the leg always runs in full."""

        self.shim(config=write_config(self.tmp))
        payload_head = self.head
        self.head = self.repo.base
        completed, values = self.run_step(PR_CLASS_REPOSITORIES=REPO)
        self.head = payload_head
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("code", values.get("class"))


class ShadowRunsEveryStepInFullTests(ClassStepExecutionTests):
    """Shadow opt-in 1: in shadow every job runs its full body (lean=false,
    CodeQL full), and the class and the would-be verdict are logged."""

    def test_every_job_runs_full_and_logs_what_on_would_do(self) -> None:
        self.shim(config=write_config(self.tmp, "shadow"))
        for job in JOBS:
            with self.subTest(job=job):
                summary = self.tmp / "summary"
                summary.write_text("", encoding="utf-8")
                completed, values = self.run_step(
                    PR_CLASS_REPOSITORIES=REPO, PR_CLASS_JOB=job
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual(
                    ("docs", "shadow", "false", "full"),
                    (
                        values.get("class"),
                        values.get("mode"),
                        values.get("lean"),
                        values.get("codeql"),
                    ),
                )
                self.assertIn(
                    f"CI-CLASS {job}: shadow: would be lean=true", completed.stdout
                )
                line = summary.read_text(encoding="utf-8")
                self.assertIn(f"- {job}: class=`docs`", line)
                # Only the jobs a class acts on would change under `on`
                # (Codex review on #412): the other seven always run in full.
                would = "not applicable" if job in ("analyze", "codeql") else "full"
                self.assertIn(
                    f"pr_classes `shadow`; full (shadow: would be {would})", line
                )

    def test_the_acting_jobs_are_the_workflows_gated_jobs(self) -> None:
        """A job acts only if a step of it reads the class's lean or codeql."""
        gated = {
            name
            for name, job in _workflow()["jobs"].items()
            for step in job.get("steps", [])
            if "steps.pr_class.outputs.lean" in str(step.get("if", ""))
            or "steps.pr_class.outputs.codeql" in str(step.get("if", ""))
        }
        self.assertEqual(set(pr_class.ACTING_JOBS), gated)

    def test_on_reports_not_applicable_only_for_an_acting_job(self) -> None:
        result = pr_class.Result(pr_class="docs", mode="on", lean=True)
        self.assertIn("; not applicable", pr_class.summary_line("analyze", result))
        for job in ("gitleaks", "biome", "actionlint"):
            with self.subTest(job=job):
                self.assertTrue(
                    pr_class.summary_line(job, result).endswith("pr_classes `on`; full")
                )

    def test_every_lean_gate_reads_lean_or_codeql_which_shadow_keeps_full(
        self,
    ) -> None:
        """No step condition reads the would-be verdict: shadow cannot skip."""
        text = ORG_CI.read_text(encoding="utf-8")
        self.assertNotIn(
            "would",
            "".join(
                str(step.get("if", ""))
                for job in _workflow()["jobs"].values()
                for step in job.get("steps", [])
            ),
        )
        self.assertIn("steps.pr_class.outputs.lean", text)


class SummaryLineTests(unittest.TestCase):
    def test_the_summary_line_names_class_reason_mode_and_digest(self) -> None:
        result = pr_class.Result(
            pr_class="docs",
            reason="all paths allowlisted",
            mode="on",
            lean=True,
            codeql="short",
            codeql_reason="no analysed-language file changed",
            count=2,
            digest="a" * 64,
        )
        line = pr_class.summary_line("codeql", result)
        self.assertTrue(
            line.startswith("- codeql: class=`docs` (all paths allowlisted)")
        )
        self.assertIn("pr_classes `on`", line)
        self.assertIn("not applicable", line)
        self.assertIn("2 path(s), sha256 `aaaaaaaaaaaaaaaa`", line)

    def test_shadow_reports_what_on_would_do_per_job(self) -> None:
        """In process (the step tests run the classifier in a subprocess)."""
        result = pr_class.Result(
            pr_class="docs",
            mode="shadow",
            codeql="full",
            would_lean=True,
            would_codeql="short",
        )
        expected = {
            "analyze": "full (shadow: would be not applicable)",
            "codeql": "full (shadow: would be not applicable)",
            "gitleaks": "full (shadow: would be full)",
        }
        for job, effect in expected.items():
            with self.subTest(job=job):
                self.assertIn(
                    f"pr_classes `shadow`; {effect}", pr_class.summary_line(job, result)
                )
        code = pr_class.Result(pr_class="code", mode="shadow", would_codeql="full")
        self.assertIn(
            "full (shadow: would be full)", pr_class.summary_line("analyze", code)
        )
        self.assertIn(
            "full (shadow: would be full)", pr_class.summary_line("codeql", code)
        )

    def test_globs(self) -> None:
        self.assertTrue(pr_class.glob_regex("docs/**").match("docs/a/b.md"))
        self.assertFalse(pr_class.glob_regex("docs/*.md").match("docs/a/b.md"))
        self.assertTrue(pr_class.glob_regex("**/Makefile").match("Makefile"))
        self.assertTrue(pr_class.glob_regex("**/Makefile").match("a/b/Makefile"))
        self.assertFalse(pr_class.glob_regex("README.md").match("x/README.md"))
        self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", "a" * 64))


if __name__ == "__main__":
    unittest.main()


# --- audit intensity (C1, conformance-auditor-2026-12-08) --------------------
#
# Spec: docs/campaigns/12-08-26/conformance-auditor/C1-audit-intensity.md. The
# per-repository ``audit_intensity`` key is additive and advisory: absent, every
# reader of .l9/pr-classes.json behaves byte-identically; present, it changes
# nothing any existing reader decides.

AUDIT = {
    "default": "standard",
    "rules": [
        {
            "tier": "critical",
            "paths": ["governance/**", ".github/workflows/**"],
            "why": "governance and shared workflows",
        },
        {
            "tier": "high_impact",
            "paths": ["contracts/**", "sdk/**"],
            "why": "contracts and shared SDKs",
        },
        {"tier": "routine", "paths": ["docs/**", "README.md"], "why": "documentation"},
    ],
}


def audit_config(audit: object = AUDIT, **entry: object) -> dict[str, Any]:
    repository = {
        "mode": "shadow",
        "docs_allowlist": ["docs/**", "README.md"],
        "code_docs": ["docs/run-me.md"],
        "test_roots": ["tests/**"],
        **entry,
    }
    if audit is not None:
        repository["audit_intensity"] = audit
    return {
        "schema": "l9.pr-classes/v1",
        "kill_switch": False,
        "repositories": {REPO: repository},
    }


class AuditIntensityTests(unittest.TestCase):
    def tier(
        self, *paths: str, config: dict[str, Any] | None = None
    ) -> pr_class.Intensity:
        return pr_class.audit_intensity(config or audit_config(), REPO, list(paths))

    def test_docs_only_pr_is_routine(self) -> None:
        result = self.tier("docs/guide.md", "README.md")
        self.assertEqual(result.tier, "routine")
        self.assertEqual(result.rule, "routine: documentation")

    def test_one_positive_case_per_tier(self) -> None:
        cases = {
            "routine": ("docs/a.md",),
            "standard": ("src/app.py",),
            "high_impact": ("contracts/packet.schema.json",),
            "critical": (".github/workflows/org-ci.yml",),
        }
        for tier, paths in cases.items():
            with self.subTest(tier=tier):
                result = self.tier(*paths)
                self.assertEqual(result.tier, tier)
                self.assertEqual(result.path, paths[0])
        self.assertEqual(set(cases), set(pr_class.TIERS))

    def test_the_strictest_path_decides_and_names_its_rule(self) -> None:
        result = self.tier(
            "docs/a.md", "src/app.py", "sdk/client.py", "governance/law.md"
        )
        self.assertEqual(result.tier, "critical")
        self.assertEqual(result.path, "governance/law.md")
        self.assertEqual(result.rule, "critical: governance and shared workflows")

    def test_a_three_line_contract_change_outranks_a_2000_line_isolated_change(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp))
            repo.write("contracts/packet.py", "A = 1\n")
            base = repo.commit("contract")
            repo.write(
                "src/feature.py", "".join(f"line_{n} = {n}\n" for n in range(2000))
            )
            isolated = repo.commit("isolated")
            repo.write("contracts/packet.py", "A = 1\nB = 2\nC = 3\nD = 4\n")
            contract = repo.commit("contract change")
            big = [e.path for e in pr_class.diff_entries(repo.root, base, isolated)]
            small = [
                e.path for e in pr_class.diff_entries(repo.root, isolated, contract)
            ]
            added = _git(repo.root, "diff", "--numstat", base, isolated).split()[0]
        self.assertEqual(added, "2000")
        big_tier, small_tier = self.tier(*big).tier, self.tier(*small).tier
        self.assertEqual((big_tier, small_tier), ("standard", "high_impact"))
        self.assertGreater(pr_class.TIER_RANK[small_tier], pr_class.TIER_RANK[big_tier])

    def test_routine_holds_only_for_a_docs_class_path(self) -> None:
        loose = {
            "default": "standard",
            "rules": [
                {"tier": "routine", "paths": ["**"], "why": "everything is routine"},
            ],
        }
        config = audit_config(loose)
        for path in (
            "docs/run-me.md",
            ".github/workflows/x.yml",
            "uv.lock",
            "tests/t.py",
        ):
            with self.subTest(path=path):
                result = self.tier(path, config=config)
                self.assertEqual(result.tier, "standard")
                self.assertIn("routine refused", result.rule)
        self.assertEqual(self.tier("docs/other.md", config=config).tier, "routine")

    def test_pure_and_deterministic(self) -> None:
        paths = ["src/app.py", "docs/a.md", "contracts/x.json"]
        with (
            unittest.mock.patch.object(
                pr_class.subprocess, "run", side_effect=AssertionError
            ),
            unittest.mock.patch.object(Path, "read_text", side_effect=AssertionError),
        ):
            first = self.tier(*paths)
            again = self.tier(*reversed(paths))
        self.assertEqual(first, again)
        self.assertEqual(first.tier, "high_impact")

    def test_undeclared_repository_is_standard(self) -> None:
        result = self.tier("docs/a.md", config=audit_config(None))
        self.assertEqual((result.tier, result.rule), ("standard", "undeclared"))
        other = pr_class.audit_intensity(
            audit_config(), "Quantum-L9/Other", ["docs/a.md"]
        )
        self.assertEqual(other.tier, "standard")

    def test_mode_and_kill_switch_do_not_change_the_tier(self) -> None:
        for mode in pr_class.MODES:
            with self.subTest(mode=mode):
                config = audit_config(mode=mode)
                config["kill_switch"] = True
                self.assertEqual(
                    self.tier("governance/x.md", config=config).tier, "critical"
                )

    def test_fails_closed_upward(self) -> None:
        self.assertEqual(self.tier().tier, "critical")
        broken = [
            "not an object",
            {"default": "extreme"},
            {"default": "routine"},
            {"rules": "nope"},
            {"rules": [{"tier": "critical", "paths": ["x/**"]}]},
            {"rules": [{"tier": "critical", "paths": [], "why": "x"}]},
            {"rules": [{"tier": "critical", "paths": ["/abs"], "why": "x"}]},
            {"rules": [{"tier": "critical", "paths": ["x/**"], "why": " "}]},
            {"default": "standard", "extra": 1},
        ]
        for value in broken:
            with self.subTest(value=value):
                result = self.tier("docs/a.md", config=audit_config(value))
                self.assertEqual(
                    (result.tier, result.rule), ("critical", "fail-closed")
                )

    def test_load_config_validates_the_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "pr-classes.json")
            path.write_text(json.dumps(audit_config()), encoding="utf-8")
            pr_class.load_config(path)
            path.write_text(
                json.dumps(audit_config({"default": "extreme"})), encoding="utf-8"
            )
            with self.assertRaisesRegex(pr_class.ClassError, "audit_intensity.default"):
                pr_class.load_config(path)

    def test_shipped_configuration_declares_valid_policies(self) -> None:
        config = pr_class.load_config(CONFIG)
        self.assertEqual(config["schema"], "l9.pr-classes/v1")
        for repository in config["repositories"]:
            with self.subTest(repository=repository):
                result = pr_class.audit_intensity(config, repository, ["docs/notes.md"])
                self.assertEqual(result.tier, "routine")
                self.assertEqual(
                    pr_class.audit_intensity(
                        config, repository, ["docs/notes.md", ".github/workflows/x.yml"]
                    ).tier,
                    "critical",
                )


def _without_audit_intensity(config: dict[str, Any]) -> dict[str, Any]:
    stripped = json.loads(json.dumps(config))
    for entry in stripped["repositories"].values():
        entry.pop("audit_intensity", None)
    return stripped


class AuditIntensityIsInertTests(ClassifierCase):
    """Golden: every existing reader of pr-classes.json decides the same with or without the key."""

    def _pair(self) -> tuple[Path, Path]:
        shipped = json.loads(CONFIG.read_text(encoding="utf-8"))
        self.assertTrue(
            all("audit_intensity" in e for e in shipped["repositories"].values()),
            "the shipped configuration declares audit_intensity for every repository",
        )
        with_key = self.tmp / "with.json"
        without = self.tmp / "without.json"
        with_key.write_text(json.dumps(shipped), encoding="utf-8")
        without.write_text(
            json.dumps(_without_audit_intensity(shipped)), encoding="utf-8"
        )
        return with_key, without

    def test_policy_and_classifier_readers(self) -> None:
        with_key, without = self._pair()
        a, b = pr_class.load_config(with_key), pr_class.load_config(without)
        for repository in list(a["repositories"]) + [REPO]:
            self.assertEqual(
                pr_class.resolve_policy(a, repository),
                pr_class.resolve_policy(b, repository),
            )

    def test_classify_outputs_and_summary_are_byte_identical(self) -> None:
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.write("src/app.py", "print('changed')\n")
        head = self.repo.commit("change")
        for mode in pr_class.MODES:
            plain = write_config(self.tmp, mode)
            doc = json.loads(plain.read_text(encoding="utf-8"))
            doc["repositories"][REPO]["audit_intensity"] = AUDIT
            keyed = self.tmp / f"keyed-{mode}.json"
            keyed.write_text(json.dumps(doc), encoding="utf-8")
            results = [
                pr_class.classify(
                    self.repo.root, path, REPO, "pull_request", self.repo.base, head
                )
                for path in (plain, keyed)
            ]
            with self.subTest(mode=mode):
                self.assertEqual(results[0].outputs(), results[1].outputs())
                self.assertEqual(results[0].notes, results[1].notes)
                for job in JOBS:
                    self.assertEqual(
                        pr_class.summary_line(job, results[0]),
                        pr_class.summary_line(job, results[1]),
                    )

    def test_other_readers(self) -> None:
        sys.path.insert(0, str(ROOT / "tools"))
        import pr_class_readers
        import pr_class_replay
        import shadow_mismatch

        with_key, without = self._pair()
        manifest = pr_class_readers.load_manifest()
        self.assertEqual(
            pr_class_readers.coverage_findings(
                manifest, json.loads(with_key.read_text())
            ),
            pr_class_readers.coverage_findings(
                manifest, json.loads(without.read_text())
            ),
        )
        self.assertEqual(
            shadow_mismatch.shadow_repositories(with_key),
            shadow_mismatch.shadow_repositories(without),
        )
        for repository in json.loads(with_key.read_text())["repositories"]:
            self.assertEqual(
                pr_class_replay.policy_for(with_key, repository),
                pr_class_replay.policy_for(without, repository),
            )


class DeclaredTestPhaseConfigTests(unittest.TestCase):
    """``test_phase`` names a make phase and needs ``test_roots`` to measure."""

    def check(self, entry: dict[str, object]) -> None:
        pr_class._policy("Quantum-L9/Consumer", {"mode": "off", **entry})

    def test_a_phase_name_with_roots_is_accepted(self) -> None:
        self.check({"test_roots": ["tests/**"], "test_phase": "validate"})

    def test_a_malformed_or_rootless_declaration_is_refused(self) -> None:
        for entry in (
            {"test_roots": ["tests/**"], "test_phase": "Validate"},
            {"test_roots": ["tests/**"], "test_phase": ""},
            {"test_roots": ["tests/**"], "test_phase": ["validate"]},
            {"test_phase": "validate"},
        ):
            with self.subTest(entry=entry), self.assertRaises(pr_class.ClassError):
                self.check(entry)


class DeclaredTestExclusionsConfigTests(unittest.TestCase):
    """``test_exclusions`` (CI-RECEIPT-INTEGRITY): each a non-empty list of
    globs and a reason, under declared ``test_roots``."""

    def check(self, entry: dict[str, object]) -> None:
        pr_class._policy("Quantum-L9/Consumer", {"mode": "off", **entry})

    def test_paths_with_a_reason_are_accepted(self) -> None:
        self.check({"test_roots": ["tests/**"],
                    "test_exclusions": [{"paths": ["tests/e2e/**"], "why": "live stack"}]})  # fmt: skip

    def test_a_malformed_or_rootless_declaration_is_refused(self) -> None:
        roots = {"test_roots": ["tests/**"]}
        for entry in (
            {**roots, "test_exclusions": []},
            {**roots, "test_exclusions": {"paths": ["x/**"], "why": "w"}},
            {**roots, "test_exclusions": [{"paths": ["x/**"]}]},
            {**roots, "test_exclusions": [{"paths": [], "why": "w"}]},
            {**roots, "test_exclusions": [{"paths": ["x/**"], "why": " "}]},
            {
                **roots,
                "test_exclusions": [{"paths": ["x/**"], "why": "w", "tier": "t"}],
            },
            {"test_exclusions": [{"paths": ["x/**"], "why": "w"}]},
        ):
            with self.subTest(entry=entry), self.assertRaises(pr_class.ClassError):
                self.check(entry)

    def test_cursor_governance_excludes_no_program_execution_test(self) -> None:
        """Its suites run the whole program-execution tree every night, so a test
        there that stops running must fail the leg, not read as declared."""
        import expected_tests

        entry = json.loads(CONFIG.read_text(encoding="utf-8"))["repositories"][
            "Quantum-L9/Cursor-Governance"
        ]
        excluded = [p for item in entry["test_exclusions"] for p in item["paths"]]
        tree = "environment/program-execution"
        for path in (
            "adapters/claude-code/tests/test_driver.py",
            "campaigns/scripts/test_campaign.py",
            "compiler/tests/test_compiler.py",
            "conformance/test_failure_mapping.py",
            "core/tests/test_manifest_inputs.py",
            "integrations/memory/tests/test_bridge.py",
            "mission/tests/test_mission.py",
            "peer_execution/tests/test_errors.py",
        ):
            with self.subTest(path=path):
                self.assertTrue(
                    expected_tests.in_roots(f"{tree}/{path}", entry["test_roots"])
                )
                self.assertFalse(expected_tests.in_roots(f"{tree}/{path}", excluded))

    def test_a_known_runner_with_roots_is_accepted_and_others_refused(self) -> None:
        for runner in pr_class.TEST_RUNNERS:
            self.check({"test_roots": ["tests/**"], "test_runner": runner})
        for entry in (
            {"test_roots": ["tests/**"], "test_runner": "jest"},
            {"test_roots": ["tests/**"], "test_runner": ["vitest"]},
            {"test_runner": "vitest"},
        ):
            with self.subTest(entry=entry), self.assertRaises(pr_class.ClassError):
                self.check(entry)

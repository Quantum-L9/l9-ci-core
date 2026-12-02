"""CI-CLASS Shadow opt-in 2: every code-docs entry names its reader.

Spec: docs/campaigns/ci-core-analyze-01/lanes/CI-CLASS-spec.md, "Shadow opt-in
2". ``.l9/pr-class-readers.json`` names, for every ``code_docs`` entry in
``.l9/pr-classes.json``, the check that reads it and a line that check carries
while it still reads it (``tools/pr_class_readers.py``). The replay table every
class PR carries is ``tools/pr_class_replay.py``.

These tests hold:

* the shipped Cursor-Governance list is exactly the master ruling (CG-CODE-DOCS
  = A), still in shadow with the kill switch off;
* coverage in both directions: an entry without a reader fails, and a reader
  without an entry fails;
* Core's own readers still read their paths in this checkout;
* the verifier fails a consumer reader that stops reading its path, read from
  a commit as the auditor runs it against a consumer checkout;
* the replay classes merge commits with the real classifier and reports the
  pull requests that change class.

No test reaches the network: a consumer's readers live in the consumer's tree,
which Core's Analyze does not hold, so they are pinned here by text and
revision and checked against a consumer checkout by the auditor.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import pr_class  # noqa: E402
import pr_class_readers  # noqa: E402
import pr_class_replay  # noqa: E402

CONFIG = ROOT / ".l9" / "pr-classes.json"
MANIFEST = ROOT / ".l9" / "pr-class-readers.json"
CG = "Quantum-L9/Cursor-Governance"
CORE = "Quantum-L9/l9-ci-core"
#: Master ruling CG-CODE-DOCS = A (Shadow opt-in 2), in order.
CG_RULING = [
    "docs/CLAUDE_SURFACE_PARITY.md",
    "docs/L9_DISPATCHER.md",
    "docs/MEMORY_PIPELINE_MAP.md",
    "docs/decisions/**",
    "docs/adr/**",
    "docs/campaigns/12-01-26/CG_Governance_Friction_Campaign_v1/LANE_MATRIX.md",
    "docs/plans/BUILT/**",
    "docs/plans/built/**",
]


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "GIT_CONFIG_NOSYSTEM": "1",
            "HOME": str(root),
            "PATH": "/usr/bin:/bin:/usr/local/bin",
        },
    )
    return completed.stdout.decode().strip()


class Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        _git(root, "init", "-q", "-b", "main")
        _git(root, "config", "commit.gpgsign", "false")

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, *paths: str) -> str:
        _git(self.root, "add", "--", *paths)
        _git(self.root, "commit", "-q", "-m", "change")
        return _git(self.root, "rev-parse", "HEAD")


def _config(directory: Path, code_docs: list[str]) -> Path:
    path = directory / f"pr-classes-{len(list(directory.glob('pr-classes-*')))}.json"
    path.write_text(
        json.dumps(
            {
                "schema": pr_class.SCHEMA,
                "kill_switch": False,
                "repositories": {
                    CG: {
                        "mode": "shadow",
                        "docs_allowlist": ["docs/**"],
                        "code_docs": code_docs,
                        "test_roots": ["tests/**"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def _manifest(entries: dict[str, list[dict[str, str]]]) -> dict[str, dict[str, object]]:
    return {CG: {"verified_at": "a" * 40, "entries": entries}}


def _reader(path: str, contains: str) -> dict[str, str]:
    return {"reader": path, "contains": contains, "check": "a named check"}


class ShippedListsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = json.loads(CONFIG.read_text(encoding="utf-8"))
        self.manifest = pr_class_readers.load_manifest(MANIFEST)

    def test_cursor_governance_code_docs_is_exactly_the_ruling_in_shadow(self) -> None:
        entry = self.config["repositories"][CG]
        self.assertEqual(CG_RULING, entry["code_docs"])
        self.assertEqual("shadow", entry["mode"])
        self.assertIs(False, self.config["kill_switch"])

    def test_every_code_docs_entry_has_a_reader_and_every_reader_an_entry(self) -> None:
        self.assertEqual(
            [], pr_class_readers.coverage_findings(self.manifest, self.config)
        )

    def test_cores_own_readers_still_read_their_paths(self) -> None:
        self.assertEqual(
            [],
            pr_class_readers.reader_findings(
                self.manifest, CORE, pr_class_readers.worktree_reader(ROOT)
            ),
        )

    def test_consumer_readers_are_pinned_to_a_verified_revision(self) -> None:
        for repository, entry in self.manifest.items():
            with self.subTest(repository=repository):
                self.assertRegex(str(entry["verified_at"]), r"^[0-9a-f]{40}$")


class CoverageTests(unittest.TestCase):
    def config(self, code_docs: list[str]) -> dict[str, object]:
        return {"repositories": {CG: {"mode": "shadow", "code_docs": code_docs}}}

    def test_an_entry_without_a_reader_fails(self) -> None:
        manifest = _manifest({"docs/a.md": [_reader("t.py", "docs/a.md")]})
        findings = pr_class_readers.coverage_findings(
            manifest, self.config(["docs/a.md", "docs/b.md"])
        )
        self.assertEqual(
            [f"{CG}: code_docs 'docs/b.md' has no declared reader"], findings
        )

    def test_a_reader_without_an_entry_fails(self) -> None:
        manifest = _manifest(
            {
                "docs/a.md": [_reader("t.py", "docs/a.md")],
                "docs/gone.md": [_reader("t.py", "docs/gone.md")],
            }
        )
        findings = pr_class_readers.coverage_findings(
            manifest, self.config(["docs/a.md"])
        )
        self.assertEqual(
            [f"{CG}: reader declared for 'docs/gone.md', which is not in code_docs"],
            findings,
        )

    def test_stale_readers_fail_when_code_docs_becomes_empty(self) -> None:
        manifest = _manifest({"docs/gone.md": [_reader("t.py", "docs/gone.md")]})
        findings = pr_class_readers.coverage_findings(manifest, self.config([]))
        self.assertEqual(
            [f"{CG}: reader declared for 'docs/gone.md', which is not in code_docs"],
            findings,
        )

    def test_a_repository_with_code_docs_and_no_readers_fails(self) -> None:
        findings = pr_class_readers.coverage_findings({}, self.config(["docs/a.md"]))
        self.assertEqual([f"{CG}: no readers are declared for its code_docs"], findings)

    def test_readers_for_a_repository_that_is_not_opted_in_fail(self) -> None:
        manifest = _manifest({"docs/a.md": [_reader("t.py", "docs/a.md")]})
        findings = pr_class_readers.coverage_findings(manifest, {"repositories": {}})
        self.assertEqual(
            [f"{CG}: readers declared for a repository that is not opted in"], findings
        )


class ReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Repo(Path(self._tmp.name))
        self.repo.write("tests/test_doc.py", 'SURFACES = (\n    "docs/a.md",\n)\n')
        self.reading = self.repo.commit("tests/test_doc.py")
        self.manifest = _manifest(
            {"docs/a.md": [_reader("tests/test_doc.py", '    "docs/a.md",')]}
        )

    def findings(self, revision: str) -> list[str]:
        return pr_class_readers.reader_findings(
            self.manifest,
            CG,
            pr_class_readers.revision_reader(self.repo.root, revision),
        )

    def test_a_reader_that_still_reads_its_path_passes(self) -> None:
        self.assertEqual([], self.findings(self.reading))

    def test_a_reader_that_stops_reading_its_path_fails(self) -> None:
        self.repo.write("tests/test_doc.py", "SURFACES = ()\n")
        stopped = self.repo.commit("tests/test_doc.py")
        self.assertEqual(
            [
                f"{CG} docs/a.md: reader tests/test_doc.py no longer contains "
                "'    \"docs/a.md\",' (a named check)"
            ],
            self.findings(stopped),
        )

    def test_a_deleted_reader_fails(self) -> None:
        _git(self.repo.root, "rm", "-q", "tests/test_doc.py")
        _git(self.repo.root, "commit", "-q", "-m", "delete")
        deleted = _git(self.repo.root, "rev-parse", "HEAD")
        self.assertEqual(
            [f"{CG} docs/a.md: reader tests/test_doc.py does not exist"],
            self.findings(deleted),
        )

    def cli(self, verified_at: str, *extra: str) -> tuple[int, str]:
        tmp = Path(self._tmp.name)
        manifest = tmp / "readers.json"
        repositories = {CG: {**self.manifest[CG], "verified_at": verified_at}}
        manifest.write_text(
            json.dumps(
                {"schema": pr_class_readers.SCHEMA, "repositories": repositories}
            ),
            encoding="utf-8",
        )
        config = tmp / "config.json"
        config.write_text(
            json.dumps({"repositories": {CG: {"code_docs": ["docs/a.md"]}}}),
            encoding="utf-8",
        )
        argv = [
            "--repository", CG, "--root", str(self.repo.root),
            "--manifest", str(manifest), "--config", str(config), *extra,
        ]  # fmt: skip
        with (
            redirect_stdout(io.StringIO()) as out,
            redirect_stderr(io.StringIO()) as err,
        ):
            status = pr_class_readers.main(argv)
        return status, out.getvalue() + err.getvalue()

    def test_the_cli_reads_at_the_pin_by_default(self) -> None:
        status, output = self.cli(self.reading)
        self.assertEqual(0, status, output)
        self.assertIn(f"at verified_at {self.reading}", output)

    def test_the_cli_fails_a_pin_whose_reader_stopped_reading(self) -> None:
        self.repo.write("tests/test_doc.py", "SURFACES = ()\n")
        stopped = self.repo.commit("tests/test_doc.py")
        status, output = self.cli(stopped)
        self.assertEqual(1, status)
        self.assertIn("FAIL", output)

    def test_the_cli_refuses_a_revision_other_than_the_pin(self) -> None:
        self.repo.write("tests/other.py", "x = 1\n")
        other = self.repo.commit("tests/other.py")
        status, output = self.cli(self.reading, "--revision", other)
        self.assertEqual(1, status)
        self.assertIn("is not the manifest's verified_at", output)
        self.assertNotIn("OK", output)

    def test_the_cli_says_a_worktree_read_is_not_bound_to_the_pin(self) -> None:
        status, output = self.cli("b" * 40, "--worktree")
        self.assertEqual(0, status, output)
        self.assertIn("not the verified_at pin", output)


class ConfinementTests(unittest.TestCase):
    def test_a_cli_path_outside_core_and_temp_is_refused(self) -> None:
        for module, error in (
            (pr_class_readers, pr_class_readers.ManifestError),
            (pr_class_replay, pr_class.ClassError),
        ):
            with self.subTest(module=module.__name__), self.assertRaises(error):
                module.confined(Path("/etc/passwd"))

    def test_a_cli_path_inside_core_or_temp_is_resolved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for module in (pr_class_readers, pr_class_replay):
                with self.subTest(module=module.__name__):
                    self.assertEqual(MANIFEST.resolve(), module.confined(MANIFEST))
                    target = Path(tmp) / "x.json"
                    self.assertEqual(
                        Path(os.path.realpath(target)), module.confined(target)
                    )


class ManifestValidationTests(unittest.TestCase):
    def load(self, document: object) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "readers.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            pr_class_readers.load_manifest(path)

    def test_defects_are_refused(self) -> None:
        good = {"reader": "t.py", "contains": "x", "check": "c"}
        cases = {
            "schema": {"schema": "other", "repositories": {}},
            "extra key": {
                "schema": pr_class_readers.SCHEMA,
                "repositories": {},
                "x": 1,
            },
            "short sha": {
                "schema": pr_class_readers.SCHEMA,
                "repositories": {CG: {"verified_at": "abc", "entries": {"d": [good]}}},
            },
            "no reader": {
                "schema": pr_class_readers.SCHEMA,
                "repositories": {CG: {"verified_at": "a" * 40, "entries": {"d": []}}},
            },
            "absolute reader": {
                "schema": pr_class_readers.SCHEMA,
                "repositories": {
                    CG: {
                        "verified_at": "a" * 40,
                        "entries": {"d": [{**good, "reader": "/etc/passwd"}]},
                    }
                },
            },
            "empty text": {
                "schema": pr_class_readers.SCHEMA,
                "repositories": {
                    CG: {
                        "verified_at": "a" * 40,
                        "entries": {"d": [{**good, "contains": " "}]},
                    }
                },
            },
        }
        for name, document in cases.items():
            with self.subTest(name), self.assertRaises(pr_class_readers.ManifestError):
                self.load(document)


class ReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = Repo(self.tmp / "repo")
        self.repo.write("src/app.py", "x = 1\n")
        self.repo.commit("src/app.py")

    def test_a_narrowed_list_turns_a_docs_merge_from_code_to_docs(self) -> None:
        self.repo.write("docs/plans/p.md", "# plan\n")
        docs_merge = self.repo.commit("docs/plans/p.md")
        self.repo.write("src/app.py", "x = 2\n")
        code_merge = self.repo.commit("src/app.py")
        old = pr_class_replay.policy_for(_config(self.tmp, ["docs/plans/**"]), CG)
        new = pr_class_replay.policy_for(_config(self.tmp, ["docs/plans/BUILT/**"]), CG)
        rows = pr_class_replay.replay(
            self.repo.root, old, new, [(1, docs_merge), (2, code_merge)]
        )
        self.assertEqual(
            [(1, "code", "docs"), (2, "code", "code")],
            [(row[0], row[2], row[3]) for row in rows],
        )
        table = pr_class_replay.render(CG, rows)
        self.assertIn("| docs | 0 | 1 |", table)
        self.assertIn("| code | 2 | 1 |", table)
        self.assertIn("| #1 | code | docs | all paths allowlisted |", table)

    def test_a_merge_it_cannot_class_is_reported_not_dropped(self) -> None:
        policy = pr_class_replay.policy_for(_config(self.tmp, []), CG)
        rows = pr_class_replay.replay(self.repo.root, policy, policy, [(7, "f" * 40)])
        self.assertEqual("unclassed", rows[0][2])
        self.assertIn("#7", pr_class_replay.render(CG, rows))

    def test_a_repository_not_in_the_configuration_is_code(self) -> None:
        policy = pr_class_replay.policy_for(_config(self.tmp, []), "Quantum-L9/Other")
        self.assertEqual(
            ("code", "repository not opted in"),
            pr_class_replay.classify_merge(self.repo.root, policy, "f" * 40),
        )


if __name__ == "__main__":
    unittest.main()

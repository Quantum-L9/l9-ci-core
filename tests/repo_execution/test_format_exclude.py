"""``.l9/format-exclude.json``: a repository-declared exclude for formatting hooks.

l9-ci-core#442: the Core-stamped ``.pre-commit-config.yaml`` took no
repository input, so its formatting hooks could rewrite byte-exact archives.
A repository may now declare pre-commit ``exclude`` patterns. The contract
pinned here:

* the patterns reach only the formatting hooks (``ruff-check`` and
  ``ruff-format``); ``mypy``, the file's top level and every other Core-owned
  file (``.gitleaks.toml``, ``ruff.toml``, ...) are byte-identical with or
  without a declaration;
* a malformed declaration fails the stamp, ``validate`` and inherited
  resolution closed, naming the problem, and nothing is written;
* without a declaration the stamped bytes are exactly the pre-#442 bytes.

Lane spec: docs/campaigns/ci-fr01/CI-M3A-STAMP-EXCLUDE.md.
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from l9_repo import inherited_config  # noqa: E402
from l9_repo.contract import ContractError  # noqa: E402
from l9_repo.stamp import (  # noqa: E402
    FORMAT_EXCLUDE_HOOKS,
    FORMAT_EXCLUDE_MAX_LENGTH,
    FORMAT_EXCLUDE_MAX_PATTERNS,
    FORMAT_EXCLUDE_PATH,
    FORMAT_EXCLUDE_SCHEMA,
    PRE_COMMIT_PATH,
    PROFILE_FILES,
    PROFILES,
    STAMP_RECORD_PATH,
    classify_stamp,
    render_declared,
    render_file,
    render_pre_commit,
    render_profile,
    stamp,
    verify_stamp,
)

REVISION = "0123456789abcdef0123456789abcdef01234567"
LOCK = ROOT / ".github" / "actions" / "install-consumer-ci" / "toolchain-lock.json"
ARCHIVE = r"^docs/.*/archive/"
PATTERNS = [ARCHIVE, r"\.log$"]

# The pre-#442 rendering, verbatim, plus the Core-owned top-level documentation
# exclude of AGENTS.md §67 (Quantum-L9/.github ADR-0021), which every stamp
# carries and no declaration changes. Only the lock's pre-commit version varies.
PRE_442_PRE_COMMIT = """\
# Core-owned: rendered from l9-ci-core
# .github/actions/install-consumer-ci/toolchain-lock.json by
# `python3 -m tools.l9_repo --workspace <repo> stamp`. Do not edit; re-stamp
# from the Core revision org-ci.yml pins. Every hook runs the lock-pinned tool
# installed by `python -m pip install -r requirements-ci.txt`.
minimum_pre_commit_version: "{minimum}"
# docs/** is documentation, never code-quality scope (Quantum-L9/.github ADR-0021).
exclude: '^docs/'
repos:
  - repo: local
    hooks:
      - id: ruff-check
        name: ruff check
        entry: python -m ruff check --fix
        language: unsupported
        types_or: [python, pyi]
        require_serial: true
      - id: ruff-format
        name: ruff format
        entry: python -m ruff format
        language: unsupported
        types_or: [python, pyi]
        require_serial: true
      - id: mypy
        name: mypy
        entry: python -m mypy
        language: unsupported
        types_or: [python, pyi]
        require_serial: true
"""

REPO_MK = (
    b".PHONY: repo-setup repo-validate repo-check repo-test\n"
    b"repo-setup repo-validate repo-check repo-test:\n\t@true\n"
)


def _hooks(data: bytes) -> dict[str, dict[str, object]]:
    import yaml  # Core dev dependency (requirements-ci.txt)

    document = yaml.safe_load(data)
    return {hook["id"]: hook for hook in document["repos"][0]["hooks"]}


def _declare(root: pathlib.Path, document: object) -> None:
    path = root / FORMAT_EXCLUDE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    text = document if isinstance(document, str) else json.dumps(document)
    path.write_text(text, encoding="utf-8")


def _snapshot(root: pathlib.Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class _Workspace(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        (self.root / "Repo.mk").write_bytes(REPO_MK)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class NoDeclarationIsByteIdentical(_Workspace):
    def test_pre_commit_bytes_are_exactly_the_pre_442_rendering(self) -> None:
        minimum = json.loads(LOCK.read_text(encoding="utf-8"))["pre-commit"]
        expected = PRE_442_PRE_COMMIT.format(minimum=minimum).encode("utf-8")
        self.assertEqual(expected, render_pre_commit())
        self.assertEqual(expected, render_pre_commit(()))
        self.assertEqual(expected, render_file(PRE_COMMIT_PATH))
        self.assertEqual(expected, render_declared(PRE_COMMIT_PATH, ()))

    def test_every_profile_renders_the_same_bytes_with_no_declaration(self) -> None:
        for profile in PROFILES:
            with self.subTest(profile=profile):
                undeclared = render_profile(profile)
                self.assertEqual(undeclared, render_profile(profile, exclude=()))
                for relative, data in undeclared.items():
                    if relative not in (".l9/repo-workflow.json", "Makefile"):
                        self.assertEqual(render_file(relative), data, relative)

    def test_a_stamp_without_a_declaration_writes_no_exclude(self) -> None:
        stamp(self.root, "python", REVISION)
        text = (self.root / PRE_COMMIT_PATH).read_text(encoding="utf-8")
        # Only the Core documentation exclude (§67); no hook carries its own.
        self.assertEqual(1, text.count("exclude"))
        self.assertIn("\nexclude: '^docs/'\n", text)
        self.assertFalse((self.root / FORMAT_EXCLUDE_PATH).exists())
        self.assertEqual([], verify_stamp(self.root)[1])


class DeclarationReachesOnlyFormattingHooks(_Workspace):
    def test_only_the_formatting_hooks_carry_the_exclude(self) -> None:
        hooks = _hooks(render_pre_commit(PATTERNS))
        self.assertEqual(("ruff-check", "ruff-format"), FORMAT_EXCLUDE_HOOKS)
        expected = f"(?:{ARCHIVE})|(?:\\.log$)"
        for hook_id, hook in hooks.items():
            with self.subTest(hook=hook_id):
                if hook_id in FORMAT_EXCLUDE_HOOKS:
                    self.assertEqual(expected, hook["exclude"])
                else:
                    self.assertNotIn("exclude", hook)

    def test_nothing_but_the_formatting_hooks_changes(self) -> None:
        import yaml

        declared = yaml.safe_load(render_pre_commit(PATTERNS))
        undeclared = yaml.safe_load(render_pre_commit())
        for hook in declared["repos"][0]["hooks"]:
            hook.pop("exclude", None)
        self.assertEqual(undeclared, declared)
        # The top-level exclude is Core's documentation scope (§67) alone.
        self.assertEqual("^docs/", declared["exclude"])

    def test_no_other_core_owned_file_changes_with_a_declaration(self) -> None:
        """Security and lint configuration never sees the exclude."""

        for profile in PROFILES:
            with self.subTest(profile=profile):
                undeclared = render_profile(profile)
                declared = render_profile(profile, exclude=PATTERNS)
                self.assertEqual(set(undeclared), set(declared))
                for relative in undeclared:
                    if relative == PRE_COMMIT_PATH:
                        continue
                    self.assertEqual(undeclared[relative], declared[relative], relative)
                if PRE_COMMIT_PATH in undeclared:
                    self.assertNotEqual(
                        undeclared[PRE_COMMIT_PATH], declared[PRE_COMMIT_PATH]
                    )
        for relative in (".gitleaks.toml", "ruff.toml", "mypy.ini"):
            self.assertEqual(
                render_file(relative), render_declared(relative, PATTERNS), relative
            )
            self.assertNotIn(b"archive", render_declared(relative, PATTERNS))

    def test_the_rendered_exclude_matches_as_pre_commit_applies_it(self) -> None:
        # pre-commit 4.4.0 (the locked version) re.search-es each hook's
        # exclude against repository-relative paths
        # (pre_commit/commands/run.py filter_by_include_exclude).
        exclude = re.compile(
            str(_hooks(render_pre_commit(PATTERNS))["ruff-format"]["exclude"])
        )
        for path in ("docs/l9-wip/archive/raw.py", "logs/run.log"):
            self.assertTrue(exclude.search(path), path)
        for path in ("src/product/archive.py", "docs/archive.py", "src/x.py"):
            self.assertIsNone(exclude.search(path), path)

    def test_a_quote_in_a_pattern_survives_yaml(self) -> None:
        hooks = _hooks(render_pre_commit(["it's/"]))
        self.assertEqual("(?:it's/)", hooks["ruff-check"]["exclude"])

    def test_stamp_renders_the_declaration_and_validate_proves_it(self) -> None:
        _declare(self.root, {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": PATTERNS})
        declaration = (self.root / FORMAT_EXCLUDE_PATH).read_bytes()
        stamp(self.root, "python", REVISION)
        self.assertEqual(
            render_pre_commit(PATTERNS), (self.root / PRE_COMMIT_PATH).read_bytes()
        )
        record = json.loads((self.root / STAMP_RECORD_PATH).read_text("utf-8"))
        self.assertNotIn(FORMAT_EXCLUDE_PATH.as_posix(), record["files"])
        # Repository-owned: the stamp never writes it.
        self.assertEqual(declaration, (self.root / FORMAT_EXCLUDE_PATH).read_bytes())
        self.assertEqual([], verify_stamp(self.root)[1])
        self.assertEqual([], stamp(self.root, "python", REVISION))

    def test_a_declaration_changed_after_the_stamp_is_reported_for_re_stamping(
        self,
    ) -> None:
        stamp(self.root, "python", REVISION)
        _declare(self.root, {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": PATTERNS})
        _, modified, behind = classify_stamp(self.root)
        self.assertEqual([], modified)
        self.assertEqual(1, len(behind))
        self.assertIn(f"{PRE_COMMIT_PATH}: differs", behind[0])
        self.assertEqual(
            [PRE_COMMIT_PATH, STAMP_RECORD_PATH.as_posix()],
            stamp(self.root, "python", REVISION),
        )
        self.assertEqual([], verify_stamp(self.root)[1])

    def test_an_inherited_pre_commit_config_resolves_with_the_declaration(
        self,
    ) -> None:
        _declare(self.root, {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": PATTERNS})
        stamp(self.root, "python", REVISION, [PRE_COMMIT_PATH])
        self.assertFalse((self.root / PRE_COMMIT_PATH).exists())
        resolution = inherited_config.resolve(self.root)
        assert resolution is not None
        self.assertEqual(render_pre_commit(PATTERNS), resolution.files[PRE_COMMIT_PATH])
        self.assertEqual([], verify_stamp(self.root)[1])


class MalformedDeclarationFailsClosed(_Workspace):
    MALFORMED: tuple[tuple[str, object, str], ...] = (
        ("not json", "{not json", "unreadable JSON"),
        ("not an object", ["x"], "must be a JSON object"),
        (
            "wrong schema",
            {"schema": "l9.format-exclude/v0", "exclude": ["x"]},
            "schema must be",
        ),
        (
            "unknown key",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": ["x"], "hooks": ["gitleaks"]},
            "unsupported keys: hooks",
        ),
        (
            "missing exclude",
            {"schema": FORMAT_EXCLUDE_SCHEMA},
            "exclude must be a non-empty list",
        ),
        (
            "empty list",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": []},
            "exclude must be a non-empty list",
        ),
        (
            "string not list",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": "x"},
            "exclude must be a non-empty list",
        ),
        (
            "non-string entry",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": [1]},
            "exclude[0] must be a non-empty string",
        ),
        (
            "empty entry",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": [""]},
            "exclude[0] must be a non-empty string",
        ),
        (
            "invalid regex",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": ["(unclosed"]},
            "not a valid regular expression",
        ),
        (
            "matches everything",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": [".*"]},
            "matches the empty string",
        ),
        (
            "one-or-more anything",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": [".+"]},
            "matches every path",
        ),
        (
            "anchored any character",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": ["^."]},
            "matches every path",
        ),
        (
            "negated character class",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": ["[^@]"]},
            "matches every path",
        ),
        (
            "complementary patterns",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": ["^[a-m]", "^[^a-m]"]},
            "together match every path",
        ),
        (
            "control character",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": ["a\nb"]},
            "contains a control character",
        ),
        (
            "too long",
            {
                "schema": FORMAT_EXCLUDE_SCHEMA,
                "exclude": ["a" * (FORMAT_EXCLUDE_MAX_LENGTH + 1)],
            },
            "longer than",
        ),
        (
            "too many",
            {
                "schema": FORMAT_EXCLUDE_SCHEMA,
                "exclude": [f"p{i}" for i in range(FORMAT_EXCLUDE_MAX_PATTERNS + 1)],
            },
            "at most",
        ),
        (
            "duplicate",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": ["a", "a"]},
            "more than once",
        ),
        (
            "flags not at start",
            {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": ["a", "(?i)b"]},
            "do not combine",
        ),
    )

    def test_a_malformed_declaration_fails_the_stamp_and_writes_nothing(self) -> None:
        for name, document, message in self.MALFORMED:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                (root / "Repo.mk").write_bytes(REPO_MK)
                _declare(root, document)
                before = _snapshot(root)
                with self.assertRaises(ContractError) as caught:
                    stamp(root, "python", REVISION)
                self.assertIn(FORMAT_EXCLUDE_PATH.as_posix(), str(caught.exception))
                self.assertIn(message, str(caught.exception))
                self.assertEqual(before, _snapshot(root))

    def test_a_malformed_declaration_fails_validate_and_resolution(self) -> None:
        stamp(self.root, "python", REVISION, [PRE_COMMIT_PATH])
        _declare(self.root, {"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": [".*"]})
        with self.assertRaises(ContractError):
            verify_stamp(self.root)
        with self.assertRaises(ContractError):
            inherited_config.resolve(self.root)

    def test_a_symlinked_or_directory_declaration_is_refused(self) -> None:
        target = self.root / "elsewhere.json"
        target.write_text(
            json.dumps({"schema": FORMAT_EXCLUDE_SCHEMA, "exclude": ["x"]})
        )
        (self.root / ".l9").mkdir()
        (self.root / FORMAT_EXCLUDE_PATH).symlink_to(target)
        with self.assertRaisesRegex(ContractError, "must not be a symlink"):
            stamp(self.root, "python", REVISION)
        (self.root / FORMAT_EXCLUDE_PATH).unlink()
        (self.root / FORMAT_EXCLUDE_PATH).mkdir()
        with self.assertRaisesRegex(ContractError, "must be a file"):
            stamp(self.root, "python", REVISION)

    def test_render_refuses_a_malformed_pattern_list_directly(self) -> None:
        with self.assertRaises(ContractError):
            render_pre_commit([".*"])
        with self.assertRaises(ContractError):
            render_declared(PRE_COMMIT_PATH, ["(unclosed"])


class ProfilesWithoutPreCommit(_Workspace):
    def test_a_typescript_profile_ignores_the_declaration(self) -> None:
        self.assertNotIn(PRE_COMMIT_PATH, PROFILE_FILES["typescript"])
        self.assertEqual(
            render_profile("typescript"),
            render_profile("typescript", exclude=PATTERNS),
        )


if __name__ == "__main__":
    unittest.main()

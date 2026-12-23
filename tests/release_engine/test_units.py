"""Unit tests: release declaration, identity, the pure plan, sdist normalisation."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import pathlib
import re
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from support import ROOT  # noqa: E402

from l9_release.build import (
    normalise_sdist,
    package_tree,
    package_tree_name,
    sums_text,
)
from l9_release.config import (
    ADAPTER_VERSION_AUTHORITY,
    FIELDS,
    OPTIONAL_FIELDS,
    SCHEMA_PATH,
    VersionPathRefused,
    load_config,
    parse_config,
    refuse_core_repository,
)
from l9_release.errors import ReleaseRefused
from l9_release.identity import changelog_section, read_version, release_identity
from l9_release.plan import Observed, decide
from l9_release.identity_document import encode as encode_identity
from l9_release.identity_document import identity_document
from l9_release.identity_document import validate as validate_identity
from l9_release.publish import parse_sums
from support import git  # noqa: E402

HEAD = "a" * 40
OTHER = "b" * 40
VALID = {
    "schema": "l9.release/v1",
    "adapter": "python-uv",
    "version_authority": "pyproject.toml",
    "changelog": "CHANGELOG.md",
    "major_tag": False,
}


class ConfigTests(unittest.TestCase):
    def test_valid_declaration(self) -> None:
        config = parse_config(dict(VALID))
        self.assertEqual(
            ("python-uv", "pyproject.toml", "CHANGELOG.md", False),
            (
                config.adapter,
                config.version_authority,
                config.changelog,
                config.major_tag,
            ),
        )

    def test_the_factory_reads_a_tree_that_is_no_repository_yet(self) -> None:
        # l9-repo-template's birth runner calls `load_config(workspace)` before the
        # new repository has a commit; losing that form stops every enrolled birth.
        with tempfile.TemporaryDirectory() as scratch:
            workspace = pathlib.Path(scratch)
            self.assertIsNone(load_config(workspace))
            (workspace / ".l9").mkdir()
            (workspace / ".l9/release.json").write_text(json.dumps(VALID))
            self.assertEqual(parse_config(dict(VALID)), load_config(workspace))

    def test_unknown_field_fails_closed(self) -> None:
        with self.assertRaisesRegex(ReleaseRefused, "unknown field"):
            parse_config({**VALID, "token": "x"})

    def test_missing_field_fails_closed(self) -> None:
        document = dict(VALID)
        del document["major_tag"]
        with self.assertRaisesRegex(ReleaseRefused, "missing field"):
            parse_config(document)

    def test_version_authority_must_match_adapter(self) -> None:
        with self.assertRaisesRegex(ReleaseRefused, "reads its version from"):
            parse_config({**VALID, "version_authority": "package.json"})

    def test_rejects_other_schema_and_bad_types(self) -> None:
        for change in (
            {"schema": "l9.release/v2"},
            {"adapter": "cargo"},
            {"adapter": ["python-uv"]},
            {"major_tag": "yes"},
            {"changelog": "../CHANGELOG.md"},
            {"changelog": "/etc/passwd"},
        ):
            with self.subTest(change=change), self.assertRaises(ReleaseRefused):
                parse_config({**VALID, **change})

    def test_published_schema_agrees_with_validator(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual("l9.release/v1", schema["title"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(FIELDS), set(schema["required"]))
        self.assertEqual(set(FIELDS) | set(OPTIONAL_FIELDS), set(schema["properties"]))
        self.assertEqual(
            set(ADAPTER_VERSION_AUTHORITY), set(schema["properties"]["adapter"]["enum"])
        )
        pairs = {
            rule["if"]["properties"]["adapter"]["const"]: rule["then"]["properties"][
                "version_authority"
            ]["const"]
            for rule in schema["allOf"]
        }
        self.assertEqual(ADAPTER_VERSION_AUTHORITY, pairs)

    def test_core_itself_is_refused(self) -> None:
        with self.assertRaisesRegex(ReleaseRefused, "tag-and-release.sh"):
            refuse_core_repository("Quantum-L9/l9-ci-core")
        refuse_core_repository("Quantum-L9/l9-meta-injector")

    def test_examples_are_valid(self) -> None:
        examples = sorted(
            (ROOT / "docs" / "release" / "examples").glob("*.release.json")
        )
        self.assertGreaterEqual(len(examples), 2)
        for path in examples:
            with self.subTest(example=path.name):
                parse_config(json.loads(path.read_text(encoding="utf-8")))


class IdentityTests(unittest.TestCase):
    def test_strict_semver_core(self) -> None:
        identity = release_identity("4.4.0")
        self.assertEqual(
            ("v4.4.0", "v4", 4),
            (identity.exact_tag, identity.major_tag, identity.major),
        )
        for bad in ("4.02.0", "04.2.0", "4.2", "4.2.0-rc.1", "4.2.0+b", "v4.2.0"):
            with self.subTest(version=bad), self.assertRaises(ReleaseRefused):
                release_identity(bad)

    def test_version_authorities(self) -> None:
        self.assertEqual(
            "3.0.0",
            read_version(
                "pyproject.toml", '[project]\nname = "x"\nversion = "3.0.0"\n'
            ),
        )
        self.assertEqual("4.4.0", read_version("package.json", '{"version": "4.4.0"}'))
        with self.assertRaisesRegex(ReleaseRefused, "dynamic"):
            read_version(
                "pyproject.toml", '[project]\nname = "x"\ndynamic = ["version"]\n'
            )
        with self.assertRaises(ReleaseRefused):
            read_version("package.json", "{}")

    def test_changelog_requires_dated_section(self) -> None:
        text = (
            "# Changelog\n\n## Unreleased\n\n- next\n\n## 4.4.0 - 2026-11-14\n\n"
            "Body line.\n\n## 4.3.0 - 2026-11-03\n\n- old\n"
        )
        section = changelog_section(text, "4.4.0")
        self.assertEqual(("2026-11-14", "Body line."), (section.date, section.body))
        self.assertEqual(
            "2026-11-03", changelog_section("## [4.3.0] - 2026-11-03\n", "4.3.0").date
        )
        for bad in ("## 4.4.0\n", "## 4.4.0 - soon\n", "## 4.4.0 - 2026-13-40\n", ""):
            with self.subTest(text=bad), self.assertRaises(ReleaseRefused):
                changelog_section(bad, "4.4.0")


def observed(**changes: object) -> Observed:
    base: dict[str, object] = {
        "head": HEAD,
        "version": "1.2.0",
        "tags": {"v1.1.0": OTHER},
        "major_tag_version": None,
        "release_exists": False,
        "release_assets": (),
        "major_declared": False,
    }
    base.update(changes)
    return Observed(**base)  # type: ignore[arg-type]


class PlanDecisionTests(unittest.TestCase):
    def test_new_release_has_every_side_effect_pending(self) -> None:
        plan = decide(observed())
        self.assertTrue(plan.is_release_commit)
        self.assertEqual(
            (True, True, True, False),
            (
                plan.create_tag,
                plan.create_release,
                plan.upload_assets,
                plan.advance_major,
            ),
        )
        self.assertTrue(plan.work_pending)

    def test_the_plan_names_its_commit(self) -> None:
        self.assertEqual(HEAD, decide(observed()).commit)
        self.assertEqual(HEAD, decide(observed(version="1.1.0")).commit)

    def test_non_bump_push_is_a_no_op(self) -> None:
        plan = decide(observed(version="1.1.0"))
        self.assertFalse(plan.is_release_commit)
        self.assertFalse(plan.work_pending)

    def test_version_not_ahead_is_refused(self) -> None:
        for version in ("1.0.9", "0.9.0"):
            with (
                self.subTest(version=version),
                self.assertRaisesRegex(ReleaseRefused, "not ahead"),
            ):
                decide(observed(version=version))

    def test_partial_publication_finishes_only_what_is_missing(self) -> None:
        tag_only = decide(observed(tags={"v1.1.0": OTHER, "v1.2.0": HEAD}))
        self.assertEqual(
            (False, True, True),
            (tag_only.create_tag, tag_only.create_release, tag_only.upload_assets),
        )
        sums_missing = decide(
            observed(
                tags={"v1.2.0": HEAD}, release_exists=True, release_assets=("x.whl",)
            )
        )
        self.assertEqual(
            (False, False, True),
            (
                sums_missing.create_tag,
                sums_missing.create_release,
                sums_missing.upload_assets,
            ),
        )
        complete = decide(
            observed(
                tags={"v1.2.0": HEAD},
                release_exists=True,
                release_assets=("x.whl", "SHA256SUMS"),
            )
        )
        self.assertTrue(complete.is_release_commit)
        self.assertFalse(complete.work_pending)

    def test_major_tag_create_advance_hold_regress(self) -> None:
        created = decide(observed(major_declared=True))
        self.assertEqual(
            ("create", True, None),
            (created.major_verdict, created.advance_major, created.previous_major_sha),
        )
        advanced = decide(
            observed(
                major_declared=True,
                tags={"v1.1.0": OTHER, "v1": OTHER},
                major_tag_version="1.1.0",
            )
        )
        self.assertEqual(
            ("advance", OTHER), (advanced.major_verdict, advanced.previous_major_sha)
        )
        held = decide(
            observed(
                major_declared=True,
                tags={"v1.2.0": HEAD, "v1": HEAD},
                release_exists=True,
                release_assets=("SHA256SUMS",),
            )
        )
        self.assertEqual(("hold", False), (held.major_verdict, held.work_pending))
        with self.assertRaisesRegex(ReleaseRefused, "refusing to move it back"):
            decide(
                observed(
                    major_declared=True,
                    tags={"v1.1.0": OTHER, "v1": OTHER},
                    major_tag_version="1.3.0",
                )
            )

    def test_undeclared_major_is_never_touched(self) -> None:
        plan = decide(observed(tags={"v1.1.0": OTHER, "v1": OTHER}))
        self.assertEqual((None, False), (plan.major_tag, plan.advance_major))


def sdist(order: list[str], mtime: int, uid: int, gzip_mtime: int) -> bytes:
    contents = {
        "pkg-1.0/PKG-INFO": b"Name: pkg\n",
        "pkg-1.0/a.py": b"A = 1\n",
        "pkg-1.0/sub/b.py": b"B = 2\n",
    }
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for name in order:
            info = tarfile.TarInfo(name)
            info.size = len(contents[name])
            info.mtime, info.uid, info.uname, info.mode = mtime, uid, "someone", 0o644
            tar.addfile(info, io.BytesIO(contents[name]))
    out = io.BytesIO()
    with gzip.GzipFile(
        filename="pkg-1.0.tar", mode="wb", fileobj=out, mtime=gzip_mtime
    ) as stream:
        stream.write(raw.getvalue())
    return out.getvalue()


class NormalisationTests(unittest.TestCase):
    NAMES = ["pkg-1.0/PKG-INFO", "pkg-1.0/a.py", "pkg-1.0/sub/b.py"]

    def test_two_divergent_envelopes_normalise_to_identical_bytes(self) -> None:
        first = sdist(self.NAMES, 1_700_000_000, 1000, 1_700_000_001)
        second = sdist(list(reversed(self.NAMES)), 1_800_000_000, 2000, 1_800_000_002)
        self.assertNotEqual(first, second)
        epoch = 1_794_678_803
        self.assertEqual(normalise_sdist(first, epoch), normalise_sdist(second, epoch))

    def test_envelope_fields_and_member_content(self) -> None:
        epoch = 1_794_678_803
        result = normalise_sdist(sdist(list(reversed(self.NAMES)), 5, 7, 9), epoch)
        self.assertEqual(b"\x1f\x8b\x08\x00", result[:4])  # no FNAME flag
        self.assertEqual(b"\x00\x00\x00\x00", result[4:8])  # gzip mtime 0
        with tarfile.open(fileobj=io.BytesIO(result), mode="r:gz") as tar:
            members = tar.getmembers()
            self.assertEqual(self.NAMES, [member.name for member in members])
            for member in members:
                self.assertEqual(
                    (epoch, 0, 0, "", ""),
                    (member.mtime, member.uid, member.gid, member.uname, member.gname),
                )
                self.assertEqual({}, member.pax_headers)
            stream = tar.extractfile("pkg-1.0/sub/b.py")
            assert stream is not None
            self.assertEqual(b"B = 2\n", stream.read())

    def test_unreadable_sdist_is_refused(self) -> None:
        with self.assertRaises(ReleaseRefused):
            normalise_sdist(b"not a tarball", 0)


class SumsTests(unittest.TestCase):
    def test_round_trip_and_rejections(self) -> None:
        files = {"b.whl": b"b", "a.tar.gz": b"a"}
        text = sums_text(files)
        self.assertEqual(text.splitlines()[0].split("  ")[1], "a.tar.gz")
        self.assertEqual(
            {n: hashlib.sha256(d).hexdigest() for n, d in files.items()},
            parse_sums(text),
        )
        for bad in (
            "",
            "abc  x\n",
            f"{'0' * 64} x\n",
            f"{'0' * 64}  dir/x\n",
            f"{'0' * 64}  SHA256SUMS\n",
        ):
            with self.subTest(text=bad), self.assertRaises(ReleaseRefused):
                parse_sums(bad)


class PackageDigestTests(unittest.TestCase):
    """MC-A449(b): an optional, derived package_digest (L8-PKGDIGEST (a))."""

    SUMS = {"pkg-1.0.0-py3-none-any.whl": "1" * 64, "pkg-1.0.0.tar.gz": "2" * 64}
    ARGS = ("Quantum-L9/p", "1.0.0", "v1.0.0", "v1", "c" * 40, "python-uv")

    def document(self, sums: dict[str, str]) -> dict[str, object]:
        return identity_document(*self.ARGS, sums, 1797308004)

    def test_nothing_declared_is_byte_identical_to_the_document_before(self) -> None:
        # The exact bytes encode() wrote before package_digest existed.
        expected = (
            "{\n"
            '  "schema": "l9.release-identity/v1",\n'
            '  "repository": "Quantum-L9/p",\n'
            '  "version": "1.0.0",\n'
            '  "tag": "v1.0.0",\n'
            '  "channel": "v1",\n'
            f'  "commit": "{"c" * 40}",\n'
            '  "adapter": "python-uv",\n'
            '  "source_date_epoch": 1797308004,\n'
            '  "published_at": "2026-12-15T04:13:24Z",\n'
            '  "files": {\n'
            f'    "pkg-1.0.0-py3-none-any.whl": "{"1" * 64}",\n'
            f'    "pkg-1.0.0.tar.gz": "{"2" * 64}"\n'
            "  }\n"
            "}\n"
        ).encode("utf-8")
        self.assertEqual(expected, encode_identity(self.document(self.SUMS)))
        self.assertIsNone(parse_config(dict(VALID)).package_digest_path)

    def test_a_package_tree_asset_becomes_the_package_digest(self) -> None:
        sums = {**self.SUMS, "pkg-1.0.0.package-tree": "3" * 64}
        document = self.document(sums)
        self.assertEqual(f"sha256:{'3' * 64}", document["package_digest"])
        encoded = encode_identity(document).decode("utf-8")
        self.assertTrue(
            encoded.endswith(f'  "package_digest": "sha256:{"3" * 64}"\n}}\n')
        )
        validate_identity(
            json.loads(encoded),
            repository="Quantum-L9/p",
            tag="v1.0.0",
            version="1.0.0",
            commit="c" * 40,
            channel="v1",
            sums=sums,
        )

    def test_validate_refuses_a_digest_the_assets_do_not_carry(self) -> None:
        sums = {**self.SUMS, "pkg-1.0.0.package-tree": "3" * 64}
        claims = {
            "tampered": dict(self.document(sums), package_digest=f"sha256:{'4' * 64}"),
            "omitted": {
                k: v for k, v in self.document(sums).items() if k != "package_digest"
            },
            "invented": dict(
                self.document(self.SUMS), package_digest=f"sha256:{'3' * 64}"
            ),
        }
        for label, document in claims.items():
            with (
                self.subTest(label),
                self.assertRaisesRegex(ReleaseRefused, "package_digest"),
            ):
                validate_identity(
                    document,
                    repository="Quantum-L9/p",
                    tag="v1.0.0",
                    version="1.0.0",
                    commit="c" * 40,
                    channel="v1",
                    sums=sums if label != "invented" else self.SUMS,
                )

    def test_two_package_trees_are_refused(self) -> None:
        sums = {**self.SUMS, "a-1.package-tree": "3" * 64, "b-1.package-tree": "4" * 64}
        with self.assertRaisesRegex(ReleaseRefused, "more than one package tree"):
            self.document(sums)

    def test_the_declaration_is_optional_and_contained(self) -> None:
        config = parse_config({**VALID, "package_digest_path": "src/pkg"})
        self.assertEqual("src/pkg", config.package_digest_path)
        for bad in ("", "/src/pkg", "../pkg", "src/../pkg", "src//pkg", "src\\pkg", 1):
            with self.subTest(bad=bad), self.assertRaises(ReleaseRefused):
                parse_config({**VALID, "package_digest_path": bad})

    def tree(
        self, files: dict[str, bytes], commit_extra=None
    ) -> tuple[pathlib.Path, str]:
        directory = pathlib.Path(tempfile.mkdtemp(prefix="l9-package-tree-"))
        git(directory, "init", "--quiet", "--initial-branch=main")
        for name, data in files.items():
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if commit_extra is not None:
            commit_extra(directory)
        git(directory, "add", "--force", "--", ".")
        git(directory, "commit", "--quiet", "-m", "tree")
        return directory, git(directory, "rev-parse", "HEAD").strip()

    def test_the_tree_is_regular_files_in_utf8_byte_order(self) -> None:
        files = {
            "src/pkg/a.py": b"a = 1\n",
            "src/pkg/B.py": b"B = 1\n",
            "src/pkg/_x.py": b"x = 1\n",
            "src/pkg/sub/c.py": b"",
            "src/pkg/__pycache__/a.cpython-312.pyc": b"\x00",
            "src/pkg/sub/d.pyc": b"\x01",
            "src/other.py": b"outside\n",
        }
        work, commit = self.tree(files)
        tree = package_tree(work, commit, "src/pkg")
        # "B.py" < "_x.py" < "a.py" < "sub/c.py" by bytes; a locale collation
        # would order the first three otherwise.
        expected = b"".join(
            name.encode()
            + b"\0"
            + hashlib.sha256(data).hexdigest().encode()
            + b"\0"
            + str(len(data)).encode()
            + b"\n"
            for name, data in (
                ("B.py", b"B = 1\n"),
                ("_x.py", b"x = 1\n"),
                ("a.py", b"a = 1\n"),
                ("sub/c.py", b""),
            )
        )
        self.assertEqual(expected, tree)
        self.assertEqual(
            "pkg-2.0.0.package-tree", package_tree_name("src/pkg", "2.0.0")
        )

    def test_a_tree_without_regular_files_or_with_a_symlink_is_refused(self) -> None:
        work, commit = self.tree({"src/pkg/a.py": b"a\n"})
        with self.assertRaisesRegex(ReleaseRefused, "holds no regular file"):
            package_tree(work, commit, "src/absent")
        work, commit = self.tree(
            {"src/pkg/a.py": b"a\n"},
            lambda root: (root / "src/pkg/link.py").symlink_to("a.py"),
        )
        with self.assertRaisesRegex(ReleaseRefused, "not a regular file"):
            package_tree(work, commit, "src/pkg")


class VersionPathConfigTests(unittest.TestCase):
    """Founder decision D1: the nested ``package_dir`` layout."""

    def test_root_layout_is_unchanged(self) -> None:
        config = parse_config(dict(VALID))
        self.assertEqual(
            ("pyproject.toml", "pyproject.toml", "."),
            (config.version_path, config.version_file, config.package_dir),
        )

    def test_nested_version_path_is_the_single_authority(self) -> None:
        config = parse_config(
            {**VALID, "version_authority": "constellation-gate/pyproject.toml"}
        )
        self.assertEqual(
            (
                "constellation-gate/pyproject.toml",
                "pyproject.toml",
                "constellation-gate",
            ),
            (config.version_path, config.version_file, config.package_dir),
        )
        node = parse_config(
            {**VALID, "adapter": "node-npm", "version_authority": "a/b/package.json"}
        )
        self.assertEqual("a/b", node.package_dir)

    def test_escaping_paths_are_refused_with_a_typed_reason(self) -> None:
        for value in (
            "/pyproject.toml",
            "../pyproject.toml",
            "pkg/../pyproject.toml",
            "pkg/../../outside/pyproject.toml",
            "./pyproject.toml",
            "pkg/./pyproject.toml",
            "pkg//pyproject.toml",
            "pkg\\pyproject.toml",
            "pkg/",
            "",
            5,
        ):
            with (
                self.subTest(value=value),
                self.assertRaises(VersionPathRefused) as caught,
            ):
                parse_config({**VALID, "version_authority": value})
            self.assertEqual("not_contained", caught.exception.reason)

    def test_nested_path_must_still_name_the_adapter_file(self) -> None:
        for value in (
            "pkg/package.json",
            "pkg/pyproject.toml.bak",
            "pkg/setup.cfg",
            "pyproject.toml/pkg",
        ):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ReleaseRefused, "reads its version from"),
            ):
                parse_config({**VALID, "version_authority": value})

    def test_published_schema_admits_exactly_what_the_validator_admits(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        field = schema["properties"]["version_authority"]
        nested = {
            rule["properties"]["adapter"]["const"]: rule["properties"][
                "version_authority"
            ]["pattern"]
            for rule in schema["anyOf"]
        }

        def schema_admits(adapter: str, value: str) -> bool:
            if not re.search(field["pattern"], value):
                return False
            if not re.search(nested[adapter], value):
                return False
            for rule in schema["allOf"]:
                condition = rule["if"]["properties"]
                if condition["adapter"]["const"] == adapter and re.search(
                    condition["version_authority"]["pattern"], value
                ):
                    expected = rule["then"]["properties"]["version_authority"]
                    if value != expected["const"]:
                        return False
            return True

        def validator_admits(adapter: str, value: str) -> bool:
            try:
                parse_config({**VALID, "adapter": adapter, "version_authority": value})
            except ReleaseRefused:
                return False
            return True

        for adapter in ADAPTER_VERSION_AUTHORITY:
            for value in (
                "pyproject.toml",
                "package.json",
                "pkg/pyproject.toml",
                "pkg/package.json",
                "a/b/pyproject.toml",
                "a/b/package.json",
                "../pyproject.toml",
                "pkg/../package.json",
                "./package.json",
                "pkg/./pyproject.toml",
                "/pyproject.toml",
                "pkg//pyproject.toml",
                "pkg\\pyproject.toml",
                "..pkg/pyproject.toml",
                ".hidden/package.json",
                "pkg/xpyproject.toml",
                "setup.cfg",
            ):
                with self.subTest(adapter=adapter, value=value):
                    self.assertEqual(
                        validator_admits(adapter, value),
                        schema_admits(adapter, value),
                    )


if __name__ == "__main__":
    unittest.main()

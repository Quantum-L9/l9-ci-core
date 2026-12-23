"""End-to-end releases of throwaway repositories, one per ecosystem.

Git runs for real against a bare ``origin``; GitHub's Releases API is the
in-memory ``FakeGitHub`` at the engine's transport boundary; ``uv`` is the
non-reproducible-envelope shim from ``support`` and ``npm`` is the real tool.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import pathlib
import sys
import tarfile
import unittest
import unittest.mock as mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from support import (  # noqa: E402
    REPOSITORY,
    FakeGitHub,
    Fixture,
    git,
    node_project,
    python_project,
    temporary,
)

from l9_release.__main__ import run  # noqa: E402
from l9_release.config import VersionPathRefused  # noqa: E402
from l9_release.errors import ReleaseInfrastructureError, ReleaseRefused  # noqa: E402
from l9_release.gitops import create_exact_tag, write_major_tag  # noqa: E402
from l9_release.identity import exact_tag_message  # noqa: E402


class ReleaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = temporary()
        self.base = pathlib.Path(self._tmp.name)
        self.fixture = Fixture(self.base)
        self.github = FakeGitHub()
        patcher = mock.patch.dict("os.environ", self.fixture.env())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.rounds = 0

    def engine(self, *argv: str) -> str:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = run(
                [
                    "--workspace",
                    str(self.fixture.work),
                    "--repository",
                    REPOSITORY,
                    *argv,
                ],
                transport=self.github,
            )
        self.assertEqual(0, code)
        return output.getvalue()

    def plan(self) -> dict[str, str]:
        text = self.engine("plan")
        return json.loads(text[text.index("{") :])

    def build(self, phases: str = "run", commit: str = "HEAD") -> pathlib.Path:
        """One build. These fixtures have no Makefile, so ``run`` stands in
        for passing phases; the phases themselves run for real in
        ``test_build_phases.py`` and ``test_release_test_receipt.py``."""

        self.rounds += 1
        dist = self.base / f"dist-{self.rounds}"
        with mock.patch("l9_release.build.run_phases"):
            self.engine(
                "--commit",
                commit,
                "build",
                "--out",
                str(dist),
                "--scratch",
                str(self.base / f"scratch-{self.rounds}"),
                "--phases",
                phases,
            )
        return dist

    def release(self) -> pathlib.Path:
        dist = self.build()
        self.engine("publish", "--dist", str(dist))
        return dist


class PythonUvReleaseTests(ReleaseCase):
    def test_full_release_then_idempotent_rerun(self) -> None:
        python_project(self.fixture, "1.0.0")
        head = self.fixture.commit("release 1.0.0")
        planned = self.plan()
        self.assertEqual(
            ("true", "true", "true", "true", "v1.0.0"),
            (
                planned["create_tag"],
                planned["create_release"],
                planned["upload_assets"],
                planned["work_pending"],
                planned["exact_tag"],
            ),
        )

        dist = self.release()
        sums = (dist / "SHA256SUMS").read_text(encoding="utf-8")
        self.assertIn("release_fixture-1.0.0.tar.gz", sums)
        self.assertIn("release_fixture-1.0.0-py3-none-any.whl", sums)
        self.assertEqual(head, self.fixture.remote_tag("v1.0.0"))
        kind = git(
            self.fixture.work,
            "cat-file",
            "-t",
            git(self.fixture.work, "ls-remote", "origin", "refs/tags/v1.0.0").split()[
                0
            ],
        ).strip()
        self.assertEqual("tag", kind)  # annotated
        release = self.github.releases["v1.0.0"]
        self.assertIn("- Release 1.0.0.", release["body"])
        self.assertIn(f"- Commit: `{head}`", release["body"])
        self.assertIn(sums, release["body"])
        self.assertEqual(
            sorted(
                [
                    *(line.split("  ")[1] for line in sums.splitlines()),
                    "SHA256SUMS",
                    "l9-release.json",
                ]
            ),
            sorted(asset["name"] for asset in release["assets"]),
        )
        identity_asset = next(
            asset for asset in release["assets"] if asset["name"] == "l9-release.json"
        )
        identity = json.loads(self.github.blobs[identity_asset["id"]])
        self.assertEqual("l9.release-identity/v1", identity["schema"])
        self.assertEqual(head, identity["commit"])
        self.assertEqual("v1.0.0", identity["tag"])
        self.assertEqual("v1", identity["channel"])
        self.assertEqual(
            {line.split("  ")[1]: line.split("  ")[0] for line in sums.splitlines()},
            identity["files"],
        )
        self.assertIsNone(self.fixture.remote_tag("v1"))  # not declared

        rerun = self.plan()
        self.assertEqual(
            ("true", "false"), (rerun["is_release_commit"], rerun["work_pending"])
        )
        uploads = len(self.github.blobs)
        self.engine("publish", "--dist", str(dist))
        self.assertEqual(uploads, len(self.github.blobs))
        self.assertIn("asset(s) verified", self.engine("verify", "--dist", str(dist)))

    def test_a_declared_package_tree_is_attested_published_and_verified(
        self,
    ) -> None:
        # MC-A449(b): .l9/release.json declares package_digest_path, so the
        # release carries the tree asset in SHA256SUMS and l9-release.json
        # carries package_digest = sha256 of that asset.
        python_project(self.fixture, "1.0.0")
        declaration = json.loads(
            (self.fixture.work / ".l9" / "release.json").read_text(encoding="utf-8")
        )
        declaration["package_digest_path"] = "src/release_fixture"
        self.fixture.write(".l9/release.json", json.dumps(declaration, indent=2) + "\n")
        self.fixture.write("src/release_fixture/__pycache__/x.cpython-312.pyc", "")
        head = self.fixture.commit("release 1.0.0")

        dist = self.release()
        name = "release_fixture-1.0.0.package-tree"
        tree = (dist / name).read_bytes()
        init = b'VERSION = "1.0.0"\n'
        self.assertEqual(
            b"__init__.py\0"
            + hashlib.sha256(init).hexdigest().encode()
            + b"\0"
            + str(len(init)).encode()
            + b"\n",
            tree,
        )
        digest = hashlib.sha256(tree).hexdigest()
        sums = (dist / "SHA256SUMS").read_text(encoding="utf-8")
        self.assertIn(f"{digest}  {name}\n", sums)
        release = self.github.releases["v1.0.0"]
        self.assertIn(name, [asset["name"] for asset in release["assets"]])
        identity_asset = next(
            asset for asset in release["assets"] if asset["name"] == "l9-release.json"
        )
        identity = json.loads(self.github.blobs[identity_asset["id"]])
        self.assertEqual(head, identity["commit"])
        self.assertEqual(f"sha256:{digest}", identity["package_digest"])
        self.assertEqual(digest, identity["files"][name])
        self.assertIn("asset(s) verified", self.engine("verify", "--dist", str(dist)))

    def test_builds_are_reproducible_across_independent_runs(self) -> None:
        python_project(self.fixture, "1.0.0")
        self.fixture.commit("release 1.0.0")
        first, second = self.build(), self.build()
        self.assertEqual(
            (first / "SHA256SUMS").read_bytes(), (second / "SHA256SUMS").read_bytes()
        )

    def test_the_notes_link_the_run_in_the_repository_that_ran_it(self) -> None:
        # The runner is hosted by the factory, so a link into the released
        # repository answers 404 (Cursor-Governance v4.0.1).
        python_project(self.fixture, "1.0.0")
        self.fixture.commit("release 1.0.0")
        run_of = {
            "GITHUB_REPOSITORY": "Quantum-L9/release-host",
            "GITHUB_RUN_ID": "4711",
        }
        with mock.patch.dict("os.environ", run_of):
            self.release()
        self.assertIn(
            "- Workflow run: "
            "https://github.com/Quantum-L9/release-host/actions/runs/4711\n",
            self.github.releases["v1.0.0"]["body"],
        )

    def test_partial_publication_converges_on_rerun(self) -> None:
        python_project(self.fixture, "1.0.0")
        self.fixture.commit("release 1.0.0")
        dist = self.build()
        self.github.fail_upload_after = 1
        with self.assertRaisesRegex(ReleaseInfrastructureError, "HTTP 502"):
            run(
                [
                    "--workspace",
                    str(self.fixture.work),
                    "--repository",
                    REPOSITORY,
                    "publish",
                    "--dist",
                    str(dist),
                ],
                transport=self.github,
            )
        stranded = self.plan()
        self.assertEqual(
            ("false", "false", "true"),
            (
                stranded["create_tag"],
                stranded["create_release"],
                stranded["upload_assets"],
            ),
        )
        self.github.fail_upload_after = None
        self.engine("publish", "--dist", str(dist))
        self.assertEqual("false", self.plan()["work_pending"])

    def test_next_release_and_non_bump_push(self) -> None:
        python_project(self.fixture, "1.0.0")
        self.fixture.commit("release 1.0.0")
        self.release()
        self.fixture.write("README.md", "docs only\n")
        self.fixture.commit("docs")
        self.assertEqual(
            ("false", "false"),
            (self.plan()["is_release_commit"], self.plan()["work_pending"]),
        )
        python_project(self.fixture, "1.1.0")
        head = self.fixture.commit("release 1.1.0")
        self.release()
        self.assertEqual(head, self.fixture.remote_tag("v1.1.0"))


class RefusalTests(ReleaseCase):
    def refused(self, *argv: str) -> str:
        with (
            self.assertRaises(ReleaseRefused) as caught,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            run(
                [
                    "--workspace",
                    str(self.fixture.work),
                    "--repository",
                    REPOSITORY,
                    *argv,
                ],
                transport=self.github,
            )
        return str(caught.exception)

    def test_dirty_tree(self) -> None:
        python_project(self.fixture, "1.0.0")
        self.fixture.commit("release 1.0.0")
        self.fixture.write("src/release_fixture/__init__.py", "VERSION = 'dirty'\n")
        message = self.refused(
            "build",
            "--out",
            str(self.base / "d"),
            "--scratch",
            str(self.base / "s"),
            "--phases",
            "verified-upstream",
        )
        self.assertIn("dirty", message)

    def test_version_not_ahead(self) -> None:
        python_project(self.fixture, "2.0.0")
        self.fixture.commit("release 2.0.0")
        self.release()
        python_project(self.fixture, "1.5.0")
        self.fixture.commit("regress")
        self.assertIn("not ahead", self.refused("plan"))

    def test_no_changelog_section(self) -> None:
        python_project(self.fixture, "1.0.0", dated=False)
        self.fixture.commit("release 1.0.0")
        self.assertIn("CHANGELOG", self.refused("plan"))

    def test_existing_exact_tag_is_never_overwritten(self) -> None:
        python_project(self.fixture, "1.0.0")
        first = self.fixture.commit("release 1.0.0")
        create_exact_tag(self.fixture.work, "origin", "v1.0.0", first, "v1.0.0")
        self.fixture.write("README.md", "later\n")
        second = self.fixture.commit("later")
        git(self.fixture.work, "tag", "--delete", "v1.0.0")
        with self.assertRaisesRegex(ReleaseInfrastructureError, "git push"):
            create_exact_tag(self.fixture.work, "origin", "v1.0.0", second, "again")
        self.assertEqual(first, self.fixture.remote_tag("v1.0.0"))
        # The plan sees the tag elsewhere: this push is not a release. The tag
        # was not written by the engine, so there is no publication to finish.
        planned = self.plan()
        self.assertEqual("false", planned["is_release_commit"])
        self.assertIn("v1.0.0 was not written by this engine", planned["reason"])

    def test_tag_writers_refuse_the_wrong_namespace(self) -> None:
        python_project(self.fixture, "1.0.0")
        head = self.fixture.commit("release 1.0.0")
        with self.assertRaisesRegex(ReleaseInfrastructureError, "non-exact"):
            create_exact_tag(self.fixture.work, "origin", "v1", head, "m")
        with self.assertRaisesRegex(ReleaseInfrastructureError, "non-major"):
            write_major_tag(self.fixture.work, "origin", "v1.0.0", head, None)

    def test_core_repository_refused(self) -> None:
        python_project(self.fixture, "1.0.0")
        self.fixture.commit("release 1.0.0")
        with self.assertRaisesRegex(ReleaseRefused, "tag-and-release.sh"):
            run(
                [
                    "--workspace",
                    str(self.fixture.work),
                    "--repository",
                    "Quantum-L9/l9-ci-core",
                    "plan",
                ],
                transport=self.github,
            )

    def test_repository_without_declaration_is_untouched(self) -> None:
        self.fixture.write("README.md", "no release declaration\n")
        self.fixture.commit("init")
        output = self.engine("plan")
        self.assertIn("does not release", output)
        self.assertEqual([], self.github.calls)


class InterruptedReleaseTests(ReleaseCase):
    """A publish that stopped after its exact tag, once main has moved on.

    The tag push is the first side effect and ``SHA256SUMS`` the last of the
    Release, so a run lost in between leaves a version that is tagged but never
    released. Every later plan of a newer head used to call that "not a new
    release" and report success.
    """

    def interrupted(self, **failure: object) -> str:
        """Commit and publish 1.0.0, losing GitHub partway; the tagged commit."""

        head = self.fixture.commit("release 1.0.0")
        dist = self.build()
        with (
            mock.patch.multiple(self.github, **failure),
            self.assertRaisesRegex(ReleaseInfrastructureError, "HTTP 502"),
        ):
            self.engine("publish", "--dist", str(dist))
        self.assertEqual(head, self.fixture.remote_tag("v1.0.0"))
        return head

    def move_main(self) -> str:
        self.fixture.write("README.md", "merged after the interrupted release\n")
        return self.fixture.commit("docs")

    def finish(self) -> dict[str, str]:
        """What the runner does: build and publish the commit the plan names."""

        planned = self.plan()
        dist = self.build(commit=planned["commit"])
        self.engine("--commit", planned["commit"], "publish", "--dist", str(dist))
        return planned

    def test_a_publish_lost_after_its_tag_is_finished_where_it_was_tagged(
        self,
    ) -> None:
        python_project(self.fixture, "1.0.0")
        tagged = self.interrupted(fail_create=True)
        self.assertEqual({}, self.github.releases)
        moved = self.move_main()
        self.assertNotEqual(tagged, moved)

        planned = self.finish()

        self.assertEqual(
            (tagged, "true", "false", "true", "true"),
            (
                planned["commit"],
                planned["work_pending"],
                planned["create_tag"],
                planned["create_release"],
                planned["upload_assets"],
            ),
        )
        self.assertIn(f"resuming v1.0.0 at {tagged}", planned["reason"])
        self.assertEqual(tagged, self.fixture.remote_tag("v1.0.0"))  # never moved
        release = self.github.releases["v1.0.0"]
        self.assertIn(f"- Commit: `{tagged}`", release["body"])
        self.assertNotIn(moved, release["body"])
        self.assertIn("SHA256SUMS", [asset["name"] for asset in release["assets"]])
        after = self.plan()
        self.assertEqual(
            (moved, "false", "false"),
            (after["commit"], after["is_release_commit"], after["work_pending"]),
        )
        self.assertNotIn("not resumed", after["reason"])

    def test_a_publish_lost_between_assets_keeps_what_was_uploaded(self) -> None:
        python_project(self.fixture, "1.0.0")
        tagged = self.interrupted(fail_upload_after=1)
        kept = dict(self.github.releases["v1.0.0"]["assets"][0])
        self.move_main()

        planned = self.finish()

        self.assertEqual(
            (tagged, "false", "true"),
            (planned["commit"], planned["create_release"], planned["upload_assets"]),
        )
        assets = self.github.releases["v1.0.0"]["assets"]
        self.assertEqual(kept, assets[0])
        self.assertIn("SHA256SUMS", [asset["name"] for asset in assets])

    def test_a_resumed_release_follows_the_declaration_it_was_tagged_with(
        self,
    ) -> None:
        node_project(self.fixture, "1.0.0", major_tag=False)
        tagged = self.interrupted(fail_create=True)
        # Main declares a major tag and another changelog afterwards.
        node_project(self.fixture, "1.0.0", major_tag=True)
        declaration = json.loads(
            (self.fixture.work / ".l9/release.json").read_text(encoding="utf-8")
        )
        declaration["changelog"] = "docs/CHANGELOG.md"
        self.fixture.write(".l9/release.json", json.dumps(declaration))
        git(self.fixture.work, "rm", "--quiet", "CHANGELOG.md")
        self.fixture.commit("move the changelog")

        self.assertEqual(tagged, self.finish()["commit"])

        self.assertIn("v1.0.0", self.github.releases)
        self.assertIsNone(self.fixture.remote_tag("v1"))

    def test_publish_refuses_a_build_of_the_newer_head(self) -> None:
        python_project(self.fixture, "1.0.0")
        tagged = self.interrupted(fail_create=True)
        moved = self.move_main()
        dist = self.build()  # built from the moved head
        with self.assertRaisesRegex(
            ReleaseRefused, f"build and publish that commit, not {moved}"
        ):
            self.engine("publish", "--dist", str(dist))
        self.assertEqual({}, self.github.releases)
        self.assertEqual(tagged, self.fixture.remote_tag("v1.0.0"))

    def not_resumed(self, reason: str) -> None:
        planned = self.plan()
        self.assertEqual(
            ("false", "false"), (planned["is_release_commit"], planned["work_pending"])
        )
        self.assertEqual(
            planned["commit"], git(self.fixture.work, "rev-parse", "HEAD").strip()
        )
        self.assertIn(
            "has no complete GitHub Release and is not resumed", planned["reason"]
        )
        self.assertIn(reason, planned["reason"])

    def test_a_tag_off_this_branch_is_not_resumed(self) -> None:
        python_project(self.fixture, "1.0.0")
        self.fixture.commit("release 1.0.0")
        git(self.fixture.work, "checkout", "--quiet", "-b", "side")
        self.fixture.write("README.md", "never merged\n")
        git(self.fixture.work, "add", "--all")
        git(self.fixture.work, "commit", "--quiet", "-m", "side")
        side = git(self.fixture.work, "rev-parse", "HEAD").strip()
        create_exact_tag(
            self.fixture.work,
            "origin",
            "v1.0.0",
            side,
            exact_tag_message(REPOSITORY, "1.0.0", "2026-11-14", side),
        )
        git(self.fixture.work, "checkout", "--quiet", "main")
        self.not_resumed(f"{side} is not on this branch")

    def test_a_lightweight_tag_is_not_resumed(self) -> None:
        python_project(self.fixture, "1.0.0")
        first = self.fixture.commit("release 1.0.0")
        git(self.fixture.work, "push", "--quiet", "origin", f"{first}:refs/tags/v1.0.0")
        self.move_main()
        self.not_resumed("v1.0.0 was not written by this engine")

    def test_an_engine_tag_of_another_repository_is_not_resumed(self) -> None:
        python_project(self.fixture, "1.0.0")
        first = self.fixture.commit("release 1.0.0")
        message = exact_tag_message("Quantum-L9/other", "1.0.0", "2026-11-14", first)
        create_exact_tag(self.fixture.work, "origin", "v1.0.0", first, message)
        self.move_main()
        self.not_resumed("v1.0.0 was not written by this engine")

    def test_a_shallow_checkout_says_what_it_cannot_prove(self) -> None:
        python_project(self.fixture, "1.0.0")
        self.interrupted(fail_create=True)
        self.move_main()
        shallow = self.base / "shallow"
        git(
            self.base,
            "clone",
            "--quiet",
            "--depth=1",
            self.fixture.origin.as_uri(),
            str(shallow),
        )
        with mock.patch.object(self.fixture, "work", shallow):
            self.not_resumed("this checkout is shallow")


class NodeNpmReleaseTests(ReleaseCase):
    def test_release_with_forward_only_major_tag(self) -> None:
        node_project(self.fixture, "4.0.0")
        first = self.fixture.commit("release 4.0.0")
        self.assertEqual("create", self.plan()["major_verdict"])
        dist = self.release()
        self.assertEqual(
            ["release-fixture-4.0.0.tgz"],
            [
                line.split("  ")[1]
                for line in (dist / "SHA256SUMS").read_text().splitlines()
            ],
        )
        self.assertEqual(first, self.fixture.remote_tag("v4"))
        self.assertEqual(first, self.fixture.remote_tag("v4.0.0"))

        node_project(self.fixture, "4.1.0")
        second = self.fixture.commit("release 4.1.0")
        self.assertEqual(
            ("advance", first),
            (self.plan()["major_verdict"], self.plan()["previous_major_sha"]),
        )
        self.release()
        self.assertEqual(second, self.fixture.remote_tag("v4"))
        self.assertEqual(first, self.fixture.remote_tag("v4.0.0"))  # exact untouched
        self.assertEqual("false", self.plan()["work_pending"])

    def test_major_tag_lease_refuses_a_racing_writer(self) -> None:
        node_project(self.fixture, "4.0.0")
        first = self.fixture.commit("release 4.0.0")
        self.release()
        node_project(self.fixture, "4.1.0")
        second = self.fixture.commit("release 4.1.0")
        with self.assertRaisesRegex(ReleaseInfrastructureError, "git push"):
            write_major_tag(self.fixture.work, "origin", "v4", second, "0" * 40)
        self.assertEqual(first, self.fixture.remote_tag("v4"))


#: Founder decision D1 (package_dir freeze exception): a nested package layout
#: whose single version authority is ``<package_dir>/<version file>``.
PACKAGE_DIR = "constellation-gate"


def nested_release_json(adapter: str, major_tag: bool, package_dir: str) -> str:
    authority = {"python-uv": "pyproject.toml", "node-npm": "package.json"}[adapter]
    return (
        json.dumps(
            {
                "schema": "l9.release/v1",
                "adapter": adapter,
                "version_authority": f"{package_dir}/{authority}",
                "changelog": f"{package_dir}/CHANGELOG.md",
                "major_tag": major_tag,
            },
            indent=2,
        )
        + "\n"
    )


def nested_python_project(
    fixture: Fixture, version: str, package_dir: str = PACKAGE_DIR
) -> None:
    fixture.write(
        ".l9/release.json", nested_release_json("python-uv", False, package_dir)
    )
    fixture.write("README.md", "Repository root: no build configuration here.\n")
    fixture.write(
        f"{package_dir}/pyproject.toml",
        f'[project]\nname = "release-fixture"\nversion = "{version}"\n',
    )
    fixture.write(
        f"{package_dir}/src/release_fixture/__init__.py", f'VERSION = "{version}"\n'
    )
    fixture.write(
        f"{package_dir}/CHANGELOG.md",
        f"# Changelog\n\n## {version} - 2026-11-14\n\n- Release {version}.\n",
    )


class NestedLayoutCase(ReleaseCase):
    def refused_typed(self, *argv: str) -> VersionPathRefused:
        with (
            self.assertRaises(VersionPathRefused) as caught,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            run(
                ["--workspace", str(self.fixture.work), "--repository", REPOSITORY]
                + list(argv),
                transport=self.github,
            )
        return caught.exception

    def build_argv(self, name: str) -> tuple[str, ...]:
        return (
            "build",
            "--out",
            str(self.base / f"{name}-out"),
            "--scratch",
            str(self.base / f"{name}-scratch"),
            "--phases",
            "verified-upstream",
        )


class NestedPythonUvLayoutTests(NestedLayoutCase):
    def test_isolated_nested_build_is_byte_identical_across_runs(self) -> None:
        nested_python_project(self.fixture, "1.2.0")
        self.fixture.commit("release 1.2.0")
        first, second = self.build(), self.build()
        names = sorted(path.name for path in first.iterdir())
        self.assertEqual(names, sorted(path.name for path in second.iterdir()))
        self.assertEqual(
            [
                "SHA256SUMS",
                "build-record.json",
                "release_fixture-1.2.0-py3-none-any.whl",
                "release_fixture-1.2.0.tar.gz",
            ],
            names,
        )
        for name in names:
            with self.subTest(file=name):
                self.assertEqual(
                    (first / name).read_bytes(), (second / name).read_bytes()
                )
        # The adapter ran in the package directory: the sdist holds the
        # package's files at the package root and nothing from above it.
        with tarfile.open(first / "release_fixture-1.2.0.tar.gz") as sdist:
            members = sorted(sdist.getnames())
        self.assertIn("release_fixture-1.2.0/pyproject.toml", members)
        self.assertIn("release_fixture-1.2.0/src/release_fixture/__init__.py", members)
        self.assertFalse(
            [m for m in members if ".l9" in m or m.endswith("README.md")], members
        )

    def test_nested_release_reads_only_the_declared_version_path(self) -> None:
        nested_python_project(self.fixture, "1.2.0")
        head = self.fixture.commit("release 1.2.0")
        planned = self.plan()
        self.assertEqual(
            ("1.2.0", "v1.2.0"), (planned["version"], planned["exact_tag"])
        )
        dist = self.release()
        self.assertEqual(head, self.fixture.remote_tag("v1.2.0"))
        body = self.github.releases["v1.2.0"]["body"]
        self.assertIn(f"from `{PACKAGE_DIR}/pyproject.toml`", body)
        self.assertIn("asset(s) verified", self.engine("verify", "--dist", str(dist)))

    def test_ancestor_build_configuration_is_refused(self) -> None:
        for leak in ("uv.toml", "pyproject.toml", ".python-version"):
            with self.subTest(leak=leak):
                nested_python_project(self.fixture, "1.2.0")
                self.fixture.write(leak, "# would be discovered by uv\n")
                self.fixture.commit(f"add root {leak}")
                error = self.refused_typed(*self.build_argv(leak))
                self.assertEqual("ancestor_config", error.reason)
                self.assertIn(leak, str(error))
                git(self.fixture.work, "rm", "--quiet", leak)
                self.fixture.commit(f"remove root {leak}")

    def test_symlink_on_the_version_path_is_refused(self) -> None:
        nested_python_project(self.fixture, "1.2.0", package_dir="real")
        (self.fixture.work / PACKAGE_DIR).symlink_to("real")
        self.fixture.write(
            ".l9/release.json", nested_release_json("python-uv", False, PACKAGE_DIR)
        )
        self.fixture.commit("version authority behind a symlink")
        error = self.refused_typed("plan")
        self.assertEqual("symlink", error.reason)
        self.assertIn(f"{PACKAGE_DIR} is a symlink", str(error))

    def test_declared_path_absent_at_head_is_refused(self) -> None:
        nested_python_project(self.fixture, "1.2.0")
        self.fixture.write(
            ".l9/release.json", nested_release_json("python-uv", False, "elsewhere")
        )
        self.fixture.commit("declaration names a missing package")
        self.assertEqual("absent_at_ref", self.refused_typed("plan").reason)


class NestedPriorMajorTests(NestedLayoutCase):
    """A prior major tag cut before ``version_path`` existed is refused with a
    typed reason, never read from the root file or any other path."""

    def test_prior_major_without_version_path_is_refused(self) -> None:
        node_project(self.fixture, "4.0.0")  # root layout, major tag on
        first = self.fixture.commit("release 4.0.0")
        self.release()
        self.assertEqual(first, self.fixture.remote_tag("v4"))

        # Move to the nested layout at 4.1.0: v4 still points at a commit
        # whose only version file is the root package.json.
        git(self.fixture.work, "rm", "--quiet", "package.json", "index.js")
        git(self.fixture.work, "rm", "--quiet", "CHANGELOG.md")
        self.fixture.write(
            ".l9/release.json", nested_release_json("node-npm", True, PACKAGE_DIR)
        )
        self.fixture.write(
            f"{PACKAGE_DIR}/package.json",
            json.dumps(
                {
                    "name": "release-fixture",
                    "version": "4.1.0",
                    "files": ["index.js"],
                    "license": "UNLICENSED",
                }
            )
            + "\n",
        )
        self.fixture.write(f"{PACKAGE_DIR}/index.js", 'module.exports = "4.1.0";\n')
        self.fixture.write(
            f"{PACKAGE_DIR}/CHANGELOG.md",
            "# Changelog\n\n## 4.1.0 - 2026-11-14\n\n- 4.1.0\n",
        )
        self.fixture.commit("release 4.1.0, nested")
        error = self.refused_typed("plan")
        self.assertEqual("absent_at_ref", error.reason)
        self.assertIn(
            f"{PACKAGE_DIR}/package.json does not exist at {first}", str(error)
        )
        self.assertEqual(first, self.fixture.remote_tag("v4"))  # untouched


#: Pinned so the root-layout build is a pure function of this test.
PINNED_GIT = {
    "GIT_AUTHOR_NAME": "l9-release-fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "l9-release-fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2026-11-14T00:00:00+00:00",
    "GIT_COMMITTER_DATE": "2026-11-14T00:00:00+00:00",
}

#: Captured from the engine at l9-ci-core main c0e7cd53 (before the package_dir
#: exception) building this exact fixture: the root layout must stay
#: byte-identical to it.
ROOT_LAYOUT_SUMS_AT_MAIN = (
    "4e4cbe5d210cbf4727731404c7d156d0447a6e1713fd54b2b22b75e7a16efa6d  "
    "release_fixture-1.0.0-py3-none-any.whl\n"
    "f38332057d5cb8e22da2a68503e0c59acc528fad3bbdee1cbc5f877daa3c0a40  "
    "release_fixture-1.0.0.tar.gz\n"
)
ROOT_LAYOUT_EPOCH_AT_MAIN = 1794614400


class RootLayoutUnchangedTests(ReleaseCase):
    def test_root_layout_build_is_byte_identical_to_main(self) -> None:
        patcher = mock.patch.dict("os.environ", PINNED_GIT)
        patcher.start()
        self.addCleanup(patcher.stop)
        python_project(self.fixture, "1.0.0")
        head = self.fixture.commit("release 1.0.0")
        dist = self.build("verified-upstream")
        self.assertEqual(ROOT_LAYOUT_SUMS_AT_MAIN, (dist / "SHA256SUMS").read_text())
        record = json.loads((dist / "build-record.json").read_text())
        self.assertEqual(
            {
                "schema": "l9.release-build/v1",
                "adapter": "python-uv",
                "version": "1.0.0",
                "commit": head,
                "source_date_epoch": ROOT_LAYOUT_EPOCH_AT_MAIN,
                "rounds": 2,
                "phases": "verified-upstream",
                "artifacts": {
                    line.split("  ")[1]: line.split("  ")[0]
                    for line in ROOT_LAYOUT_SUMS_AT_MAIN.splitlines()
                },
            },
            record,
        )


if __name__ == "__main__":
    unittest.main()

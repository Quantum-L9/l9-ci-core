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
from collections.abc import Callable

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

from l9_bindings.converge import SKIP_CI  # noqa: E402
from l9_release.__main__ import run  # noqa: E402
from l9_release.config import VersionPathRefused  # noqa: E402
from l9_release.errors import ReleaseInfrastructureError, ReleaseRefused  # noqa: E402
from l9_release.github import Response  # noqa: E402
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
        self.assertIn("v1.0.0 does not carry the message", planned["reason"])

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

    def build_other_bytes(self) -> None:
        """Every build from now on differs, as a newer build backend's does."""

        shim = self.fixture.bin / "uv"
        text = shim.read_text(encoding="utf-8")
        self.assertIn("(1980, 1, 1", text)
        shim.write_text(text.replace("(1980, 1, 1", "(1981, 1, 1"), encoding="utf-8")

    def published(self, name: str) -> str:
        assets = self.github.releases["v1.0.0"]["assets"]
        found = next(asset["id"] for asset in assets if asset["name"] == name)
        return self.github.blobs[found].decode("utf-8")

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

    def failed_upload_is_sent_again(self, sent: int, name: str) -> None:
        """GitHub keeps an empty asset under the name of the upload it lost."""

        python_project(self.fixture, "1.0.0")
        self.interrupted(fail_upload_after=sent)
        left = self.github.releases["v1.0.0"]["assets"][-1]
        self.assertEqual("starter", left["state"])
        self.assertTrue(left["name"].endswith(name), left["name"])
        self.move_main()

        self.assertEqual("true", self.finish()["upload_assets"])

        assets = self.github.releases["v1.0.0"]["assets"]
        self.assertEqual({"uploaded"}, {asset["state"] for asset in assets})
        self.assertEqual("SHA256SUMS", assets[-1]["name"])
        self.assertEqual("false", self.plan()["work_pending"])

    def test_a_failed_first_upload_is_cleared_and_sent_again(self) -> None:
        self.failed_upload_is_sent_again(0, ".whl")

    def test_a_failed_last_upload_is_cleared_and_sent_again(self) -> None:
        self.failed_upload_is_sent_again(3, "SHA256SUMS")

    def test_a_rebuild_with_other_bytes_adds_nothing(self) -> None:
        python_project(self.fixture, "1.0.0", major_tag=True)
        tagged = self.interrupted(fail_upload_after=1)
        before = json.dumps(self.github.releases)
        kept = self.github.releases["v1.0.0"]["assets"][0]["name"]
        self.move_main()
        self.build_other_bytes()

        with self.assertRaisesRegex(
            ReleaseRefused,
            f"v1.0.0 already carries {kept}, and this build of {tagged} did not "
            "produce it. .* release the next version",
        ):
            self.finish()

        self.assertEqual(before, json.dumps(self.github.releases))
        self.assertIsNone(self.fixture.remote_tag("v1"))
        # Still unfinished, and still said to be.
        self.assertEqual("true", self.plan()["work_pending"])

    def test_the_notes_follow_the_build_that_is_published(self) -> None:
        python_project(self.fixture, "1.0.0")
        self.interrupted(fail_upload_after=0)
        first = self.github.releases["v1.0.0"]["body"]
        self.move_main()
        self.build_other_bytes()

        self.finish()

        release = self.github.releases["v1.0.0"]
        self.assertNotEqual(first, release["body"])
        self.assertIn(self.published("SHA256SUMS"), release["body"])

    def notes_after_another_build(self, edited: Callable[[str], str]) -> str:
        """The notes once a build with other bytes finished a Release whose notes
        someone had ``edited`` after its first run stopped."""

        python_project(self.fixture, "1.0.0")
        self.interrupted(fail_upload_after=0)
        release = self.github.releases["v1.0.0"]
        release["body"] = edited(release["body"])
        self.move_main()
        self.build_other_bytes()
        self.finish()
        return str(self.github.releases["v1.0.0"]["body"])

    def test_notes_a_person_wrote_are_kept(self) -> None:
        for own in (
            "Written by hand.",
            "Written by hand.\n\n### Provenance\n\nBuilt on my laptop.\n",
            "We dropped the ### Provenance block on purpose.\n",
        ):
            with self.subTest(own):
                self.setUp()
                self.assertEqual(own, self.notes_after_another_build(lambda _: own))

    def test_only_the_engines_own_block_is_rewritten(self) -> None:
        for newline in ("\n", "\r\n"):  # an edit in GitHub's web form saves CRLF
            with self.subTest(repr(newline)):
                self.setUp()
                above, below = "Read UPGRADING first.", "Thanks to everyone."
                notes = self.notes_after_another_build(
                    lambda written, newline=newline: (
                        f"{above}\n\n{written}\n{below}\n".replace("\n", newline)
                    )
                )
                self.assertTrue(notes.startswith(f"{above}\n\n"), notes)
                self.assertTrue(notes.endswith(f"\n{below}\n"), notes)
                self.assertIn(self.published("SHA256SUMS"), notes)
                self.assertEqual(1, notes.count("### Provenance"))
                self.assertEqual(1, notes.count("```text"))

    def lost_before_its_major_tag(self) -> tuple[str, str]:
        """1.1.0 published in full, its run stopped just before ``v1`` moved:
        the commits of 1.0.0 (where ``v1`` still is) and of 1.1.0."""

        python_project(self.fixture, "1.0.0", major_tag=True)
        first = self.fixture.commit("release 1.0.0")
        self.release()
        python_project(self.fixture, "1.1.0", major_tag=True)
        tagged = self.fixture.commit("release 1.1.0")
        dist = self.build()
        lost = ReleaseInfrastructureError("git push failed")
        with (
            mock.patch("l9_release.gitops.write_major_tag", side_effect=lost),
            self.assertRaises(ReleaseInfrastructureError),
        ):
            self.engine("publish", "--dist", str(dist))
        self.assertEqual(first, self.fixture.remote_tag("v1"))
        return first, tagged

    def test_a_publish_lost_before_its_major_tag_is_finished_at_that_commit(
        self,
    ) -> None:
        _, tagged = self.lost_before_its_major_tag()
        # The published files decide: a rebuild that differs adds nothing, and
        # neither does an identity document an earlier engine did not write.
        self.build_other_bytes()
        release = self.github.releases["v1.1.0"]
        release["assets"] = [
            asset for asset in release["assets"] if asset["name"] != "l9-release.json"
        ]
        before = json.dumps(self.github.releases)

        planned = self.finish()

        self.assertEqual(
            (tagged, "false", "true"),
            (planned["commit"], planned["upload_assets"], planned["advance_major"]),
        )
        self.assertEqual(tagged, self.fixture.remote_tag("v1"))
        self.assertEqual(before, json.dumps(self.github.releases))
        self.assertEqual("false", self.plan()["work_pending"])

    def test_a_major_tag_behind_a_complete_release_is_reported_not_moved(self) -> None:
        """Someone may have moved it back on purpose; that looks the same."""

        first, _ = self.lost_before_its_major_tag()
        moved = self.move_main()

        planned = self.plan()

        self.assertEqual((moved, "false"), (planned["commit"], planned["work_pending"]))
        self.assertIn(
            "v1 is not at that commit, and the next release moves it",
            planned["reason"],
        )
        self.engine("publish", "--dist", str(self.build()))
        self.assertEqual(first, self.fixture.remote_tag("v1"))

        python_project(self.fixture, "1.2.0", major_tag=True)
        latest = self.fixture.commit("release 1.2.0")
        self.release()
        self.assertEqual(latest, self.fixture.remote_tag("v1"))
        self.fixture.write("README.md", "moved again\n")
        self.fixture.commit("docs again")
        self.assertNotIn("v1 is not", self.plan()["reason"])

    def test_the_major_tag_never_points_at_a_release_that_does_not_verify(
        self,
    ) -> None:
        python_project(self.fixture, "1.0.0", major_tag=True)
        self.fixture.commit("release 1.0.0")
        dist = self.build()
        with (
            mock.patch.object(self.github, "damage_uploads", True),
            self.assertRaises(ReleaseRefused),
        ):
            self.engine("publish", "--dist", str(dist))
        self.assertIn("v1.0.0", self.github.releases)
        self.assertIsNone(self.fixture.remote_tag("v1"))

    def test_a_major_tag_off_this_branch_does_not_stop_a_resume(self) -> None:
        python_project(self.fixture, "1.0.0", major_tag=True)
        self.fixture.commit("start")
        git(self.fixture.work, "checkout", "--quiet", "-b", "side")
        self.fixture.write("README.md", "released from a branch that never merged\n")
        git(self.fixture.work, "add", "--all")
        git(self.fixture.work, "commit", "--quiet", "-m", "side")
        git(self.fixture.work, "push", "--quiet", "origin", "HEAD:refs/tags/v1")
        git(self.fixture.work, "checkout", "--quiet", "main")
        python_project(self.fixture, "1.1.0", major_tag=True)
        head = self.fixture.commit("release 1.1.0")
        dist = self.build()
        with (
            mock.patch.object(self.github, "fail_create", True),
            self.assertRaises(ReleaseInfrastructureError),
        ):
            self.engine("publish", "--dist", str(dist))
        self.move_main()
        # The runner's checkout: all of main, and nothing of the side branch.
        checkout = self.base / "checkout"
        git(
            self.base,
            "clone",
            "--quiet",
            "--no-tags",
            "--single-branch",
            self.fixture.origin.as_uri(),
            str(checkout),
        )
        with mock.patch.object(self.fixture, "work", checkout):
            self.assertEqual(head, self.finish()["commit"])
        self.assertEqual(head, self.fixture.remote_tag("v1"))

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
            f"its GitHub Release is not complete, and it is not resumed: {reason}",
            planned["reason"],
        )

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
        self.not_resumed(f"this checkout does not show {side} on this branch")

    def test_a_lightweight_tag_is_not_resumed(self) -> None:
        python_project(self.fixture, "1.0.0")
        first = self.fixture.commit("release 1.0.0")
        git(self.fixture.work, "push", "--quiet", "origin", f"{first}:refs/tags/v1.0.0")
        self.move_main()
        self.not_resumed("v1.0.0 does not carry the message this engine writes")

    def test_a_tag_that_is_not_utf8_is_not_resumed(self) -> None:
        python_project(self.fixture, "1.0.0")
        first = self.fixture.commit("release 1.0.0")
        message = self.base / "message"
        message.write_bytes("Première version".encode("latin-1"))
        git(self.fixture.work, "tag", "-a", "-F", str(message), "v1.0.0", first)
        git(self.fixture.work, "push", "--quiet", "origin", "refs/tags/v1.0.0")
        self.move_main()
        self.not_resumed("git cat-file tag FETCH_HEAD returned text that is not UTF-8")

    def test_a_tagged_commit_with_a_broken_declaration_is_not_resumed(self) -> None:
        python_project(self.fixture, "1.0.0")
        valid = (self.fixture.work / ".l9/release.json").read_text(encoding="utf-8")
        for broken, why in (
            ("not json", "is not readable JSON"),
            (
                valid.replace("{", '{"two\\nlines": 1,', 1),
                "unknown field(s): two lines",
            ),
        ):
            with self.subTest(why):
                self.setUp()
                python_project(self.fixture, "1.0.0")
                self.fixture.write(".l9/release.json", broken)
                tagged = self.fixture.commit("break the declaration")
                message = exact_tag_message(REPOSITORY, "1.0.0", "2026-11-14", tagged)
                create_exact_tag(self.fixture.work, "origin", "v1.0.0", tagged, message)
                self.fixture.write(".l9/release.json", valid)
                self.fixture.commit("repair it")
                reason = self.plan()["reason"]
                self.assertIn(why, reason)
                self.assertNotIn("\n", reason)

    def test_nothing_is_read_at_a_tag_this_engine_did_not_write(self) -> None:
        python_project(self.fixture, "1.0.0")
        valid = (self.fixture.work / ".l9/release.json").read_text(encoding="utf-8")
        self.fixture.write(".l9/release.json", '{"nested": ' + "[" * 200_000)
        by_hand = self.fixture.commit("a declaration no parser survives")
        self.fixture.write(".l9/release.json", valid)
        self.fixture.commit("repair it")
        git(
            self.fixture.work,
            "push",
            "--quiet",
            "origin",
            f"{by_hand}:refs/tags/v1.0.0",
        )
        self.not_resumed("v1.0.0 does not carry the message this engine writes")

    def test_an_older_version_is_not_resumed_after_a_newer_one(self) -> None:
        python_project(self.fixture, "1.0.0")
        self.interrupted(fail_create=True)
        python_project(self.fixture, "1.1.0")
        self.fixture.commit("release 1.1.0")
        self.release()
        python_project(self.fixture, "1.0.0")
        self.fixture.commit("revert to 1.0.0")
        self.not_resumed("a later version is already tagged")
        self.assertEqual(["v1.1.0"], sorted(self.github.releases))

    def test_an_engine_tag_of_another_repository_is_not_resumed(self) -> None:
        python_project(self.fixture, "1.0.0")
        first = self.fixture.commit("release 1.0.0")
        message = exact_tag_message("Quantum-L9/other", "1.0.0", "2026-11-14", first)
        create_exact_tag(self.fixture.work, "origin", "v1.0.0", first, message)
        self.move_main()
        self.not_resumed(
            f"v1.0.0 does not carry the message this engine writes for {REPOSITORY}"
        )

    def test_a_shallow_checkout_says_what_it_cannot_prove(self) -> None:
        python_project(self.fixture, "1.0.0")
        tagged = self.interrupted(fail_create=True)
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
            self.not_resumed(f"this checkout does not show {tagged} on this branch")


class SilentHeadTests(ReleaseCase):
    """A head whose message keeps GitHub from starting the tag's workflows.

    The binding engine moves a pin with one such commit on the default branch. A
    tag there would complete the release, and the workflow that publishes and
    deploys the repository would never start.
    """

    PIN = f"chore(binding): core -> {'1' * 40} {SKIP_CI}"

    def released(self, message: str = "release 1.0.0") -> str:
        python_project(self.fixture, "1.0.0")
        return self.fixture.commit(message)

    def pin(self, message: str = PIN) -> str:
        self.fixture.write("pin.txt", f"{self.rounds}{len(message)}\n")
        self.rounds += 1
        return self.fixture.commit(message)

    def finish(self) -> dict[str, str]:
        """What the runner does: build and publish the commit the plan names."""

        planned = self.plan()
        dist = self.build(commit=planned["commit"])
        self.engine("--commit", planned["commit"], "publish", "--dist", str(dist))
        return planned

    def test_the_release_is_made_from_the_commit_before_the_pin_commits(self) -> None:
        bump = self.released()
        self.pin()
        head = self.pin()

        planned = self.finish()

        self.assertEqual(
            (bump, "true", "true"),
            (planned["commit"], planned["create_tag"], planned["work_pending"]),
        )
        self.assertIn(
            f"at {bump}, because the message of {head} keeps", planned["reason"]
        )
        self.assertEqual(bump, self.fixture.remote_tag("v1.0.0"))
        self.assertIn(f"- Commit: `{bump}`", self.github.releases["v1.0.0"]["body"])
        after = self.plan()
        self.assertEqual(
            (head, "false", "false"),
            (after["commit"], after["is_release_commit"], after["work_pending"]),
        )

    def test_every_documented_instruction_is_silent_and_nothing_else(self) -> None:
        bump = self.released()
        for silent in (
            "x [skip ci]",
            "x [ci skip]",
            "x [no ci]",
            "x [skip actions]",
            "x [actions skip]",
            "x [Skip CI]",
            "x\n\nwords, then [skip ci] in the body",
            "x\n\n\nSigned-off-by: a <a@example.test>\nskip-checks:true",
            "x\n\n\nskip-checks: true",
        ):
            with self.subTest(silent):
                self.pin(silent)
                self.assertEqual(bump, self.plan()["commit"])
        for heard in (
            "skip ci",
            "x [skip-ci]",
            "x (no ci)",
            "x skip-checks: true",
            "x\n\n\nskip-checks: true-ish",
        ):
            with self.subTest(heard):
                head = self.pin(heard)
                planned = self.plan()
                self.assertEqual(head, planned["commit"])
                self.assertNotIn("keeps GitHub", planned["reason"])

    def the_head_stays(self, head: str, why: str) -> None:
        planned = self.plan()
        self.assertEqual((head, "true"), (planned["commit"], planned["create_tag"]))
        self.assertTrue(planned["reason"].startswith("outstanding: exact tag"))
        self.assertIn(
            f"the message of {head} keeps GitHub from starting", planned["reason"]
        )
        self.assertIn(f", and {why}", planned["reason"])
        self.assertNotIn("\n", planned["reason"])

    def test_a_bump_that_is_silent_itself_is_released_and_says_so(self) -> None:
        python_project(self.fixture, "0.9.0")
        before = self.fixture.commit("0.9.0")
        head = self.released(f"release 1.0.0 {SKIP_CI}")
        self.the_head_stays(head, f"{before} before it is version 0.9.0")
        self.assertEqual(head, self.finish()["commit"])
        self.assertEqual(head, self.fixture.remote_tag("v1.0.0"))

    def test_a_commit_that_could_not_be_released_is_not_taken(self) -> None:
        python_project(self.fixture, "1.0.0", dated=False)
        self.fixture.commit("bump without a date")
        head = self.released(f"date the changelog {SKIP_CI}")
        self.the_head_stays(head, "no dated CHANGELOG section '## 1.0.0 - YYYY-MM-DD'")

    def test_a_first_commit_and_a_shallow_checkout_keep_the_head(self) -> None:
        head = self.released(f"everything at once {SKIP_CI}")
        self.the_head_stays(head, "this checkout shows no commit before it to release")
        self.setUp()
        self.released()
        head = self.pin()
        shallow = self.base / "shallow"
        origin = self.fixture.origin.as_uri()
        git(self.base, "clone", "--quiet", "--depth=1", origin, str(shallow))
        with mock.patch.object(self.fixture, "work", shallow):
            self.the_head_stays(head, "this checkout shows no commit before it")

    def test_a_branch_merged_before_the_head_is_not_taken(self) -> None:
        bump = self.released()
        work = self.fixture.work
        git(work, "checkout", "--quiet", "-b", "side")
        self.fixture.write("side.txt", "side\n")
        git(work, "add", "--all")
        with mock.patch.dict("os.environ", GIT_COMMITTER_DATE="@2000000000 +0000"):
            git(work, "commit", "--quiet", "-m", "side, dated after the bump")
        git(work, "checkout", "--quiet", "main")
        git(work, "merge", "--quiet", "--no-ff", "-m", f"merge {SKIP_CI}", "side")
        self.assertEqual(bump, self.plan()["commit"])

    def test_a_declared_major_tag_moves_to_the_same_commit(self) -> None:
        node_project(self.fixture, "4.0.0")
        first = self.fixture.commit("release 4.0.0")
        self.release()
        node_project(self.fixture, "4.1.0")
        bump = self.fixture.commit("release 4.1.0")
        self.pin()

        planned = self.finish()

        self.assertEqual(
            (bump, "true", first),
            (
                planned["commit"],
                planned["advance_major"],
                planned["previous_major_sha"],
            ),
        )
        self.assertEqual(bump, self.fixture.remote_tag("v4.1.0"))
        self.assertEqual(bump, self.fixture.remote_tag("v4"))

    def test_the_earlier_commit_is_read_by_its_own_declaration(self) -> None:
        python_project(self.fixture, "1.0.0")
        (self.fixture.work / ".l9" / "release.json").unlink()
        before = self.fixture.commit("1.0.0, not enrolled yet")
        head = self.released(f"enroll {SKIP_CI}")
        self.the_head_stays(head, f".l9/release.json does not exist at {before}")

    def test_an_unanswered_read_about_the_earlier_commit_tags_nothing(self) -> None:
        self.released()
        self.pin()
        answer, reads = self.github.request, []

        def the_second_is_lost(
            method: str,
            url: str,
            body: bytes | None = None,
            headers: dict[str, str] | None = None,
        ) -> Response:
            reads.append(url)
            if len(reads) == 2:
                return Response(502, b"{}")
            return answer(method, url, body, headers)

        with (
            mock.patch.object(self.github, "request", the_second_is_lost),
            self.assertRaisesRegex(ReleaseInfrastructureError, "502"),
        ):
            self.plan()

    def test_the_commit_asked_about_is_judged_not_the_checkout(self) -> None:
        bump = self.released()
        head = self.pin()
        self.pin("an ordinary commit")
        text = self.engine("--commit", head, "plan")
        self.assertEqual(bump, json.loads(text[text.index("{") :])["commit"])

    def test_a_release_tagged_at_a_silent_head_is_finished_there(self) -> None:
        self.released(f"release 1.0.0 {SKIP_CI}")
        dist = self.build()
        with (
            mock.patch.object(self.github, "fail_create", True),
            self.assertRaisesRegex(ReleaseInfrastructureError, "HTTP 502"),
        ):
            self.engine("publish", "--dist", str(dist))
        planned = self.finish()
        self.assertEqual("false", planned["create_tag"])
        self.assertNotIn("keeps GitHub", planned["reason"])
        self.assertIn("v1.0.0", self.github.releases)

    def test_publish_refuses_a_build_of_the_silent_head(self) -> None:
        bump = self.released()
        head = self.pin()
        dist = self.build()
        with self.assertRaisesRegex(
            ReleaseRefused,
            f"released from {bump}: build and publish that commit, not {head}",
        ):
            self.engine("publish", "--dist", str(dist))
        self.assertIsNone(self.fixture.remote_tag("v1.0.0"))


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

    def test_an_annotated_major_tag_advances_too(self) -> None:
        node_project(self.fixture, "4.0.0")
        first = self.fixture.commit("release 4.0.0")
        self.release()
        git(self.fixture.work, "tag", "--annotate", "--message", "by hand", "v4", first)
        git(self.fixture.work, "push", "--quiet", "--force", "origin", "refs/tags/v4")
        node_project(self.fixture, "4.1.0")
        second = self.fixture.commit("release 4.1.0")
        self.release()
        self.assertEqual(second, self.fixture.remote_tag("v4"))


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

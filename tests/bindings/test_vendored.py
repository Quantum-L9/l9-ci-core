"""The ``vendored`` class: a consumer's copied source follows its producer.

Real git repositories stand in for the two bots. What these tests hold:

* a copy is judged against what the producer's branch held, state by state;
* a behind copy is replaced whole and proposed once, as a pull request;
* a copy that is edited or ahead blocks, and nothing in it is overwritten;
* only Core's policy declares an edge, and the committed policy names the bots.
"""

from __future__ import annotations

import contextlib
import io
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import converge, defaults, model  # noqa: E402

CONSUMER = "Quantum-L9/copier"
OWNER = "Quantum-L9/owner"
REFRESH = "sh -c 'cat packages/shared/version > lock.txt'"
ENTRY = {
    "id": "shared",
    "consumer": CONSUMER,
    "producer": OWNER,
    "branch": "main",
    "paths": ["packages/shared", "contracts/parity.json"],
    "lock": "lock.txt",
    "refresh": REFRESH,
}


def git(cwd: pathlib.Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@l9.invalid"]
        + ["-c", "commit.gpgsign=false", *arguments],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(f"git {arguments}: {completed.stderr}")
    return completed.stdout.strip()


def policy(**changes: object) -> tuple[tuple[str, model.Binding], ...]:
    return defaults._vendored([{**ENTRY, **changes}], pathlib.Path("policy.yaml"))


class Fixture(unittest.TestCase):
    """An owner with three states of the shared files, and a copy of the first."""

    def setUp(self) -> None:
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="l9-vendored-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.owner = self.root / "owner"
        self.owner.mkdir()
        git(self.owner, "init", "-q", "-b", "main")
        git(self.owner, "config", "uploadpack.allowFilter", "true")
        git(self.owner, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.first = self.release("1", {"old.ts": "gone later"})
        self.origin = self.root / "copier.git"
        self.copier = self.root / "copier"
        shutil.copytree(self.owner, self.copier, ignore=shutil.ignore_patterns(".git"))
        (self.copier / "app.ts").write_text("the copier's own\n")
        (self.copier / "lock.txt").write_text("1")
        git(self.copier, "init", "-q", "-b", "main")
        git(self.copier, "add", "--all")
        git(self.copier, "commit", "-q", "-m", "first copy")
        git(self.root, "clone", "-q", "--bare", str(self.copier), str(self.origin))
        git(self.copier, "remote", "add", "origin", str(self.origin))
        self.binding = policy()[0][1]
        url = mock.patch.object(
            model.Binding,
            "producer_url",
            new_callable=mock.PropertyMock,
            return_value=self.owner.as_uri(),
        )
        url.start()
        self.addCleanup(url.stop)

    def release(self, version: str, files: dict[str, str | None]) -> str:
        shared = self.owner / "packages" / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        (self.owner / "contracts").mkdir(exist_ok=True)
        (shared / "version").write_text(version)
        (self.owner / "contracts" / "parity.json").write_text(f'{{"set": {version}}}\n')
        for name, text in files.items():
            if text is None:
                (shared / name).unlink()
            else:
                (shared / name).write_text(text)
        git(self.owner, "add", "--all")
        git(self.owner, "commit", "-q", "-m", f"release {version}")
        return git(self.owner, "rev-parse", "HEAD")

    def commit(self, message: str) -> None:
        git(self.copier, "add", "--all")
        git(self.copier, "commit", "-q", "-m", message)

    def verdict(self) -> converge.Verdict:
        return converge.evaluate(self.binding, self.copier, None, consumer=CONSUMER)


class CompareTests(Fixture):
    def test_an_equal_copy_is_converged_and_an_unrelated_commit_is_not_drift(
        self,
    ) -> None:
        (self.owner / "README.md").write_text("the owner's own\n")
        git(self.owner, "add", "--all")
        git(self.owner, "commit", "-q", "-m", "unrelated")
        verdict = self.verdict()
        self.assertEqual(converge.CONVERGED, verdict.state, verdict.detail)
        self.assertEqual(self.first, verdict.target)

    def test_a_copy_of_an_earlier_state_is_drifted_to_the_newest(self) -> None:
        self.release("2", {})
        newest = self.release("3", {"new.ts": "new"})
        verdict = self.verdict()
        self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
        self.assertEqual((self.first, newest), (verdict.current, verdict.target))

    def test_paths_from_different_states_are_behind_not_foreign(self) -> None:
        self.release("2", {})
        parity = self.owner / "contracts" / "parity.json"
        shutil.copy(parity, self.copier / "contracts" / "parity.json")
        self.commit("one path newer")
        self.release("3", {})
        verdict = self.verdict()
        self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
        self.assertIsNone(verdict.current)

    def test_a_missing_path_is_behind(self) -> None:
        (self.copier / "contracts" / "parity.json").unlink()
        self.commit("lost a path")
        self.assertEqual(converge.DRIFTED, self.verdict().state)

    def test_an_edited_or_newer_copy_blocks_and_is_named(self) -> None:
        self.release("2", {})
        changes = {
            "edited": lambda shared: (shared / "version").write_text("1 patched"),
            "ahead": lambda shared: (shared / "version").write_text("4"),
            "extra file": lambda shared: (shared / "mine.ts").write_text("mine"),
            "mode only": lambda shared: (shared / "old.ts").chmod(0o755),
        }
        for name, change in changes.items():
            with self.subTest(name):
                change(self.copier / "packages" / "shared")
                self.commit(name)
                verdict = self.verdict()
                self.assertEqual(converge.BLOCKED, verdict.state)
                self.assertIn("packages/shared match no state", verdict.detail)
                self.assertNotIn("contracts/parity.json", verdict.detail)
                git(self.copier, "reset", "-q", "--hard", "HEAD~1")

    def test_a_commit_that_never_was_the_owners_main_is_ahead(self) -> None:
        git(self.owner, "switch", "-q", "-c", "feature")
        self.release("2-draft", {})
        shared = self.copier / "packages" / "shared"
        shutil.rmtree(shared)
        shutil.copytree(self.owner / "packages" / "shared", shared)
        self.commit("took a draft")
        self.release("2", {})
        git(self.owner, "switch", "-q", "main")
        git(self.owner, "merge", "-q", "--no-ff", "-m", "merge", "feature")
        self.assertEqual(converge.BLOCKED, self.verdict().state)

    def test_an_unreadable_owner_or_a_path_it_dropped_blocks(self) -> None:
        shutil.rmtree(self.owner / "contracts")
        git(self.owner, "add", "--all")
        git(self.owner, "commit", "-q", "-m", "dropped a path")
        self.assertIn("no longer has contracts/parity.json", self.verdict().detail)
        shutil.rmtree(self.owner)
        verdict = self.verdict()
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn(f"cannot read {OWNER} main", verdict.detail)


class ConvergeTests(Fixture):
    def converge(self) -> tuple[converge.Verdict, list[tuple[str, str]]]:
        calls: list[tuple[str, str]] = []

        def github(method, url, token, payload=None):  # type: ignore[no-untyped-def]
            calls.append((method, url))
            if method == "POST" and url.endswith("/pulls"):
                return 201, {"number": 7}
            return 200, []

        bindings = model.Bindings(CONSUMER, (self.binding,))
        with (
            mock.patch.object(converge, "_request", side_effect=github),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            # "direct" is what the policy says for every other class.
            verdicts = converge.converge(
                bindings,
                self.copier,
                "token",
                dry_run=False,
                delivery=dict.fromkeys(
                    (*defaults.DELIVERY_CLASSES, "vendored"), "direct"
                ),
            )
        return verdicts[0], calls

    def test_a_behind_copy_becomes_one_pull_request_with_the_owners_files(self) -> None:
        self.release("2", {"old.ts": None, "new.ts": "new"})
        before = git(self.copier, "rev-parse", "main")
        verdict, calls = self.converge()
        self.assertEqual(converge.PROPOSED, verdict.state, verdict.detail)
        self.assertEqual(
            1, sum(url.endswith("/pulls") for m, url in calls if m == "POST")
        )
        self.assertEqual(
            before, git(self.origin, "rev-parse", "main"), "main untouched"
        )
        branch = f"l9/binding/shared/{verdict.target}"
        for path in self.binding.paths:
            self.assertEqual(
                git(self.owner, "rev-parse", f"HEAD:{path}"),
                git(self.origin, "rev-parse", f"{branch}:{path}"),
            )
        self.assertEqual("2", git(self.origin, "show", f"{branch}:lock.txt"))
        self.assertEqual(
            ["contracts/parity.json", "lock.txt", "packages/shared/new.ts"]
            + ["packages/shared/old.ts", "packages/shared/version"],
            sorted(
                git(
                    self.origin, "diff", "--no-renames", "--name-only", "main", branch
                ).split()
            ),
        )

    def test_an_edited_copy_is_left_alone(self) -> None:
        self.release("2", {})
        (self.copier / "packages" / "shared" / "version").write_text("1 patched")
        self.commit("edited")
        verdict, calls = self.converge()
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertEqual([], [url for method, url in calls if method != "GET"])
        self.assertEqual(
            "main", git(self.origin, "branch", "--format=%(refname:short)")
        )

    def test_a_failing_refresh_or_one_that_writes_elsewhere_proposes_nothing(
        self,
    ) -> None:
        self.release("2", {})
        for refresh, reason in (
            ("sh -c 'exit 3'", "failed with 3"),
            ("sh -c 'echo x >> app.ts'", "does not own"),
        ):
            with self.subTest(refresh):
                self.binding = policy(refresh=refresh)[0][1]
                verdict, calls = self.converge()
                self.assertEqual(converge.BLOCKED, verdict.state)
                self.assertIn(reason, verdict.detail)
                self.assertEqual([], [url for m, url in calls if m != "GET"])
                git(self.copier, "switch", "-q", "--discard-changes", "main")

    def test_a_file_the_consumer_ignores_blocks_instead_of_being_lost(self) -> None:
        (self.copier / ".gitignore").write_text("dist/\n")
        self.commit("ignore dist")
        (self.owner / "packages" / "shared" / "dist").mkdir()
        self.release("2", {"dist/index.js": "built"})
        verdict, _ = self.converge()
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("ignore or attributes rule", verdict.detail)


class PolicyTests(unittest.TestCase):
    REFUSALS: dict[str, dict[str, object]] = {
        "no paths": {"paths": []},
        "a path outside": {"paths": ["../x"]},
        "an absolute path": {"paths": ["/etc"]},
        "the git directory": {"paths": [".git"]},
        "a path inside another": {"paths": ["packages/shared", "packages/shared/src"]},
        "itself": {"consumer": OWNER},
        "not a repository": {"producer": "owner"},
        "an empty refresh": {"refresh": ""},
        "an unknown key": {"auto_merge": False},
    }

    def test_each_refusal_is_refused(self) -> None:
        for name, change in self.REFUSALS.items():
            with self.subTest(name), self.assertRaises(defaults.DefaultsInvalid):
                policy(**change)

    def test_a_consumer_cannot_declare_the_class(self) -> None:
        declared = {"id": "x", "producer": OWNER, "channel": "v0", "class": "vendored"}
        with self.assertRaises(model.BindingsInvalid):
            model.parse(
                {"schema": model.SCHEMA, "consumer": CONSUMER, "bindings": [declared]}
            )

    def test_it_is_always_a_pull_request_that_merges_when_green(self) -> None:
        binding = policy()[0][1]
        self.assertTrue(converge._pull_only(binding, CONSUMER))
        self.assertEqual(model.Policy(True, True, False), binding.policy)
        self.assertNotIn(model.VENDORED, defaults.delivery())

    def test_the_committed_policy_binds_seo_bot_to_website_bot(self) -> None:
        committed = defaults.load_policy()
        with tempfile.TemporaryDirectory() as empty:
            workspace = pathlib.Path(empty)
            derived = defaults.derive("Quantum-L9/SEO-Bot", workspace, committed)
            other = defaults.derive("Quantum-L9/Website-Bot", workspace, committed)
        self.assertEqual(["shared-packages"], [binding.id for binding in derived])
        self.assertEqual("Quantum-L9/Website-Bot", derived[0].producer)
        self.assertIn("packages/bot-interop", derived[0].paths)
        self.assertEqual((), other, "the owner copies from nobody")

    def test_discovery_includes_the_consumer(self) -> None:
        with (
            mock.patch.object(
                converge, "_org_page", return_value=(["Quantum-L9/SEO-Bot"], 1)
            ),
            mock.patch.object(converge, "_optional", return_value=(404, {})),
        ):
            self.assertEqual(
                ["Quantum-L9/SEO-Bot"], converge.discover("Quantum-L9", "token")
            )

    def test_the_policy_names_each_key_the_loader_reads(self) -> None:
        document = yaml.safe_load(defaults.POLICY.read_text(encoding="utf-8"))
        self.assertEqual(
            {frozenset(defaults._VENDORED_KEYS)},
            {frozenset(entry) for entry in document["vendored"]},
        )


if __name__ == "__main__":
    unittest.main()

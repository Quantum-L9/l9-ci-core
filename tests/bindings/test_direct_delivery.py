"""PIN-DIRECT: a drifted binding lands as one commit on the default branch.

Founder order 2026-12-17: no auto-pin pull request, no CI minutes, no wait. The engine
plans exactly as before and then writes the change through the Git Data API (blob ->
tree -> commit -> PATCH refs/heads/main with force false). These tests run that against
a real consumer repository and a real bare ``origin``; the Git Data API is a fake that
does the same thing to the bare repository with git plumbing, so the commit really lands
(or is really refused), and its fast-forward rule is git's own.

They hold:

* a direct delivery opens no pull request and pushes no branch, and its one commit on
  ``main`` is byte-exactly the rewrite, with ``[skip ci]`` in its subject;
* when ``main`` moved under the write, the engine re-reads, re-plans and retries on the
  moved branch, at most ``DIRECT_ATTEMPTS`` times, and never forces;
* a binding already converged on the moved branch writes nothing;
* a refusal that leaves ``main`` where it was (a ruleset) blocks, with GitHub's words;
* a backward move is refused before anything is written;
* Cursor-Governance still takes the pull path, and so does an absent policy;
* the organization policy names ``direct`` for every class, and a malformed one raises.
"""

from __future__ import annotations

import base64
import dataclasses
import os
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

from l9_bindings import apply as writer  # noqa: E402
from l9_bindings import converge, defaults, model, workflow_ref  # noqa: E402

CONSUMER = "Quantum-L9/l9-meta-injector"
TOPOLOGY = "Quantum-L9/l9-constellation-topology"
ACCEPT = ".github/workflows/accept-fed-packets.yml"
RELEASE = ".github/workflows/release.yml"
OLD = "4806492b203f8a701c6d32f1c16988b79636b0de"
NEW = "5" * 39 + "e"
NEWER = "6" * 39 + "f"
DIRECT = dict.fromkeys(defaults.DELIVERY_CLASSES, converge.DIRECT)

BINDING = {
    "id": "topology-acceptance",
    "producer": TOPOLOGY,
    "channel": "v0",
    "class": "workflow-ref",
    "file": RELEASE,
    "call": {
        "job": "topology-acceptance",
        "workflow": ACCEPT,
        "input": "topology_revision",
    },
    "version_source": {"kind": "producer-head", "branch": "main"},
}


def release(revision: str) -> str:
    return (
        "name: release\n"
        "on:\n  push:\n    branches: [main]\n"
        "jobs:\n"
        "  topology-acceptance:\n"
        f"    uses: {TOPOLOGY}/{ACCEPT}@{revision}\n"
        "    with:\n"
        f"      topology_revision: {revision}\n"
    )


def run(cwd: pathlib.Path, *command: str, env: dict | None = None, data=None) -> str:
    completed = subprocess.run(
        list(command),
        cwd=cwd,
        capture_output=True,
        check=False,
        input=data,
        env={**os.environ, **(env or {})},
    )
    if completed.returncode != 0:
        raise AssertionError(f"{command} failed: {completed.stderr!r}")
    return completed.stdout.decode("utf-8").strip()


IDENTITY_ENV = {
    "GIT_AUTHOR_NAME": "fixture",
    "GIT_AUTHOR_EMAIL": "fixture@l9.invalid",
    "GIT_COMMITTER_NAME": "fixture",
    "GIT_COMMITTER_EMAIL": "fixture@l9.invalid",
}


def git(cwd: pathlib.Path, *arguments: str, data=None) -> str:
    return run(
        cwd,
        "git",
        "-c",
        "commit.gpgsign=false",
        *arguments,
        env=IDENTITY_ENV,
        data=data,
    )


class FakeGitData:
    """GitHub's Git Data API, done to a bare repository with git plumbing."""

    def __init__(self, origin: pathlib.Path, scratch: pathlib.Path) -> None:
        self.origin = origin
        self.scratch = scratch
        self.calls: list[tuple[str, str]] = []
        #: Called before each ref update: a test moves ``main`` here.
        self.before_patch = lambda attempt: None
        #: A refusal that leaves the ref alone (a ruleset), when set.
        self.refuse_with: str | None = None
        self.patches = 0

    def __call__(self, method: str, url: str, token: str, payload=None):
        if "/pulls?state=open&base=main" in url:
            return 200, []  # what every run asks: is a proposal out of date?
        self.calls.append((method, url))
        if "/pulls" in url:
            raise AssertionError(f"a direct delivery must not call {method} {url}")
        if method == "POST" and url.endswith("/git/blobs"):
            content = base64.b64decode(payload["content"])
            return 201, {
                "sha": git(self.origin, "hash-object", "-w", "--stdin", data=content)
            }
        if method == "POST" and url.endswith("/git/trees"):
            index = self.scratch / f"index-{len(self.calls)}"
            env = {**IDENTITY_ENV, "GIT_INDEX_FILE": str(index)}
            run(self.origin, "git", "read-tree", payload["base_tree"], env=env)
            for entry in payload["tree"]:
                if entry["sha"] is None:
                    run(
                        self.origin,
                        "git",
                        "update-index",
                        "--force-remove",
                        entry["path"],
                        env=env,
                    )
                else:
                    run(
                        self.origin,
                        "git",
                        "update-index",
                        "--add",
                        "--cacheinfo",
                        f"{entry['mode']},{entry['sha']},{entry['path']}",
                        env=env,
                    )
            return 201, {"sha": run(self.origin, "git", "write-tree", env=env)}
        if method == "POST" and url.endswith("/git/commits"):
            arguments = ["commit-tree", payload["tree"], "-m", payload["message"]]
            for parent in payload["parents"]:
                arguments += ["-p", parent]
            return 201, {"sha": git(self.origin, *arguments)}
        if method == "PATCH" and url.endswith("/git/refs/heads/main"):
            self.patches += 1
            self.before_patch(self.patches)
            if payload.get("force") is not False:
                raise AssertionError("a direct delivery is never forced")
            if self.refuse_with is not None:
                raise writer.ApplyError(
                    f"PATCH {url} failed with HTTP 422: {self.refuse_with}"
                )
            current = git(self.origin, "rev-parse", "refs/heads/main")
            ahead = subprocess.run(
                ["git", "merge-base", "--is-ancestor", current, payload["sha"]],
                cwd=self.origin,
                check=False,
            )
            if ahead.returncode != 0:
                raise writer.ApplyError(
                    f"PATCH {url} failed with HTTP 422: "
                    '{"message":"Update is not a fast forward"}'
                )
            git(self.origin, "update-ref", "refs/heads/main", payload["sha"], current)
            return 200, {"object": {"sha": payload["sha"]}}
        raise AssertionError(f"unexpected {method} {url}")


class Fixture(unittest.TestCase):
    consumer = CONSUMER

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-direct-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.origin = self.base / "origin.git"
        self.work = self.base / "consumer"
        git(
            self.base,
            "init",
            "--quiet",
            "--bare",
            "--initial-branch=main",
            str(self.origin),
        )
        git(self.base, "init", "--quiet", "--initial-branch=main", str(self.work))
        git(self.work, "remote", "add", "origin", str(self.origin))
        self.write(RELEASE, release(OLD))
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": self.consumer,
                    "bindings": [BINDING],
                },
                sort_keys=False,
            ),
        )
        self.commit("chore: declare the binding")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        self.api = FakeGitData(self.origin, self.base)
        self.observed = NEW
        self.forward = mock.Mock()
        self.pull = mock.Mock(
            side_effect=AssertionError("no pull request on the direct path")
        )
        for patcher in (
            mock.patch.object(
                workflow_ref, "observe", side_effect=lambda b, t: self.observed
            ),
            mock.patch.object(workflow_ref, "forward", self.forward),
            mock.patch.object(converge, "_request", self.api),
            mock.patch.object(converge, "_pr", self.pull),
            mock.patch.object(converge, "_open_pull", return_value=None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, relative: str, text: str) -> None:
        path = self.work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", message)
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        return git(self.work, "rev-parse", "HEAD")

    def converge(self, delivery: dict | None = DIRECT) -> list[converge.Verdict]:
        return converge.converge(
            self.bindings, self.work, "token", dry_run=False, delivery=delivery
        )

    def origin_main(self) -> str:
        return git(self.origin, "rev-parse", "refs/heads/main")

    def origin_file(self, path: str = RELEASE) -> str:
        return git(self.origin, "show", f"refs/heads/main:{path}")

    def origin_branches(self) -> set[str]:
        listing = git(self.origin, "for-each-ref", "--format=%(refname)", "refs/heads")
        return set(listing.splitlines())

    def move_main(self, attempt: int) -> None:
        """Another writer lands an unrelated commit on origin's main."""
        other = self.base / f"other-{attempt}"
        git(self.base, "clone", "--quiet", str(self.origin), str(other))
        (other / f"note-{attempt}.txt").write_text(f"{attempt}\n", encoding="utf-8")
        git(other, "add", "--all")
        git(other, "commit", "--quiet", "-m", f"chore: someone else {attempt}")
        git(other, "push", "--quiet", "origin", "HEAD:refs/heads/main")


class DirectDeliveryTests(Fixture):
    def test_one_commit_lands_on_main_with_no_pull_request_or_branch(self) -> None:
        before = self.origin_main()
        [verdict] = self.converge()
        self.assertEqual(converge.DELIVERED, verdict.state, verdict.detail)
        self.assertEqual(release(NEW), self.origin_file() + "\n")
        landed = self.origin_main()
        self.assertEqual(before, git(self.origin, "rev-parse", f"{landed}^"))
        subject = git(self.origin, "log", "-1", "--format=%s", landed)
        self.assertEqual(
            f"chore(binding): topology-acceptance -> {NEW} {converge.SKIP_CI}", subject
        )
        self.assertIn("[skip ci]", subject)
        # Only RELEASE changed, and nothing but main exists on origin.
        changed = git(self.origin, "diff", "--name-only", before, landed)
        self.assertEqual(RELEASE, changed)
        self.assertEqual({"refs/heads/main"}, self.origin_branches())
        self.pull.assert_not_called()
        self.assertFalse([call for call in self.api.calls if "/pulls" in call[1]])
        self.assertEqual(1, self.api.patches)

    def test_a_grouped_binding_lands_both_jobs_in_one_commit(self) -> None:
        # Meta's two Topology calls (AGENTS.md section 110).
        compiled = ".github/workflows/compile.yml"

        def both(revision: str) -> str:
            job = (
                f"  topology-publication:\n    uses: {TOPOLOGY}/{compiled}@{revision}\n"
            )
            return release(revision) + job

        self.write(RELEASE, both(OLD))
        second = {"job": "topology-publication", "workflow": compiled}
        grouped = {**BINDING, "also": [second]}
        document = {"schema": "l9.bindings/v1", "consumer": self.consumer}
        self.write(
            ".l9/bindings.yaml", yaml.safe_dump({**document, "bindings": [grouped]})
        )
        before = self.commit("chore: group the calls")
        loaded = model.load(self.work)
        assert loaded is not None
        self.bindings = loaded
        [verdict] = self.converge()
        self.assertEqual(converge.DELIVERED, verdict.state, verdict.detail)
        landed = self.origin_main()
        self.assertEqual(before, git(self.origin, "rev-parse", f"{landed}^"))
        self.assertEqual(both(NEW), self.origin_file() + "\n")
        self.assertEqual(
            f"chore(binding): topology-acceptance -> {NEW} {converge.SKIP_CI}",
            git(self.origin, "log", "-1", "--format=%s", landed),
        )
        self.assertEqual({"refs/heads/main"}, self.origin_branches())
        self.assertEqual(1, self.api.patches)

    def test_a_moved_main_is_reread_replanned_and_retried(self) -> None:
        self.api.before_patch = lambda attempt: (
            self.move_main(attempt) if attempt == 1 else None
        )
        [verdict] = self.converge()
        self.assertEqual(converge.DELIVERED, verdict.state, verdict.detail)
        self.assertEqual(2, self.api.patches)
        landed = self.origin_main()
        # Landed on top of the other writer's commit, which survives.
        self.assertEqual("1", git(self.origin, "show", f"{landed}:note-1.txt"))
        self.assertEqual(release(NEW), self.origin_file() + "\n")
        self.assertIn("[skip ci]", git(self.origin, "log", "-1", "--format=%s", landed))

    def test_a_main_that_keeps_moving_blocks_after_the_bound_and_is_never_forced(
        self,
    ) -> None:
        self.api.before_patch = self.move_main
        [verdict] = self.converge()
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("never forced", verdict.detail)
        self.assertEqual(converge.DIRECT_ATTEMPTS, self.api.patches)
        self.assertEqual(release(OLD), self.origin_file() + "\n")
        log = git(self.origin, "log", "--format=%s", "refs/heads/main")
        self.assertNotIn("chore(binding)", log)

    def test_a_binding_converged_on_the_moved_main_writes_nothing(self) -> None:
        moved: list[str] = []

        def someone_moves_the_pin(attempt: int) -> None:
            other = self.base / "other"
            git(self.base, "clone", "--quiet", str(self.origin), str(other))
            (other / RELEASE).write_text(release(NEW), encoding="utf-8")
            git(other, "add", "--all")
            git(other, "commit", "--quiet", "-m", "chore: moved by hand")
            git(other, "push", "--quiet", "origin", "HEAD:refs/heads/main")
            moved.append(self.origin_main())

        self.api.before_patch = someone_moves_the_pin
        [verdict] = self.converge()
        self.assertEqual(converge.CONVERGED, verdict.state, verdict.detail)
        self.assertEqual(1, self.api.patches)
        self.assertEqual([self.origin_main()], moved)

    def refuse(self) -> None:
        """Main is protected: every direct commit is refused, main stays put."""
        self.api.refuse_with = '{"message":"Repository rule violations found"}'

    def declare(self, **policy: object) -> None:
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": CONSUMER,
                    "bindings": [{**BINDING, "proof": RELEASE, "policy": policy}],
                },
                sort_keys=False,
            ),
        )
        self.commit("chore: declare the policy")
        self.bindings = model.load(self.work)
        assert self.bindings is not None

    def test_a_protected_main_gets_the_same_change_as_a_proposal(self) -> None:
        # F-686-1: a ruleset with no bypass refuses the direct commit. The
        # engine opens the guarded proposal instead; main is never touched.
        self.refuse()
        self.pull.side_effect = None
        self.pull.return_value = {"number": 41, "html_url": "https://example/41"}
        before = self.origin_main()
        [verdict] = self.converge()
        self.assertEqual(converge.PROPOSED, verdict.state, verdict.detail)
        self.assertEqual(1, self.api.patches, "one direct attempt, never forced")
        self.assertEqual(before, self.origin_main())
        self.pull.assert_called_once()
        repository, _token, branch, base, title, _body = self.pull.call_args.args
        self.assertEqual(CONSUMER, repository)
        self.assertEqual("main", base)
        self.assertEqual(f"l9/binding/topology-acceptance/{NEW}", branch)
        self.assertNotIn("[skip ci]", title)
        # The proposal branch holds exactly the confined change, on main.
        tip = git(self.origin, "rev-parse", f"refs/heads/{branch}")
        self.assertEqual(before, git(self.origin, "rev-parse", f"{tip}^"))
        self.assertEqual(RELEASE, git(self.origin, "diff", "--name-only", before, tip))
        self.assertEqual(
            release(NEW), git(self.origin, "show", f"{tip}:{RELEASE}") + "\n"
        )
        self.assertNotIn("[skip ci]", git(self.origin, "log", "-1", "--format=%s", tip))

    def test_a_protected_main_without_auto_pr_blocks_with_githubs_words(self) -> None:
        self.declare(auto_pr=False, requires_proof=True)
        self.refuse()
        before = self.origin_main()
        [verdict] = self.converge()
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("Repository rule violations found", verdict.detail)
        self.assertIn("auto_pr: false", verdict.detail)
        self.assertEqual(1, self.api.patches)
        self.assertEqual(before, self.origin_main())
        self.assertEqual({"refs/heads/main"}, self.origin_branches())
        self.pull.assert_not_called()

    def test_a_foreign_branch_blocks_the_fallback_and_is_not_overwritten(self) -> None:
        self.refuse()
        branch = f"l9/binding/topology-acceptance/{NEW}"
        other = self.base / "foreign"
        git(self.base, "clone", "--quiet", str(self.origin), str(other))
        (other / "foreign.txt").write_text("not the engine's\n", encoding="utf-8")
        git(other, "add", "--all")
        git(other, "commit", "--quiet", "-m", "chore: someone's work")
        git(other, "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
        foreign = git(self.origin, "rev-parse", f"refs/heads/{branch}")
        [verdict] = self.converge()
        self.assertEqual(converge.BLOCKED, verdict.state, verdict.detail)
        self.assertIn("not proven to be the engine's own", verdict.detail)
        self.assertEqual(foreign, git(self.origin, "rev-parse", f"refs/heads/{branch}"))
        self.pull.assert_not_called()

    def test_a_backward_move_is_refused_before_anything_is_written(self) -> None:
        self.forward.side_effect = workflow_ref.WorkflowRefError(
            "binding topology-acceptance pins 4806492b203f, which is not an "
            "ancestor of the producer main; the engine never moves a pin backward"
        )
        before = self.origin_main()
        [verdict] = self.converge()
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("backward", verdict.detail)
        self.assertEqual([], self.api.calls)
        self.assertEqual(before, self.origin_main())

    def test_a_converged_binding_makes_no_call(self) -> None:
        self.observed = OLD
        [verdict] = self.converge()
        self.assertEqual(converge.CONVERGED, verdict.state)
        self.assertEqual([], self.api.calls)

    def test_auto_pr_false_no_longer_gates_a_direct_delivery(self) -> None:
        declared = {
            **BINDING,
            "proof": RELEASE,
            "policy": {"auto_pr": False, "requires_proof": True},
        }
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": CONSUMER,
                    "bindings": [declared],
                },
                sort_keys=False,
            ),
        )
        self.commit("chore: opt out of pull requests")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        [verdict] = self.converge()
        self.assertEqual(converge.DELIVERED, verdict.state, verdict.detail)


class DirectScopeTests(Fixture):
    """A direct library or contract commit changes only its declared files
    (F-680-3): the lock, the pyproject.toml beside it and a contract's file."""

    def library_verdict(self) -> converge.Verdict:
        binding = model.Binding(
            id="gate-sdk",
            producer="Quantum-L9/Gate_SDK",
            channel="v1",
            klass="library",
            policy=model.Policy(auto_pr=True, auto_merge=False, requires_proof=False),
            lock="uv.lock",
            package="constellation-node-sdk",
            refresh="uv lock --upgrade-package {package}",
        )
        identity = converge.ReleaseIdentity(
            repository="Quantum-L9/Gate_SDK",
            channel="v1",
            tag="v1.2.3",
            version="1.2.3",
            commit=NEW,
            files={},
            source="tag",
            release_url=None,
        )
        return converge.Verdict(binding, converge.DRIFTED, "", identity=identity)

    def deliver(
        self, written: dict[str, str], verdict: converge.Verdict | None = None
    ) -> list[converge.Verdict]:
        verdicts = [verdict or self.library_verdict()]

        def write_change(workspace, *_args, **_kwargs):
            for relative, text in written.items():
                (workspace / relative).write_text(text, encoding="utf-8")
            return "gate-sdk", "`uv lock`", {}, {}, []

        with mock.patch.object(converge, "_write_change", write_change):
            converge._deliver_direct(
                self.work,
                verdicts,
                0,
                [],
                self.bindings,
                "token",
                None,
                git(self.work, "rev-parse", "HEAD"),
                "l9/binding/gate-sdk/1.2.3",
            )
        return verdicts

    def test_a_refresh_that_writes_an_undeclared_file_is_refused(self) -> None:
        before = self.origin_main()
        with self.assertRaises(writer.ApplyError) as raised:
            self.deliver({"uv.lock": "locked\n", "setup.cfg": "[x]\n"})
        self.assertIn("setup.cfg", str(raised.exception))
        self.assertEqual(before, self.origin_main())
        self.assertEqual(0, self.api.patches)

    def test_the_lock_and_its_manifest_are_delivered(self) -> None:
        before = self.origin_main()
        [verdict] = self.deliver(
            {"uv.lock": "locked\n", "pyproject.toml": "[project]\n"}
        )
        self.assertEqual(converge.DELIVERED, verdict.state, verdict.detail)
        landed = self.origin_main()
        changed = git(self.origin, "diff", "--name-only", before, landed)
        self.assertEqual(["pyproject.toml", "uv.lock"], sorted(changed.splitlines()))

    def npm_verdict(self, lock: str = "package-lock.json") -> converge.Verdict:
        verdict = self.library_verdict()
        binding = dataclasses.replace(
            verdict.binding,
            lock=lock,
            package="@quantum-l9/gate-sdk",
            refresh="npm install {package}@{version}",
        )
        return dataclasses.replace(verdict, binding=binding)

    def deliver_npm(self, written: dict[str, str]) -> list[converge.Verdict]:
        return self.deliver(written, self.npm_verdict())

    def test_an_npm_lock_and_its_package_json_are_delivered(self) -> None:
        # F-680-4: an npm refresh rewrites package.json beside the lock.
        before = self.origin_main()
        [verdict] = self.deliver_npm(
            {"package-lock.json": "{}\n", "package.json": "{}\n"}
        )
        self.assertEqual(converge.DELIVERED, verdict.state, verdict.detail)
        changed = git(self.origin, "diff", "--name-only", before, self.origin_main())
        self.assertEqual(
            ["package-lock.json", "package.json"], sorted(changed.splitlines())
        )

    def test_an_npm_refresh_that_writes_another_file_is_refused(self) -> None:
        before = self.origin_main()
        for stray in ("pyproject.toml", ".npmrc", "sub/package.json"):
            with self.subTest(stray=stray):
                (self.work / "sub").mkdir(exist_ok=True)
                with self.assertRaises(writer.ApplyError) as raised:
                    self.deliver_npm({"package-lock.json": "{}\n", stray: "x\n"})
                self.assertIn(stray, str(raised.exception))
                self.assertEqual(before, self.origin_main())
        self.assertEqual(0, self.api.patches)

    def test_a_uv_lock_never_declares_package_json(self) -> None:
        with self.assertRaises(writer.ApplyError) as raised:
            self.deliver({"uv.lock": "locked\n", "package.json": "{}\n"})
        self.assertIn("package.json", str(raised.exception))

    def test_the_manifest_follows_the_lock_kind(self) -> None:
        for lock, manifest in (
            ("uv.lock", "pyproject.toml"),
            ("requirements.txt", "pyproject.toml"),
            ("package-lock.json", "package.json"),
            ("web/npm-shrinkwrap.json", "web/package.json"),
        ):
            with self.subTest(lock=lock):
                binding = self.npm_verdict(lock).binding
                self.assertEqual({lock, manifest}, converge._declared_files(binding))

    def test_declared_files_follow_the_lock_directory(self) -> None:
        binding = model.Binding(
            id="c",
            producer="Quantum-L9/x",
            channel="v1",
            klass="contract",
            policy=model.Policy(auto_pr=True, auto_merge=False, requires_proof=False),
            file=".l9/contract.yaml",
            lock="sub/uv.lock",
        )
        self.assertEqual(
            {".l9/contract.yaml", "sub/uv.lock", "sub/pyproject.toml"},
            converge._declared_files(binding),
        )


class PullPathTests(Fixture):
    def test_without_a_policy_the_pull_path_is_unchanged(self) -> None:
        self.pull.side_effect = None
        self.pull.return_value = {"number": 7}
        [verdict] = self.converge(delivery=None)
        self.assertEqual(converge.PROPOSED, verdict.state, verdict.detail)
        self.pull.assert_called_once()
        self.assertEqual(0, self.api.patches)
        self.assertIn(
            f"refs/heads/l9/binding/topology-acceptance/{NEW}", self.origin_branches()
        )


class PullRequestRepositoryTests(Fixture):
    consumer = "Quantum-L9/Cursor-Governance"

    def test_cursor_governance_still_takes_the_pull_path(self) -> None:
        # The engine merges there since 2026-12-24, but only a tested pull request.
        self.assertNotIn(self.consumer.lower(), model.HELD_REPOSITORIES)
        self.assertIn(self.consumer.lower(), model.PULL_REQUEST_REPOSITORIES)
        self.assertLess(model.HELD_REPOSITORIES, model.PULL_REQUEST_REPOSITORIES)
        self.pull.side_effect = None
        self.pull.return_value = {"number": 9}
        # Cursor-Governance has no admitted workflow-ref edge, so admit it here only.
        with mock.patch.object(workflow_ref, "admitted"):
            [verdict] = self.converge()
        self.assertEqual(converge.PROPOSED, verdict.state, verdict.detail)
        self.pull.assert_called_once()
        self.assertEqual(0, self.api.patches)


class PolicyTests(unittest.TestCase):
    def test_the_organization_delivers_every_class_directly(self) -> None:
        self.assertEqual(DIRECT, defaults.delivery())
        # core-self has no delivery policy: Core's own pins always go through
        # a canary-gated pull request (AGENTS.md section 84), so the policy
        # cannot name it (CoreSelfDeliveryTests in tests/bindings/test_core_self.py).
        self.assertEqual(
            set(defaults.DELIVERY_CLASSES),
            set(model.CLASSES) - {"deployed", model.CORE_SELF},
        )

    def policy(self, body: str) -> pathlib.Path:
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / "binding-defaults.yaml"
        path.write_text(body, encoding="utf-8")
        return path

    def test_an_absent_delivery_is_the_pull_path(self) -> None:
        path = self.policy("schema: l9.binding-defaults/v1\n")
        self.assertEqual(
            dict.fromkeys(defaults.DELIVERY_CLASSES, "pull"), defaults.delivery(path)
        )

    def test_a_malformed_delivery_is_refused(self) -> None:
        for body in (
            "delivery: direct\n",
            "delivery:\n  core-ref: direct\n",
            "delivery:\n"
            + "".join(f"  {k}: direct\n" for k in defaults.DELIVERY_CLASSES[:-1])
            + f"  {defaults.DELIVERY_CLASSES[-1]}: sideways\n",
        ):
            with self.subTest(body=body):
                policy = self.policy(body)
                with self.assertRaises(defaults.DefaultsInvalid):
                    defaults.delivery(policy)

    def test_the_policy_still_loads(self) -> None:
        defaults.load_policy()

    def test_the_cli_passes_the_organization_policy(self) -> None:
        bindings = model.parse(
            {"schema": "l9.bindings/v1", "consumer": CONSUMER, "bindings": [BINDING]}
        )
        with (
            mock.patch.object(converge.defaults, "resolve", return_value=bindings),
            mock.patch.object(converge, "converge", return_value=[]) as engine,
        ):
            code = converge.main(
                [
                    "--workspace",
                    str(ROOT),
                    "--consumer",
                    CONSUMER,
                    "--token",
                    "t",
                    "converge",
                ]
            )
        self.assertEqual(0, code)
        self.assertEqual(DIRECT, engine.call_args.kwargs["delivery"])


if __name__ == "__main__":
    unittest.main()


class PullOnlyTests(unittest.TestCase):
    """Engine callers and Core's own pins never take the direct path."""

    def core_ref(self, consumer: str, file: str) -> model.Binding:
        (binding,) = model.parse(
            {
                "schema": model.SCHEMA,
                "consumer": consumer,
                "bindings": [
                    {
                        "id": "core-x",
                        "producer": model.CORE_REPOSITORY,
                        "channel": "v2",
                        "class": model.CORE_REF,
                        "file": file,
                        "version_source": {"kind": model.CORE_QUALIFIED},
                    }
                ],
            }
        ).bindings
        return binding

    def test_an_engine_caller_is_pull_only(self) -> None:
        # A direct commit carries [skip ci], which would suppress the
        # scheduler's own push-triggered rerun on its new engine pin.
        template = "Quantum-L9/l9-repo-template"
        for file in (
            ".github/workflows/binding-schedule.yml",
            ".github/workflows/release-schedule.yml",
            ".github/workflows/settings-apply.yml",
        ):
            with self.subTest(file=file):
                self.assertTrue(
                    converge._pull_only(self.core_ref(template, file), template)
                )

    def test_a_release_consumer_may_go_direct(self) -> None:
        consumer = "Quantum-L9/Cognitive.Engine.Graphs"
        binding = self.core_ref(consumer, ".github/workflows/l9-release.yml")
        self.assertFalse(converge._pull_only(binding, consumer))

    def test_an_unreadable_release_plane_is_pull(self) -> None:
        consumer = "Quantum-L9/l9-repo-template"
        binding = self.core_ref(consumer, ".github/workflows/binding-schedule.yml")
        with mock.patch.object(
            converge.core_ref,
            "engine_caller",
            side_effect=converge.core_ref.CoreRefError("x"),
        ):
            self.assertTrue(converge._pull_only(binding, consumer))

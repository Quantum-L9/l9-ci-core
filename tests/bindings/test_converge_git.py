"""Integration suite for the converge write path.

``test_units.py`` stops at a verdict. This suite runs ``converge`` end to end
against a real repository with a real bare ``origin``, so the branch, the
commit, the push and the pull-request call are exercised the way
``binding-converge.yml`` exercises them. Only the two remote reads
(``channel_head``, ``fetch_identity``) and the REST calls (``_pr``,
``_settle``, ``_optional``) are stubbed: the network is not under test,
the write path is.

What that buys, in the order the engine does it:

* a drift verdict becomes a branch named for the binding and the version;
* the commit carries the declared fields and nothing else — an unrelated key
  in the same JSON document must survive byte for byte;
* the push lands on the remote, so a consumer can see the branch;
* ``_pr`` is called exactly once, with the title and base the workflow
  expects, and auto-merge is requested only where the binding allows it;
* every failure between branch and pull request is a ``blocked`` verdict
  naming the command that failed, never a silent pass.

The rest of the file covers the parts of the engine that only exist on the
CLI surface (``main``, ``discover``) and the REST layer beneath
``fetch_identity``, because those are the lines the workflow runs and no
other suite reaches.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import re
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock as mock
import urllib.error
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import apply as writer  # noqa: E402
from l9_bindings import converge, dispatch, locks, model, remote  # noqa: E402

CONSUMER = "Quantum-L9/Cursor-Governance"
PRODUCER = "Quantum-L9/l9-graphiti-memory"
WHEEL = "l9_graphiti_memory-3.0.2-py3-none-any.whl"
DIGEST = "4822" + "0" * 60

CONTRACT_BINDING = {
    "id": "memory",
    "producer": PRODUCER,
    "channel": "v3",
    "class": "contract",
    "file": "ops/config/memory-binding.json",
    "artifact": "*.whl",
    "fields": {
        "version": ["expected_package_version", "release_evidence.package_version"],
        "revision": "source.ref",
        "digest": "release_evidence.artifact_sha256",
        "revision_note": {
            "path": "source.ref_note",
            "template": "Annotated tag {tag} (object {object}) peels to {commit}.",
        },
    },
    "proof": ".github/workflows/memory-cross-repo.yml",
}

LIBRARY_BINDING = {
    "id": "sdk",
    "producer": "Quantum-L9/Gate_SDK",
    "channel": "v1",
    "class": "library",
    "lock": "uv.lock",
    "package": "l9-ci-sdk",
    "refresh": "python3 relock.py {package} {version}",
    "policy": {"auto_merge": True},
}

MEMORY_DOCUMENT = {
    "expected_package_version": "3.0.1",
    "source": {"ref": "96ed99eb" + "1" * 32, "ref_note": "pinned by hand"},
    "release_evidence": {"artifact_sha256": "0" * 64, "package_version": "3.0.1"},
    "invariant": "prose no release document can derive",
}

RELOCK = """\
import pathlib, sys

package, version = sys.argv[1], sys.argv[2]
path = pathlib.Path("uv.lock")
out, replace_next = [], False
for line in path.read_text().splitlines():
    if replace_next and line.startswith("version = "):
        line, replace_next = f'version = "{version}"', False
    elif line == f'name = "{package}"':
        replace_next = True
    out.append(line)
path.write_text("\\n".join(out) + "\\n")
"""

STALE = """\
import pathlib

# A refresh that runs, exits 0, and leaves the lock on the wrong release.
path = pathlib.Path("uv.lock")
path.write_text(
    'version = 1\\n\\n[[package]]\\nname = "l9-ci-sdk"\\nversion = "1.0.0"\\n',
    encoding="utf-8",
)
"""


def run(cwd: pathlib.Path, *command: str) -> str:
    completed = subprocess.run(
        list(command), cwd=cwd, text=True, capture_output=True, check=False
    )
    if completed.returncode != 0:
        raise AssertionError(f"{command} failed: {completed.stderr}{completed.stdout}")
    return completed.stdout


def git(cwd: pathlib.Path, *arguments: str) -> str:
    return run(
        cwd,
        "git",
        "-c",
        "user.name=Binding Fixture",
        "-c",
        "user.email=binding@l9.invalid",
        "-c",
        "commit.gpgsign=false",
        *arguments,
    )


def checkout(origin: pathlib.Path) -> pathlib.Path:
    """What binding-converge.yml checks out: ``main``'s last commit, no history."""
    work = pathlib.Path(tempfile.mkdtemp(prefix="l9-bindings-rerun-")) / "c"
    source = f"file://{origin}"  # git ignores --depth for a plain path
    run(work.parent, "git", "clone", "--quiet", "--depth", "1", source, str(work))
    return work


def identity(
    version: str, commit: str, files: dict[str, str]
) -> remote.ReleaseIdentity:
    return remote.ReleaseIdentity(
        PRODUCER,
        "v3",
        f"v{version}",
        version,
        commit,
        files,
        "document",
        f"https://github.com/{PRODUCER}/releases/tag/v{version}",
    )


class Fixture(unittest.TestCase):
    """A consumer repository with a bare ``origin`` and one declared binding."""

    binding: dict = CONTRACT_BINDING
    files: dict[str, str] = {}

    def setUp(self) -> None:
        # What each run asks GitHub at its end: is a proposal out of date?
        listing = mock.patch.object(converge, "_open_proposals", return_value=[])
        self.open_proposals = listing.start()
        self.addCleanup(listing.stop)
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-bindings-"))
        self.origin = self.base / "origin.git"
        self.work = self.base / "consumer"
        run(
            self.base,
            "git",
            "init",
            "--quiet",
            "--bare",
            "--initial-branch=main",
            str(self.origin),
        )
        run(
            self.base, "git", "init", "--quiet", "--initial-branch=main", str(self.work)
        )
        git(self.work, "remote", "add", "origin", str(self.origin))
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": CONSUMER,
                    "bindings": [self.binding],
                },
                sort_keys=False,
            ),
        )
        for name, text in self.files.items():
            self.write(name, text)
        self.commit("chore: declare the binding")
        self.bindings = model.load(self.work)
        assert self.bindings is not None

    def write(self, relative: str, text: str) -> None:
        path = self.work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", message)
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        return git(self.work, "rev-parse", "HEAD").strip()

    def origin_ref(self, ref: str) -> str | None:
        completed = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", ref],
            cwd=self.origin,
            text=True,
            capture_output=True,
            check=False,
        )
        return completed.stdout.strip() or None

    def origin_refs(self) -> set[str]:
        listing = git(self.origin, "for-each-ref", "--format=%(refname)")
        return {line for line in listing.splitlines() if line}

    def show(self, revision: str, path: str) -> str:
        return git(self.work, "show", f"{revision}:{path}")


class ContractConvergeTests(Fixture):
    binding = CONTRACT_BINDING
    files = {
        "ops/config/memory-binding.json": json.dumps(MEMORY_DOCUMENT, indent=2) + "\n"
    }

    def setUp(self) -> None:
        super().setUp()
        self.head = remote.ChannelHead("v3", "v3.0.2", "3.0.2", "d" * 40, "c" * 40)
        self.release = identity("3.0.2", "d" * 40, {WHEEL: DIGEST})

    def _converge(self, **kwargs) -> tuple[list[converge.Verdict], mock.Mock]:
        pull = mock.Mock(return_value={"number": 42, "node_id": "PR_NODE"})
        with (
            mock.patch.object(converge, "channel_head", return_value=self.head),
            mock.patch.object(converge, "fetch_identity", return_value=self.release),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(
                converge, "_settle", return_value=(False, "required check(s) not green")
            ) as merge,
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=kwargs.get("dry_run", False)
            )
        self.merge = merge
        return verdicts, pull

    def test_drift_pushes_a_branch_that_carries_only_the_declared_fields(self) -> None:
        verdicts, pull = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        self.assertEqual(verdicts[0].detail, "opened #42 for 3.0.2")

        branch = "l9/binding/memory/3.0.2"
        self.assertEqual(
            self.origin_ref(f"refs/heads/{branch}"),
            git(self.work, "rev-parse", branch).strip(),
        )
        self.assertEqual(
            git(self.work, "diff", "--name-only", f"main..{branch}").split(),
            ["ops/config/memory-binding.json"],
        )

        document = json.loads(self.show(branch, "ops/config/memory-binding.json"))
        self.assertEqual(document["expected_package_version"], "3.0.2")
        self.assertEqual(document["release_evidence"]["package_version"], "3.0.2")
        self.assertEqual(document["release_evidence"]["artifact_sha256"], DIGEST)
        self.assertEqual(document["source"]["ref"], "d" * 40)
        self.assertEqual(
            document["source"]["ref_note"],
            f"Annotated tag v3.0.2 (object {'c' * 40}) peels to {'d' * 40}.",
        )
        self.assertEqual(
            document["invariant"], MEMORY_DOCUMENT["invariant"], "undeclared keys move"
        )
        self.assertEqual(list(document), list(MEMORY_DOCUMENT), "key order changed")

        subject = git(self.work, "log", "-1", "--format=%s", branch).strip()
        self.assertEqual(subject, "chore(binding): memory -> 3.0.2 (v3.0.2)")
        body = git(self.work, "log", "-1", "--format=%b", branch)
        self.assertIn("rewrote ops/config/memory-binding.json", body)

        pull.assert_called_once()
        arguments = pull.call_args.args
        self.assertEqual(arguments[0], CONSUMER)
        self.assertEqual(arguments[2], branch)
        self.assertEqual(arguments[3], "main")
        self.assertEqual(arguments[4], "chore(binding): memory -> 3.0.2")
        self.assertIn("| `version` | `3.0.1` | `3.0.2` |", arguments[5])
        self.assertIn(WHEEL, arguments[5])
        self.assertIn("auto_merge=false, requires_proof=true", arguments[5])
        self.merge.assert_not_called()

    def test_dry_run_writes_nothing_anywhere(self) -> None:
        verdicts, pull = self._converge(dry_run=True)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.DRIFTED])
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})
        self.assertIsNone(self.origin_ref("refs/heads/l9/binding/memory/3.0.2"))
        pull.assert_not_called()

    def test_a_push_that_cannot_reach_the_remote_blocks_and_names_the_command(
        self,
    ) -> None:
        git(self.work, "remote", "remove", "origin")
        verdicts, pull = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("git push", verdicts[0].detail)
        pull.assert_not_called()


#: A refresh that also appends to a protected root file, as Cursor-Governance's
#: memory pin refresh appends pin records to AGENTS.md (MC-A552).
RELOCK_AND_RECORD = (
    RELOCK
    + """
if len(sys.argv) > 3:
    with open(sys.argv[3], "a", encoding="utf-8") as handle:
        handle.write(f"- pin {package} {version}\\n")
"""
)
ROOT_PROTECTION = json.dumps(
    {
        "pr_template": {"stamp": "<!-- L9_PROTECTED_ROOT_PR -->"},
        "protected_files": [
            {"path": "AGENTS.md", "rule": "additive_only"},
            {"path": "CLAUDE.md", "rule": "managed"},
        ],
    }
)
STAMP = "<!-- L9_PROTECTED_ROOT_PR -->"


class ProtectedRootStampTests(Fixture):
    """MC-A552: a proposal touching an append-only root file carries the stamp.

    The consumer's own ops/config/root-file-protection.json decides which paths
    are additive_only and what the stamp is; only a proposal whose diff touches
    one of those paths gets it.
    """

    binding = {
        **LIBRARY_BINDING,
        "refresh": "python3 relock.py {package} {version} AGENTS.md",
    }
    files = {
        "uv.lock": 'version = 1\n\n[[package]]\nname = "l9-ci-sdk"\nversion = "1.3.3"\n',
        "relock.py": RELOCK_AND_RECORD,
        "AGENTS.md": "# Agents\n",
        "CLAUDE.md": "# Claude\n",
        "ops/config/root-file-protection.json": ROOT_PROTECTION,
    }

    def _body(self) -> str:
        pull = mock.Mock(return_value={"number": 8, "node_id": "PR_NODE"})
        with (
            mock.patch.object(
                converge,
                "channel_head",
                return_value=remote.ChannelHead(
                    "v1", "v1.3.4", "1.3.4", "e" * 40, None
                ),
            ),
            mock.patch.object(
                converge, "fetch_identity", return_value=identity("1.3.4", "e" * 40, {})
            ),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(
                converge, "_settle", mock.Mock(return_value=(False, "x"))
            ),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=False
            )
        self.assertEqual([v.state for v in verdicts], [converge.PROPOSED])
        pull.assert_called_once()
        return str(pull.call_args.args[5])

    def test_a_diff_touching_an_additive_only_root_file_is_stamped(self) -> None:
        body = self._body()
        self.assertTrue(body.startswith(STAMP), body[:200])
        self.assertIn("`AGENTS.md`", body.split("\n\n")[1])
        self.assertIn("binding on", body)

    def test_any_other_diff_is_not_stamped(self) -> None:
        # The same refresh, writing only a managed (not additive_only) file.
        self.binding = {
            **LIBRARY_BINDING,
            "refresh": "python3 relock.py {package} {version} CLAUDE.md",
        }
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": CONSUMER,
                    "bindings": [self.binding],
                },
                sort_keys=False,
            ),
        )
        self.commit("chore: refresh into a managed file")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        self.assertNotIn(STAMP, self._body())

    def test_a_consumer_without_the_contract_is_not_stamped(self) -> None:
        git(self.work, "rm", "--quiet", "ops/config/root-file-protection.json")
        self.commit("chore: no root-file contract")
        self.assertNotIn(STAMP, self._body())


class LibraryConvergeTests(Fixture):
    binding = LIBRARY_BINDING
    files = {
        "uv.lock": 'version = 1\n\n[[package]]\nname = "l9-ci-sdk"\nversion = "1.3.3"\n',
        "relock.py": RELOCK,
        "noop.py": "import sys\n\nassert sys.argv[1:]\n",
        "stale.py": STALE,
    }

    def setUp(self) -> None:
        super().setUp()
        self.head = remote.ChannelHead("v1", "v1.3.4", "1.3.4", "e" * 40, None)
        self.release = identity("1.3.4", "e" * 40, {})

    def _converge(self) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        pull = mock.Mock(return_value={"number": 7, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        with (
            mock.patch.object(converge, "channel_head", return_value=self.head),
            mock.patch.object(converge, "fetch_identity", return_value=self.release),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=False
            )
        return verdicts, pull, merge

    def test_the_declared_refresh_moves_the_lock_and_the_proposal_is_armed(
        self,
    ) -> None:
        verdicts, pull, merge = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        # CONSUMER is Quantum-L9/Cursor-Governance, which the engine may merge
        # since 2026-12-24 (AGENTS.md section 91), once its checks are green.
        self.assertIn("auto-merge armed", verdicts[0].detail)

        branch = "l9/binding/sdk/1.3.4"
        self.assertEqual(
            git(self.work, "diff", "--name-only", f"main..{branch}").split(),
            ["uv.lock"],
        )
        self.assertIn(
            'name = "l9-ci-sdk"\nversion = "1.3.4"', self.show(branch, "uv.lock")
        )
        self.assertEqual(
            git(self.work, "log", "-1", "--format=%b", branch).strip(),
            "`python3 relock.py l9-ci-sdk 1.3.4`",
        )
        self.assertEqual(
            self.origin_ref(f"refs/heads/{branch}"),
            git(self.work, "rev-parse", branch).strip(),
        )
        self.assertIn(
            "| `lock` | `1.3.3` | `l9-ci-sdk==1.3.4` |", pull.call_args.args[5]
        )
        merge.assert_not_called()

    def test_the_commit_carries_its_own_identity(self) -> None:
        # A hosted runner has no ``user.email``. The engine must not inherit
        # one: it authors the commit, so the identity travels with the command.
        # Without that, every converge on a clean runner dies at ``git commit``
        # with exit 128 and the binding blocks for a reason no reviewer can fix.
        environment = {
            "HOME": tempfile.mkdtemp(prefix="l9-no-identity-"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        with mock.patch.dict(os.environ, environment):
            for name in (
                "GIT_AUTHOR_NAME",
                "GIT_AUTHOR_EMAIL",
                "GIT_COMMITTER_NAME",
                "GIT_COMMITTER_EMAIL",
            ):
                os.environ.pop(name, None)
            verdicts, _, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        author = git(
            self.work, "log", "-1", "--format=%an <%ae>", "l9/binding/sdk/1.3.4"
        )
        self.assertEqual(author.strip(), "core <core@invalid>")

    def test_a_refresh_that_changes_nothing_blocks_rather_than_converging(
        self,
    ) -> None:
        # The lock still drifts (so the engine takes the write path) but the
        # declared refresh writes nothing. Nothing is committed and the binding
        # is blocked: a no-op refresh has not converged anything, and calling
        # it converged is how a drifted consumer stays drifted in silence.
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": CONSUMER,
                    "bindings": [
                        {
                            **LIBRARY_BINDING,
                            "refresh": "python3 noop.py {package} {version}",
                        }
                    ],
                },
                sort_keys=False,
            ),
        )
        self.commit("test: a refresh that writes nothing")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        verdicts, pull, merge = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("pinning 1.3.3, not 1.3.4", verdicts[0].detail)
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})
        pull.assert_not_called()
        merge.assert_not_called()

    def test_an_unreadable_lock_blocks_before_any_write(self) -> None:
        self.write("uv.lock", "not toml [")
        self.commit("test: break the lock")
        verdicts, pull, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("not readable TOML", verdicts[0].detail)
        pull.assert_not_called()
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})

    def test_a_refresh_command_that_fails_blocks_and_quotes_the_command(self) -> None:
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": CONSUMER,
                    "bindings": [
                        {
                            **LIBRARY_BINDING,
                            "refresh": "python3 missing.py {package} {version}",
                        }
                    ],
                },
                sort_keys=False,
            ),
        )
        self.commit("test: a refresh that cannot run")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        verdicts, pull, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("missing.py", verdicts[0].detail)
        pull.assert_not_called()
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})

    def test_a_refresh_that_leaves_the_wrong_version_blocks(self) -> None:
        # The command succeeds but the lock does not reach the release, so the
        # pull request would claim a version the consumer does not pin.
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": CONSUMER,
                    "bindings": [
                        {
                            **LIBRARY_BINDING,
                            "refresh": "python3 stale.py {package} {version}",
                        }
                    ],
                },
                sort_keys=False,
            ),
        )
        self.commit("test: a refresh that leaves the wrong version")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        verdicts, pull, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("pinning 1.0.0, not 1.3.4", verdicts[0].detail)
        pull.assert_not_called()
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})


GATE_SDK_RELEASE = "5c1cfc2049b7d8d762d6a08289b465929d6f732e"  # Gate_SDK v1.3.4
IDEAOS_COMMIT = "e20f6c4ef71cd82f3a4cf6152b1090286e9970c4"

# The shape IdeaOS (main, pyproject.toml:13) and Mack-5.0 pin Gate_SDK in:
# a PEP 508 direct reference to a commit, locked as a ``rev`` git source.
DIRECT_REFERENCE_PYPROJECT = f"""\
[project]
name = "consumer"
requires-python = ">=3.12"
dependencies = [
  "constellation-node-sdk @ git+https://github.com/Quantum-L9/Gate_SDK.git@{IDEAOS_COMMIT}",
]
"""


def _git_lock(commit: str) -> str:
    return (
        'version = 1\n\n[[package]]\nname = "constellation-node-sdk"\n'
        'version = "1.1.0"\n'
        'source = { git = "https://github.com/Quantum-L9/Gate_SDK.git'
        f'?rev={commit}#{commit}" }}\n'
    )


# Stands in for `uv lock --upgrade-package`: like uv, it can only lock what the
# manifest's direct reference names, so it moves nothing unless that moved.
UV_LIKE = """\
import pathlib, re, sys

reference = re.search(r"Gate_SDK\\.git@([0-9a-f]{40})", pathlib.Path("pyproject.toml").read_text())
commit = reference.group(1)
pathlib.Path("uv.lock").write_text(
    'version = 1\\n\\n[[package]]\\nname = "constellation-node-sdk"\\n'
    'version = "1.3.4"\\n'
    f'source = {{ git = "https://github.com/Quantum-L9/Gate_SDK.git?rev={commit}#{commit}" }}\\n'
)
"""


class ManifestPinConvergeTests(Fixture):
    """Run 49703913803: a manifest pin capped the gate-sdk refresh.

    IdeaOS and Mack-5.0 pin Gate_SDK in pyproject.toml by a direct reference
    to a commit, so the default's ``uv lock --upgrade-package`` re-locked the
    same commit and the read-back blocked. The engine moves the manifest pin to
    the release commit first; the refresh then locks it, in one commit.
    """

    binding = {
        "id": "gate-sdk",
        "producer": "Quantum-L9/Gate_SDK",
        "channel": "v1",
        "class": "library",
        "lock": "uv.lock",
        "package": "constellation-node-sdk",
        "refresh": "python3 uv_like.py {package}",
    }
    files = {
        "pyproject.toml": DIRECT_REFERENCE_PYPROJECT,
        "uv.lock": _git_lock(IDEAOS_COMMIT),
        "uv_like.py": UV_LIKE,
    }

    def setUp(self) -> None:
        super().setUp()
        self.head = remote.ChannelHead("v1", "v1.3.4", "1.3.4", GATE_SDK_RELEASE, None)
        self.release = identity("1.3.4", GATE_SDK_RELEASE, {})

    def _converge(self) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        pull = mock.Mock(return_value={"number": 9, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        with (
            mock.patch.object(converge, "channel_head", return_value=self.head),
            mock.patch.object(converge, "fetch_identity", return_value=self.release),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=False
            )
        return verdicts, pull, merge

    def test_the_direct_reference_and_the_lock_move_in_one_commit(self) -> None:
        verdicts, pull, merge = self._converge()
        self.assertEqual([v.state for v in verdicts], [converge.PROPOSED])
        branch = "l9/binding/gate-sdk/1.3.4"
        self.assertEqual(
            sorted(git(self.work, "diff", "--name-only", f"main..{branch}").split()),
            ["pyproject.toml", "uv.lock"],
        )
        self.assertEqual(
            git(self.work, "rev-list", "--count", f"main..{branch}").strip(), "1"
        )
        manifest = self.show(branch, "pyproject.toml")
        self.assertIn(f"Gate_SDK.git@{GATE_SDK_RELEASE}", manifest)
        self.assertNotIn(IDEAOS_COMMIT, manifest)
        self.assertIn(f"rev={GATE_SDK_RELEASE}", self.show(branch, "uv.lock"))
        self.assertIn(
            f"moved the pyproject.toml pin (direct reference {IDEAOS_COMMIT} -> "
            f"{GATE_SDK_RELEASE})",
            git(self.work, "log", "-1", "--format=%b", branch),
        )
        pull.assert_called_once()
        merge.assert_not_called()

    def test_without_the_manifest_move_the_read_back_still_blocks(self) -> None:
        # The fail-closed read-back is unchanged: were the manifest left
        # alone, the refresh re-locks the old commit and nothing is proposed.
        with mock.patch.object(writer, "pin_manifest", return_value=[]):
            verdicts, pull, _ = self._converge()
        self.assertEqual([v.state for v in verdicts], [converge.BLOCKED])
        self.assertIn(f"pinning {IDEAOS_COMMIT}", verdicts[0].detail)
        pull.assert_not_called()


class LiveMainRaceTests(Fixture):
    """Template #131 / #132: main reached the target while the run planned.

    Binding-schedule run 49703913803 evaluated template main before #131
    merged, so its verdict said drifted; #131 then merged (and its branch was
    deleted), and the run opened #132 for a pin main already carried. Here a
    second clone lands the target on origin's main between the evaluation and
    the proposal: the engine re-checks live main and proposes nothing.
    """

    binding = LIBRARY_BINDING
    files = {
        "uv.lock": 'version = 1\n\n[[package]]\nname = "l9-ci-sdk"\nversion = "1.3.3"\n',
        "relock.py": RELOCK,
    }

    def setUp(self) -> None:
        super().setUp()
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        self.head = remote.ChannelHead("v1", "v1.3.4", "1.3.4", "e" * 40, None)
        self.release = identity("1.3.4", "e" * 40, {})

    def land_target_on_origin_main(self) -> str:
        other = self.base / "other"
        run(self.base, "git", "clone", "--quiet", str(self.origin), str(other))
        (other / "uv.lock").write_text(
            'version = 1\n\n[[package]]\nname = "l9-ci-sdk"\nversion = "1.3.4"\n',
            encoding="utf-8",
        )
        git(other, "commit", "--quiet", "-am", "merge #131: l9-ci-sdk -> 1.3.4")
        git(other, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        return git(other, "rev-parse", "HEAD").strip()

    def _converge(
        self, race: bool
    ) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        real = converge.evaluate
        calls: list[pathlib.Path] = []

        def evaluate(binding, workspace, token, **kwargs):  # type: ignore[no-untyped-def]
            verdict = real(binding, workspace, token, **kwargs)
            calls.append(pathlib.Path(workspace))
            if race and len(calls) == 1:
                self.land_target_on_origin_main()
            return verdict

        pull = mock.Mock(return_value={"number": 132, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        with (
            mock.patch.object(converge, "evaluate", side_effect=evaluate),
            mock.patch.object(converge, "channel_head", return_value=self.head),
            mock.patch.object(converge, "fetch_identity", return_value=self.release),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=False
            )
        self.calls = calls
        return verdicts, pull, merge

    def test_a_target_that_reached_main_mid_run_proposes_nothing(self) -> None:
        verdicts, pull, merge = self._converge(race=True)
        self.assertEqual([v.state for v in verdicts], [converge.CONVERGED])
        self.assertIn("nothing proposed", verdicts[0].detail)
        self.assertIsNone(self.origin_ref("refs/heads/l9/binding/sdk/1.3.4"))
        pull.assert_not_called()
        merge.assert_not_called()
        # The second evaluation ran on live main, in a worktree that is gone.
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(self.calls[1].exists())
        self.assertNotIn(
            str(self.calls[1]), git(self.work, "worktree", "list", "--porcelain")
        )

    def test_an_unmoved_main_is_not_evaluated_twice(self) -> None:
        verdicts, pull, _ = self._converge(race=False)
        self.assertEqual([v.state for v in verdicts], [converge.PROPOSED])
        self.assertEqual(len(self.calls), 1)
        pull.assert_called_once()


class ExistingProposalTests(Fixture):
    """A later run against a proposal that is still open (CICV-M75 C1).

    Run 49078814276 (2026-12-13) blocked l9-ci-debt-intelligence with
    ``! [rejected] l9/binding/ci-sdk/2.1.1 (fetch first)``: the previous day's
    run had opened #160 from that branch and it was still open. The engine
    rebuilt the branch from main, the new commit could not fast-forward the
    one already pushed, and the run went red on a binding that was already
    proposed. Each test here is a second, later run in a fresh checkout of
    the consumer, exactly as the next scheduled job is.
    """

    BRANCH = "l9/binding/sdk/1.3.4"
    binding = LIBRARY_BINDING
    files = {
        "uv.lock": 'version = 1\n\n[[package]]\nname = "l9-ci-sdk"\nversion = "1.3.3"\n',
        "relock.py": RELOCK,
    }

    def setUp(self) -> None:
        super().setUp()
        self.head = remote.ChannelHead("v1", "v1.3.4", "1.3.4", "e" * 40, None)
        self.release = identity("1.3.4", "e" * 40, {})

    def _converge(self) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        pull = mock.Mock(return_value={"number": 7, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        with (
            mock.patch.object(converge, "channel_head", return_value=self.head),
            mock.patch.object(converge, "fetch_identity", return_value=self.release),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=False
            )
        return verdicts, pull, merge

    def _first_run(self) -> str:
        verdicts, _, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        tip = self.origin_ref(f"refs/heads/{self.BRANCH}")
        assert tip is not None
        return tip

    def _later_run(
        self, open_pull: object
    ) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        self.work = checkout(self.origin)
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        # A day later: an unchanged tree committed now is a different commit.
        later = {
            "GIT_AUTHOR_DATE": "2030-01-02T06:41:00Z",
            "GIT_COMMITTER_DATE": "2030-01-02T06:41:00Z",
        }
        lookup = (
            mock.Mock(side_effect=open_pull)
            if isinstance(open_pull, Exception)
            else mock.Mock(return_value=open_pull)
        )
        with (
            mock.patch.dict(os.environ, later),
            mock.patch.object(converge, "_open_pull", lookup),
        ):
            verdicts, pull, merge = self._converge()
        self.lookup = lookup
        return verdicts, pull, merge

    def test_an_open_proposal_is_reported_and_nothing_is_written(self) -> None:
        tip = self._first_run()
        refs = self.origin_refs()
        verdicts, pull, merge = self._later_run({"number": 160})
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        self.assertEqual(
            verdicts[0].detail,
            f"#160 already proposes 1.3.4 on {self.BRANCH}; nothing written; "
            "required check(s) not green",
        )
        self.lookup.assert_called_once_with(CONSUMER, "token", self.BRANCH)
        self.assertEqual(self.origin_ref(f"refs/heads/{self.BRANCH}"), tip)
        self.assertEqual(self.origin_refs(), refs)
        # No commit, no local branch, no pull-request call; the open proposal
        # is offered to the MC-A545 merge gate, which finds it not yet green.
        self.assertEqual(git(self.work, "status", "--porcelain"), "")
        self.assertEqual(git(self.work, "branch", "--show-current").strip(), "main")
        self.assertEqual(
            git(self.work, "rev-parse", "HEAD").strip(),
            git(self.work, "rev-parse", "origin/main").strip(),
        )
        pull.assert_not_called()
        merge.assert_called_once()
        self.assertEqual(merge.call_args.args[2], 160)

    def test_the_engines_own_branch_without_a_proposal_is_reused_as_pushed(
        self,
    ) -> None:
        # The engine's earlier proposal of exactly this change on this base,
        # whose pull request was closed: it is reopened as a pull request from
        # the branch as pushed, and nothing is written to origin.
        tip = self._first_run()
        refs = self.origin_refs()
        verdicts, pull, _ = self._later_run(None)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        self.assertIn(
            f"from the engine's existing {self.BRANCH} at {tip[:12]}",
            verdicts[0].detail,
        )
        self.assertEqual(self.origin_ref(f"refs/heads/{self.BRANCH}"), tip)
        self.assertEqual(self.origin_refs(), refs)
        pull.assert_called_once()
        self.assertEqual(pull.call_args.args[2], self.BRANCH)

    def test_a_stale_engine_branch_is_replaced_under_a_lease(self) -> None:
        tip = self._first_run()
        # main moves on after the engine pushed its proposal.
        git(self.work, "switch", "--quiet", "main")
        self.write("NOTES.md", "main moved\n")
        moved = self.commit("docs: main moves")
        verdicts, pull, _ = self._later_run(None)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        self.assertIn(f"replaced the engine's stale {self.BRANCH}", verdicts[0].detail)
        replaced = self.origin_ref(f"refs/heads/{self.BRANCH}")
        self.assertNotEqual(replaced, tip)
        self.assertEqual(git(self.origin, "rev-parse", f"{replaced}^").strip(), moved)
        pull.assert_called_once()

    def test_a_branch_main_already_holds_is_fast_forwarded(self) -> None:
        main = git(self.work, "rev-parse", "HEAD").strip()
        git(self.work, "push", "--quiet", "origin", f"{main}:refs/heads/{self.BRANCH}")
        verdicts, pull, _ = self._later_run(None)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        tip = self.origin_ref(f"refs/heads/{self.BRANCH}")
        self.assertEqual(git(self.origin, "rev-parse", f"{tip}^").strip(), main)
        pull.assert_called_once()

    def _run_beside_the_conflicting_proposal(self) -> list[str]:
        """A run while the proposal is open and conflicts; the calls it made."""
        tip = self.origin_ref(f"refs/heads/{self.BRANCH}")
        opened = {"created_at": "2026-12-01T06:41:00Z"}
        entry = {**opened, "head": {"ref": self.BRANCH, "sha": tip}}
        self.open_proposals.return_value = [(7, "sdk", "1.3.4", entry)]
        github = mock.Mock(return_value=(200, {"mergeable": False}))
        with (
            mock.patch.object(converge, "_request", github),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            [verdict], _, _ = self._later_run({"number": 7})
        self.assertEqual(converge.PROPOSED, verdict.state)
        self.open_proposals.return_value = []
        return [call.args[0] for call in github.call_args_list]

    def test_only_the_engines_own_branch_is_closed_and_replaced(self) -> None:
        """One rule for both: closed, a branch it may not replace would block.

        ``main`` has two commits the proposal lacks. The first merges cleanly, the
        second changes the line beside the pin.
        """
        beside = self.files["uv.lock"] + 'source = "mirror"\n'
        amend = ("commit", "--quiet", "--amend", "--no-edit")
        empty = ("commit", "--quiet", "--allow-empty", "-m")
        merge = ("merge", "--quiet", "--no-ff", "--no-edit")

        def resolve(work: pathlib.Path) -> None:
            with self.assertRaisesRegex(AssertionError, "CONFLICT"):
                git(work, *merge, "origin/main")
            resolved = beside.replace("1.3.3", "1.3.4")
            (work / "uv.lock").write_text(resolved, encoding="utf-8")
            git(work, "commit", "--quiet", "--all", "--no-edit")

        def add_to_a_merge(work: pathlib.Path) -> None:
            git(work, *merge, "--no-commit", "origin/main^")
            (work / "NOTES.md").write_text("a person's work\n", encoding="utf-8")
            git(work, "commit", "--quiet", "--all", "--no-edit")

        work_on_a_branch = (
            ("switch", "--quiet", "-c", "work"),
            (*empty, "docs: a person's work"),
            ("switch", "--quiet", self.BRANCH),
            (*merge, "work"),
        )
        start_over = ("switch", "--quiet", "-C", self.BRANCH, "origin/main~2")
        engine = (*converge.IDENTITY, *empty, "chore(binding): sdk -> 1.3.4")
        cases: dict[str, tuple[bool, tuple]] = {
            "as the engine pushed it": (True, ()),
            "after Update branch": (True, ((*merge, "origin/main^"),)),
            "a conflict resolved by hand": (False, (resolve,)),
            "a merge with a change of its own": (False, (add_to_a_merge,)),
            "a person's commit on top": (False, ((*empty, "docs: work"),)),
            "a person's commit behind a merge": (False, work_on_a_branch),
            "a person's commit under the engine's": (
                False,
                (start_over, (*empty, "docs: work"), engine),
            ),
            "the engine's commit, amended": (False, (amend,)),
            "a person's change, committed as the engine": (
                False,
                ((*converge.IDENTITY, *amend, "--author", "A <a@l9.invalid>"),),
            ),
            "another commit under the engine's name": (
                False,
                (start_over, (*converge.IDENTITY, *empty, "docs: work")),
            ),
            "a person's commit whose subject holds a line separator": (
                False,
                ((*empty, "docs: a\u2028b"),),
            ),
            "a merge of main and nothing else": (
                False,
                (start_over, (*merge, "origin/main^")),
            ),
        }
        for name, (own, steps) in cases.items():
            with self.subTest(name):
                self.setUp()
                self._first_run()
                git(self.work, "switch", "--quiet", "main")
                self.write("NOTES.md", "main moved\n")
                self.commit("docs: main moves")
                self.write("uv.lock", beside)
                main = self.commit("chore: use the mirror")
                person = self.base / "person"
                run(self.base, "git", "clone", "--quiet", str(self.origin), "person")
                git(person, "switch", "--quiet", self.BRANCH)
                for step in steps:
                    step(person) if callable(step) else git(person, *step)
                git(person, "push", "--quiet", "--force", "origin", self.BRANCH)
                tip = self.origin_ref(f"refs/heads/{self.BRANCH}")

                calls = self._run_beside_the_conflicting_proposal()
                self.assertEqual(["GET", "PATCH", "POST"] if own else ["GET"], calls)
                self.assertEqual(tip, self.origin_ref(f"refs/heads/{self.BRANCH}"))

                [verdict], pull, _ = self._later_run(None)
                now = self.origin_ref(f"refs/heads/{self.BRANCH}")
                if own:
                    self.assertEqual(converge.PROPOSED, verdict.state)
                    parent = git(self.origin, "rev-parse", f"{now}^").strip()
                    self.assertEqual(main, parent)
                    pull.assert_called_once()
                else:
                    self.assertEqual(converge.BLOCKED, verdict.state)
                    self.assertIn("never overwrites foreign work", verdict.detail)
                    self.assertEqual(tip, now)
                    pull.assert_not_called()

    def test_a_branch_nobody_could_read_is_left_alone(self) -> None:
        self._first_run()
        tip = self.origin_ref(f"refs/heads/{self.BRANCH}")
        lost = converge.core_ref.CoreRefError("git fetch failed")
        with mock.patch.object(converge.core_ref, "complete_history", side_effect=lost):
            [verdict], pull, _ = self._later_run(None)
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertEqual(tip, self.origin_ref(f"refs/heads/{self.BRANCH}"))
        pull.assert_not_called()

    def test_a_branch_with_a_foreign_commit_blocks_and_is_never_overwritten(
        self,
    ) -> None:
        self._first_run()
        # Someone else adds a commit on top of the engine's proposal.
        helper = pathlib.Path(tempfile.mkdtemp(prefix="l9-bindings-foreign-")) / "c"
        run(helper.parent, "git", "clone", "--quiet", str(self.origin), str(helper))
        git(helper, "switch", "--quiet", self.BRANCH)
        (helper / "NOTES.md").write_text("a person's work\n", encoding="utf-8")
        git(helper, "add", "NOTES.md")
        git(helper, "commit", "--quiet", "-m", "chore(binding): looks like ours")
        git(helper, "push", "--quiet", "origin", self.BRANCH)
        tip = self.origin_ref(f"refs/heads/{self.BRANCH}")
        verdicts, pull, merge = self._later_run(None)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn(f"origin already holds {self.BRANCH}", verdicts[0].detail)
        self.assertIn("never overwrites foreign work", verdicts[0].detail)
        self.assertEqual(self.origin_ref(f"refs/heads/{self.BRANCH}"), tip)
        pull.assert_not_called()
        merge.assert_not_called()

    def test_a_single_commit_by_someone_else_is_foreign(self) -> None:
        # The branch name alone is not ownership: one commit by a person,
        # even with the engine's subject, blocks.
        helper = pathlib.Path(tempfile.mkdtemp(prefix="l9-bindings-foreign-")) / "c"
        run(helper.parent, "git", "clone", "--quiet", str(self.origin), str(helper))
        git(helper, "switch", "--quiet", "-c", self.BRANCH)
        (helper / "NOTES.md").write_text("a person's work\n", encoding="utf-8")
        git(helper, "add", "NOTES.md")
        git(helper, "commit", "--quiet", "-m", "chore(binding): sdk -> 1.3.4")
        git(helper, "push", "--quiet", "origin", self.BRANCH)
        tip = self.origin_ref(f"refs/heads/{self.BRANCH}")
        verdicts, pull, _ = self._later_run(None)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("never overwrites foreign work", verdicts[0].detail)
        self.assertEqual(self.origin_ref(f"refs/heads/{self.BRANCH}"), tip)
        pull.assert_not_called()

    def test_an_unanswerable_proposal_lookup_blocks_rather_than_pushing(self) -> None:
        tip = self._first_run()
        verdicts, pull, _ = self._later_run(writer.ApplyError("HTTP 502"))
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("HTTP 502", verdicts[0].detail)
        self.assertEqual(self.origin_ref(f"refs/heads/{self.BRANCH}"), tip)
        pull.assert_not_called()


JUNK = """\
import pathlib, sys

# A refresh that writes part of its work and then fails.
pathlib.Path("half-written.txt").write_text("partial\\n", encoding="utf-8")
sys.exit(1)
"""


class CandidateIsolationTests(Fixture):
    """Two drifted bindings in one checkout each propose only themselves
    (CICV-M75 C2)."""

    binding = LIBRARY_BINDING
    files = {
        "uv.lock": 'version = 1\n\n[[package]]\nname = "l9-ci-sdk"\nversion = "1.3.3"\n'
        '\n[[package]]\nname = "other-sdk"\nversion = "1.3.3"\n',
        "relock.py": RELOCK,
        "junk.py": JUNK,
    }

    def setUp(self) -> None:
        super().setUp()
        self.head = remote.ChannelHead("v1", "v1.3.4", "1.3.4", "e" * 40, None)
        self.release = identity("1.3.4", "e" * 40, {})

    def _declare(self, first: dict, second: dict) -> None:
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": CONSUMER,
                    "bindings": [first, second],
                },
                sort_keys=False,
            ),
        )
        self.commit("test: two bindings")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        self.main = git(self.work, "rev-parse", "HEAD").strip()

    def _converge(self) -> list[converge.Verdict]:
        with (
            mock.patch.object(converge, "channel_head", return_value=self.head),
            mock.patch.object(converge, "fetch_identity", return_value=self.release),
            mock.patch.object(
                converge, "_pr", return_value={"number": 7, "node_id": "N"}
            ),
            mock.patch.object(
                converge, "_settle", return_value=(False, "required check(s) not green")
            ),
        ):
            return converge.converge(self.bindings, self.work, "token", dry_run=False)

    def _subjects(self, branch: str) -> list[str]:
        return git(self.work, "log", "--format=%s", f"{self.main}..{branch}").split(
            "\n"
        )[:-1]

    def test_each_branch_starts_at_the_checked_out_commit(self) -> None:
        other = {**LIBRARY_BINDING, "id": "other", "package": "other-sdk"}
        self._declare(LIBRARY_BINDING, other)
        verdicts = self._converge()
        self.assertEqual(
            [(v.binding.id, v.state) for v in verdicts],
            [("sdk", converge.PROPOSED), ("other", converge.PROPOSED)],
        )
        self.assertEqual(
            self._subjects("l9/binding/sdk/1.3.4"),
            ["chore(binding): sdk -> 1.3.4 (v1.3.4)"],
        )
        self.assertEqual(
            self._subjects("l9/binding/other/1.3.4"),
            ["chore(binding): other -> 1.3.4 (v1.3.4)"],
        )
        lock = self.show("origin/l9/binding/other/1.3.4", "uv.lock")
        self.assertIn('name = "l9-ci-sdk"\nversion = "1.3.3"', lock)
        self.assertIn('name = "other-sdk"\nversion = "1.3.4"', lock)

    def test_a_failed_refresh_leaves_nothing_for_the_next_binding(self) -> None:
        failing = {**LIBRARY_BINDING, "refresh": "python3 junk.py {package} {version}"}
        other = {**LIBRARY_BINDING, "id": "other", "package": "other-sdk"}
        self._declare(failing, other)
        verdicts = self._converge()
        self.assertEqual(
            [(v.binding.id, v.state) for v in verdicts],
            [("sdk", converge.BLOCKED), ("other", converge.PROPOSED)],
        )
        branch = "origin/l9/binding/other/1.3.4"
        self.assertEqual(
            git(self.work, "diff", "--name-only", self.main, branch).split(),
            ["uv.lock"],
        )
        self.assertIsNone(self.origin_ref("refs/heads/l9/binding/sdk/1.3.4"))

    def test_a_tree_dirty_before_the_run_blocks_and_is_left_alone(self) -> None:
        other = {**LIBRARY_BINDING, "id": "other", "package": "other-sdk"}
        self._declare(LIBRARY_BINDING, other)
        self.write("notes.txt", "a human's uncommitted work\n")
        verdicts = self._converge()
        self.assertEqual(
            [v.state for v in verdicts], [converge.BLOCKED, converge.BLOCKED]
        )
        self.assertIn("uncommitted changes", verdicts[0].detail)
        self.assertIn("notes.txt", verdicts[0].detail)
        self.assertEqual(
            (self.work / "notes.txt").read_text(encoding="utf-8"),
            "a human's uncommitted work\n",
        )
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})

    def test_an_unstaged_edit_of_a_one_letter_root_file_blocks(self) -> None:
        # Codex review on #600: `` M x`` stripped to ``M x`` once lost the
        # file name to a fixed-width slice, so the tree read as clean and
        # ``--discard-changes`` reverted the human's edit.
        other = {**LIBRARY_BINDING, "id": "other", "package": "other-sdk"}
        self._declare(LIBRARY_BINDING, other)
        self.write("x", "committed\n")
        self.commit("test: a one-letter file")
        self.main = git(self.work, "rev-parse", "HEAD").strip()
        self.write("x", "a human's unstaged edit\n")
        verdicts = self._converge()
        self.assertEqual(
            [v.state for v in verdicts], [converge.BLOCKED, converge.BLOCKED]
        )
        self.assertIn("M x", verdicts[0].detail)
        self.assertEqual(
            (self.work / "x").read_text(encoding="utf-8"), "a human's unstaged edit\n"
        )
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})


class DiscoveryTests(unittest.TestCase):
    def test_only_repositories_that_declare_a_binding_are_returned(self) -> None:
        def optional(url: str, token: str) -> tuple[int, object]:
            if "/orgs/Quantum-L9/repos" in url:
                return 200, [
                    {"full_name": "Quantum-L9/declares"},
                    {"full_name": "Quantum-L9/does-not"},
                    {"not_a_repository": True},
                ]
            if url.endswith("/repos/Quantum-L9/declares/contents/.l9/bindings.yaml"):
                return 200, {}
            return 404, {}

        with mock.patch.object(converge, "_optional", side_effect=optional):
            found = converge.discover("Quantum-L9", "token")
        self.assertEqual(found, ["Quantum-L9/declares"])

    def test_pagination_stops_on_a_short_page_and_an_empty_page(self) -> None:
        calls: list[str] = []

        def optional(url: str, token: str) -> tuple[int, object]:
            calls.append(url)
            # Read the page number off the end: ``per_page=100`` contains
            # "page=1", so a substring test would never advance past page one.
            page = url.rsplit("page=", 1)[-1]
            if page == "1":
                return 200, [
                    {"full_name": f"Quantum-L9/r{index}"} for index in range(100)
                ]
            if page == "2":
                return 200, []
            return 404, {}

        with mock.patch.object(converge, "_optional", side_effect=optional):
            found = converge.discover("Quantum-L9", "token")
        self.assertEqual(found, [])
        self.assertTrue(any("page=2" in url for url in calls))

    # CICV-M75 C3: this test asserted the opposite ("an unreachable org returns
    # nothing rather than raising"). An empty list skips every converge job, so
    # that contract turned an unread organization into a green run that
    # evaluated nothing. Unknown is never converged: it now raises.
    def test_an_unreachable_org_raises_rather_than_returning_nothing(self) -> None:
        for status, body in ((500, {}), (404, {}), (200, {"message": "x"})):
            with (
                self.subTest(status=status, body=body),
                mock.patch.object(converge, "_optional", return_value=(status, body)),
                self.assertRaisesRegex(writer.ApplyError, "discovery is incomplete"),
            ):
                converge.discover("Quantum-L9", "token")

    def test_a_later_page_that_fails_raises_rather_than_truncating(self) -> None:
        def optional(url: str, token: str) -> tuple[int, object]:
            if "/orgs/Quantum-L9/repos" in url:
                if url.rsplit("page=", 1)[-1] == "1":
                    return 200, [
                        {"full_name": f"Quantum-L9/r{index}"} for index in range(100)
                    ]
                return 404, {}
            return 200, {}

        with (
            mock.patch.object(converge, "_optional", side_effect=optional),
            self.assertRaisesRegex(writer.ApplyError, "page=2"),
        ):
            converge.discover("Quantum-L9", "token")


class CliTests(Fixture):
    binding = CONTRACT_BINDING
    files = {
        "ops/config/memory-binding.json": json.dumps(MEMORY_DOCUMENT, indent=2) + "\n"
    }

    def setUp(self) -> None:
        super().setUp()
        self.head = remote.ChannelHead("v3", "v3.0.2", "3.0.2", "d" * 40, None)
        self.release = identity("3.0.2", "d" * 40, {WHEEL: DIGEST})

    def _main(self, *arguments: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(converge, "channel_head", return_value=self.head),
            mock.patch.object(converge, "fetch_identity", return_value=self.release),
            mock.patch.object(converge, "_pr", return_value={"number": 42}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = converge.main(["--workspace", str(self.work), *arguments])
        return code, out.getvalue(), err.getvalue()

    def test_validate_parses_the_declaration_and_exits_zero(self) -> None:
        code, out, _ = self._main("validate")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), f"bindings: 1 declared for {CONSUMER}")

    def test_plan_reports_drift_and_exits_three(self) -> None:
        code, out, _ = self._main("--token", "token", "plan")
        self.assertEqual(code, 3)
        self.assertIn("memory", out)
        self.assertIn("drifted", out)
        self.assertIn("3.0.1", out)
        self.assertIn("-> 3.0.2", out)

    def test_plan_json_is_machine_readable(self) -> None:
        code, out, _ = self._main("--token", "token", "plan", "--json")
        self.assertEqual(code, 3)
        payload = json.loads(out)
        self.assertEqual(payload[0]["id"], "memory")
        self.assertEqual(payload[0]["state"], "drifted")
        self.assertEqual(payload[0]["tag"], "v3.0.2")
        self.assertEqual(payload[0]["commit"], "d" * 40)

    def test_converge_without_a_token_is_refused_before_it_writes(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            code, _, err = self._main("converge")
        self.assertEqual(code, 2)
        self.assertIn("needs a token", err)
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})

    def test_discover_without_a_token_is_refused(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            code, _, err = self._main("discover", "--org", "Quantum-L9")
        self.assertEqual(code, 2)
        self.assertIn("needs a token", err)

    def test_discover_prints_the_repositories(self) -> None:
        with mock.patch.object(converge, "discover", return_value=[CONSUMER]):
            code, out, _ = self._main(
                "--token", "token", "discover", "--org", "Quantum-L9"
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [CONSUMER])

    def test_a_failing_discovery_exits_two(self) -> None:
        with mock.patch.object(
            converge, "discover", side_effect=writer.ApplyError("GET /orgs failed")
        ):
            code, _, err = self._main(
                "--token", "token", "discover", "--org", "Quantum-L9"
            )
        self.assertEqual(code, 2)
        self.assertIn("GET /orgs failed", err)

    def test_invalid_bindings_exit_one(self) -> None:
        self.write(".l9/bindings.yaml", "schema: l9.bindings/v9\nconsumer: x\n")
        code, _, err = self._main("validate")
        self.assertEqual(code, 1)
        self.assertIn("bindings:", err)

    def test_a_consumer_that_declares_nothing_exits_zero(self) -> None:
        (self.work / ".l9/bindings.yaml").unlink()
        code, out, _ = self._main("validate")
        self.assertEqual(code, 0)
        self.assertIn("none declared", out)

    def test_a_blocked_binding_exits_two(self) -> None:
        with (
            mock.patch.object(
                converge, "channel_head", side_effect=remote.RemoteError("unreachable")
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = converge.main(
                ["--workspace", str(self.work), "--token", "t", "plan"]
            )
        self.assertEqual(code, 2)


class IsolationTests(Fixture):
    """BINDING-ISOLATE: one invalid binding fails only itself, and loudly.

    Dec 18: an engine that predates ``call`` (#664) failed Meta and
    l9-ci-debt-intelligence whole, so their ci-sdk pin (no new key) stopped
    converging too.
    """

    binding = CONTRACT_BINDING
    files = {
        "ops/config/memory-binding.json": json.dumps(MEMORY_DOCUMENT, indent=2) + "\n"
    }
    #: A library binding naming a key this engine's closed schema does not know
    #: (as ``call`` was unknown to 478fcc4).
    BAD = {**LIBRARY_BINDING, "future_key": {"job": "x"}}

    def setUp(self) -> None:
        super().setUp()
        self.write_bindings([self.BAD, CONTRACT_BINDING])
        self.head = remote.ChannelHead("v3", "v3.0.2", "3.0.2", "d" * 40, "c" * 40)
        self.release = identity("3.0.2", "d" * 40, {WHEEL: DIGEST})

    def write_bindings(self, entries: list, **top: object) -> None:
        document = {"schema": "l9.bindings/v1", "consumer": CONSUMER, **top}
        document["bindings"] = entries
        self.write(".l9/bindings.yaml", yaml.safe_dump(document, sort_keys=False))
        self.commit("chore: declare an invalid binding beside a valid one")

    def _main(self, *arguments: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(converge, "channel_head", return_value=self.head),
            mock.patch.object(converge, "fetch_identity", return_value=self.release),
            mock.patch.object(converge, "_pr", return_value={"number": 42}),
            mock.patch.object(
                converge, "_settle", return_value=(False, "required check(s) pending")
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = converge.main(["--workspace", str(self.work), *arguments])
        return code, out.getvalue(), err.getvalue()

    def test_load_rejects_the_bad_binding_and_keeps_the_good_one(self) -> None:
        bindings = model.load(self.work)
        assert bindings is not None
        self.assertEqual(["memory"], [binding.id for binding in bindings.bindings])
        (rejected,) = bindings.rejected
        self.assertEqual("sdk", rejected.id)
        self.assertEqual("bindings[sdk]", rejected.label)
        self.assertIn("names unknown key(s) ['future_key']", rejected.reason)

    def test_the_good_binding_converges_and_the_bad_one_fails_the_run(self) -> None:
        code, out, err = self._main("--token", "token", "converge")
        # The valid binding converged: its proposal branch was pushed.
        branch = "refs/heads/l9/binding/memory/3.0.2"
        self.assertIsNotNone(self.origin_ref(branch))
        self.assertRegex(out, r"(?m)^memory\s+proposed\s")
        # The invalid one is reported by name and key, never acted on, and the
        # exit is 2: binding-converge.yml passes only 0 and 3.
        self.assertRegex(
            out, r"(?m)^sdk\s+invalid\s.*names unknown key\(s\) \['future_key'\]"
        )
        self.assertIn("bindings: invalid bindings[sdk]:", err)
        self.assertEqual(2, code)
        self.assertFalse(
            any("l9/binding/sdk" in ref for ref in self.origin_refs()),
            "a rejected binding opened a proposal",
        )

    def test_json_names_the_rejected_binding_as_invalid(self) -> None:
        code, out, _ = self._main("--token", "token", "plan", "--json")
        self.assertEqual(2, code)
        states = {entry["id"]: entry["state"] for entry in json.loads(out)}
        self.assertEqual({"memory": "drifted", "sdk": "invalid"}, states)

    def test_validate_fails_on_a_rejected_binding(self) -> None:
        code, out, err = self._main("validate")
        self.assertEqual(1, code)
        self.assertIn(f"bindings: 1 declared for {CONSUMER}", out)
        self.assertIn("names unknown key(s) ['future_key']", err)

    def test_an_entry_without_a_readable_id_is_rejected_by_position(self) -> None:
        self.write_bindings(["not a mapping", CONTRACT_BINDING])
        bindings = model.load(self.work)
        assert bindings is not None
        self.assertEqual(["memory"], [binding.id for binding in bindings.bindings])
        self.assertEqual(["bindings[0]"], [r.label for r in bindings.rejected])

    def test_only_invalid_bindings_still_fail_and_never_read_as_none(self) -> None:
        self.write_bindings([self.BAD])
        code, out, _ = self._main("--token", "token", "plan")
        self.assertEqual(2, code)
        self.assertNotIn("none declared", out)
        self.assertIn("invalid", out)

    def test_file_level_errors_stay_fatal(self) -> None:
        cases = {
            "unparseable YAML": ("a: [1,\n", "not readable YAML"),
            "wrong schema": (
                yaml.safe_dump(
                    {
                        "schema": "l9.bindings/v2",
                        "consumer": CONSUMER,
                        "bindings": [CONTRACT_BINDING],
                    }
                ),
                "schema must be",
            ),
            "wrong consumer": (
                yaml.safe_dump(
                    {
                        "schema": "l9.bindings/v1",
                        "consumer": "Quantum-L9/Someone-Else",
                        "bindings": [CONTRACT_BINDING],
                    }
                ),
                "names consumer",
            ),
            "unknown top-level key": (
                yaml.safe_dump(
                    {
                        "schema": "l9.bindings/v1",
                        "consumer": CONSUMER,
                        "bindings": [CONTRACT_BINDING],
                        "extra": 1,
                    }
                ),
                "unknown key",
            ),
            # A duplicate id is fatal even when one of the two is rejected.
            "duplicate id, one rejected": (
                yaml.safe_dump(
                    {
                        "schema": "l9.bindings/v1",
                        "consumer": CONSUMER,
                        "bindings": [
                            CONTRACT_BINDING,
                            {**CONTRACT_BINDING, "evidence_typo": 1},
                        ],
                    }
                ),
                "declares binding 'memory' twice",
            ),
        }
        for name, (text, expected) in cases.items():
            with self.subTest(name):
                self.write(".l9/bindings.yaml", text)
                code, out, err = self._main(
                    "--token", "token", "--consumer", CONSUMER, "converge"
                )
                self.assertEqual(1, code, name)
                self.assertIn(expected, err, name)
                self.assertEqual("", out, name)
                self.assertEqual({"refs/heads/main"}, self.origin_refs(), name)

    def test_strict_parse_still_raises_on_one_bad_binding(self) -> None:
        document = {
            "schema": "l9.bindings/v1",
            "consumer": CONSUMER,
            "bindings": [self.BAD, CONTRACT_BINDING],
        }
        with self.assertRaisesRegex(model.BindingsInvalid, "unknown key"):
            model.parse(document)


class ModuleEntryPointTests(unittest.TestCase):
    def test_python_dash_m_runs_the_documented_cli(self) -> None:
        workspace = pathlib.Path(tempfile.mkdtemp(prefix="l9-bindings-"))
        (workspace / ".l9").mkdir()
        (workspace / ".l9/bindings.yaml").write_text(
            yaml.safe_dump(
                {
                    "schema": "l9.bindings/v1",
                    "consumer": CONSUMER,
                    "bindings": [CONTRACT_BINDING],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "tools.l9_bindings",
                "--workspace",
                str(workspace),
                "validate",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(f"1 declared for {CONSUMER}", completed.stdout)


class _Response:
    """The slice of ``http.client.HTTPResponse`` that ``remote`` reads."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class RemoteRestTests(unittest.TestCase):
    """The REST half of ``remote``, against a stubbed transport."""

    def setUp(self) -> None:
        self.head = remote.ChannelHead("v3", "v3.0.2", "3.0.2", "d" * 40, None)
        self.document = json.dumps(
            {
                "schema": "l9.release-identity/v1",
                "repository": PRODUCER,
                "tag": "v3.0.2",
                "version": "3.0.2",
                "commit": "d" * 40,
                "channel": "v3",
                "files": {WHEEL: DIGEST},
            }
        ).encode()

    def _urlopen(self, routes: dict[str, bytes], status: int = 200):
        def open_(request, timeout=None):  # noqa: ANN001 - transport signature
            for suffix, body in routes.items():
                if request.full_url.endswith(suffix):
                    return _Response(status, body)
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

        return open_

    def test_the_identity_document_is_read_from_the_release_asset(self) -> None:
        release = {
            "html_url": "https://github.com/o/r/releases/tag/v3.0.2",
            "assets": [
                {"name": "l9-release.json", "url": "https://api.test/asset/1"},
            ],
        }
        routes = {
            "/releases/tags/v3.0.2": json.dumps(release).encode(),
            "/asset/1": self.document,
        }
        with mock.patch.object(remote.urllib.request, "urlopen", self._urlopen(routes)):
            found = remote.fetch_identity(PRODUCER, self.head, "token")
        self.assertEqual(found.source, "document")
        self.assertEqual(found.files, {WHEEL: DIGEST})
        self.assertEqual(found.commit, "d" * 40)
        self.assertTrue(found.release_url.endswith("/v3.0.2"))

    def test_a_release_with_only_sums_derives_the_identity(self) -> None:
        release = {
            "html_url": "u",
            "assets": [{"name": "SHA256SUMS", "url": "https://api.test/sums"}],
        }
        sums = f"{DIGEST}  {WHEEL}\n{'1' * 64}  {WHEEL}.asc\n".encode()
        routes = {
            "/releases/tags/v3.0.2": json.dumps(release).encode(),
            "/sums": sums,
        }
        with mock.patch.object(remote.urllib.request, "urlopen", self._urlopen(routes)):
            found = remote.fetch_identity(PRODUCER, self.head, "token")
        self.assertEqual(found.source, "derived")
        self.assertEqual(found.files, {WHEEL: DIGEST, f"{WHEEL}.asc": "1" * 64})

    def test_a_missing_release_is_tag_only(self) -> None:
        with mock.patch.object(
            remote.urllib.request,
            "urlopen",
            side_effect=urllib.error.HTTPError("u", 404, "Not Found", {}, None),
        ):
            found = remote.fetch_identity(PRODUCER, self.head, "token")
        self.assertEqual(found.source, "tag-only")
        self.assertEqual(found.files, {})

    def test_a_server_error_is_a_remote_error_not_an_absence(self) -> None:
        with mock.patch.object(
            remote.urllib.request,
            "urlopen",
            side_effect=urllib.error.HTTPError("u", 500, "boom", {}, None),
        ):
            with self.assertRaises(remote.RemoteError) as caught:
                remote._release(PRODUCER, "v3.0.2", None)
        self.assertIn("500", str(caught.exception))

    def test_a_transport_failure_is_a_remote_error(self) -> None:
        with mock.patch.object(
            remote.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("no route"),
        ):
            with self.assertRaises(remote.RemoteError) as caught:
                remote._release(PRODUCER, "v3.0.2", None)
        self.assertIn("no route", str(caught.exception))

    def test_a_release_that_is_not_json_is_refused(self) -> None:
        with mock.patch.object(
            remote.urllib.request,
            "urlopen",
            self._urlopen({"/releases/tags/v3.0.2": b"<html>"}),
        ):
            with self.assertRaises(remote.RemoteError) as caught:
                remote._release(PRODUCER, "v3.0.2", None)
        self.assertIn("not JSON", str(caught.exception))

    def test_sums_that_name_no_artifact_are_refused(self) -> None:
        with self.assertRaises(remote.RemoteError):
            remote._sums(b"# empty\n", "v3.0.2")

    def test_an_asset_without_an_api_url_is_refused(self) -> None:
        release = {"assets": [{"name": "SHA256SUMS"}]}
        with self.assertRaises(remote.RemoteError) as caught:
            remote._asset(release, "SHA256SUMS", None)
        self.assertIn("no API url", str(caught.exception))

    def test_a_missing_asset_is_none(self) -> None:
        self.assertIsNone(remote._asset({"assets": []}, "SHA256SUMS", None))


class LockFormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = pathlib.Path(tempfile.mkdtemp(prefix="l9-lock-"))

    def test_a_package_lock_reads_packages_then_dependencies(self) -> None:
        path = self.directory / "package-lock.json"
        path.write_text(
            json.dumps(
                {
                    "packages": {"node_modules/@l9/sdk": {"version": "2.0.0"}},
                    "dependencies": {"@l9/sdk": {"version": "1.0.0"}},
                }
            ),
            encoding="utf-8",
        )
        self.assertEqual(
            locks.pinned(self.directory, "package-lock.json", "@l9/sdk"), "2.0.0"
        )
        path.write_text(
            json.dumps({"dependencies": {"@l9/sdk": {"version": "1.0.0"}}}),
            encoding="utf-8",
        )
        self.assertEqual(
            locks.pinned(self.directory, "package-lock.json", "@l9/sdk"), "1.0.0"
        )

    def test_a_package_absent_from_the_lock_is_none_not_an_error(self) -> None:
        (self.directory / "uv.lock").write_text(
            '[[package]]\nname = "something-else"\nversion = "1.0.0"\n',
            encoding="utf-8",
        )
        self.assertIsNone(locks.pinned(self.directory, "uv.lock", "l9-ci-sdk"))

    def test_a_missing_lock_raises_rather_than_reporting_converged(self) -> None:
        with self.assertRaises(locks.LockUnreadable):
            locks.pinned(self.directory, "uv.lock", "l9-ci-sdk")


class DocumentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = pathlib.Path(tempfile.mkdtemp(prefix="l9-document-"))

    def test_a_non_json_destination_is_refused(self) -> None:
        path = self.directory / "binding.yaml"
        path.write_text("a: 1\n", encoding="utf-8")
        with self.assertRaises(writer.ApplyError) as caught:
            writer.read_document(path)
        self.assertIn("not JSON", str(caught.exception))

    def test_a_json_document_that_is_not_an_object_is_refused(self) -> None:
        path = self.directory / "binding.json"
        path.write_text("[]", encoding="utf-8")
        with self.assertRaises(writer.ApplyError) as caught:
            writer.read_document(path)
        self.assertIn("not a JSON object", str(caught.exception))

    def test_unreadable_json_is_refused(self) -> None:
        path = self.directory / "binding.json"
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(writer.ApplyError) as caught:
            writer.read_document(path)
        self.assertIn("not readable JSON", str(caught.exception))

    def test_an_unresolved_template_token_is_refused(self) -> None:
        with self.assertRaises(writer.ApplyError) as caught:
            writer.render("tag {tag} at {unknown}", {"tag": "v1"})
        self.assertIn("unknown", str(caught.exception))


class RestWriteTests(unittest.TestCase):
    """The pull-request half of ``converge``, against a stubbed transport."""

    def test_a_post_returns_the_created_object(self) -> None:
        body = json.dumps({"number": 12, "node_id": "NODE"}).encode()
        with mock.patch.object(
            converge.urllib.request,
            "urlopen",
            lambda request, timeout=None: _Response(201, body),
        ):
            status, payload = converge._request(
                "POST", "https://api.test/pulls", "token", {"title": "t"}
            )
        self.assertEqual(status, 201)
        self.assertEqual(payload["number"], 12)

    def test_an_http_error_carries_the_response_body(self) -> None:
        with mock.patch.object(
            converge.urllib.request,
            "urlopen",
            side_effect=urllib.error.HTTPError(
                "u", 422, "Unprocessable", {}, io.BytesIO(b'{"message": "no"}')
            ),
        ):
            with self.assertRaises(writer.ApplyError) as caught:
                converge._request("POST", "https://api.test/pulls", "token", {})
        self.assertIn("422", str(caught.exception))
        self.assertIn('"no"', str(caught.exception))

    def test_a_transport_failure_is_an_apply_error(self) -> None:
        with mock.patch.object(
            converge.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("no route"),
        ):
            with self.assertRaises(writer.ApplyError) as caught:
                converge._request("GET", "https://api.test/pulls", "token")
        self.assertIn("no route", str(caught.exception))

    def test_an_existing_pull_request_is_reused(self) -> None:
        existing = {"number": 5, "node_id": "OLD"}
        with mock.patch.object(
            converge, "_request", return_value=(200, [existing])
        ) as request:
            found = converge._pr(CONSUMER, "token", "branch", "main", "title", "body")
        self.assertEqual(found, existing)
        self.assertEqual(request.call_count, 1)
        self.assertIn(
            "/pulls?state=open&head=Quantum-L9:branch", request.call_args.args[1]
        )

    def test_a_missing_pull_request_is_created_with_the_given_base(self) -> None:
        created = {"number": 6, "node_id": "NEW"}
        with mock.patch.object(
            converge, "_request", side_effect=[(200, []), (201, created)]
        ) as request:
            found = converge._pr(CONSUMER, "token", "branch", "main", "title", "body")
        self.assertEqual(found, created)
        method, url, _, payload = request.call_args.args
        self.assertEqual(
            (method, url), ("POST", f"{remote.API}/repos/{CONSUMER}/pulls")
        )
        self.assertEqual(payload["head"], "branch")
        self.assertEqual(payload["base"], "main")
        self.assertEqual(payload["title"], "title")

    def test_the_merge_is_a_squash_bound_to_the_live_head(self) -> None:
        # MC-A545: the engine's own merge, never GitHub auto-merge; the sha
        # makes GitHub refuse if the head moved after the gate read it.
        with mock.patch.object(converge, "_request", return_value=(200, {})) as request:
            converge._merge(CONSUMER, "token", 7, "a" * 40)
        method, url, _token, payload = request.call_args.args
        self.assertEqual(method, "PUT")
        self.assertTrue(url.endswith(f"/repos/{CONSUMER}/pulls/7/merge"))
        self.assertEqual(payload, {"sha": "a" * 40, "merge_method": "squash"})
        self.assertFalse(hasattr(converge, "_auto_merge"))

    def test_optional_returns_404_as_an_answer(self) -> None:
        with mock.patch.object(
            converge.urllib.request,
            "urlopen",
            side_effect=urllib.error.HTTPError("u", 404, "Not Found", {}, None),
        ):
            self.assertEqual(converge._optional("https://api.test/x", "t"), (404, {}))

    def test_optional_fails_on_anything_else(self) -> None:
        with mock.patch.object(
            converge.urllib.request,
            "urlopen",
            side_effect=urllib.error.HTTPError("u", 503, "Unavailable", {}, None),
        ):
            with self.assertRaises(writer.ApplyError):
                converge._optional("https://api.test/x", "t")


class LostConnectionTests(unittest.TestCase):
    """A connection lost after the request was sent is a failed request.

    ``urllib`` wraps only a failure to send in ``URLError``. These reach the
    caller bare, and one that nothing catches ends the whole run.
    """

    READS = (
        (writer.ApplyError, lambda: converge._request("GET", "https://api.test", "t")),
        (
            writer.ApplyError,
            lambda: converge._request("PUT", "https://api.test", "t", {}),
        ),
        (writer.ApplyError, lambda: converge._optional("https://api.test", "t")),
        (remote.RemoteError, lambda: remote._request("https://api.test", "t")),
    )
    POST = (
        dispatch.DispatchError,
        lambda: dispatch._post("https://api.test", "t", {}),
    )

    def test_no_answer_is_a_failed_request(self) -> None:
        for lost in (
            http.client.RemoteDisconnected("closed connection without response"),
            ConnectionResetError("reset by peer"),
            TimeoutError("timed out"),
            http.client.BadStatusLine("HTTP/1.1 20"),
        ):
            for error, request in (*self.READS, self.POST):
                with (
                    self.subTest(lost=lost, error=error),
                    mock.patch.object(urllib.request, "urlopen", side_effect=lost),
                    self.assertRaisesRegex(error, f"failed: {type(lost).__name__}"),
                ):
                    request()

    def test_an_answer_that_ends_early_is_a_failed_request(self) -> None:
        answer = _Response(200, b"")
        answer.read = mock.Mock(side_effect=http.client.IncompleteRead(b"{", 9))
        for error, request in self.READS:
            with (
                self.subTest(error=error),
                mock.patch.object(urllib.request, "urlopen", return_value=answer),
                self.assertRaisesRegex(error, "failed: IncompleteRead"),
            ):
                request()

    def test_an_answer_that_is_not_json_is_a_failed_request(self) -> None:
        for page in (b"<html>", b"\xff\xfe"):
            for error, request in self.READS[:3]:
                with (
                    self.subTest(page=page, error=error),
                    mock.patch.object(
                        urllib.request, "urlopen", return_value=_Response(200, page)
                    ),
                    self.assertRaisesRegex(error, "https://api.test sent no JSON: "),
                ):
                    request()

    def test_an_error_page_that_ends_early_keeps_its_status(self) -> None:
        page = mock.Mock()
        page.read.side_effect = http.client.IncompleteRead(b"<html>", 9)
        for error, request in (*self.READS, self.POST):
            answer = urllib.error.HTTPError("u", 502, "Bad Gateway", {}, page)
            with (
                self.subTest(error=error),
                mock.patch.object(urllib.request, "urlopen", side_effect=answer),
                self.assertRaisesRegex(error, "502"),
            ):
                request()
            self.assertIn("its text was lost", remote.error_text(answer))


class SchemaRefusalTests(unittest.TestCase):
    """``l9.bindings/v1`` is closed: every one of these is refused by name."""

    def _document(self, **overrides: object) -> dict:
        document = {
            "schema": "l9.bindings/v1",
            "consumer": CONSUMER,
            "bindings": [json.loads(json.dumps(CONTRACT_BINDING))],
        }
        document.update(overrides)
        return document

    def _binding(self, **overrides: object) -> dict:
        document = self._document()
        document["bindings"][0].update(overrides)
        return document

    def _binding_without(self, *keys: str, binding: dict | None = None) -> dict:
        """Omit keys entirely: ``None`` would trip the string guard first."""
        document = self._document()
        if binding is not None:
            document["bindings"] = [json.loads(json.dumps(binding))]
        for key in keys:
            document["bindings"][0].pop(key, None)
        return document

    def test_the_valid_declaration_parses_and_exposes_its_producer_url(self) -> None:
        bindings = model.parse(self._document())
        self.assertEqual(bindings.consumer, CONSUMER)
        self.assertEqual(
            bindings.by_id("memory").producer_url, f"https://github.com/{PRODUCER}.git"
        )
        with self.assertRaises(model.BindingsInvalid):
            bindings.by_id("absent")

    def test_invalid_declarations_are_refused_with_the_offending_place(self) -> None:
        cases: dict[str, tuple[dict, str]] = {
            "not a mapping": ([], "must be a mapping"),
            "unknown top key": (self._document(schema_extra=1), "unknown key"),
            "wrong schema": (self._document(schema="l9.bindings/v2"), "schema must be"),
            "consumer not owner/name": (
                self._document(consumer="cursor"),
                "owner/name",
            ),
            "no bindings": (self._document(bindings=[]), "at least one binding"),
            "binding not a mapping": (
                self._document(bindings=["x"]),
                "must be a mapping",
            ),
            "unknown binding key": (self._binding(auto_mrege=True), "unknown key"),
            "id not a slug": (self._binding(id="Memory"), "must match"),
            "producer not owner/name": (self._binding(producer="memory"), "owner/name"),
            "channel not a major": (self._binding(channel="3"), "major channel"),
            "unknown class": (
                self._binding(**{"class": "floating"}),
                "must be one of",
            ),
            "description not a string": (
                self._binding(description=7),
                "must be a string",
            ),
            "unknown policy key": (
                self._binding(policy={"auto_pr": True, "automerge": True}),
                "unknown key",
            ),
            "policy not a mapping": (self._binding(policy=[]), "must be a mapping"),
            "policy flag not a boolean": (
                self._binding(policy={"auto_pr": "yes"}),
                "true or false",
            ),
            "contract without proof": (
                self._binding(policy={"requires_proof": False}),
                "always requires its proof",
            ),
            "contract without file": (self._binding_without("file"), "requires file"),
            "contract without fields": (
                self._binding_without("fields"),
                "requires file",
            ),
            "contract naming a lock": (self._binding(lock="uv.lock"), "not a lock"),
            "library without lock": (
                self._binding_without("lock", binding=LIBRARY_BINDING),
                "requires lock",
            ),
            "library naming a file": (
                self._document(
                    bindings=[{**LIBRARY_BINDING, "file": "ops/config/x.json"}]
                ),
                "names a lock",
            ),
            "deployed without environment": (
                self._document(
                    bindings=[
                        {
                            "id": "c1",
                            "producer": PRODUCER,
                            "channel": "v3",
                            "class": "deployed",
                        }
                    ]
                ),
                "requires an environment",
            ),
            "deployed naming a lock": (
                self._document(
                    bindings=[
                        {
                            "id": "c1",
                            "producer": PRODUCER,
                            "channel": "v3",
                            "class": "deployed",
                            "environment": "c1",
                            "lock": "uv.lock",
                        }
                    ]
                ),
                "writes no file",
            ),
            "unknown field name": (
                self._binding(fields={"sha": "source.ref"}),
                "unknown field",
            ),
            "fields not a mapping": (self._binding(fields=[]), "non-empty mapping"),
            "field value not a path": (
                self._binding(fields={"version": 7}),
                "dotted path",
            ),
            "field mapping with an unknown key": (
                self._binding(fields={"version": {"path": "a", "extra": 1}}),
                "unknown key",
            ),
            "empty path list": (
                self._binding(fields={"version": []}),
                "non-empty list",
            ),
            "path that is not dotted": (
                self._binding(fields={"version": "a..b"}),
                "not a dotted path",
            ),
            "template on a field that carries no prose": (
                self._binding(
                    fields={
                        "version": {"path": "a", "template": "{version}"},
                    }
                ),
                "only revision_note",
            ),
            "template naming an unknown token": (
                self._binding(
                    fields={
                        "revision_note": {
                            "path": "a",
                            "template": "tag {tagg}",
                        }
                    }
                ),
                "unknown token",
            ),
            "template naming no token at all": (
                self._binding(
                    fields={"revision_note": {"path": "a", "template": "nothing"}}
                ),
                "names no known token",
            ),
            "digest without an artifact": (
                self._binding_without("artifact"),
                "must name which published file",
            ),
            "duplicate binding id": (
                self._document(
                    bindings=[
                        json.loads(json.dumps(CONTRACT_BINDING)),
                        json.loads(json.dumps(CONTRACT_BINDING)),
                    ]
                ),
                "twice",
            ),
        }
        for name, (document, expected) in cases.items():
            with self.subTest(name):
                with self.assertRaises(model.BindingsInvalid) as caught:
                    model.parse(document)
                self.assertIn(expected, str(caught.exception), name)

    def test_a_missing_declaration_is_absent_not_empty(self) -> None:
        directory = pathlib.Path(tempfile.mkdtemp(prefix="l9-bindings-"))
        self.assertIsNone(model.load(directory))

    def test_unreadable_yaml_is_refused(self) -> None:
        directory = pathlib.Path(tempfile.mkdtemp(prefix="l9-bindings-"))
        (directory / ".l9").mkdir()
        (directory / ".l9/bindings.yaml").write_text("a: [1,\n", encoding="utf-8")
        with self.assertRaises(model.BindingsInvalid) as caught:
            model.load(directory)
        self.assertIn("not readable YAML", str(caught.exception))

    def test_a_refresh_on_a_contract_binding_is_refused(self) -> None:
        binding = model.parse(self._document()).bindings[0]
        with self.assertRaises(writer.ApplyError) as caught:
            writer.refresh(pathlib.Path("."), binding, "3.0.2")
        self.assertIn("not a library binding", str(caught.exception))


# -- A contract binding with coupled carriers (BIND-CONVERGE) ---------------
#
# Cursor-Governance pins l9-graphiti-memory three times: the release identity in
# ``ops/config/memory-binding.json`` (the contract), the exact specifier in
# ``pyproject.toml`` and the resolved entry in ``uv.lock``. A field rewrite
# alone moved only the first, so the engine's pull request contradicted the
# lock and a person added a follow-up commit to the engine's branch. A contract
# may therefore also declare ``lock``, ``package`` and ``refresh``, all three
# or none: the refresh runs first and is read back, then the fields are
# rewritten, on one branch in one commit, and a document at the head over a
# stale lock is drift, never convergence.

COUPLED_PACKAGE = "l9-graphite-memory"

COUPLED_BINDING = {
    **CONTRACT_BINDING,
    "lock": "uv.lock",
    "package": COUPLED_PACKAGE,
    "refresh": "python3 rebind.py {package} {version}",
}

# Moves both coupled carriers the way a consumer's refresh script would: the
# exact specifier in the manifest and the resolved entry in the lock.
COUPLED_REBIND = """\
import pathlib, re, sys

package, version = sys.argv[1], sys.argv[2]
manifest = pathlib.Path("pyproject.toml")
manifest.write_text(
    re.sub(rf'"{package}==[^"]+"', f'"{package}=={version}"', manifest.read_text())
)
lock = pathlib.Path("uv.lock")
out, replace_next = [], False
for line in lock.read_text().splitlines():
    if replace_next and line.startswith("version = "):
        line, replace_next = f'version = "{version}"', False
    elif line == f'name = "{package}"':
        replace_next = True
    out.append(line)
lock.write_text("\\n".join(out) + "\\n")
"""

COUPLED_STALE = """\
import pathlib

pathlib.Path("uv.lock").write_text(
    'version = 1\\n\\n[[package]]\\nname = "l9-graphite-memory"\\nversion = "1.0.0"\\n'
)
"""


def _coupled_lock(version: str) -> str:
    return (
        f'version = 1\n\n[[package]]\nname = "{COUPLED_PACKAGE}"\n'
        f'version = "{version}"\n'
    )


def _coupled_document(**overrides: object) -> dict:
    return {
        "schema": "l9.bindings/v1",
        "consumer": CONSUMER,
        "bindings": [{**COUPLED_BINDING, **overrides}],
    }


def _coupled_without(*keys: str) -> dict:
    declared = _coupled_document()
    for key in keys:
        declared["bindings"][0].pop(key)
    return declared


class CoupledContractModelTests(unittest.TestCase):
    def test_a_contract_declaring_the_whole_triple_parses(self) -> None:
        binding = model.parse(_coupled_document()).bindings[0]
        self.assertEqual(binding.klass, "contract")
        self.assertEqual(
            (binding.lock, binding.package, binding.refresh),
            ("uv.lock", COUPLED_PACKAGE, "python3 rebind.py {package} {version}"),
        )
        self.assertFalse(binding.policy.auto_merge)
        self.assertTrue(binding.policy.requires_proof)

    def test_a_partial_triple_is_refused_and_names_what_is_missing(self) -> None:
        cases = {
            ("package", "refresh"): "['package', 'refresh']",
            ("lock", "refresh"): "['lock', 'refresh']",
            ("lock", "package"): "['lock', 'package']",
            ("refresh",): "['refresh']",
            ("package",): "['package']",
            ("lock",): "['lock']",
        }
        for keys, missing in cases.items():
            with self.subTest(omitted=keys):
                declared = _coupled_without(*keys)
                with self.assertRaises(model.BindingsInvalid) as caught:
                    model.parse(declared)
                self.assertIn(f"(missing {missing})", str(caught.exception))
                self.assertIn("not a lock", str(caught.exception))

    def test_a_contract_refresh_must_name_the_package_it_moves(self) -> None:
        declared = _coupled_document(refresh="python3 rebind.py {version}")
        with self.assertRaises(model.BindingsInvalid) as caught:
            model.parse(declared)
        self.assertIn("refresh: must name {package}", str(caught.exception))

    def test_a_coupled_contract_still_refuses_a_target(self) -> None:
        declared = _coupled_document(environment="production")
        with self.assertRaises(model.BindingsInvalid) as caught:
            model.parse(declared)
        self.assertIn("not a lock or target", str(caught.exception))

    def test_a_coupled_contract_auto_merges_only_when_declared(self) -> None:
        self.assertFalse(model.parse(_coupled_document()).bindings[0].policy.auto_merge)
        declared = model.parse(_coupled_document(policy={"auto_merge": True}))
        self.assertTrue(declared.bindings[0].policy.auto_merge)
        self.assertTrue(declared.bindings[0].policy.requires_proof)

    def test_a_coupled_contract_still_requires_its_proof(self) -> None:
        declared = _coupled_without("proof")
        with self.assertRaises(model.BindingsInvalid) as caught:
            model.parse(declared)
        self.assertIn("requires file, fields and proof", str(caught.exception))


class CoupledContractSchemaTests(unittest.TestCase):
    """``.l9/bindings.schema.json`` and the loader agree on the triple."""

    SCHEMA = ROOT / ".l9" / "bindings.schema.json"

    @classmethod
    def setUpClass(cls) -> None:
        import jsonschema

        schema = json.loads(cls.SCHEMA.read_text(encoding="utf-8"))
        validator_class = jsonschema.validators.validator_for(schema)
        validator_class.check_schema(schema)
        cls.validator = validator_class(schema)

    def errors(self, declared: object) -> list[str]:
        return sorted(error.message for error in self.validator.iter_errors(declared))

    def test_the_coupled_contract_passes_the_schema_and_the_loader(self) -> None:
        self.assertEqual(self.errors(_coupled_document()), [])
        model.parse(_coupled_document())

    def test_a_partial_triple_fails_the_schema_and_the_loader(self) -> None:
        for keys in (("package", "refresh"), ("lock",), ("refresh",)):
            with self.subTest(omitted=keys):
                declared = _coupled_without(*keys)
                self.assertNotEqual(self.errors(declared), [])
                with self.assertRaises(model.BindingsInvalid):
                    model.parse(declared)

    def test_a_deployed_binding_still_may_not_declare_a_refresh(self) -> None:
        declared = {
            "schema": "l9.bindings/v1",
            "consumer": CONSUMER,
            "bindings": [
                {
                    "id": "runtime",
                    "producer": PRODUCER,
                    "channel": "v3",
                    "class": "deployed",
                    "environment": "production",
                    "lock": "uv.lock",
                    "package": COUPLED_PACKAGE,
                    "refresh": "uv lock --upgrade-package {package}",
                }
            ],
        }
        self.assertNotEqual(self.errors(declared), [])
        with self.assertRaises(model.BindingsInvalid):
            model.parse(declared)


class CoupledContractConvergeTests(Fixture):
    binding = COUPLED_BINDING
    files = {
        "ops/config/memory-binding.json": json.dumps(MEMORY_DOCUMENT, indent=2) + "\n",
        "pyproject.toml": f'[project]\ndependencies = ["{COUPLED_PACKAGE}==3.0.1"]\n',
        "uv.lock": _coupled_lock("3.0.1"),
        "rebind.py": COUPLED_REBIND,
        "stale.py": COUPLED_STALE,
    }

    def setUp(self) -> None:
        super().setUp()
        self.head = remote.ChannelHead("v3", "v3.0.2", "3.0.2", "d" * 40, "c" * 40)
        self.release = identity("3.0.2", "d" * 40, {WHEEL: DIGEST})

    def _converge(
        self, *, dry_run: bool = False
    ) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        pull = mock.Mock(return_value={"number": 43, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        with (
            mock.patch.object(converge, "channel_head", return_value=self.head),
            mock.patch.object(converge, "fetch_identity", return_value=self.release),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=dry_run
            )
        return verdicts, pull, merge

    def _redeclare(self, **overrides: object) -> None:
        self.write(
            ".l9/bindings.yaml",
            yaml.safe_dump(_coupled_document(**overrides), sort_keys=False),
        )
        self.commit("test: redeclare the coupled binding")
        self.bindings = model.load(self.work)
        assert self.bindings is not None

    def _document_at_head(self) -> None:
        current = json.loads(json.dumps(MEMORY_DOCUMENT))
        current["expected_package_version"] = "3.0.2"
        current["release_evidence"]["package_version"] = "3.0.2"
        current["source"]["ref"] = "d" * 40
        self.write(
            "ops/config/memory-binding.json", json.dumps(current, indent=2) + "\n"
        )

    def test_a_document_at_the_head_over_a_stale_lock_is_drift(self) -> None:
        self._document_at_head()
        self.commit("test: the document reached the head, the lock did not")
        verdicts, pull, _ = self._converge(dry_run=True)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.DRIFTED])
        self.assertEqual(
            verdicts[0].detail,
            f"uv.lock pins {COUPLED_PACKAGE} 3.0.1, v3.0.2 is 3.0.2",
        )
        pull.assert_not_called()

    def test_a_stale_document_over_a_lock_at_the_head_is_drift(self) -> None:
        self.write("uv.lock", _coupled_lock("3.0.2"))
        self.commit("test: the lock reached the head, the document did not")
        verdicts, _, _ = self._converge(dry_run=True)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.DRIFTED])
        self.assertIn("expected_package_version pins 3.0.1", verdicts[0].detail)

    def test_both_carriers_at_the_head_is_converged(self) -> None:
        self._document_at_head()
        self.write("uv.lock", _coupled_lock("3.0.2"))
        self.commit("test: every carrier at the head")
        verdicts, pull, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.CONVERGED])
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})
        pull.assert_not_called()

    def test_an_absent_lock_blocks_rather_than_converging(self) -> None:
        self._document_at_head()
        git(self.work, "rm", "--quiet", "uv.lock")
        self.commit("test: the declared lock is gone")
        verdicts, _, _ = self._converge(dry_run=True)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("uv.lock is declared but absent", verdicts[0].detail)

    def test_one_pull_request_one_commit_moves_every_carrier(self) -> None:
        verdicts, pull, merge = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        self.assertEqual(verdicts[0].detail, "opened #43 for 3.0.2")

        branch = "l9/binding/memory/3.0.2"
        self.assertEqual(
            self.origin_ref(f"refs/heads/{branch}"),
            git(self.work, "rev-parse", branch).strip(),
        )
        self.assertEqual(
            git(self.work, "rev-list", "--count", f"main..{branch}").strip(), "1"
        )
        self.assertEqual(
            sorted(git(self.work, "diff", "--name-only", f"main..{branch}").split()),
            ["ops/config/memory-binding.json", "pyproject.toml", "uv.lock"],
        )
        self.assertIn(
            f'"{COUPLED_PACKAGE}==3.0.2"', self.show(branch, "pyproject.toml")
        )
        self.assertIn(
            f'name = "{COUPLED_PACKAGE}"\nversion = "3.0.2"',
            self.show(branch, "uv.lock"),
        )
        written = json.loads(self.show(branch, "ops/config/memory-binding.json"))
        self.assertEqual(written["expected_package_version"], "3.0.2")
        self.assertEqual(written["release_evidence"]["artifact_sha256"], DIGEST)
        self.assertEqual(written["source"]["ref"], "d" * 40)

        body = git(self.work, "log", "-1", "--format=%b", branch).strip()
        self.assertEqual(
            body,
            "`python3 rebind.py l9-graphite-memory 3.0.2`; "
            "rewrote ops/config/memory-binding.json",
        )
        pull.assert_called_once()
        text = pull.call_args.args[5]
        self.assertIn(f"| `lock` | `3.0.1` | `{COUPLED_PACKAGE}==3.0.2` |", text)
        self.assertIn("| `version` | `3.0.1` | `3.0.2` |", text)
        self.assertIn("auto_merge=false, requires_proof=true", text)
        merge.assert_not_called()

    def test_a_refresh_that_leaves_the_wrong_version_rewrites_no_field(self) -> None:
        self._redeclare(refresh="python3 stale.py {package} {version}")
        verdicts, pull, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("pinning 1.0.0, not 3.0.2", verdicts[0].detail)
        on_disk = json.loads(
            (self.work / "ops/config/memory-binding.json").read_text(encoding="utf-8")
        )
        self.assertEqual(on_disk, MEMORY_DOCUMENT, "a field moved before the lock")
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})
        pull.assert_not_called()

    def test_a_coupled_refresh_that_fails_blocks_and_quotes_the_command(self) -> None:
        self._redeclare(refresh="python3 missing.py {package} {version}")
        verdicts, pull, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("missing.py", verdicts[0].detail)
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})
        pull.assert_not_called()


# --- CIA-BIND-FOLLOW-DEPLOYED: a binding that follows the deployed version ---
#
# ``version_source: {kind: deployed-readiness, url, field}`` makes the target
# the version the producer's readiness endpoint reports, resolved to exactly
# that release. The live case the lane was cut for: Memory's readiness says
# 3.4.7 while v3.4.8 is already published, and the consumer must pin 3.4.7.

READYZ = "https://memory.quantumaipartners.com/readyz"
SOURCE = {"kind": "deployed-readiness", "url": READYZ, "field": "package_version"}
COMMIT_347 = "7" * 40
OBJECT_347 = "a" * 40
COMMIT_348 = "8" * 40
COMMIT_346 = "6" * 40
LS_REMOTE = (
    f"{OBJECT_347}\trefs/tags/v3.4.7\n"
    f"{COMMIT_347}\trefs/tags/v3.4.7^{{}}\n"
    f"{COMMIT_348}\trefs/tags/v3.4.8\n"
)
DEPLOYED_EVENT = {
    "event_type": "l9.deployed.v1",
    "client_payload": {
        "source_kind": "deployed",
        "repository": PRODUCER,
        "version": "3.4.7",
        "tag": "v3.4.7",
        "image_digest": "sha256:" + "e" * 64,
        "environment": "c1",
    },
}


def _ls_remote(listing: str = LS_REMOTE):
    def fake(arguments, token, cwd=None):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(arguments, 0, listing, "")

    return fake


def _readyz(body: object):
    payload = body if isinstance(body, bytes) else json.dumps(body).encode()
    return mock.patch.object(converge.readiness, "fetch", return_value=payload)


def _identity_of(_repository, head, _token=None):  # type: ignore[no-untyped-def]
    return identity(head.version, head.commit, {WHEEL: DIGEST})


class VersionSourceModelTests(unittest.TestCase):
    """The loader and ``.l9/bindings.schema.json`` agree on ``version_source``."""

    SCHEMA = ROOT / ".l9" / "bindings.schema.json"

    @classmethod
    def setUpClass(cls) -> None:
        import jsonschema

        schema = json.loads(cls.SCHEMA.read_text(encoding="utf-8"))
        validator_class = jsonschema.validators.validator_for(schema)
        validator_class.check_schema(schema)
        cls.validator = validator_class(schema)

    def errors(self, declared: object) -> list[str]:
        return sorted(error.message for error in self.validator.iter_errors(declared))

    def test_absent_is_none_and_the_declaration_is_unchanged(self) -> None:
        binding = model.parse(_coupled_document()).bindings[0]
        self.assertIsNone(binding.version_source)

    def test_library_and_contract_bindings_accept_a_deployed_readiness_source(
        self,
    ) -> None:
        library = {
            "schema": "l9.bindings/v1",
            "consumer": CONSUMER,
            "bindings": [{**LIBRARY_BINDING, "version_source": SOURCE}],
        }
        for declared in (_coupled_document(version_source=SOURCE), library):
            with self.subTest(klass=declared["bindings"][0]["class"]):
                self.assertEqual(self.errors(declared), [])
                source = model.parse(declared).bindings[0].version_source
                self.assertEqual(
                    source,
                    model.VersionSource(
                        "deployed-readiness", READYZ, "package_version"
                    ),
                )

    def test_a_deployed_binding_refuses_a_version_source(self) -> None:
        declared = {
            "schema": "l9.bindings/v1",
            "consumer": CONSUMER,
            "bindings": [
                {
                    "id": "runtime",
                    "producer": PRODUCER,
                    "channel": "v3",
                    "class": "deployed",
                    "environment": "c1",
                    "version_source": SOURCE,
                }
            ],
        }
        self.assertNotEqual(self.errors(declared), [])
        with self.assertRaisesRegex(
            model.BindingsInvalid, "deployed binding dispatches a release"
        ):
            model.parse(declared)

    def test_invalid_sources_fail_the_schema_and_the_loader(self) -> None:
        cases = {
            "plain http": {**SOURCE, "url": "http://memory.example/readyz"},
            "credentials in url": {**SOURCE, "url": "https://u:p@memory.example/r"},
            "unknown kind": {**SOURCE, "kind": "deployed"},
            "unknown key": {**SOURCE, "token": "x"},
            "missing field": {"kind": "deployed-readiness", "url": READYZ},
            "field not dotted": {**SOURCE, "field": "package version"},
            "bad environment": {**SOURCE, "environment": "C1 prod"},
        }
        for name, source in cases.items():
            with self.subTest(case=name):
                declared = _coupled_document(version_source=source)
                self.assertNotEqual(self.errors(declared), [])
                with self.assertRaises(model.BindingsInvalid):
                    model.parse(declared)


PUBLIC_ADDRESS = "93.184.215.14"


def _resolves_to(*addresses: str):
    """Stub DNS for the readiness host: ``getaddrinfo`` answers these addresses."""

    def fake(host, port, *args, **kwargs):  # type: ignore[no-untyped-def]
        family = socket.AF_INET6 if ":" in addresses[0] else socket.AF_INET
        return [
            (family, socket.SOCK_STREAM, 6, "", (address, port))
            for address in addresses
        ]

    return mock.patch.object(converge.readiness.socket, "getaddrinfo", fake)


class ReadinessTests(unittest.TestCase):
    source = model.VersionSource("deployed-readiness", READYZ, "package_version")

    def setUp(self) -> None:
        patcher = _resolves_to(PUBLIC_ADDRESS)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_field_is_read_from_the_readiness_json(self) -> None:
        body = json.dumps({"status": "ready", "package_version": "3.4.7"}).encode()
        self.assertEqual(converge.readiness.version_from(body, self.source), "3.4.7")

    def test_a_nested_field_is_read_by_its_dotted_path(self) -> None:
        source = model.VersionSource("deployed-readiness", READYZ, "build.version")
        body = json.dumps({"build": {"version": "3.4.7"}}).encode()
        self.assertEqual(converge.readiness.version_from(body, source), "3.4.7")

    def test_missing_non_string_and_non_version_fields_are_refused(self) -> None:
        for document in (
            {"status": "ready"},
            {"package_version": 347},
            {"package_version": "3.4.7-rc1"},
            {"package_version": "latest"},
        ):
            body = json.dumps(document).encode()
            with self.subTest(document=document):
                with self.assertRaises(converge.readiness.ReadinessError):
                    converge.readiness.version_from(body, self.source)

    def test_a_body_that_is_not_json_is_refused(self) -> None:
        with self.assertRaisesRegex(
            converge.readiness.ReadinessError, "not return JSON"
        ):
            converge.readiness.version_from(b"<html>", self.source)

    def test_plain_http_is_refused_before_any_request(self) -> None:
        with mock.patch.object(converge.readiness, "_opener") as opener:
            with self.assertRaisesRegex(converge.readiness.ReadinessError, "https"):
                converge.readiness.fetch("http://memory.example/readyz")
        opener.assert_not_called()

    def test_a_redirect_off_https_is_refused(self) -> None:
        handler = converge.readiness._HttpsOnlyRedirect()
        request = urllib.request.Request(READYZ)
        with self.assertRaisesRegex(converge.readiness.ReadinessError, "off HTTPS"):
            handler.redirect_request(
                request, None, 302, "Found", {}, "http://memory.example/readyz"
            )

    def test_transport_and_http_failures_are_readiness_errors(self) -> None:
        failures = (
            urllib.error.URLError("refused"),
            urllib.error.HTTPError(READYZ, 503, "unavailable", None, None),  # type: ignore[arg-type]
            TimeoutError("timed out"),
        )
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                opener = mock.Mock()
                opener.open.side_effect = failure
                with mock.patch.object(
                    converge.readiness, "_opener", return_value=opener
                ):
                    with self.assertRaises(converge.readiness.ReadinessError):
                        converge.readiness.fetch(READYZ)

    def test_an_oversized_body_is_refused_and_no_token_is_sent(self) -> None:
        response = mock.MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = b"x" * (
            converge.readiness.MAX_BYTES + 1
        )
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(converge.readiness, "_opener", return_value=opener):
            with self.assertRaisesRegex(converge.readiness.ReadinessError, "more than"):
                converge.readiness.fetch(READYZ)
        request = opener.open.call_args.args[0]
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(
            opener.open.call_args.kwargs["timeout"], converge.readiness.TIMEOUT_SECONDS
        )


def _answer(status: int, body: bytes = b'{"package_version": "3.4.7"}'):
    """An opener whose single response has this final status and body."""
    response = mock.MagicMock()
    response.__enter__.return_value.status = status
    response.__enter__.return_value.read.return_value = body
    opener = mock.Mock()
    opener.open.return_value = response
    return mock.patch.object(converge.readiness, "_opener", return_value=opener)


class ReadinessHardeningTests(unittest.TestCase):
    """CIA-BIND-READINESS-HARDEN: what the readiness read refuses and bounds."""

    source = model.VersionSource("deployed-readiness", READYZ, "package_version")

    def test_hosts_resolving_to_non_public_addresses_are_refused(self) -> None:
        cases = {
            "loopback v4": ("127.0.0.1", "loopback"),
            "private 10/8": ("10.1.2.3", "private"),
            "link-local metadata": ("169.254.169.254", "link-local"),
            "loopback v6": ("::1", "loopback"),
            "unspecified": ("0.0.0.0", "unspecified"),
            "v4-mapped loopback": ("::ffff:127.0.0.1", "loopback"),
            "CGNAT low": ("100.64.0.1", "carrier-grade NAT"),
            "CGNAT high": ("100.127.255.254", "carrier-grade NAT"),
            "NAT64 well-known": ("64:ff9b::7f00:1", "NAT64"),
            "NAT64 local-use": ("64:ff9b:1::a00:1", "NAT64"),
            "link-local v6": ("fe80::1", "link-local"),
            "unique-local fc00": ("fc00::1", "private"),
            "unique-local fd00": ("fd12:3456::1", "private"),
            "multicast v4": ("224.0.0.1", "multicast"),
            "multicast v6": ("ff02::1", "multicast"),
        }
        for name, (address, reason) in cases.items():
            with self.subTest(case=name):
                opener = mock.Mock()
                with (
                    _resolves_to(address),
                    mock.patch.object(
                        converge.readiness, "_opener", return_value=opener
                    ),
                ):
                    with self.assertRaisesRegex(
                        converge.readiness.ReadinessError, reason
                    ):
                        converge.readiness.fetch(READYZ)
                opener.open.assert_not_called()

    def test_one_non_public_answer_among_public_ones_is_refused(self) -> None:
        with _resolves_to(PUBLIC_ADDRESS, "10.0.0.7"):
            with self.assertRaisesRegex(converge.readiness.ReadinessError, "private"):
                converge.readiness.check_host(READYZ)

    def test_a_public_host_passes_the_check(self) -> None:
        with _resolves_to(PUBLIC_ADDRESS):
            converge.readiness.check_host(READYZ)

    def test_addresses_just_outside_the_translated_ranges_are_public(self) -> None:
        for address in ("100.63.255.254", "100.128.0.1", "2606:4700::1111"):
            with self.subTest(address=address):
                with _resolves_to(address):
                    converge.readiness.check_host(READYZ)

    def test_a_redirect_never_echoes_its_location(self) -> None:
        handler = converge.readiness._HttpsOnlyRedirect()
        request = urllib.request.Request(READYZ)
        cases = (
            ("http://leak-4d2e.example/readyz", PUBLIC_ADDRESS, "off HTTPS"),
            ("https://leak-4d2e.example/readyz", "10.0.0.5", "private"),
            ("https://leak-4d2e.example/readyz", "100.64.0.9", "carrier-grade"),
        )
        for target, address, reason in cases:
            with self.subTest(target=target, address=address):
                with _resolves_to(address):
                    with self.assertRaises(converge.readiness.ReadinessError) as caught:
                        handler.redirect_request(
                            request, None, 302, "Found", {}, target
                        )
                text = str(caught.exception)
                self.assertIn(reason, text)
                self.assertNotIn("leak-4d2e", text)
                self.assertNotIn(address, text)

    def test_an_unresolvable_redirect_target_is_not_echoed(self) -> None:
        handler = converge.readiness._HttpsOnlyRedirect()
        request = urllib.request.Request(READYZ)
        target = "https://leak-91aa.example/readyz"
        with mock.patch.object(
            converge.readiness.socket,
            "getaddrinfo",
            side_effect=socket.gaierror("leak-91aa: unknown"),
        ):
            with self.assertRaises(converge.readiness.ReadinessError) as caught:
                handler.redirect_request(request, None, 302, "Found", {}, target)
        self.assertIn("does not resolve", str(caught.exception))
        self.assertNotIn("leak-91aa", str(caught.exception))

    def test_a_redirect_to_a_non_public_host_is_refused(self) -> None:
        handler = converge.readiness._HttpsOnlyRedirect()
        request = urllib.request.Request(READYZ)
        target = "https://internal.example/readyz"
        with _resolves_to("10.0.0.5"):
            with self.assertRaisesRegex(converge.readiness.ReadinessError, "private"):
                handler.redirect_request(request, None, 302, "Found", {}, target)

    def test_the_connected_peer_is_checked_again(self) -> None:
        connection = converge.readiness._PublicHTTPSConnection("memory.example")
        peer = mock.Mock()
        peer.getpeername.return_value = ("127.0.0.1", 443)

        def connected() -> None:
            connection.sock = peer

        with mock.patch.object(
            http.client.HTTPSConnection, "connect", side_effect=connected
        ):
            with self.assertRaisesRegex(
                converge.readiness.ReadinessError, "connected to 127.0.0.1"
            ):
                connection.connect()
        peer.close.assert_called()

    def test_a_read_through_a_proxy_names_the_proxy_not_the_host(self) -> None:
        """Qualification 2026-12-12 (D1): a tunnelled read named the proxy as the host."""
        connection = converge.readiness._PublicHTTPSConnection("127.0.0.1", 3128)
        connection.set_tunnel("memory.example", 443)
        peer = mock.Mock()
        peer.getpeername.return_value = ("127.0.0.1", 3128)

        def connected() -> None:
            connection.sock = peer

        with mock.patch.object(
            http.client.HTTPSConnection, "connect", side_effect=connected
        ):
            with self.assertRaises(converge.readiness.ReadinessError) as caught:
                connection.connect()
        text = str(caught.exception)
        self.assertIn("memory.example was reached through an HTTPS proxy", text)
        self.assertIn("at 127.0.0.1, which is a loopback address", text)
        self.assertIn("is refused", text)
        self.assertNotIn("127.0.0.1 connected to", text)
        peer.close.assert_called()

    def test_reasons_read_as_english(self) -> None:
        """Qualification 2026-12-12 (D2): "a unspecified address"."""
        self.assertEqual(
            converge.readiness._forbidden("0.0.0.0"), "is an unspecified address"
        )
        self.assertEqual(
            converge.readiness._forbidden("127.0.0.1"), "is a loopback address"
        )

    def test_a_non_200_final_status_is_refused(self) -> None:
        for status in (201, 204, 206):
            with self.subTest(status=status):
                with _resolves_to(PUBLIC_ADDRESS), _answer(status):
                    with self.assertRaisesRegex(
                        converge.readiness.ReadinessError, f"HTTP {status}, not 200"
                    ):
                        converge.readiness.fetch(READYZ)

    def test_a_200_is_read(self) -> None:
        with _resolves_to(PUBLIC_ADDRESS), _answer(200):
            body = converge.readiness.fetch(READYZ)
        self.assertEqual(converge.readiness.version_from(body, self.source), "3.4.7")

    def test_one_deadline_bounds_the_whole_request(self) -> None:
        released = threading.Event()

        def slow(_url: str) -> bytes:
            released.wait(5)
            return b"{}"

        started = time.monotonic()
        with mock.patch.object(converge.readiness, "_fetch_once", slow):
            with self.assertRaisesRegex(
                converge.readiness.ReadinessError, "did not complete within 0.2 s"
            ):
                converge.readiness.fetch(READYZ, deadline=0.2)
        released.set()
        self.assertLess(time.monotonic() - started, 2.0)

    def test_errors_name_the_field_never_its_value_or_the_body(self) -> None:
        secret = "<script>leak-7f3a</script>"
        cases = (
            json.dumps({"package_version": secret}).encode(),
            json.dumps({"package_version": {"nested": secret}}).encode(),
            json.dumps({"package_version": 7, "note": secret}).encode(),
            f"not json {secret}".encode(),
        )
        for body in cases:
            with self.subTest(body=body[:24]):
                with self.assertRaises(converge.readiness.ReadinessError) as caught:
                    converge.readiness.version_from(body, self.source)
                self.assertNotIn("leak-7f3a", str(caught.exception))
                self.assertNotIn("7", str(caught.exception).replace(READYZ, ""))


class ReleaseAtTests(unittest.TestCase):
    def test_the_exact_release_resolves_to_its_peeled_commit(self) -> None:
        with mock.patch.object(remote, "_git", _ls_remote()):
            head = remote.release_at(PRODUCER, "v3", "3.4.7")
        self.assertEqual(
            head, remote.ChannelHead("v3", "v3.4.7", "3.4.7", COMMIT_347, OBJECT_347)
        )

    def test_a_lightweight_tag_has_no_separate_object(self) -> None:
        with mock.patch.object(remote, "_git", _ls_remote()):
            head = remote.release_at(PRODUCER, "v3", "3.4.8")
        self.assertEqual(
            head, remote.ChannelHead("v3", "v3.4.8", "3.4.8", COMMIT_348, None)
        )

    def test_an_absent_or_off_channel_version_is_none(self) -> None:
        with mock.patch.object(remote, "_git", _ls_remote()) as git_call:
            self.assertIsNone(remote.release_at(PRODUCER, "v3", "3.4.9"))
        for version in ("4.0.0", "3.4", "3.4.7.1"):
            with self.subTest(version=version):
                self.assertIsNone(remote.release_at(PRODUCER, "v3", version))
        del git_call


class FollowDeployedConvergeTests(Fixture):
    """The coupled Memory contract (JSON manifest fields + uv.lock), following
    what is deployed instead of the channel head."""

    binding = {**COUPLED_BINDING, "version_source": SOURCE}
    files = {
        "ops/config/memory-binding.json": json.dumps(MEMORY_DOCUMENT, indent=2) + "\n",
        "pyproject.toml": f'[project]\ndependencies = ["{COUPLED_PACKAGE}==3.0.1"]\n',
        "uv.lock": _coupled_lock("3.0.1"),
        "rebind.py": COUPLED_REBIND,
    }

    def _converge(
        self,
        readyz: object = None,
        *,
        dry_run: bool = False,
        listing: str = LS_REMOTE,
        event: object = None,
    ) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock, mock.Mock]:
        if readyz is None:
            readyz = {"status": "ready", "package_version": "3.4.7"}
        pull = mock.Mock(return_value={"number": 44, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        head = mock.Mock(side_effect=AssertionError("channel head consulted"))
        fetch = (
            mock.patch.object(
                converge.readiness,
                "fetch",
                side_effect=converge.readiness.ReadinessError("GET readyz failed"),
            )
            if readyz == "unreachable"
            else _readyz(readyz)
        )
        with (
            fetch,
            mock.patch.object(remote, "_git", _ls_remote(listing)),
            mock.patch.object(converge, "channel_head", head),
            mock.patch.object(converge, "fetch_identity", side_effect=_identity_of),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
        ):
            verdicts = converge.converge(
                self.bindings,
                self.work,
                "token",
                dry_run=dry_run,
                event=converge.events.parse(event) if event is not None else None,
            )
        return verdicts, pull, merge, head

    def test_the_target_is_the_deployed_version_not_the_newest_release(self) -> None:
        verdicts, pull, _, head = self._converge(dry_run=True)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.DRIFTED])
        self.assertEqual(verdicts[0].target, "3.4.7")
        self.assertEqual(verdicts[0].head.tag, "v3.4.7")
        self.assertEqual(verdicts[0].identity.commit, COMMIT_347)
        head.assert_not_called()
        pull.assert_not_called()

    def test_the_existing_coupled_path_moves_every_carrier_to_the_deployed_release(
        self,
    ) -> None:
        verdicts, pull, merge, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        self.assertEqual(verdicts[0].detail, "opened #44 for 3.4.7")
        branch = "l9/binding/memory/3.4.7"
        self.assertEqual(
            self.origin_ref(f"refs/heads/{branch}"),
            git(self.work, "rev-parse", branch).strip(),
        )
        self.assertEqual(
            sorted(git(self.work, "diff", "--name-only", f"main..{branch}").split()),
            ["ops/config/memory-binding.json", "pyproject.toml", "uv.lock"],
        )
        self.assertIn(
            f'"{COUPLED_PACKAGE}==3.4.7"', self.show(branch, "pyproject.toml")
        )
        self.assertIn('version = "3.4.7"', self.show(branch, "uv.lock"))
        written = json.loads(self.show(branch, "ops/config/memory-binding.json"))
        self.assertEqual(written["expected_package_version"], "3.4.7")
        self.assertEqual(written["release_evidence"]["package_version"], "3.4.7")
        self.assertEqual(written["source"]["ref"], COMMIT_347)
        self.assertEqual(
            written["source"]["ref_note"],
            f"Annotated tag v3.4.7 (object {OBJECT_347}) peels to {COMMIT_347}.",
        )
        self.assertEqual(written["invariant"], MEMORY_DOCUMENT["invariant"])
        pull.assert_called_once()
        self.assertEqual(pull.call_args.args[4], "chore(binding): memory -> 3.4.7")
        merge.assert_not_called()

    def test_a_consumer_already_on_the_deployed_release_is_converged(self) -> None:
        current = json.loads(json.dumps(MEMORY_DOCUMENT))
        current["expected_package_version"] = "3.4.7"
        current["release_evidence"]["package_version"] = "3.4.7"
        current["source"]["ref"] = COMMIT_347
        self.write("ops/config/memory-binding.json", json.dumps(current, indent=2))
        self.write("uv.lock", _coupled_lock("3.4.7"))
        self.commit("test: at the deployed release, behind the newest")
        verdicts, pull, _, _ = self._converge()
        self.assertEqual([verdict.state for verdict in verdicts], [converge.CONVERGED])
        pull.assert_not_called()
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})

    def test_a_rollback_on_the_deployment_is_followed_down(self) -> None:
        """Operator ruling 2026-12-11: what is deployed is what is used, down too."""
        current = json.loads(json.dumps(MEMORY_DOCUMENT))
        current["expected_package_version"] = "3.4.7"
        current["release_evidence"]["package_version"] = "3.4.7"
        current["source"]["ref"] = COMMIT_347
        self.write("ops/config/memory-binding.json", json.dumps(current, indent=2))
        self.write("uv.lock", _coupled_lock("3.4.7"))
        self.commit("test: pinned to 3.4.7 before the deployment rolled back")
        listing = LS_REMOTE + f"{COMMIT_346}\trefs/tags/v3.4.6\n"
        verdicts, pull, _, _ = self._converge(
            {"package_version": "3.4.6"}, listing=listing
        )
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        self.assertEqual((verdicts[0].current, verdicts[0].target), ("3.4.7", "3.4.6"))
        self.assertEqual(verdicts[0].identity.commit, COMMIT_346)
        self.assertEqual(pull.call_args.args[4], "chore(binding): memory -> 3.4.6")
        self.assertIn(
            'version = "3.4.6"', self.show("l9/binding/memory/3.4.6", "uv.lock")
        )

    def test_a_blocked_verdict_never_echoes_the_readiness_value(self) -> None:
        for readyz in (
            {"package_version": "<b>leak-91c2</b>"},
            {"package_version": "9.9.9"},
        ):
            with self.subTest(readyz=readyz):
                verdicts, pull, _, _ = self._converge(readyz)
                self.assertEqual(
                    [verdict.state for verdict in verdicts], [converge.BLOCKED]
                )
                detail = json.dumps(verdicts[0].as_dict())
                self.assertNotIn("leak-91c2", detail)
                self.assertNotIn("9.9.9", detail)
                self.assertIn("package_version", detail)
                pull.assert_not_called()

    def test_an_event_mismatch_does_not_echo_the_readiness_value(self) -> None:
        event = json.loads(json.dumps(DEPLOYED_EVENT))
        event["client_payload"].update(version="3.4.8", tag="v3.4.8")
        verdicts, _, _, _ = self._converge({"package_version": "3.4.7"}, event=event)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn("reports a different version", verdicts[0].detail)
        self.assertNotIn("3.4.7", verdicts[0].detail)

    def _assert_blocked(self, verdicts, pull, reason: str) -> None:  # type: ignore[no-untyped-def]
        self.assertEqual([verdict.state for verdict in verdicts], [converge.BLOCKED])
        self.assertIn(reason, verdicts[0].detail)
        pull.assert_not_called()
        self.assertEqual(self.origin_refs(), {"refs/heads/main"})

    def test_an_unreachable_readiness_endpoint_blocks_with_no_pull_request(
        self,
    ) -> None:
        verdicts, pull, _, head = self._converge("unreachable")
        self._assert_blocked(verdicts, pull, "GET readyz failed")
        head.assert_not_called()

    def test_a_missing_or_invalid_field_blocks_with_no_pull_request(self) -> None:
        for readyz, reason in (
            ({"status": "ready"}, "reports no package_version"),
            ({"package_version": "unknown"}, "not a MAJOR.MINOR.PATCH version"),
        ):
            with self.subTest(readyz=readyz):
                verdicts, pull, _, head = self._converge(readyz)
                self._assert_blocked(verdicts, pull, reason)
                head.assert_not_called()

    def test_a_deployed_version_with_no_published_release_blocks(self) -> None:
        verdicts, pull, _, head = self._converge({"package_version": "3.4.9"})
        self._assert_blocked(verdicts, pull, "holds no release for the version")
        head.assert_not_called()

    def test_an_event_matching_readiness_converges_that_binding(self) -> None:
        verdicts, pull, _, _ = self._converge(event=DEPLOYED_EVENT)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        pull.assert_called_once()

    def test_an_event_readiness_contradicts_blocks(self) -> None:
        event = json.loads(json.dumps(DEPLOYED_EVENT))
        event["client_payload"].update(version="3.4.8", tag="v3.4.8")
        verdicts, pull, _, _ = self._converge(event=event)
        self._assert_blocked(verdicts, pull, "event says 3.4.8 is deployed")

    def test_a_duplicate_event_writes_nothing_the_second_time(self) -> None:
        # Negative witness (CICV-M95 WP4): the same l9.deployed.v1 delivered
        # twice. The first converges the binding (one branch, one pull
        # request); the second, in a fresh checkout a day later, finds that
        # proposal open and writes nothing: no commit, no push, no pull
        # request. Duplicate delivery is safe by the C1 reconcile, not by any
        # event bookkeeping.
        verdicts, pull, _, _ = self._converge(event=DEPLOYED_EVENT)
        self.assertEqual([verdict.state for verdict in verdicts], [converge.PROPOSED])
        branch = "l9/binding/memory/3.4.7"
        tip = self.origin_ref(f"refs/heads/{branch}")
        refs = self.origin_refs()
        self.work = checkout(self.origin)
        self.bindings = model.load(self.work)
        later = {
            "GIT_AUTHOR_DATE": "2030-01-02T06:41:00Z",
            "GIT_COMMITTER_DATE": "2030-01-02T06:41:00Z",
        }
        lookup = mock.Mock(return_value={"number": 44})
        with (
            mock.patch.dict(os.environ, later),
            mock.patch.object(converge, "_open_pull", lookup),
        ):
            again, pull_again, merge_again, _ = self._converge(event=DEPLOYED_EVENT)
        self.assertEqual([verdict.state for verdict in again], [converge.PROPOSED])
        self.assertEqual(
            again[0].detail, f"#44 already proposes 3.4.7 on {branch}; nothing written"
        )
        self.assertEqual(self.origin_ref(f"refs/heads/{branch}"), tip)
        self.assertEqual(self.origin_refs(), refs)
        self.assertEqual(git(self.work, "status", "--porcelain"), "")
        pull_again.assert_not_called()
        merge_again.assert_not_called()
        pull.assert_called_once()

    def test_an_event_for_another_repository_selects_nothing(self) -> None:
        event = json.loads(json.dumps(DEPLOYED_EVENT))
        event["client_payload"]["repository"] = "Quantum-L9/Constellation.Gate"
        verdicts, pull, _, _ = self._converge(event=event)
        self.assertEqual(verdicts, [])
        pull.assert_not_called()


class DeployedEventTests(unittest.TestCase):
    SCHEMA = ROOT / ".l9" / "deployed-event.schema.json"

    @classmethod
    def setUpClass(cls) -> None:
        import jsonschema

        schema = json.loads(cls.SCHEMA.read_text(encoding="utf-8"))
        validator_class = jsonschema.validators.validator_for(schema)
        validator_class.check_schema(schema)
        cls.validator = validator_class(schema)

    def errors(self, document: object) -> list[str]:
        return sorted(error.message for error in self.validator.iter_errors(document))

    def _payload(self, **changes: object) -> dict:
        document = json.loads(json.dumps(DEPLOYED_EVENT))
        document["client_payload"].update(changes)
        return document

    def test_the_parser_and_the_schema_name_the_same_payload_fields(self) -> None:
        """Qualification 2026-12-12: producer and consumer agree field for field."""
        schema = json.loads(self.SCHEMA.read_text(encoding="utf-8"))
        payload = schema["properties"]["client_payload"]
        self.assertEqual(set(payload["properties"]), converge.events._PAYLOAD_KEYS)
        self.assertEqual(set(payload["required"]), converge.events._PAYLOAD_KEYS)
        self.assertIs(payload["additionalProperties"], False)
        self.assertEqual(
            {
                name: spec["type"]
                for name, spec in payload["properties"].items()
                if "type" in spec
            },
            {
                name: "string"
                for name in converge.events._PAYLOAD_KEYS
                if name != "source_kind"
            },
        )

    def test_sample_producer_payloads_agree_with_the_parser(self) -> None:
        """Every sample a sender could emit: schema and parser give one verdict."""
        samples = {
            "production deploy": self._payload(environment="production"),
            "staging deploy": self._payload(environment="staging"),
            "c1 label": self._payload(environment="c1"),
            "other producer": self._payload(repository="Quantum-L9/Constellation.Gate"),
            "major bump": self._payload(version="4.0.0", tag="v4.0.0"),
            "uppercase digest": self._payload(image_digest="sha256:" + "E" * 64),
            "prerelease version": self._payload(version="3.4.9-rc1", tag="v3.4.9-rc1"),
            "numeric version": self._payload(version=348),
            "empty environment": self._payload(environment=""),
        }
        for name, document in samples.items():
            with self.subTest(sample=name):
                schema_ok = self.errors(document) == []
                try:
                    converge.events.parse(document)
                    parser_ok = True
                except converge.events.EventInvalid:
                    parser_ok = False
                self.assertEqual(schema_ok, parser_ok)

    def test_the_contract_example_passes_the_schema_and_the_parser(self) -> None:
        self.assertEqual(self.errors(DEPLOYED_EVENT), [])
        event = converge.events.parse(DEPLOYED_EVENT)
        self.assertEqual(
            (event.repository, event.version, event.tag, event.environment),
            (PRODUCER, "3.4.7", "v3.4.7", "c1"),
        )

    def test_the_webhook_form_is_accepted(self) -> None:
        webhook = {
            "action": "l9.deployed.v1",
            "client_payload": DEPLOYED_EVENT["client_payload"],
        }
        self.assertEqual(converge.events.parse(webhook).version, "3.4.7")

    def test_invalid_events_fail_the_schema_and_the_parser(self) -> None:
        missing = json.loads(json.dumps(DEPLOYED_EVENT))
        del missing["client_payload"]["image_digest"]
        cases = {
            "wrong type": {**DEPLOYED_EVENT, "event_type": "l9.release.requested.v2"},
            "wrong source kind": self._payload(source_kind="released"),
            "bad version": self._payload(version="3.4", tag="v3.4"),
            "bad digest": self._payload(image_digest="sha256:abc"),
            "bad environment": self._payload(environment="C1"),
            "unknown key": self._payload(extra=1),
            "missing key": missing,
        }
        for name, document in cases.items():
            with self.subTest(case=name):
                self.assertNotEqual(self.errors(document), [])
                with self.assertRaises(converge.events.EventInvalid):
                    converge.events.parse(document)

    def test_a_tag_that_is_not_the_version_is_refused(self) -> None:
        mismatched = self._payload(tag="v3.4.8")
        with self.assertRaisesRegex(converge.events.EventInvalid, "tag"):
            converge.events.parse(mismatched)

    def test_the_event_is_read_from_a_bounded_stream(self) -> None:
        self.assertEqual(
            converge.events.read(io.StringIO(json.dumps(DEPLOYED_EVENT))).version,
            "3.4.7",
        )
        oversized = io.StringIO(" " * (converge.events.MAX_EVENT_BYTES + 1))
        with self.assertRaisesRegex(converge.events.EventInvalid, "larger than"):
            converge.events.read(oversized)
        garbage = io.StringIO("{not json")
        with self.assertRaisesRegex(converge.events.EventInvalid, "not JSON"):
            converge.events.read(garbage)

    def test_selection_honours_the_declared_environment(self) -> None:
        staging = converge.events.parse(self._payload(environment="c1-staging"))
        production = converge.events.parse(DEPLOYED_EVENT)
        pinned = model.parse(
            _coupled_document(version_source={**SOURCE, "environment": "c1"})
        )
        unpinned = model.parse(_coupled_document(version_source=SOURCE))
        channel = model.parse(_coupled_document())
        self.assertEqual(len(production.select(pinned)), 1)
        self.assertEqual(staging.select(pinned), ())
        self.assertEqual(len(staging.select(unpinned)), 1)
        self.assertEqual(production.select(channel), ())


class FollowDeployedCliTests(Fixture):
    binding = {**COUPLED_BINDING, "version_source": SOURCE}
    files = FollowDeployedConvergeTests.files

    def _main(self, *arguments: str, stdin: object = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        source = io.StringIO(json.dumps(stdin) if stdin is not None else "")
        with (
            _readyz({"package_version": "3.4.7"}),
            mock.patch.object(remote, "_git", _ls_remote()),
            mock.patch.object(converge, "fetch_identity", side_effect=_identity_of),
            mock.patch.object(sys, "stdin", source),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = converge.main(["--workspace", str(self.work), *arguments])
        return code, out.getvalue(), err.getvalue()

    def test_plan_with_an_event_reports_drift_to_the_deployed_version(self) -> None:
        code, out, _ = self._main("plan", "--json", "--event", stdin=DEPLOYED_EVENT)
        self.assertEqual(code, 3)
        [row] = json.loads(out)
        self.assertEqual(
            (row["state"], row["target"], row["tag"]), ("drifted", "3.4.7", "v3.4.7")
        )

    def test_the_event_flag_takes_no_path(self) -> None:
        parser = converge._parser()
        arguments = ["plan", "--event", "/etc/passwd"]
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(arguments)

    def test_an_invalid_event_exits_one(self) -> None:
        code, _, err = self._main("plan", "--event", stdin={"action": "x"})
        self.assertEqual(code, 1)
        self.assertIn("event type", err)

    def test_an_event_selecting_nothing_says_so_and_exits_zero(self) -> None:
        event = json.loads(json.dumps(DEPLOYED_EVENT))
        event["client_payload"]["repository"] = "Quantum-L9/Constellation.Gate"
        code, out, _ = self._main("plan", "--event", stdin=event)
        self.assertEqual(code, 0)
        self.assertIn("no binding of", out)


# binding-converge.yml forwards an l9.deployed.v1 event to `converge --event`
# (CICV-M75 WP4, CTO approval CICV-M95). The template caller receives the
# deployed event, but the reusable workflow had no input for it, so every event
# ran every binding of every consumer. The `event` input closes that gap with
# the engine's existing selection (tools/l9_bindings/event.py). The event is
# untrusted: it must reach the engine as standard input from a file, never
# through a `${{ }}` expression inside a `run:` script and never as an argument.
CONVERGE_WORKFLOW = ROOT / ".github" / "workflows" / "binding-converge.yml"


def _converge_workflow() -> dict[object, object]:
    document = yaml.safe_load(CONVERGE_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _converge_step() -> dict[str, object]:
    steps = _converge_workflow()["jobs"]["converge"]["steps"]  # type: ignore[index]
    (step,) = [s for s in steps if s.get("name") == "Converge"]
    return step


class WorkflowEventInputTests(unittest.TestCase):
    def test_the_event_input_is_optional_and_empty_by_default(self) -> None:
        document = _converge_workflow()
        trigger = document.get(True, document.get("on"))
        assert isinstance(trigger, dict)
        event = trigger["workflow_call"]["inputs"]["event"]
        self.assertEqual(event["type"], "string")
        self.assertFalse(event["required"])
        self.assertEqual(event["default"], "")

    def test_the_event_reaches_the_step_only_through_its_environment(self) -> None:
        step = _converge_step()
        self.assertEqual(step["env"]["EVENT"], "${{ inputs.event }}")
        # No expression in the script reads the event or any caller input.
        self.assertNotRegex(
            str(step["run"]),
            re.compile(r"\$\{\{[^}]*\b(inputs\.|github\.event)"),
        )

    def test_the_event_is_standard_input_and_only_narrows_the_run(self) -> None:
        run = str(_converge_step()["run"])
        self.assertIn('if [ -n "$EVENT" ]; then', run)
        self.assertIn(
            'printf \'%s\' "$EVENT" > "$RUNNER_TEMP/l9-deployed-event.json"', run
        )
        self.assertIn('exec 0< "$RUNNER_TEMP/l9-deployed-event.json"', run)
        self.assertIn("args+=(--event)", run)
        # The event never becomes an argument value: `--event` is a flag.
        self.assertNotRegex(run, re.compile(r"--event\s+\S*EVENT"))

    def test_discover_stays_whole_under_an_event(self) -> None:
        # The plan job lists every consumer whatever the event says; each
        # consumer's converge narrows its own bindings, so a lost or duplicate
        # event changes only when a consumer converges, not which are looked at.
        plan = _converge_workflow()["jobs"]["plan"]  # type: ignore[index]
        self.assertNotIn("inputs.event", yaml.safe_dump(plan))


if __name__ == "__main__":
    unittest.main()

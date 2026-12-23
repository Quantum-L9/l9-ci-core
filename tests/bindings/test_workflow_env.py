"""The ``workflow-env`` binding class (CI-CONVERGENCE-2026-12-13 MB-5).

A workflow-env binding moves pins written as workflow ``env:`` values: Core's
``nightly-sink.yml`` / ``nightly-full-suite.yml`` ``L9_ASSURANCE_RELEASE`` and
``L9_HARNESS_PIN`` (hand-edited in #635), l9-state's ``L9_SCE_RELEASE``. What
these tests hold:

* the declaration is closed, and ``.l9/bindings.schema.json`` agrees with the
  loader on what it accepts and refuses; auto-merge is always refused;
* the keys are found at their declared scope and written byte-exactly;
* it fails closed on a missing key, a value out of the declared form, a
  conflicting occurrence (an undeclared scope, a key twice, targets that
  disagree), and an unqualified source or current pin;
* every key of one binding moves in one commit and one pull request, a
  converged binding writes nothing, a replay against an open proposal writes
  nothing, and a target that reached main mid-run is not proposed.
"""

from __future__ import annotations

import json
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

from l9_bindings import converge, core_ref, model, readiness, remote, workflow_env  # noqa: E402

CONSUMER = "Quantum-L9/l9-ci-core"
SINK = ".github/workflows/nightly-sink.yml"
FULL = ".github/workflows/nightly-full-suite.yml"
ASSURANCE = "Quantum-L9/l9-assurance"
OLD = "1" * 39 + "a"
NEW = "2" * 39 + "b"
NEWER = "3" * 39 + "c"

BINDING = {
    "id": "assurance",
    "description": "l9-assurance checked out by the nightly shadow jobs.",
    "producer": ASSURANCE,
    "channel": "v2",
    "class": "workflow-env",
    "form": "commit",
    "env": [
        {"file": SINK, "key": "L9_ASSURANCE_RELEASE", "job": "shadow"},
        {"file": FULL, "key": "L9_ASSURANCE_RELEASE", "job": "shadow"},
    ],
}

TAG_BINDING = {
    "id": "sce",
    "producer": "Quantum-L9/l9-semantic-compiler-engine",
    "channel": "v0",
    "class": "workflow-env",
    "form": "tag",
    "env": [
        {"file": ".github/workflows/state-conformance.yml", "key": "L9_SCE_RELEASE"}
    ],
}


def workflow(value: str, *, extra: str = "", top: str = "") -> str:
    """A nightly-shaped workflow: the pin in job ``shadow``'s env."""
    return (
        "name: nightly\n"
        "on:\n  schedule:\n    - cron: '0 3 * * *'\n"
        f"{top}"
        "jobs:\n"
        "  build:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo build\n"
        "  shadow:\n"
        "    runs-on: ubuntu-latest\n"
        "    env:\n"
        f"      L9_ASSURANCE_RELEASE: {value}  # l9-assurance release\n"
        "      L9_HARNESS_PIN: 2849072d14ab772d9cdf7f02a2360d537994f6ed\n"
        f"{extra}"
        "    steps:\n"
        "      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5\n"
        "        with:\n"
        "          repository: Quantum-L9/l9-assurance\n"
        "          ref: ${{ env.L9_ASSURANCE_RELEASE }}\n"
    )


def document(binding: dict, consumer: str = CONSUMER) -> dict:
    return {"schema": "l9.bindings/v1", "consumer": consumer, "bindings": [binding]}


def parse(binding: dict) -> model.Binding:
    return model.parse(document(binding)).bindings[0]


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
        "user.name=Workflow Env Fixture",
        "-c",
        "user.email=workflow-env@l9.invalid",
        "-c",
        "commit.gpgsign=false",
        *arguments,
    )


def head(version: str, commit: str) -> remote.ChannelHead:
    return remote.ChannelHead("v2", f"v{version}", version, commit, None)


def identity(version: str, commit: str) -> remote.ReleaseIdentity:
    return remote.ReleaseIdentity(
        repository=ASSURANCE,
        channel="v2",
        tag=f"v{version}",
        version=version,
        commit=commit,
        files={},
        source="tag-only",
        release_url=None,
    )


#: The channel as ls-remote reports it: v2.1.1 at OLD, v2.2.0 at NEW.
RELEASES = {
    "v2.1.1": (2, 1, 1),
    OLD: (2, 1, 1),
    "v2.2.0": (2, 2, 0),
    NEW: (2, 2, 0),
}


class ModelTests(unittest.TestCase):
    def test_a_workflow_env_binding_parses_and_auto_merges_by_default(self) -> None:
        # MC-A545: a workflow-env proposal auto-merges unless the binding opts
        # out; the merge itself is gated in converge._merge_ready.
        binding = parse(BINDING)
        self.assertEqual(model.WORKFLOW_ENV, binding.klass)
        self.assertEqual(model.FORM_COMMIT, binding.form)
        self.assertEqual(
            (
                model.EnvTarget(SINK, "L9_ASSURANCE_RELEASE", "shadow"),
                model.EnvTarget(FULL, "L9_ASSURANCE_RELEASE", "shadow"),
            ),
            binding.env,
        )
        self.assertTrue(binding.policy.auto_pr)
        self.assertTrue(binding.policy.auto_merge)
        opted_out = parse({**BINDING, "policy": {"auto_merge": False}})
        self.assertFalse(opted_out.policy.auto_merge)
        self.assertIsNone(parse(TAG_BINDING).env[0].job)

    def test_a_core_workflow_env_binding_follows_the_qualified_revision(self) -> None:
        core = {
            **BINDING,
            "producer": model.CORE_REPOSITORY,
            "version_source": {"kind": "core-qualified"},
        }
        self.assertEqual(model.CORE_QUALIFIED, parse(core).version_source.kind)

    def test_a_readiness_source_is_accepted(self) -> None:
        followed = {
            **TAG_BINDING,
            "version_source": {
                "kind": "deployed-readiness",
                "url": "https://example.invalid/ready",
                "field": "version",
            },
        }
        self.assertEqual(model.DEPLOYED_READINESS, parse(followed).version_source.kind)

    REFUSALS: dict[str, dict] = {
        "requires_proof": {**BINDING, "policy": {"requires_proof": True}},
        "no env": {k: v for k, v in BINDING.items() if k != "env"},
        "empty env": {**BINDING, "env": []},
        "no form": {k: v for k, v in BINDING.items() if k != "form"},
        "unknown form": {**BINDING, "form": "branch"},
        "file": {**BINDING, "file": SINK},
        "fields": {**BINDING, "fields": {"version": "a", "revision": "b"}},
        "lock": {**BINDING, "lock": "uv.lock", "package": "p", "refresh": "{package}"},
        "environment": {**BINDING, "environment": "staging"},
        "proof": {**BINDING, "proof": ".github/workflows/proof.yml"},
        "not a workflow": {**BINDING, "env": [{"file": "Makefile", "key": "X"}]},
        "bad key": {**BINDING, "env": [{"file": SINK, "key": "1X"}]},
        "bad job": {**BINDING, "env": [{"file": SINK, "key": "X", "job": "a b"}]},
        "target key": {**BINDING, "env": [{"file": SINK, "key": "X", "step": 1}]},
        "twice": {**BINDING, "env": [{"file": SINK, "key": "X"}] * 2},
        "core without qualified source": {**BINDING, "producer": model.CORE_REPOSITORY},
        "qualified source off Core": {
            **BINDING,
            "version_source": {"kind": "core-qualified"},
        },
        "qualified tag": {
            **TAG_BINDING,
            "producer": model.CORE_REPOSITORY,
            "version_source": {"kind": "core-qualified"},
        },
    }

    def test_refusals(self) -> None:
        for name, binding in self.REFUSALS.items():
            with self.subTest(name), self.assertRaises(model.BindingsInvalid):
                parse(binding)

    def test_env_and_form_belong_to_workflow_env_only(self) -> None:
        library = {
            "id": "sdk",
            "producer": "Quantum-L9/l9-ci-sdk",
            "channel": "v2",
            "class": "library",
            "lock": "uv.lock",
            "package": "l9-ci-sdk",
            "refresh": "uv lock --upgrade-package {package}",
        }
        for extra in ({"form": "commit"}, {"env": [{"file": SINK, "key": "X"}]}):
            with self.subTest(extra), self.assertRaises(model.BindingsInvalid):
                parse({**library, **extra})


class SchemaTests(unittest.TestCase):
    """``.l9/bindings.schema.json`` and the loader agree on workflow-env."""

    @classmethod
    def setUpClass(cls) -> None:
        import jsonschema

        schema = json.loads(
            (ROOT / ".l9" / "bindings.schema.json").read_text(encoding="utf-8")
        )
        validator_class = jsonschema.validators.validator_for(schema)
        validator_class.check_schema(schema)
        cls.validator = validator_class(schema)

    def valid(self, binding: dict) -> bool:
        return not list(self.validator.iter_errors(document(binding)))

    def test_the_declarations_pass_both(self) -> None:
        for binding in (
            BINDING,
            TAG_BINDING,
            {
                **BINDING,
                "producer": model.CORE_REPOSITORY,
                "version_source": {"kind": "core-qualified"},
            },
        ):
            with self.subTest(binding["id"]):
                self.assertTrue(self.valid(binding))
                parse(binding)

    def test_what_the_loader_refuses_the_schema_refuses(self) -> None:
        for name, binding in ModelTests.REFUSALS.items():
            with self.subTest(name):
                self.assertFalse(self.valid(binding))
                with self.assertRaises(model.BindingsInvalid):
                    parse(binding)

    def test_env_and_form_are_refused_on_other_classes(self) -> None:
        core_ref_binding = {
            "id": "core",
            "producer": model.CORE_REPOSITORY,
            "channel": "v2",
            "class": "core-ref",
            "file": SINK,
            "version_source": {"kind": "core-qualified"},
        }
        self.assertTrue(self.valid(core_ref_binding))
        for extra in ({"form": "commit"}, {"env": [{"file": SINK, "key": "X"}]}):
            with self.subTest(extra):
                self.assertFalse(self.valid({**core_ref_binding, **extra}))
                with self.assertRaises(model.BindingsInvalid):
                    parse({**core_ref_binding, **extra})


class LocateTests(unittest.TestCase):
    """Keys are found at their scope, and nothing ambiguous is moved."""

    def setUp(self) -> None:
        self.work = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-env-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        (self.work / ".github" / "workflows").mkdir(parents=True)

    def write(self, path: str, text: str) -> None:
        with (self.work / path).open("w", encoding="utf-8", newline="") as handle:
            handle.write(text)

    def both(self, sink: str, full: str | None = None) -> None:
        self.write(SINK, sink)
        self.write(FULL, full if full is not None else sink)

    def refused(self, binding: dict, pattern: str) -> None:
        parsed = parse(binding)
        with self.assertRaisesRegex(workflow_env.WorkflowEnvError, pattern):
            workflow_env.occurrences(self.work, parsed)

    def test_cores_own_nightly_workflows_are_located(self) -> None:
        # The worked case: Core's real nightly workflows, as committed.
        for path in (SINK, FULL):
            shutil.copyfile(ROOT / path, self.work / path)
        for key in ("L9_ASSURANCE_RELEASE", "L9_HARNESS_PIN"):
            binding = {
                **BINDING,
                "env": [
                    {"file": SINK, "key": key, "job": "shadow"},
                    {"file": FULL, "key": key, "job": "shadow"},
                ],
            }
            with self.subTest(key):
                found = workflow_env.occurrences(self.work, parse(binding))
                loaded = yaml.safe_load((ROOT / SINK).read_text(encoding="utf-8"))
                self.assertEqual(
                    {loaded["jobs"]["shadow"]["env"][key]},
                    {occurrence.value for occurrence in found},
                )
                self.assertEqual(2, len(found))

    def test_a_workflow_level_key_is_located(self) -> None:
        self.write(
            TAG_BINDING["env"][0]["file"],
            "on: push\nenv:\n  L9_SCE_RELEASE: v0.22.1\njobs: {}\n",
        )
        found = workflow_env.occurrences(self.work, parse(TAG_BINDING))
        self.assertEqual(["v0.22.1"], [occurrence.value for occurrence in found])

    def test_a_missing_key_blocks(self) -> None:
        self.both(workflow(OLD).replace("L9_ASSURANCE_RELEASE", "L9_OTHER"))
        self.refused(BINDING, "is missing")

    def test_a_missing_file_blocks(self) -> None:
        self.write(SINK, workflow(OLD))
        self.refused(BINDING, "is not a workflow file")

    def test_a_symlinked_workflow_blocks(self) -> None:
        self.write(FULL, workflow(OLD))
        (self.work / "elsewhere.yml").write_text(workflow(OLD), encoding="utf-8")
        (self.work / SINK).symlink_to(self.work / "elsewhere.yml")
        self.refused(BINDING, "is not a workflow file")

    def test_a_value_out_of_form_blocks(self) -> None:
        for name, value in {
            "short sha": OLD[:12],
            "uppercase": OLD.upper(),
            "tag for a commit": "v2.2.0",
            "expression": "${{ vars.PIN }}",
            "number": "1234567",
        }.items():
            with self.subTest(name):
                self.both(workflow(value))
                self.refused(BINDING, "declared form|not a string")

    def test_a_tag_of_another_channel_blocks(self) -> None:
        self.write(
            TAG_BINDING["env"][0]["file"],
            "on: push\nenv:\n  L9_SCE_RELEASE: v1.0.0\njobs: {}\n",
        )
        self.refused(TAG_BINDING, "declared form")

    def test_an_undeclared_scope_blocks(self) -> None:
        for name, text in {
            "workflow level": workflow(
                OLD, top=f"env:\n  L9_ASSURANCE_RELEASE: {OLD}\n"
            ),
            "step level": workflow(OLD)
            + f"        env:\n          L9_ASSURANCE_RELEASE: {OLD}\n",
            "another job": workflow(OLD).replace(
                "  build:\n    runs-on: ubuntu-latest\n",
                "  build:\n    runs-on: ubuntu-latest\n    env:\n"
                f"      L9_ASSURANCE_RELEASE: {NEW}\n",
            ),
        }.items():
            with self.subTest(name):
                self.both(text)
                self.refused(BINDING, "does not declare")

    def test_a_key_twice_in_one_mapping_blocks(self) -> None:
        self.both(workflow(OLD, extra=f"      L9_ASSURANCE_RELEASE: {OLD}\n"))
        self.refused(BINDING, "set twice")

    def test_a_value_shared_through_an_anchor_blocks(self) -> None:
        # Two declared jobs sharing one anchored env mapping are one node and
        # one span: a rewrite per target would splice it twice (v0.10.00).
        path = TAG_BINDING["env"][0]["file"]
        text = (
            "on: push\njobs:\n"
            "  a:\n    env: &pins\n      L9_SCE_RELEASE: v0.9.0\n"
            "    runs-on: x\n"
            "  b:\n    env: *pins\n    runs-on: x\n"
        )
        self.write(path, text)
        shared = {
            **TAG_BINDING,
            "env": [
                {"file": path, "key": "L9_SCE_RELEASE", "job": "a"},
                {"file": path, "key": "L9_SCE_RELEASE", "job": "b"},
            ],
        }
        self.refused(shared, "anchor or alias")
        parsed = parse(shared)
        with self.assertRaises(workflow_env.WorkflowEnvError):
            workflow_env.rewrite(self.work, parsed, "v0.10.0")
        self.assertEqual(text.encode(), (self.work / path).read_bytes())

    def test_targets_that_disagree_block(self) -> None:
        self.both(workflow(OLD), workflow(NEW))
        self.refused(BINDING, "disagree")

    def test_the_rewrite_changes_only_the_value(self) -> None:
        sink = workflow(f'"{OLD}"').replace("\n", "\r\n")
        full = workflow(f"'{OLD}'")
        self.both(sink, full)
        moved = workflow_env.rewrite(self.work, parse(BINDING), NEW)
        self.assertEqual(2, moved)
        self.assertEqual(
            sink.replace(OLD, NEW).encode(), (self.work / SINK).read_bytes()
        )
        self.assertEqual(
            full.replace(OLD, NEW).encode(), (self.work / FULL).read_bytes()
        )

    def test_a_refused_rewrite_writes_no_file(self) -> None:
        self.both(workflow(OLD), workflow(OLD).replace("L9_ASSURANCE_RELEASE:", "X:"))
        before = (self.work / SINK).read_bytes()
        parsed = parse(BINDING)
        with self.assertRaises(workflow_env.WorkflowEnvError):
            workflow_env.rewrite(self.work, parsed, NEW)
        self.assertEqual(before, (self.work / SINK).read_bytes())


class EvaluateTests(unittest.TestCase):
    """Sources: channel head, deployed readiness, Core's qualified revision."""

    def setUp(self) -> None:
        self.work = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-env-eval-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        (self.work / ".github" / "workflows").mkdir(parents=True)

    def at(self, value: str) -> None:
        for path in (SINK, FULL):
            (self.work / path).write_text(workflow(value), encoding="utf-8")

    def evaluate(
        self, binding: dict, *, version: str = "2.2.0", commit: str = NEW
    ) -> converge.Verdict:
        with (
            mock.patch.object(
                converge, "channel_head", return_value=head(version, commit)
            ),
            mock.patch.object(
                converge, "fetch_identity", return_value=identity(version, commit)
            ),
            mock.patch.object(workflow_env, "releases", return_value=RELEASES),
        ):
            return converge.evaluate(parse(binding), self.work, None, consumer=CONSUMER)

    def test_a_stale_commit_drifts_to_the_release_commit(self) -> None:
        self.at(OLD)
        verdict = self.evaluate(BINDING)
        self.assertEqual(converge.DRIFTED, verdict.state)
        self.assertEqual((OLD, NEW), (verdict.current, verdict.target))

    def test_the_release_commit_is_converged(self) -> None:
        self.at(NEW)
        self.assertEqual(converge.CONVERGED, self.evaluate(BINDING).state)

    def test_a_pin_that_is_no_release_blocks(self) -> None:
        self.at("4" * 39 + "d")
        verdict = self.evaluate(BINDING)
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("names no release", verdict.detail)

    def test_a_pin_ahead_of_the_channel_head_blocks(self) -> None:
        self.at(NEWER)
        releases = {**RELEASES, NEWER: (2, 3, 0)}
        with mock.patch.object(workflow_env, "releases", return_value=releases):
            with (
                mock.patch.object(
                    converge, "channel_head", return_value=head("2.2.0", NEW)
                ),
                mock.patch.object(
                    converge, "fetch_identity", return_value=identity("2.2.0", NEW)
                ),
            ):
                verdict = converge.evaluate(parse(BINDING), self.work, None)
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("never moves a pin backward", verdict.detail)

    def test_an_empty_channel_blocks(self) -> None:
        self.at(OLD)
        with mock.patch.object(converge, "channel_head", return_value=None):
            verdict = converge.evaluate(parse(BINDING), self.work, None)
        self.assertEqual(converge.BLOCKED, verdict.state)

    def test_an_unreachable_producer_blocks(self) -> None:
        self.at(OLD)
        with mock.patch.object(
            converge, "channel_head", side_effect=remote.RemoteError("ls-remote failed")
        ):
            verdict = converge.evaluate(parse(BINDING), self.work, None)
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("ls-remote failed", verdict.detail)

    def test_a_tag_form_follows_the_deployed_release_even_backward(self) -> None:
        path = self.work / TAG_BINDING["env"][0]["file"]
        path.write_text("on: push\nenv:\n  L9_SCE_RELEASE: v0.22.1\n", encoding="utf-8")
        followed = {
            **TAG_BINDING,
            "version_source": {
                "kind": "deployed-readiness",
                "url": "https://example.invalid/ready",
                "field": "version",
            },
        }
        deployed = remote.ChannelHead("v0", "v0.22.0", "0.22.0", "a" * 40, None)
        known = {"v0.22.0": (0, 22, 0), "v0.22.1": (0, 22, 1)}
        with (
            mock.patch.object(readiness, "deployed_version", return_value="0.22.0"),
            mock.patch.object(remote, "release_at", return_value=deployed),
            mock.patch.object(
                converge,
                "fetch_identity",
                return_value=remote.ReleaseIdentity(
                    "Quantum-L9/l9-semantic-compiler-engine",
                    "v0",
                    "v0.22.0",
                    "0.22.0",
                    "a" * 40,
                    {},
                    "tag-only",
                    None,
                ),
            ),
            mock.patch.object(workflow_env, "releases", return_value=known),
            mock.patch.object(converge, "channel_head") as channel,
        ):
            verdict = converge.evaluate(parse(followed), self.work, None)
        channel.assert_not_called()
        self.assertEqual(converge.DRIFTED, verdict.state)
        self.assertEqual(("v0.22.1", "v0.22.0"), (verdict.current, verdict.target))

    def test_a_core_pin_moves_to_the_qualified_revision_only(self) -> None:
        self.at(OLD)
        core = {
            **BINDING,
            "producer": model.CORE_REPOSITORY,
            "version_source": {"kind": "core-qualified"},
        }
        answer = mock.Mock(return_value=core_ref.Qualified(NEW, NEWER))
        with (
            mock.patch.object(core_ref, "qualified_revision", answer),
            mock.patch.object(converge, "channel_head") as channel,
        ):
            verdict = converge.evaluate(parse(core), self.work, None)
        channel.assert_not_called()
        answer.assert_called_once_with(current=(OLD,))
        self.assertEqual((converge.DRIFTED, NEW), (verdict.state, verdict.target))
        with mock.patch.object(
            core_ref,
            "qualified_revision",
            side_effect=core_ref.CoreRefError("not an ancestor"),
        ):
            verdict = converge.evaluate(parse(core), self.work, None)
        self.assertEqual(converge.BLOCKED, verdict.state)

    def test_a_conflict_blocks_before_any_producer_is_read(self) -> None:
        (self.work / SINK).write_text(workflow(OLD), encoding="utf-8")
        (self.work / FULL).write_text(workflow(NEW), encoding="utf-8")
        with mock.patch.object(converge, "channel_head") as channel:
            verdict = converge.evaluate(parse(BINDING), self.work, None)
        self.assertEqual(converge.BLOCKED, verdict.state)
        channel.assert_not_called()


class ConvergeTests(unittest.TestCase):
    """End to end against a consumer with a bare ``origin``."""

    BRANCH = "l9/binding/assurance/2.2.0"

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-env-git-"))
        self.addCleanup(shutil.rmtree, self.base, True)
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
            self.base,
            "git",
            "init",
            "--quiet",
            "--initial-branch=main",
            str(self.work),
        )
        git(self.work, "remote", "add", "origin", str(self.origin))
        (self.work / ".l9").mkdir()
        (self.work / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(document(BINDING), sort_keys=False), encoding="utf-8"
        )
        (self.work / ".github" / "workflows").mkdir(parents=True)

    def start(self, value: str) -> str:
        for path in (SINK, FULL):
            (self.work / path).write_text(workflow(value), encoding="utf-8")
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", "consumer")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        return git(self.work, "rev-parse", "HEAD").strip()

    def converge(
        self, *, dry_run: bool = False, race: bool = False
    ) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        real = converge.evaluate
        self.calls: list[pathlib.Path] = []

        def evaluate(binding, workspace, token, **kwargs):  # type: ignore[no-untyped-def]
            verdict = real(binding, workspace, token, **kwargs)
            self.calls.append(pathlib.Path(workspace))
            if race and len(self.calls) == 1:
                self.land_target_on_origin_main()
            return verdict

        pull = mock.Mock(return_value={"number": 7, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        with (
            mock.patch.object(converge, "evaluate", side_effect=evaluate),
            mock.patch.object(
                converge, "channel_head", return_value=head("2.2.0", NEW)
            ),
            mock.patch.object(
                converge, "fetch_identity", return_value=identity("2.2.0", NEW)
            ),
            mock.patch.object(workflow_env, "releases", return_value=RELEASES),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
            mock.patch.object(converge, "_open_proposals", return_value=[]),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=dry_run
            )
        return verdicts, pull, merge

    def land_target_on_origin_main(self) -> None:
        other = self.base / "other"
        run(self.base, "git", "clone", "--quiet", str(self.origin), str(other))
        for path in (SINK, FULL):
            (other / path).write_text(workflow(NEW), encoding="utf-8")
        git(other, "commit", "--quiet", "-am", "merge: assurance -> 2.2.0")
        git(other, "push", "--quiet", "origin", "HEAD:refs/heads/main")

    def origin_branch(self) -> str | None:
        completed = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{self.BRANCH}"],
            cwd=self.origin,
            text=True,
            capture_output=True,
            check=False,
        )
        return completed.stdout.strip() or None

    def test_every_key_moves_in_one_commit_and_one_pull_request(self) -> None:
        start = self.start(OLD)
        verdicts, pull, merge = self.converge()
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        tip = self.origin_branch()
        assert tip is not None
        self.assertEqual(start, git(self.work, "rev-parse", f"{tip}^").strip())
        changed = sorted(git(self.work, "diff", "--name-only", start, tip).split())
        self.assertEqual(sorted([SINK, FULL]), changed)
        for path in (SINK, FULL):
            shown = git(self.work, "show", f"{tip}:{path}")
            self.assertEqual(workflow(NEW), shown)
        pull.assert_called_once()
        self.assertEqual(self.BRANCH, pull.call_args.args[2])
        body = pull.call_args.args[5]
        self.assertIn(NEW, body)
        # MC-A545: armed by default, never merged at open (checks are pending).
        self.assertIn("auto_merge=true", body)
        self.assertIn("auto-merge armed", verdicts[0].detail)
        merge.assert_not_called()

    def test_a_converged_binding_writes_nothing(self) -> None:
        self.start(NEW)
        verdicts, pull, merge = self.converge()
        self.assertEqual([converge.CONVERGED], [v.state for v in verdicts])
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()
        merge.assert_not_called()

    def test_a_replay_against_the_open_proposal_writes_nothing(self) -> None:
        self.start(OLD)
        self.converge()
        first = self.origin_branch()
        fresh = self.base / "rerun"
        run(self.base, "git", "clone", "--quiet", str(self.origin), str(fresh))
        self.work = fresh
        self.bindings = model.load(fresh)
        with mock.patch.object(converge, "_open_pull", return_value={"number": 7}):
            verdicts, pull, merge = self.converge()
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        self.assertIn("nothing written", verdicts[0].detail)
        self.assertEqual(first, self.origin_branch())
        pull.assert_not_called()
        # MC-A545: the open proposal is offered to the merge gate, which here
        # finds it not yet green; nothing is written either way.
        merge.assert_called_once()
        self.assertEqual(7, merge.call_args.args[2])

    def test_a_target_that_reached_main_mid_run_proposes_nothing(self) -> None:
        self.start(OLD)
        verdicts, pull, merge = self.converge(race=True)
        self.assertEqual([converge.CONVERGED], [v.state for v in verdicts])
        self.assertIn("nothing proposed", verdicts[0].detail)
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()
        merge.assert_not_called()
        self.assertEqual(2, len(self.calls))
        self.assertFalse(self.calls[1].exists())

    def test_dry_run_writes_nothing(self) -> None:
        self.start(OLD)
        verdicts, pull, _ = self.converge(dry_run=True)
        self.assertEqual([converge.DRIFTED], [v.state for v in verdicts])
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()

    def test_a_rewrite_that_touches_another_file_blocks(self) -> None:
        self.start(OLD)
        original = workflow_env.rewrite

        def spill(workspace: pathlib.Path, binding: model.Binding, value: str) -> int:
            (workspace / "stray.txt").write_text("stray\n", encoding="utf-8")
            return original(workspace, binding, value)

        with mock.patch.object(workflow_env, "rewrite", spill):
            verdicts, pull, _ = self.converge()
        self.assertEqual([converge.BLOCKED], [v.state for v in verdicts])
        self.assertIn("stray.txt", verdicts[0].detail)
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()


if __name__ == "__main__":
    unittest.main()

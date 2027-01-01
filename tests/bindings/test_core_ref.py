"""The ``core-ref`` binding class (CICV-A lane 2).

A core-ref binding moves every Core ``uses:`` pin in one consumer workflow to
the revision Core main qualified. What these tests hold, in the order the
engine applies it:

* the declaration is closed: Core is the producer, a ``core-qualified`` version
  source is required and accepted nowhere else, and auto-merge is refused
  (model and ``.l9/bindings.schema.json`` agree);
* only consumers, workflows and surfaces Core's release plane lists are moved;
* the qualified revision is the one full SHA every Core pin in Core main's
  ``org-ci.yml`` names, an ancestor of main; anything else blocks;
* the rewrite moves every pin in the file to that one SHA and changes no other
  byte and no other file;
* a replay against an open proposal writes nothing.

Gate is the worked case. ``tests/fixtures/core-ref`` holds Constellation.Gate's
``.github/workflows/l9-release.yml`` byte for byte at Gate main (blob
2346120f) and at Gate #133's head ae010ccc (blob 49fb556d). The engine run
against the first must produce exactly the second, and against the second must
be a no-op.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import converge, core_ref, defaults, model  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "core-ref"
GATE_BEFORE = FIXTURES / "gate-l9-release.before.yml"
GATE_PR133 = FIXTURES / "gate-l9-release.pr133.yml"
GATE = "Quantum-L9/Constellation.Gate"
WORKFLOW = ".github/workflows/l9-release.yml"
# The revision every Core pin in Core main org-ci.yml names (lines 1480, 2282,
# 2450, 2455, 2614 at Core main 26eefb36), and the one Gate #133 moved to.
QUALIFIED = "56575065666b833890b1a0930e910fd9cc36ab20"
OLD = "89c9bc4e5ceafab932c92a2fdca2d3739fccf95f"
MAIN = "26eefb366afb5391f254a967f65c99c68ade215f"

TEMPLATE = "Quantum-L9/l9-repo-template"
CALLER = (TEMPLATE, ".github/workflows/binding-schedule.yml")

BINDING = {
    "id": "core",
    "description": "Core release surfaces pinned in the release workflow.",
    "producer": model.CORE_REPOSITORY,
    "channel": "v2",
    "class": "core-ref",
    "file": WORKFLOW,
    "version_source": {"kind": "core-qualified"},
}


def document(binding: dict, consumer: str = GATE) -> dict:
    return {"schema": "l9.bindings/v1", "consumer": consumer, "bindings": [binding]}


def parse(binding: dict, consumer: str = GATE) -> model.Bindings:
    return model.parse(document(binding, consumer))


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
        "user.name=Core Ref Fixture",
        "-c",
        "user.email=core-ref@l9.invalid",
        "-c",
        "commit.gpgsign=false",
        *arguments,
    )


class ModelTests(unittest.TestCase):
    def test_a_core_ref_binding_parses_and_auto_merges_by_default(self) -> None:
        # MC-A545: default on, gated in converge._merge_ready; opt-out honoured.
        binding = parse(BINDING).bindings[0]
        self.assertEqual(model.CORE_REF, binding.klass)
        self.assertEqual(model.CORE_QUALIFIED, binding.version_source.kind)
        self.assertTrue(binding.policy.auto_pr)
        self.assertTrue(binding.policy.auto_merge)
        opted_out = parse({**BINDING, "policy": {"auto_merge": False}}).bindings[0]
        self.assertFalse(opted_out.policy.auto_merge)

    def test_refusals(self) -> None:
        cases = {
            "producer": {**BINDING, "producer": "Quantum-L9/l9-ci-sdk"},
            "no source": {k: v for k, v in BINDING.items() if k != "version_source"},
            "readiness source": {
                **BINDING,
                "version_source": {
                    "kind": "deployed-readiness",
                    "url": "https://example.invalid/ready",
                    "field": "version",
                },
            },
            "source key": {
                **BINDING,
                "version_source": {"kind": "core-qualified", "url": "https://x"},
            },
            "no file": {k: v for k, v in BINDING.items() if k != "file"},
            "fields": {**BINDING, "fields": {"version": "a", "revision": "b"}},
            "lock": {**BINDING, "lock": "uv.lock"},
            "environment": {**BINDING, "environment": "staging"},
        }
        for name, binding in cases.items():
            with self.subTest(name), self.assertRaises(model.BindingsInvalid):
                parse(binding)

    def test_core_qualified_is_the_source_of_a_core_ref_binding_only(self) -> None:
        library = {
            "id": "sdk",
            "producer": "Quantum-L9/l9-ci-sdk",
            "channel": "v2",
            "class": "library",
            "lock": "uv.lock",
            "package": "l9-ci-sdk",
            "refresh": "uv lock --upgrade-package {package}",
            "version_source": {"kind": "core-qualified"},
        }
        with self.assertRaisesRegex(model.BindingsInvalid, "core-ref binding only"):
            parse(library)


class SchemaTests(unittest.TestCase):
    """``.l9/bindings.schema.json`` and the loader agree on core-ref."""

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

    def test_the_gate_declaration_passes_both(self) -> None:
        self.assertTrue(self.valid(BINDING))
        parse(BINDING)

    def test_what_the_loader_refuses_the_schema_refuses(self) -> None:
        for name, binding in {
            "producer": {**BINDING, "producer": "Quantum-L9/l9-ci-sdk"},
            "no source": {k: v for k, v in BINDING.items() if k != "version_source"},
            "source key": {
                **BINDING,
                "version_source": {"kind": "core-qualified", "url": "https://x"},
            },
            "no file": {k: v for k, v in BINDING.items() if k != "file"},
            "lock": {
                **BINDING,
                "lock": "uv.lock",
                "package": "p",
                "refresh": "{package}",
            },
        }.items():
            with self.subTest(name):
                self.assertFalse(self.valid(binding))
                with self.assertRaises(model.BindingsInvalid):
                    parse(binding)

    def test_a_readiness_source_still_needs_url_and_field(self) -> None:
        contract = {
            "id": "memory",
            "producer": "Quantum-L9/l9-graphiti-memory",
            "channel": "v3",
            "class": "contract",
            "file": "ops/config/memory-binding.json",
            "fields": {"version": "a", "revision": "b"},
            "proof": ".github/workflows/proof.yml",
            "version_source": {"kind": "deployed-readiness"},
        }
        self.assertFalse(self.valid(contract))
        with self.assertRaises(model.BindingsInvalid):
            parse(contract)


class NarrowingTests(unittest.TestCase):
    """Only what Core's release plane lists may move (D5)."""

    def binding(self, **overrides: object) -> model.Binding:
        return parse({**BINDING, **overrides}).bindings[0]

    def test_gate_may_move_its_two_release_surfaces(self) -> None:
        self.assertEqual(
            (
                ".github/workflows/analyze-semgrep.yml",
                ".github/actions/container-release",
            ),
            core_ref.narrowing(GATE, self.binding()),
        )

    def test_an_unlisted_consumer_is_refused(self) -> None:
        # Its standard release workflow is admitted without an entry
        # (tests/bindings/test_standard_release.py); nothing else of it is.
        binding = self.binding(file=".github/workflows/l9-analysis.yml")
        with self.assertRaisesRegex(core_ref.CoreRefError, "not a listed consumer"):
            core_ref.narrowing(UNLISTED, binding)

    def test_an_excepted_consumer_is_refused_even_its_release_workflow(self) -> None:
        with self.assertRaisesRegex(core_ref.CoreRefError, "not a listed consumer"):
            core_ref.narrowing(UNADMITTED, self.binding())

    def test_another_workflow_of_a_listed_consumer_is_refused(self) -> None:
        binding = self.binding(file=".github/workflows/ci.yml")
        with self.assertRaisesRegex(core_ref.CoreRefError, "only in"):
            core_ref.narrowing(GATE, binding)

    def test_another_channel_is_refused(self) -> None:
        binding = self.binding(channel="v3")
        with self.assertRaisesRegex(core_ref.CoreRefError, "integration channel"):
            core_ref.narrowing(GATE, binding)

    def test_an_unreadable_release_plane_fails_closed(self) -> None:
        missing = pathlib.Path(tempfile.mkdtemp()) / "absent.yaml"
        binding = self.binding()
        with self.assertRaises(core_ref.CoreRefError):
            core_ref.narrowing(GATE, binding, missing)

    def test_core_revision_selection_stays_forbidden_to_consumers(self) -> None:
        plane = yaml.safe_load(
            (ROOT / ".l9" / "release-plane.yaml").read_text(encoding="utf-8")
        )
        consumer = plane["production"]["consumer"]
        self.assertIs(False, consumer["core_revision_selection_allowed"])


class PinRewriteTests(unittest.TestCase):
    """The rewrite is Gate #133, exactly."""

    def setUp(self) -> None:
        self.work = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-ref-"))
        (self.work / ".github" / "workflows").mkdir(parents=True)
        self.path = self.work / WORKFLOW
        self.binding = parse(BINDING).bindings[0]
        self.surfaces = core_ref.narrowing(GATE, self.binding)

    def place(self, text: str) -> None:
        self.path.write_bytes(text.encode("utf-8"))

    def test_workflow_and_action_references_are_both_pins(self) -> None:
        found = core_ref.PINS.edges(GATE_BEFORE.read_text(encoding="utf-8"))
        self.assertEqual(
            [
                (64, ".github/workflows/analyze-semgrep.yml", OLD),
                (95, ".github/actions/container-release", OLD),
            ],
            found,
        )

    def test_the_gate_rewrite_is_gate_133_byte_for_byte(self) -> None:
        self.path.write_bytes(GATE_BEFORE.read_bytes())
        self.assertEqual(2, core_ref.rewrite(self.work, self.binding, QUALIFIED))
        self.assertEqual(GATE_PR133.read_bytes(), self.path.read_bytes())

    def test_gate_133_is_already_converged(self) -> None:
        self.path.write_bytes(GATE_PR133.read_bytes())
        self.assertEqual(0, core_ref.rewrite(self.work, self.binding, QUALIFIED))
        self.assertEqual(GATE_PR133.read_bytes(), self.path.read_bytes())

    def test_a_pin_to_a_surface_not_listed_is_refused(self) -> None:
        self.place(
            "jobs:\n  a:\n    uses: Quantum-L9/l9-ci-core/.github/workflows/"
            f"org-ci.yml@{OLD}\n"
        )
        with self.assertRaisesRegex(core_ref.CoreRefError, "not a permitted surface"):
            core_ref.edges(self.work, self.binding, self.surfaces)

    def test_a_floating_pin_is_refused(self) -> None:
        self.place(
            "jobs:\n  a:\n    uses: Quantum-L9/l9-ci-core/.github/workflows/"
            "analyze-semgrep.yml@main\n"
        )
        with self.assertRaisesRegex(core_ref.CoreRefError, "floating"):
            core_ref.edges(self.work, self.binding, self.surfaces)

    def test_a_workflow_without_core_pins_is_refused(self) -> None:
        self.place("jobs: {}\n")
        with self.assertRaisesRegex(core_ref.CoreRefError, "no Core pin"):
            core_ref.edges(self.work, self.binding, self.surfaces)

    def test_crlf_line_endings_survive(self) -> None:
        text = GATE_BEFORE.read_text(encoding="utf-8").replace("\n", "\r\n")
        self.place(text)
        core_ref.rewrite(self.work, self.binding, QUALIFIED)
        self.assertEqual(
            text.replace(OLD, QUALIFIED).encode("utf-8"), self.path.read_bytes()
        )


class QualifiedRevisionTests(unittest.TestCase):
    """The qualified revision, read from a local stand-in for Core main."""

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-main-"))
        self.core = self.base / "core"
        self.uri = self.core.as_uri()
        run(
            self.base, "git", "init", "--quiet", "--initial-branch=main", str(self.core)
        )
        (self.core / "README").write_text("core\n", encoding="utf-8")
        self.first = self.commit("first")

    def commit(self, message: str) -> str:
        git(self.core, "add", "--all")
        git(self.core, "commit", "--quiet", "-m", message)
        return git(self.core, "rev-parse", "HEAD").strip()

    def org_ci(self, *references: str) -> None:
        lines = ["jobs:", "  a:", "    steps:"]
        lines += [
            f"      - uses: Quantum-L9/l9-ci-core/.github/actions/step-{n}@{ref}"
            for n, ref in enumerate(references)
        ]
        path = self.core / ".github" / "workflows" / "org-ci.yml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def qualify(self) -> core_ref.Qualified:
        return core_ref.qualified_revision(self.uri)

    def test_one_coherent_ancestor_revision_is_qualified(self) -> None:
        self.org_ci(self.first, self.first, self.first)
        main = self.commit("pin")
        self.assertEqual(core_ref.Qualified(self.first, main), self.qualify())

    def test_pins_that_disagree_qualify_nothing(self) -> None:
        self.org_ci(self.first, "b" * 40)
        self.commit("pin")
        with self.assertRaisesRegex(core_ref.CoreRefError, "2 revisions"):
            self.qualify()

    def test_a_floating_pin_qualifies_nothing(self) -> None:
        self.org_ci(self.first, "main")
        self.commit("pin")
        with self.assertRaisesRegex(core_ref.CoreRefError, "floating"):
            self.qualify()

    def test_a_consumer_pin_behind_the_qualified_revision_moves_forward(self) -> None:
        self.org_ci(self.first, self.first)
        main = self.commit("pin")
        qualified = core_ref.qualified_revision(self.uri, current=(self.first,))
        self.assertEqual(core_ref.Qualified(self.first, main), qualified)
        (self.core / "LATER").write_text("later\n", encoding="utf-8")
        ahead = self.commit("later")
        self.org_ci(ahead, ahead)
        self.commit("advance")
        self.assertEqual(
            ahead,
            core_ref.qualified_revision(self.uri, current=(self.first,)).revision,
        )

    def test_a_consumer_pin_ahead_of_the_qualified_revision_blocks(self) -> None:
        # Codex review on #625: the template pinned binding-converge.yml at
        # d9f453bc while Core qualified 56575065, which predates the `event`
        # input the template passes. Moving the pin there would go backward.
        self.org_ci(self.first, self.first)
        self.commit("pin")
        (self.core / "LATER").write_text("later\n", encoding="utf-8")
        ahead = self.commit("a commit past the qualified revision")
        with self.assertRaisesRegex(core_ref.CoreRefError, "go backward"):
            core_ref.qualified_revision(self.uri, current=(ahead,))

    def test_an_unknown_consumer_pin_blocks(self) -> None:
        self.org_ci(self.first, self.first)
        self.commit("pin")
        with self.assertRaisesRegex(core_ref.CoreRefError, "go backward"):
            core_ref.qualified_revision(self.uri, current=("e" * 40,))

    def enroll(self, *workflows: str) -> None:
        """Core's release plane at the next commit lists these template callers."""
        path = self.core / ".l9" / "release-plane.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump(
                {
                    "consumer_release_engine": {
                        "engine_callers": [
                            {
                                "repository": TEMPLATE,
                                "workflow": workflow,
                                "permitted_surfaces": [
                                    ".github/workflows/binding-converge.yml"
                                ],
                            }
                            for workflow in workflows
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

    def test_an_engine_caller_moves_to_a_revision_that_enrolls_it(self) -> None:
        self.enroll(CALLER[1])
        enrolled = self.commit("enroll the caller")
        self.org_ci(enrolled, enrolled)
        main = self.commit("pin")
        self.assertEqual(
            core_ref.Qualified(enrolled, main),
            core_ref.qualified_revision(self.uri, current=(self.first,), caller=CALLER),
        )

    def test_a_revision_that_predates_the_enrollment_is_refused(self) -> None:
        # MC-A321 downgrade trap: Core qualified 2a461f9a while the change
        # enrolling the template's callers (#625) landed after it.
        self.org_ci(self.first, self.first)
        self.commit("pin the pre-enrollment revision")
        self.enroll(CALLER[1])
        self.commit("enroll the caller after the qualified revision")
        with self.assertRaisesRegex(
            core_ref.CoreRefError, "engine-caller capability missing.*absent"
        ):
            core_ref.qualified_revision(self.uri, current=(self.first,), caller=CALLER)

    def test_a_revision_that_enrolls_only_another_caller_is_refused(self) -> None:
        self.enroll(".github/workflows/release-schedule.yml")
        enrolled = self.commit("enroll another caller")
        self.org_ci(enrolled, enrolled)
        self.commit("pin")
        with self.assertRaisesRegex(
            core_ref.CoreRefError, "engine-caller capability missing"
        ):
            core_ref.qualified_revision(self.uri, current=(self.first,), caller=CALLER)

    def test_an_engine_caller_never_moves_to_a_non_descendant(self) -> None:
        self.enroll(CALLER[1])
        enrolled = self.commit("enroll the caller")
        self.org_ci(enrolled, enrolled)
        self.commit("pin")
        (self.core / "LATER").write_text("later\n", encoding="utf-8")
        ahead = self.commit("the caller already sits past the qualified revision")
        with self.assertRaisesRegex(core_ref.CoreRefError, "go backward"):
            core_ref.qualified_revision(self.uri, current=(ahead,), caller=CALLER)

    def test_a_consumer_needs_no_enrollment(self) -> None:
        # The integration channel's consumers (Gate, ...) carry no caller.
        self.org_ci(self.first, self.first)
        main = self.commit("pin")
        self.assertEqual(
            core_ref.Qualified(self.first, main),
            core_ref.qualified_revision(self.uri, current=(self.first,)),
        )

    def test_a_revision_off_main_qualifies_nothing(self) -> None:
        git(self.core, "switch", "--quiet", "-c", "side")
        (self.core / "SIDE").write_text("side\n", encoding="utf-8")
        side = self.commit("side")
        git(self.core, "switch", "--quiet", "main")
        self.org_ci(side, side)
        self.commit("pin a side commit")
        with self.assertRaises(core_ref.CoreRefError):
            self.qualify()

    def test_a_missing_workflow_qualifies_nothing(self) -> None:
        with self.assertRaisesRegex(core_ref.CoreRefError, "git show"):
            self.qualify()

    def test_a_workflow_without_pins_qualifies_nothing(self) -> None:
        self.org_ci()
        self.commit("no pins")
        with self.assertRaisesRegex(core_ref.CoreRefError, "carries no Core pin"):
            self.qualify()

    def test_an_unreachable_core_qualifies_nothing(self) -> None:
        absent = (self.base / "absent").as_uri()
        with self.assertRaisesRegex(core_ref.CoreRefError, "git clone"):
            core_ref.qualified_revision(absent)


class ConvergeTests(unittest.TestCase):
    """End to end against a Gate stand-in with a bare ``origin``."""

    BRANCH = f"l9/binding/core/{QUALIFIED}"

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-ref-gate-"))
        self.origin = self.base / "origin.git"
        self.work = self.base / "gate"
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
        (self.work / ".l9").mkdir()
        (self.work / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(document(BINDING), sort_keys=False), encoding="utf-8"
        )
        (self.work / ".github" / "workflows").mkdir(parents=True)

    def start(self, workflow: pathlib.Path) -> str:
        (self.work / WORKFLOW).write_bytes(workflow.read_bytes())
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", "gate")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        return git(self.work, "rev-parse", "HEAD").strip()

    def converge(
        self, *, qualified: object = None, dry_run: bool = False
    ) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        answer = (
            mock.Mock(side_effect=qualified)
            if isinstance(qualified, Exception)
            else mock.Mock(return_value=core_ref.Qualified(QUALIFIED, MAIN))
        )
        pull = mock.Mock(return_value={"number": 133, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        with (
            mock.patch.object(core_ref, "qualified_revision", answer),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
            mock.patch.object(converge, "_open_proposals", return_value=[]),
            mock.patch.object(converge, "channel_head") as head,
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=dry_run
            )
        head.assert_not_called()
        return verdicts, pull, merge

    def origin_branch(self) -> str | None:
        completed = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{self.BRANCH}"],
            cwd=self.origin,
            text=True,
            capture_output=True,
            check=False,
        )
        return completed.stdout.strip() or None

    def test_gate_main_is_proposed_as_exactly_gate_133(self) -> None:
        start = self.start(GATE_BEFORE)
        verdicts, pull, merge = self.converge()
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        tip = self.origin_branch()
        assert tip is not None
        self.assertEqual(start, git(self.work, "rev-parse", f"{tip}^").strip())
        changed = git(self.work, "diff", "--name-only", start, tip).split()
        self.assertEqual([WORKFLOW], changed)
        self.assertEqual(
            GATE_PR133.read_bytes(),
            subprocess.run(
                ["git", "show", f"{tip}:{WORKFLOW}"],
                cwd=self.work,
                capture_output=True,
                check=True,
            ).stdout,
        )
        pull.assert_called_once()
        self.assertEqual(self.BRANCH, pull.call_args.args[2])
        self.assertIn(QUALIFIED, pull.call_args.args[5])
        merge.assert_not_called()

    def test_gate_at_133_is_a_no_op(self) -> None:
        self.start(GATE_PR133)
        verdicts, pull, merge = self.converge()
        self.assertEqual([converge.CONVERGED], [v.state for v in verdicts])
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()
        merge.assert_not_called()

    def test_a_replay_against_the_open_proposal_writes_nothing(self) -> None:
        self.start(GATE_BEFORE)
        self.converge()
        first = self.origin_branch()
        # The next scheduled run is a fresh checkout of the consumer's main.
        fresh = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-ref-rerun-")) / "g"
        run(fresh.parent, "git", "clone", "--quiet", str(self.origin), str(fresh))
        self.work = fresh
        self.bindings = model.load(fresh)
        assert self.bindings is not None
        with mock.patch.object(converge, "_open_pull", return_value={"number": 133}):
            verdicts, pull, merge = self.converge()
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        self.assertIn("nothing written", verdicts[0].detail)
        self.assertEqual(first, self.origin_branch())
        pull.assert_not_called()
        # MC-A545: the open proposal is offered to the merge gate (not yet
        # green here); nothing is written either way.
        merge.assert_called_once()
        self.assertEqual(133, merge.call_args.args[2])

    def test_an_unqualified_revision_is_never_proposed(self) -> None:
        self.start(GATE_BEFORE)
        verdicts, pull, _ = self.converge(
            qualified=core_ref.CoreRefError("pins Core at 2 revisions")
        )
        self.assertEqual([converge.BLOCKED], [v.state for v in verdicts])
        self.assertIn("2 revisions", verdicts[0].detail)
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()

    def test_a_rewrite_that_touches_another_file_blocks(self) -> None:
        self.start(GATE_BEFORE)
        original = core_ref.rewrite

        def spill(workspace: pathlib.Path, binding: model.Binding, sha: str) -> int:
            (workspace / "stray.txt").write_text("stray\n", encoding="utf-8")
            return original(workspace, binding, sha)

        with mock.patch.object(core_ref, "rewrite", spill):
            verdicts, pull, _ = self.converge()
        self.assertEqual([converge.BLOCKED], [v.state for v in verdicts])
        self.assertIn("stray.txt", verdicts[0].detail)
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()

    def test_dry_run_writes_nothing(self) -> None:
        self.start(GATE_BEFORE)
        verdicts, pull, _ = self.converge(dry_run=True)
        self.assertEqual([converge.DRIFTED], [v.state for v in verdicts])
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()

    def test_an_unlisted_consumer_is_blocked_before_core_is_read(self) -> None:
        self.start(GATE_BEFORE)
        other = model.parse(document(BINDING, UNADMITTED))
        answer = mock.Mock()
        with mock.patch.object(core_ref, "qualified_revision", answer):
            verdict = converge.evaluate(
                other.bindings[0], self.work, None, consumer=other.consumer
            )
        self.assertEqual(converge.BLOCKED, verdict.state)
        answer.assert_not_called()

    def test_a_core_ref_binding_without_its_consumer_is_blocked(self) -> None:
        self.start(GATE_BEFORE)
        verdict = converge.evaluate(self.bindings.bindings[0], self.work, None)
        self.assertEqual(converge.BLOCKED, verdict.state)


#: l9-repo-template's two engine callers at d32f0bde, byte for byte (blobs
#: 8f809448 and 00d7418a): each pins a Core engine in `uses:` and passes the
#: same commit as the `core-ref:` input the engine verifies its checkout against.
ENGINE_CALLERS = {
    ".github/workflows/binding-schedule.yml": (
        FIXTURES / "template-binding-schedule.yml",
        ".github/workflows/binding-converge.yml",
        "d9f453bcb7eb42c2e63757f748827c2bd2b98490",
    ),
    ".github/workflows/release-schedule.yml": (
        FIXTURES / "template-release-schedule.yml",
        ".github/workflows/release-runner.yml",
        "56e9c493bd5690f916b07c67ceea07322797a841",
    ),
    # MC-A487: the settings-engine caller at l9-repo-template 262893c4, byte for
    # byte (blob 0a0a5a7a): settings-apply.yml:55 uses: and :57 core-ref:.
    ".github/workflows/settings-apply.yml": (
        FIXTURES / "template-settings-apply.yml",
        ".github/workflows/settings-runner.yml",
        "e0b464aa901529d3d86183606e01fa956d9fd987",
    ),
}


class EngineCallerTests(unittest.TestCase):
    """The factory's own Core pins (CICV-Q3, master MC-A268)."""

    def setUp(self) -> None:
        self.work = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-ref-template-"))
        (self.work / ".github" / "workflows").mkdir(parents=True)

    def binding(self, workflow: str) -> model.Binding:
        return parse({**BINDING, "id": "engine", "file": workflow}, TEMPLATE).bindings[
            0
        ]

    def test_release_plane_names_both_callers_and_selects_nothing(self) -> None:
        plane = yaml.safe_load(
            (ROOT / ".l9" / "release-plane.yaml").read_text(encoding="utf-8")
        )
        callers = plane["consumer_release_engine"]["engine_callers"]
        self.assertEqual(
            [
                {
                    "repository": TEMPLATE,
                    "workflow": workflow,
                    "permitted_surfaces": [surface],
                }
                for workflow, (_, surface, _) in ENGINE_CALLERS.items()
            ],
            callers,
        )
        consumer = plane["production"]["consumer"]
        self.assertIs(False, consumer["core_revision_selection_allowed"])

    def test_each_caller_may_move_only_its_own_engine(self) -> None:
        for workflow, (_, surface, _) in ENGINE_CALLERS.items():
            with self.subTest(workflow=workflow):
                self.assertEqual(
                    (surface,), core_ref.narrowing(TEMPLATE, self.binding(workflow))
                )

    def test_only_engine_callers_are_classed_as_callers(self) -> None:
        for workflow in ENGINE_CALLERS:
            with self.subTest(workflow=workflow):
                self.assertTrue(
                    core_ref.engine_caller(TEMPLATE, self.binding(workflow))
                )
        self.assertFalse(core_ref.engine_caller(GATE, parse(BINDING).bindings[0]))

    def test_the_engine_asks_for_the_caller_capability_and_consumers_do_not(
        self,
    ) -> None:
        cases = {
            CALLER[1]: (TEMPLATE, ENGINE_CALLERS[CALLER[1]][0], CALLER),
            WORKFLOW: (GATE, GATE_BEFORE, None),
        }
        for workflow, (consumer, fixture, caller) in cases.items():
            with self.subTest(workflow=workflow):
                path = self.work / workflow
                path.write_bytes(fixture.read_bytes())
                binding = parse({**BINDING, "file": workflow}, consumer).bindings[0]
                refusal = core_ref.CoreRefError("engine-caller capability missing")
                answer = mock.Mock(side_effect=refusal)
                with mock.patch.object(core_ref, "qualified_revision", answer):
                    verdict = converge.evaluate(
                        binding, self.work, None, consumer=consumer
                    )
                self.assertEqual(converge.BLOCKED, verdict.state, verdict.detail)
                self.assertIn("engine-caller capability missing", verdict.detail)
                self.assertEqual(caller, answer.call_args.kwargs["caller"])

    def test_another_template_workflow_is_refused(self) -> None:
        binding = self.binding(".github/workflows/ci.yml")
        with self.assertRaisesRegex(core_ref.CoreRefError, "only in"):
            core_ref.narrowing(TEMPLATE, binding)

    def test_the_pin_and_its_core_ref_move_together_and_nothing_else(self) -> None:
        for workflow, (fixture, surface, old) in ENGINE_CALLERS.items():
            with self.subTest(workflow=workflow):
                path = self.work / workflow
                path.write_bytes(fixture.read_bytes())
                binding = self.binding(workflow)
                found = core_ref.edges(self.work, binding, (surface,))
                self.assertEqual([(surface, old)], [(s, r) for _, s, r in found])
                self.assertEqual(2, core_ref.rewrite(self.work, binding, QUALIFIED))
                expected = fixture.read_bytes().replace(
                    old.encode(), QUALIFIED.encode()
                )
                self.assertEqual(expected, path.read_bytes())
                self.assertEqual(0, core_ref.rewrite(self.work, binding, QUALIFIED))

    def test_a_pair_that_does_not_hold_blocks_and_writes_nothing(self) -> None:
        fixture, surface, old = ENGINE_CALLERS[".github/workflows/binding-schedule.yml"]
        text = fixture.read_text(encoding="utf-8")
        cases = {
            "different sha": text.replace(f"core-ref: {old}", f"core-ref: {OLD}"),
            "expression": text.replace(
                f"core-ref: {old}", "core-ref: ${{ github.sha }}"
            ),
            "short sha": text.replace(f"core-ref: {old}", f"core-ref: {old[:12]}"),
            "no pin above": f"on: push\njobs:\n  a:\n    with:\n      core-ref: {old}\n"
            + text,
        }
        binding = self.binding(".github/workflows/binding-schedule.yml")
        path = self.work / ".github/workflows/binding-schedule.yml"
        for name, broken in cases.items():
            with self.subTest(name):
                path.write_text(broken, encoding="utf-8")
                with self.assertRaises(core_ref.CoreRefError):
                    core_ref.edges(self.work, binding, (surface,))
                with self.assertRaises(core_ref.CoreRefError):
                    core_ref.rewrite(self.work, binding, QUALIFIED)
                self.assertEqual(broken, path.read_text(encoding="utf-8"))

    def test_consumer_files_without_core_ref_are_unchanged_by_the_pairing(self) -> None:
        # The integration channel's consumers pass no core-ref: Gate still moves
        # exactly its two pins.
        path = self.work / WORKFLOW
        path.write_bytes(GATE_BEFORE.read_bytes())
        binding = parse(BINDING).bindings[0]
        self.assertEqual(2, core_ref.rewrite(self.work, binding, QUALIFIED))
        self.assertEqual(GATE_PR133.read_bytes(), path.read_bytes())


STATE = "Quantum-L9/l9-state"
BUILD_PROOF = ".github/workflows/node-image-build-proof.yml"
SCAN_PROOF = ".github/workflows/release-scan-proof.yml"
ANALYZE = ".github/workflows/analyze-semgrep.yml"
CONTAINER = ".github/actions/container-release"
#: Every (repository, workflow, surfaces) the release plane admitted before
#: MC-A390, from both lists (integration-channel consumers, engine callers).
ADMITTED_BEFORE_MC_A390 = {
    ("Quantum-L9/l9-cognitive-runtime", ".github/workflows/release-staging.yml"): (
        ANALYZE,
        CONTAINER,
    ),
    (STATE, ".github/workflows/l9-release.yml"): (ANALYZE, CONTAINER),
    ("Quantum-L9/l9-graphiti-memory", ".github/workflows/release-container.yml"): (
        ANALYZE,
        CONTAINER,
    ),
    (GATE, ".github/workflows/l9-release.yml"): (ANALYZE, CONTAINER),
    (TEMPLATE, ".github/workflows/binding-schedule.yml"): (
        ".github/workflows/binding-converge.yml",
    ),
    (TEMPLATE, ".github/workflows/release-schedule.yml"): (
        ".github/workflows/release-runner.yml",
    ),
}


CEG = "Quantum-L9/Cognitive.Engine.Graphs"
EIE = "Quantum-L9/Enrichment.Inference.Engine"
SETTINGS_CALLER = ".github/workflows/settings-apply.yml"
SETTINGS_RUNNER = ".github/workflows/settings-runner.yml"
#: MC-A487: the engines' release workflows (each pins both surfaces and
#: publishes an image) and the factory's settings-engine caller.
ADMITTED_BY_MC_A487 = {
    (CEG, WORKFLOW): (ANALYZE, CONTAINER),
    (EIE, WORKFLOW): (ANALYZE, CONTAINER),
    (TEMPLATE, SETTINGS_CALLER): (SETTINGS_RUNNER,),
}
#: CG-RELEASE-C2: Cursor-Governance's release workflow (Cursor-Governance #2214).
ADMITTED_BY_CG_RELEASE_C2 = {
    ("Quantum-L9/Cursor-Governance", WORKFLOW): (ANALYZE, CONTAINER),
}
#: Command Center's release workflow: its own service since Cursor-Governance
#: ADR-0062, with a `core` core-ref binding of its own.
ADMITTED_COMMAND_CENTER = {
    ("Quantum-L9/l9-command-center", WORKFLOW): (ANALYZE, CONTAINER),
    ("Quantum-L9/l9-feedback-gateway", WORKFLOW): (ANALYZE, CONTAINER),
}
#: CI-SELECTIVE-REUSE-01 L3 part 2 (AGENTS.md section 86), Founder decisions
#: 2026-12-21: the three analysis callers, and consumer-facing action pins
#: outside any admission, each with exactly the surfaces it pinned that day.
ANALYSIS = ".github/workflows/l9-analysis.yml"
ANALYSIS_SURFACES = (
    ".github/actions/build-artifact-manifest",
    ".github/actions/invoke-sdk",
    ".github/actions/provision-sdk",
    ".github/actions/resolve-governance",
    ".github/actions/route-artifacts",
    ".github/actions/validate-bundle",
    ".github/workflows/publish-analysis.yml",
)
ADMITTED_BY_L3_PART_2 = {
    ("Quantum-L9/LLM-Router", ANALYSIS): ANALYSIS_SURFACES,
    ("Quantum-L9/l9-pr-repair", ANALYSIS): ANALYSIS_SURFACES,
    ("Quantum-L9/l9-dependency-template", ANALYSIS): ANALYSIS_SURFACES,
    ("Quantum-L9/Cognitive.Engine.Graphs", ".github/workflows/sonar.yml"): (
        ".github/actions/run-sonar",
    ),
    ("Quantum-L9/Enrichment.Inference.Engine", ".github/workflows/ci.yml"): (
        ".github/actions/install-consumer-ci",
    ),
    ("Quantum-L9/Enrichment.Inference.Engine", ".github/workflows/pr-pipeline.yml"): (
        ".github/actions/install-consumer-ci",
    ),
}
INSTALLER = ".github/actions/install-consumer-ci"
CHECKOUT_ACTION = ".github/actions/trusted-checkout"
#: The pins Cognitive.Engine.Graphs#881 and Enrichment.Inference.Engine#639
#: added (docs/campaigns/ceg-eie-code-fixes-12-24-26/SPEC.md): each workflow, the
#: one surface it pins, and how many times, read at CEG 23fa4d2c and EIE 30901c6a.
CEG_EIE_FIX_PINS = {
    (CEG, ".github/workflows/accept-eie-ceg.yml"): (CHECKOUT_ACTION, 1),
    (CEG, ".github/workflows/accept-gate-seam.yml"): (CHECKOUT_ACTION, 1),
    (CEG, ".github/workflows/ci-quality.yml"): (INSTALLER, 1),
    (CEG, ".github/workflows/nightly.yml"): (INSTALLER, 1),
    (EIE, ".github/workflows/accept-eie-ceg.yml"): (CHECKOUT_ACTION, 3),
    (EIE, ".github/workflows/accept-gate-seam.yml"): (CHECKOUT_ACTION, 3),
    (EIE, ".github/workflows/l9-contract-control.yml"): (CHECKOUT_ACTION, 1),
}
ADMITTED_BY_CEG_EIE_FIXES = {
    pair: (surface,) for pair, (surface, _count) in CEG_EIE_FIX_PINS.items()
}
#: A repository the release plane does not list, for the refusal tests.
UNLISTED = "Quantum-L9/not-a-release-plane-consumer"
#: One the founder declined (.l9/binding-defaults.yaml exceptions, 2026-12-21).
UNADMITTED = "Quantum-L9/igorbot"
#: The engines' l9-release.yml byte for byte: Cognitive.Engine.Graphs 8eaa4847
#: (blob 702ac819) and Enrichment.Inference.Engine bf904a5a (blob fc7a35fb).
#: Both pin analyze-semgrep.yml at :62 and container-release at :93 on 89c9bc4e.
ENGINE_RELEASES = {
    CEG: FIXTURES / "ceg-l9-release.yml",
    EIE: FIXTURES / "eie-l9-release.yml",
}
#: Core surfaces each engine reaches outside its release workflow; never admitted.
NON_RELEASE_SURFACES = (
    ".github/actions/checkout-external",
    ".github/actions/install-consumer-ci",
    SETTINGS_RUNNER,
)


class EngineReleaseAdmissionTests(unittest.TestCase):
    """MC-A487: CEG and EIE release workflows, and the settings caller."""

    def setUp(self) -> None:
        self.work = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-ref-engine-"))
        (self.work / ".github" / "workflows").mkdir(parents=True)

    def binding(self, consumer: str, workflow: str = WORKFLOW) -> model.Binding:
        return parse({**BINDING, "file": workflow}, consumer).bindings[0]

    def test_each_engine_is_admitted_for_its_two_release_surfaces(self) -> None:
        for consumer in ENGINE_RELEASES:
            with self.subTest(consumer=consumer):
                self.assertEqual(
                    (ANALYZE, CONTAINER),
                    core_ref.narrowing(consumer, self.binding(consumer)),
                )
                self.assertFalse(
                    core_ref.engine_caller(consumer, self.binding(consumer))
                )

    def test_the_engines_real_pins_are_exactly_the_admitted_surfaces(self) -> None:
        for consumer, fixture in ENGINE_RELEASES.items():
            with self.subTest(consumer=consumer):
                (self.work / WORKFLOW).write_bytes(fixture.read_bytes())
                binding = self.binding(consumer)
                found = core_ref.edges(
                    self.work, binding, core_ref.narrowing(consumer, binding)
                )
                self.assertEqual(
                    [(62, ANALYZE, OLD), (93, CONTAINER, OLD)],
                    [(line, surface, ref) for line, surface, ref in found],
                )
                self.assertEqual(2, core_ref.rewrite(self.work, binding, QUALIFIED))
                self.assertEqual(
                    fixture.read_bytes().replace(OLD.encode(), QUALIFIED.encode()),
                    (self.work / WORKFLOW).read_bytes(),
                )

    def test_an_engine_pin_to_any_other_surface_is_refused(self) -> None:
        for consumer in ENGINE_RELEASES:
            for surface in NON_RELEASE_SURFACES:
                with self.subTest(consumer=consumer, surface=surface):
                    (self.work / WORKFLOW).write_text(
                        "jobs:\n  scan:\n"
                        f"    uses: Quantum-L9/l9-ci-core/{ANALYZE}@{QUALIFIED}\n"
                        "  other:\n    steps:\n"
                        f"      - uses: Quantum-L9/l9-ci-core/{surface}@{QUALIFIED}\n",
                        encoding="utf-8",
                    )
                    binding = self.binding(consumer)
                    surfaces = core_ref.narrowing(consumer, binding)
                    with self.assertRaisesRegex(
                        core_ref.CoreRefError, "not a permitted surface"
                    ):
                        core_ref.edges(self.work, binding, surfaces)

    def test_another_engine_workflow_is_refused(self) -> None:
        # A listed repository's other workflows stay refused. ci-quality.yml and
        # nightly.yml stood here while they pinned @v2, which follows the tag;
        # they pin a commit since Cognitive.Engine.Graphs#881 and are admitted
        # (ADMITTED_BY_CEG_EIE_FIXES). These carry no Core pin; deep-plan.yml lost
        # its only one with Cognitive.Engine.Graphs#928, and while it stayed listed
        # it blocked every other Core pin of the repository.
        for consumer, workflow in (
            (CEG, ".github/workflows/deep-plan.yml"),
            (CEG, ".github/workflows/ci.yml"),
            (CEG, ".github/workflows/contracts.yml"),
            (EIE, ".github/workflows/compliance.yml"),
            (EIE, ".github/workflows/supply-chain.yml"),
        ):
            with self.subTest(consumer=consumer, workflow=workflow):
                binding = self.binding(consumer, workflow)
                with self.assertRaisesRegex(core_ref.CoreRefError, "only in"):
                    core_ref.narrowing(consumer, binding)

    def test_l3_part_2_admits_exactly_the_pinned_surfaces(self) -> None:
        for (consumer, workflow), surfaces in ADMITTED_BY_L3_PART_2.items():
            with self.subTest(consumer=consumer, workflow=workflow):
                binding = self.binding(consumer, workflow)
                self.assertEqual(surfaces, core_ref.narrowing(consumer, binding))
                self.assertFalse(core_ref.engine_caller(consumer, binding))

    def fix_workflow(self, consumer: str, workflow: str, revision: str) -> str:
        """The workflow's Core pins as merged, comment style included."""
        surface, count = CEG_EIE_FIX_PINS[(consumer, workflow)]
        return "jobs:\n  accept:\n    steps:\n" + "".join(
            f"      - name: Step {number}\n"
            f"        uses: Quantum-L9/l9-ci-core/{surface}@{revision}  # v2\n"
            for number in range(count)
        )

    def test_the_engine_finds_and_moves_the_ceg_and_eie_fix_pins(self) -> None:
        # Neither repository declares a core-ref binding, so what the engine
        # scans is what it derives from the release plane, as a real run does.
        for consumer in (CEG, EIE):
            files = [file for owner, file in CEG_EIE_FIX_PINS if owner == consumer]
            with tempfile.TemporaryDirectory(prefix="l9-core-ref-fixes-") as scratch:
                work = pathlib.Path(scratch)
                (work / ".github" / "workflows").mkdir(parents=True)
                for file in files:
                    (work / file).write_text(
                        self.fix_workflow(consumer, file, OLD), encoding="utf-8"
                    )
                found = defaults.resolve(consumer, work)
                assert found is not None, f"the engine derives nothing for {consumer}"
                bindings = {str(binding.file): binding for binding in found.bindings}
                self.assertEqual(set(files), set(bindings))
                answer = mock.Mock(return_value=core_ref.Qualified(QUALIFIED, MAIN))
                for file in files:
                    with (
                        self.subTest(consumer=consumer, workflow=file),
                        mock.patch.object(core_ref, "qualified_revision", answer),
                    ):
                        count = CEG_EIE_FIX_PINS[(consumer, file)][1]
                        binding = bindings[file]
                        verdict = converge.evaluate(
                            binding, work, None, consumer=consumer
                        )
                        self.assertEqual(
                            converge.DRIFTED, verdict.state, verdict.detail
                        )
                        self.assertEqual(OLD, verdict.current)
                        self.assertEqual(QUALIFIED, verdict.target)
                        self.assertEqual(
                            count, core_ref.rewrite(work, binding, QUALIFIED)
                        )
                        self.assertEqual(
                            self.fix_workflow(consumer, file, QUALIFIED),
                            (work / file).read_text(encoding="utf-8"),
                        )
                        verdict = converge.evaluate(
                            binding, work, None, consumer=consumer
                        )
                        self.assertEqual(
                            converge.CONVERGED, verdict.state, verdict.detail
                        )

    def test_a_fix_workflow_may_pin_only_its_own_surface(self) -> None:
        for (consumer, workflow), (surface, _) in CEG_EIE_FIX_PINS.items():
            other = INSTALLER if surface == CHECKOUT_ACTION else CHECKOUT_ACTION
            with self.subTest(consumer=consumer, workflow=workflow):
                binding = self.binding(consumer, workflow)
                surfaces = core_ref.narrowing(consumer, binding)
                self.assertEqual((surface,), surfaces)
                self.assertFalse(core_ref.engine_caller(consumer, binding))
                (self.work / workflow).write_text(
                    self.fix_workflow(consumer, workflow, OLD).replace(surface, other),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(
                    core_ref.CoreRefError, "not a permitted surface"
                ):
                    core_ref.edges(self.work, binding, surfaces)

    def test_the_settings_caller_is_admitted_for_the_settings_runner_only(
        self,
    ) -> None:
        binding = self.binding(TEMPLATE, SETTINGS_CALLER)
        self.assertEqual((SETTINGS_RUNNER,), core_ref.narrowing(TEMPLATE, binding))
        self.assertTrue(core_ref.engine_caller(TEMPLATE, binding))
        for surface in (
            ANALYZE,
            CONTAINER,
            ".github/workflows/binding-converge.yml",
            ".github/workflows/release-runner.yml",
        ):
            with self.subTest(surface=surface):
                (self.work / SETTINGS_CALLER).write_text(
                    "jobs:\n  settings:\n"
                    f"    uses: Quantum-L9/l9-ci-core/{surface}@{QUALIFIED}\n"
                    f"    with:\n      core-ref: {QUALIFIED}\n",
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(
                    core_ref.CoreRefError, "not a permitted surface"
                ):
                    core_ref.edges(self.work, binding, (SETTINGS_RUNNER,))

    def test_existing_pairs_keep_their_surfaces(self) -> None:
        for (consumer, workflow), surfaces in ADMITTED_BEFORE_MC_A390.items():
            with self.subTest(consumer=consumer, workflow=workflow):
                self.assertEqual(
                    surfaces,
                    core_ref.narrowing(consumer, self.binding(consumer, workflow)),
                )


class StateBuildProofTests(unittest.TestCase):
    """l9-state's build-only image proof may pin container-release alone (MC-A390)."""

    def binding(self, workflow: str = BUILD_PROOF) -> model.Binding:
        return parse(
            {**BINDING, "id": "core-build-proof", "file": workflow}, STATE
        ).bindings[0]

    def test_the_build_proof_is_admitted_for_container_release_only(self) -> None:
        self.assertEqual((CONTAINER,), core_ref.narrowing(STATE, self.binding()))

    def test_the_build_proof_may_not_pin_analyze_semgrep(self) -> None:
        work = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-ref-state-"))
        path = work / BUILD_PROOF
        path.parent.mkdir(parents=True)
        path.write_text(
            "jobs:\n  scan:\n"
            f"    uses: Quantum-L9/l9-ci-core/{ANALYZE}@{QUALIFIED}\n"
            "  build:\n    steps:\n"
            f"      - uses: Quantum-L9/l9-ci-core/{CONTAINER}@{QUALIFIED}\n",
            encoding="utf-8",
        )
        binding = self.binding()
        surfaces = core_ref.narrowing(STATE, binding)
        with self.assertRaisesRegex(core_ref.CoreRefError, "not a permitted surface"):
            core_ref.edges(work, binding, surfaces)

    def test_the_release_workflow_keeps_both_surfaces(self) -> None:
        self.assertEqual(
            (ANALYZE, CONTAINER),
            core_ref.narrowing(STATE, self.binding(".github/workflows/l9-release.yml")),
        )

    def test_nothing_else_is_widened(self) -> None:
        plane = yaml.safe_load(
            (ROOT / ".l9" / "release-plane.yaml").read_text(encoding="utf-8")
        )
        entries = [
            *plane["core_release"]["optional_integration_channel"]["consumers"],
            *plane["consumer_release_engine"]["engine_callers"],
        ]
        admitted = {
            (entry["repository"], entry["workflow"]): tuple(entry["permitted_surfaces"])
            for entry in entries
        }
        self.assertEqual(len(entries), len(admitted), "a pair is listed twice")
        self.assertEqual(
            {
                **ADMITTED_BEFORE_MC_A390,
                (STATE, BUILD_PROOF): (CONTAINER,),
                (GATE, SCAN_PROOF): (ANALYZE,),
                **ADMITTED_BY_MC_A487,
                **ADMITTED_BY_CG_RELEASE_C2,
                **ADMITTED_COMMAND_CENTER,
                **ADMITTED_BY_L3_PART_2,
                **ADMITTED_BY_CEG_EIE_FIXES,
            },
            admitted,
        )

    def test_gate_scan_proof_is_admitted_for_analyze_semgrep_only(self) -> None:
        # MC-A418: Constellation.Gate's non-publishing release-scan proof.
        binding = parse(
            {**BINDING, "id": "core-scan-proof", "file": SCAN_PROOF}
        ).bindings[0]
        self.assertEqual((ANALYZE,), core_ref.narrowing(GATE, binding))

    def test_gate_scan_proof_may_not_pin_container_release(self) -> None:
        work = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-ref-gate-scan-"))
        path = work / SCAN_PROOF
        path.parent.mkdir(parents=True)
        path.write_text(
            "jobs:\n  scan:\n"
            f"    uses: Quantum-L9/l9-ci-core/{ANALYZE}@{QUALIFIED}\n"
            "  publish:\n    steps:\n"
            f"      - uses: Quantum-L9/l9-ci-core/{CONTAINER}@{QUALIFIED}\n",
            encoding="utf-8",
        )
        binding = parse(
            {**BINDING, "id": "core-scan-proof", "file": SCAN_PROOF}
        ).bindings[0]
        surfaces = core_ref.narrowing(GATE, binding)
        with self.assertRaisesRegex(core_ref.CoreRefError, "not a permitted surface"):
            core_ref.edges(work, binding, surfaces)

    def test_consumers_still_select_no_core_revision(self) -> None:
        plane = yaml.safe_load(
            (ROOT / ".l9" / "release-plane.yaml").read_text(encoding="utf-8")
        )
        self.assertIs(
            False, plane["production"]["consumer"]["core_revision_selection_allowed"]
        )


class GroupedProposalTests(unittest.TestCase):
    """Constellation.Gate #141 / #142: coupled Core pins move in one proposal.

    Gate's test_release_scan_proof_workflow requires release-scan-proof.yml to
    pin the Core revision l9-release.yml pins. Binding-schedule run 49723797336
    proposed the two (`core`, `core-release-scan`) in two pull requests, so
    each failed that invariant alone. Both now move in one commit and one PR.
    """

    BRANCH = f"l9/binding/core-ref/{QUALIFIED}"

    def setUp(self) -> None:
        base = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-ref-group-"))
        self.origin = base / "origin.git"
        self.work = base / "gate"
        run(
            base,
            "git",
            "init",
            "--quiet",
            "--bare",
            "--initial-branch=main",
            str(self.origin),
        )
        run(base, "git", "init", "--quiet", "--initial-branch=main", str(self.work))
        git(self.work, "remote", "add", "origin", str(self.origin))
        (self.work / ".l9").mkdir()
        bindings = {
            "schema": model.SCHEMA,
            "consumer": GATE,
            "bindings": [
                BINDING,
                {**BINDING, "id": "core-release-scan", "file": SCAN_PROOF},
            ],
        }
        (self.work / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(bindings, sort_keys=False), encoding="utf-8"
        )
        (self.work / ".github" / "workflows").mkdir(parents=True)
        (self.work / WORKFLOW).write_bytes(GATE_BEFORE.read_bytes())
        (self.work / SCAN_PROOF).write_text(
            f"jobs:\n  scan:\n    uses: Quantum-L9/l9-ci-core/{ANALYZE}@{OLD}\n",
            encoding="utf-8",
        )
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", "gate")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        self.bindings = model.load(self.work)
        assert self.bindings is not None

    def converge(self) -> tuple[list[converge.Verdict], mock.Mock]:
        pull = mock.Mock(return_value={"number": 143, "node_id": "PR_NODE"})
        with (
            mock.patch.object(
                core_ref,
                "qualified_revision",
                mock.Mock(return_value=core_ref.Qualified(QUALIFIED, MAIN)),
            ),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(
                converge,
                "_settle",
                mock.Mock(return_value=(False, "required check(s) not green")),
            ),
            mock.patch.object(converge, "_open_proposals", return_value=[]),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=False
            )
        return verdicts, pull

    def test_coupled_pins_move_in_one_commit_and_one_pull_request(self) -> None:
        verdicts, pull = self.converge()
        self.assertEqual(
            [converge.PROPOSED, converge.PROPOSED], [v.state for v in verdicts]
        )
        self.assertIn("with core", verdicts[1].detail)
        pull.assert_called_once()
        self.assertEqual(pull.call_args.args[2], self.BRANCH)
        self.assertIn("core-ref (core, core-release-scan)", pull.call_args.args[4])
        tip = git(self.origin, "rev-parse", f"refs/heads/{self.BRANCH}").strip()
        self.assertEqual(
            "1", git(self.work, "rev-list", "--count", f"main..{tip}").strip()
        )
        self.assertEqual(
            sorted(git(self.work, "diff", "--name-only", "main", tip).split()),
            sorted([WORKFLOW, SCAN_PROOF]),
        )
        # Gate's invariant holds on the proposal: one Core revision everywhere.
        for workflow in (WORKFLOW, SCAN_PROOF):
            shown = git(self.work, "show", f"{tip}:{workflow}")
            self.assertEqual(
                {QUALIFIED},
                set(re.findall(r"l9-ci-core/[^@\s]+@([0-9a-f]{40})", shown)),
            )

    def test_a_replay_writes_nothing(self) -> None:
        self.converge()
        # A replay is a fresh run: it checks out main again.
        fresh = self.work.parent / "replay"
        run(self.work.parent, "git", "clone", "--quiet", str(self.origin), str(fresh))
        self.work = fresh
        self.bindings = model.load(fresh)
        assert self.bindings is not None
        with mock.patch.object(converge, "_open_pull", return_value={"number": 143}):
            verdicts, pull = self.converge()
        self.assertEqual(
            [converge.PROPOSED, converge.PROPOSED], [v.state for v in verdicts]
        )
        for verdict in verdicts:
            self.assertIn("nothing written", verdict.detail)
        pull.assert_not_called()


if __name__ == "__main__":
    unittest.main()

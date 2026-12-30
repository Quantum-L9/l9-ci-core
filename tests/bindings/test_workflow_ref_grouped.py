"""One ``workflow-ref`` binding that moves several jobs of one file (``also``).

Meta's ``release.yml`` pins ``topology-acceptance`` and ``topology-publication`` to
one Topology commit. As two bindings they moved in two pull requests, and between
the two merges Meta could not publish (AGENTS.md section 110). What these tests hold:

* the declaration is closed, and one job has one binding;
* every call is an edge Core admits, before the producer is read;
* all calls move in one write, one commit and one pull request, and only the
  declared values change;
* a half-moved file is repaired, and no pin moves backward;
* a binding without ``also`` says and writes exactly what it did.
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

from l9_bindings import converge, defaults, model, workflow_ref  # noqa: E402

CONSUMER = "Quantum-L9/l9-meta-injector"
RELEASE = ".github/workflows/release.yml"
TOPOLOGY = "Quantum-L9/l9-constellation-topology"
ACCEPT = ".github/workflows/accept-fed-packets.yml"
COMPILE = ".github/workflows/compile.yml"
OLD = "4806492b203f8a701c6d32f1c16988b79636b0de"
OLDER = "a" * 40
NEW = "5" * 39 + "e"

SINGLE = {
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
#: Meta's job also passes ``topology_revision`` (test_both_pairs_move); without an
#: input here, both kinds of call are covered.
SECOND = {"job": "topology-publication", "workflow": COMPILE}
GROUPED = {**SINGLE, "also": [SECOND]}
#: Today's second binding, which a grouped one replaces.
SEPARATE = {**SINGLE, "id": "topology-publication", "call": SECOND}


def release(
    acceptance: str,
    publication: str,
    *,
    paired: str | None = None,
    extra: str = "",
) -> str:
    """Meta's release.yml, reduced: both calls, and an unrelated copy of OLD."""
    return (
        "name: release\n"
        f"# last reviewed at {OLD}\n"
        "on:\n  push:\n    branches: [main]\n"
        "jobs:\n"
        "  topology-publication:\n"
        "    needs: [topology-acceptance]\r\n"
        f"    uses: '{TOPOLOGY}/{COMPILE}@{publication}'  # Topology\n"
        "    with:\n"
        "      mode: publish\n"
        "  topology-acceptance:\n"
        f"    uses: {TOPOLOGY}/{ACCEPT}@{acceptance}\n"
        "    with:\n"
        f"      topology_revision: {paired or acceptance}\n"
        f"{extra}"
    )


def document(*bindings: dict) -> dict:
    return {
        "schema": "l9.bindings/v1",
        "consumer": CONSUMER,
        "bindings": list(bindings),
    }


def parse(binding: dict) -> model.Binding:
    return model.parse(document(binding)).bindings[0]


def workspace(test: unittest.TestCase, text: str) -> pathlib.Path:
    root = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-ref-grouped-"))
    test.addCleanup(shutil.rmtree, root, True)
    (root / RELEASE).parent.mkdir(parents=True)
    (root / RELEASE).write_bytes(text.encode("utf-8"))
    return root


class DeclarationTests(unittest.TestCase):
    REFUSALS = {
        "empty": ({**GROUPED, "also": []}, "non-empty list"),
        "null": ({**GROUPED, "also": None}, "non-empty list"),
        "one mapping": ({**GROUPED, "also": SECOND}, "non-empty list"),
        "unknown key": (
            {**GROUPED, "also": [{**SECOND, "file": RELEASE}]},
            r"also\[0\].*unknown key",
        ),
        "no workflow": ({**GROUPED, "also": [{"job": "x"}]}, r"also\[0\]\.workflow"),
        "no call": ({k: v for k, v in GROUPED.items() if k != "call"}, "requires call"),
        "other class": (
            {
                "id": "core",
                "producer": model.CORE_REPOSITORY,
                "channel": "v2",
                "class": "core-ref",
                "file": RELEASE,
                "version_source": {"kind": "core-qualified"},
                "also": [SECOND],
            },
            "also is a key of a workflow-ref binding only",
        ),
    }
    #: What a JSON schema cannot say, so the loader alone refuses it.
    REPEATED = {
        "the first call's job": [{**SECOND, "job": "topology-acceptance"}],
        "one further job": [SECOND, {**SECOND, "workflow": ACCEPT}],
    }

    def valid(self, binding: dict) -> bool:
        import jsonschema

        schema = json.loads(
            (ROOT / ".l9" / "bindings.schema.json").read_text(encoding="utf-8")
        )
        validator_class = jsonschema.validators.validator_for(schema)
        validator_class.check_schema(schema)
        return not list(validator_class(schema).iter_errors(document(binding)))

    def test_the_declaration_parses_and_passes_the_schema(self) -> None:
        binding = parse(GROUPED)
        self.assertEqual("topology-acceptance", binding.call.job)  # type: ignore[union-attr]
        self.assertEqual((model.Call("topology-publication", COMPILE),), binding.also)
        self.assertEqual((binding.call, *binding.also), binding.calls)
        self.assertTrue(self.valid(GROUPED))
        self.assertEqual((), parse(SINGLE).also)

    def test_loader_and_schema_refuse_alike(self) -> None:
        for name, (binding, reason) in self.REFUSALS.items():
            with self.subTest(name):
                with self.assertRaisesRegex(model.BindingsInvalid, reason):
                    parse(binding)
                self.assertFalse(self.valid(binding))

    def test_a_job_named_twice_in_one_binding_is_refused(self) -> None:
        for name, also in self.REPEATED.items():
            with (
                self.subTest(name),
                self.assertRaisesRegex(model.BindingsInvalid, "twice; a job has one"),
            ):
                parse({**GROUPED, "also": also})

    def load(self, *bindings: dict) -> model.Bindings:
        """The consumer's own file, read as the engine reads it."""
        root = workspace(self, release(OLD, OLD))
        (root / ".l9").mkdir()
        (root / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(document(*bindings)), encoding="utf-8"
        )
        found = defaults.resolve(CONSUMER, root)
        assert found is not None
        return found

    def test_a_job_named_by_two_bindings_stops_both_and_only_both(self) -> None:
        bystander = {
            **SINGLE,
            "id": "elsewhere",
            "file": ".github/workflows/other.yml",
        }
        found = self.load(GROUPED, SEPARATE, bystander)
        self.assertEqual(["elsewhere"], [entry.id for entry in found.bindings])
        self.assertEqual(
            ["topology-acceptance", "topology-publication"],
            [entry.id for entry in found.rejected],
        )
        for entry in found.rejected:
            self.assertIn(f"{RELEASE} jobs.topology-publication", entry.reason)
            self.assertIn("none of them moves", entry.reason)

    def test_two_bindings_on_two_jobs_of_one_file_still_stand(self) -> None:
        found = self.load(SINGLE, SEPARATE)
        self.assertEqual(2, len(found.bindings))
        self.assertEqual((), found.rejected)


class AdmissionTests(unittest.TestCase):
    def test_core_admits_both_meta_calls_and_lists_the_producer_once(self) -> None:
        workflow_ref.admitted(CONSUMER, parse(GROUPED))
        self.assertEqual(
            [TOPOLOGY], workflow_ref.producers(model.parse(document(GROUPED)))
        )

    def refused(self, binding: dict, reason: str) -> None:
        """Blocked by name, with no producer read and no producer token."""
        unread = AssertionError("the producer must not be read")
        with (
            mock.patch.object(workflow_ref, "observe", side_effect=unread),
            mock.patch.object(workflow_ref, "last_change", side_effect=unread),
        ):
            verdict = converge.evaluate(
                parse(binding),
                workspace(self, release(OLD, OLD)),
                None,
                consumer=CONSUMER,
            )
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertRegex(verdict.detail, reason)
        self.assertEqual([], workflow_ref.producers(model.parse(document(binding))))

    def test_an_unadmitted_second_edge_blocks_before_any_producer_read(self) -> None:
        for name, second in {
            "job": {**SECOND, "job": "candidate"},
            "workflow": {**SECOND, "workflow": ".github/workflows/x.yml"},
        }.items():
            with self.subTest(name):
                self.refused(
                    {**GROUPED, "also": [second]},
                    f"jobs.{second['job']} -> .*{second['workflow']} is not admitted",
                )

    def test_callee_last_change_is_refused_for_a_group(self) -> None:
        self.refused(
            {
                **GROUPED,
                "version_source": {"kind": "callee-last-change", "branch": "main"},
            },
            "topology-acceptance, topology-publication together, which needs "
            "version_source producer-head",
        )


class RewriteTests(unittest.TestCase):
    def test_both_calls_move_in_one_write_and_nothing_else_changes(self) -> None:
        root = workspace(self, release(OLD, OLD))
        binding = parse(GROUPED)
        self.assertEqual(3, workflow_ref.rewrite(root, binding, NEW))
        # release() keeps one OLD in a comment, a CRLF line, quotes and comments.
        self.assertEqual(release(NEW, NEW).encode(), (root / RELEASE).read_bytes())
        self.assertIn(OLD, (root / RELEASE).read_text(encoding="utf-8"))
        self.assertEqual(0, workflow_ref.rewrite(root, binding, NEW))
        self.assertEqual(release(NEW, NEW).encode(), (root / RELEASE).read_bytes())

    def test_both_pairs_move(self) -> None:
        def meta(acceptance: str, publication: str) -> str:
            return release(acceptance, publication).replace(
                "mode: publish", f"topology_revision: {publication}"
            )

        paired = {**SECOND, "input": "topology_revision"}
        for text, moved in ((meta(OLD, OLD), 4), (meta(NEW, OLD), 2)):
            with self.subTest(moved=moved):
                root = workspace(self, text)
                binding = parse({**GROUPED, "also": [paired]})
                self.assertEqual(moved, workflow_ref.rewrite(root, binding, NEW))
                self.assertEqual(meta(NEW, NEW).encode(), (root / RELEASE).read_bytes())

    def test_differing_calls_are_located_and_repaired_in_one_write(self) -> None:
        for acceptance, publication, moved in (
            (NEW, OLD, 1),
            (OLD, NEW, 2),
            (OLD, OLDER, 3),
        ):
            with self.subTest(acceptance=acceptance, publication=publication):
                root = workspace(self, release(acceptance, publication))
                binding = parse(GROUPED)
                pin = workflow_ref.locate(root, binding)
                self.assertEqual(
                    [acceptance, publication], [each.revision for each in pin.calls]
                )
                self.assertEqual(moved, workflow_ref.rewrite(root, binding, NEW))
                self.assertEqual(
                    release(NEW, NEW).encode(), (root / RELEASE).read_bytes()
                )

    def test_each_ambiguity_blocks_and_nothing_is_written(self) -> None:
        shared = {**GROUPED, "also": [{**SECOND, "workflow": ACCEPT}]}
        call = f"{TOPOLOGY}/{ACCEPT}@{OLD}"
        cases = {
            "pair disagrees inside one call": (
                GROUPED,
                release(OLD, OLD, paired=NEW),
                "pair must agree",
            ),
            "undeclared third job, first call's workflow": (
                GROUPED,
                release(OLD, OLD, extra=f"  again:\n    uses: {call}\n"),
                "jobs.again also calls",
            ),
            "undeclared third job, second call's workflow": (
                GROUPED,
                release(
                    OLD,
                    OLD,
                    extra=f"  again:\n    uses: {TOPOLOGY}/{COMPILE}@{OLD}\n",
                ),
                "jobs.again also calls",
            ),
            "second job calls another workflow": (
                shared,
                release(OLD, OLD),
                "jobs.topology-publication.uses is .* not a call of",
            ),
            "second job is floating": (
                GROUPED,
                release(OLD, "main"),
                "only a full 40-hex",
            ),
            "second job passes an undeclared copy": (
                GROUPED,
                release(OLD, OLD).replace("mode: publish", f"mode: {OLD}"),
                "topology-publication.with.mode also holds",
            ),
            "second job is missing": (
                GROUPED,
                release(OLD, OLD).replace("  topology-publication:", "  publish:"),
                "topology-publication is missing",
            ),
            "one value behind an anchor": (
                {**GROUPED, "also": [{**SECOND, "input": "topology_revision"}]},
                "jobs:\n"
                f"  topology-publication:\n    uses: {TOPOLOGY}/{COMPILE}@{OLD}\n"
                f"    with: &inputs\n      topology_revision: {OLD}\n"
                f"  topology-acceptance:\n    uses: {call}\n    with: *inputs\n",
                "YAML anchor or alias",
            ),
        }
        for name, (binding, text, reason) in cases.items():
            with self.subTest(name):
                root = workspace(self, text)
                with self.assertRaisesRegex(workflow_ref.WorkflowRefError, reason):
                    workflow_ref.rewrite(root, parse(binding), NEW)
                self.assertEqual(text.encode(), (root / RELEASE).read_bytes())

    def test_two_declared_jobs_may_call_one_workflow(self) -> None:
        text = release(OLD, OLD).replace(COMPILE, ACCEPT)
        root = workspace(self, text)
        binding = parse({**GROUPED, "also": [{**SECOND, "workflow": ACCEPT}]})
        self.assertEqual(3, workflow_ref.rewrite(root, binding, NEW))
        self.assertEqual(
            release(NEW, NEW).replace(COMPILE, ACCEPT).encode(),
            (root / RELEASE).read_bytes(),
        )


class EvaluateTests(unittest.TestCase):
    def evaluate(
        self, text: str, binding: dict = GROUPED, refuse: str | None = None
    ) -> converge.Verdict:
        def forward(entry, current, observed, token):  # type: ignore[no-untyped-def]
            self.checked.append(current)
            if current == refuse:
                raise workflow_ref._backward(entry, current, observed)

        self.checked: list[str] = []
        with (
            mock.patch.object(workflow_ref, "observe", return_value=NEW),
            mock.patch.object(workflow_ref, "forward", side_effect=forward),
        ):
            return converge.evaluate(
                parse(binding), workspace(self, text), None, consumer=CONSUMER
            )

    def test_converged_only_when_every_call_is_there(self) -> None:
        verdict = self.evaluate(release(NEW, NEW))
        self.assertEqual(converge.CONVERGED, verdict.state)
        self.assertEqual((NEW, NEW), (verdict.current, verdict.target))
        self.assertEqual([], self.checked)
        self.assertEqual(
            f"{RELEASE}:13 jobs.topology-acceptance and with.topology_revision pin "
            f"{NEW[:12]}, {RELEASE}:9 jobs.topology-publication pins {NEW[:12]}; "
            f"{TOPOLOGY} refs/heads/main observed at {NEW}",
            verdict.detail,
        )

    def test_a_call_that_is_behind_is_drift_and_is_named(self) -> None:
        for acceptance, publication, behind in (
            (OLD, OLD, [OLD]),
            (NEW, OLD, [OLD]),
            (OLD, NEW, [OLD]),
            (OLD, OLDER, [OLD, OLDER]),
        ):
            with self.subTest(acceptance=acceptance, publication=publication):
                verdict = self.evaluate(release(acceptance, publication))
                self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
                self.assertEqual((OLD, NEW), (verdict.current, verdict.target))
                self.assertEqual(behind, self.checked)
                self.assertIn(
                    f"jobs.topology-acceptance pins {acceptance[:12]}", verdict.detail
                )
                self.assertIn(
                    f"jobs.topology-publication pins {publication[:12]}",
                    verdict.detail,
                )

    def test_one_call_off_the_branch_blocks_the_binding(self) -> None:
        for acceptance in (NEW, OLD):
            with self.subTest(acceptance=acceptance):
                verdict = self.evaluate(release(acceptance, OLDER), refuse=OLDER)
                self.assertEqual(converge.BLOCKED, verdict.state)
                self.assertIn("jobs.topology-publication: ", verdict.detail)
                self.assertIn("never moves a pin backward", verdict.detail)

    def test_a_binding_without_also_says_what_it_said(self) -> None:
        at = f"{TOPOLOGY} refs/heads/main observed at {NEW}"
        where = f"{RELEASE}:13 jobs.topology-acceptance"
        # The other job's pin is not this binding's, wherever it stands.
        for text, state, detail in (
            (
                release(NEW, OLD),
                converge.CONVERGED,
                f"{where} and with.topology_revision pin {NEW[:12]}; {at}",
            ),
            (
                release(OLD, OLDER),
                converge.DRIFTED,
                f"{where} pins {OLD[:12]}; {at}",
            ),
        ):
            with self.subTest(state):
                verdict = self.evaluate(text, SINGLE)
                self.assertEqual((state, detail), (verdict.state, verdict.detail))
        verdict = self.evaluate(release(OLDER, NEW), SINGLE, refuse=OLDER)
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertEqual(
            f"binding topology-acceptance pins {OLDER[:12]}, which is not an ancestor "
            f"of {TOPOLOGY} main {NEW[:12]}; the engine never moves a pin backward or "
            "off its branch",
            verdict.detail,
        )


class ProposalTests(unittest.TestCase):
    """The pull path, on real git: one branch, one commit, one pull request."""

    BRANCH = f"l9/binding/topology-acceptance/{NEW}"

    def git(self, cwd: pathlib.Path, *arguments: str) -> str:
        completed = subprocess.run(
            ["git", "-c", "user.name=f", "-c", "user.email=f@l9.invalid"]
            + ["-c", "commit.gpgsign=false", *arguments],
            cwd=cwd,
            capture_output=True,
            check=False,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        return completed.stdout.decode("utf-8")

    def setUp(self) -> None:
        base = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-ref-grouped-git-"))
        self.addCleanup(shutil.rmtree, base, True)
        self.origin, self.work = base / "origin.git", base / "consumer"
        for path, bare in ((self.origin, ["--bare"]), (self.work, [])):
            self.git(base, "init", "-q", "--initial-branch=main", *bare, str(path))
        self.git(self.work, "remote", "add", "origin", str(self.origin))
        (self.work / RELEASE).parent.mkdir(parents=True)
        (self.work / ".l9").mkdir()

    def converge(
        self, text: str, forward: mock.Mock | None = None
    ) -> tuple[converge.Verdict, mock.Mock]:
        (self.work / RELEASE).write_bytes(text.encode())
        (self.work / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(document(GROUPED), sort_keys=False), encoding="utf-8"
        )
        self.git(self.work, "add", "--all")
        self.git(self.work, "commit", "-q", "-m", "consumer")
        self.git(self.work, "push", "-q", "origin", "HEAD:refs/heads/main")
        bindings = model.load(self.work)
        assert bindings is not None
        pull = mock.Mock(return_value={"number": 9})
        with (
            mock.patch.object(workflow_ref, "observe", return_value=NEW),
            mock.patch.object(workflow_ref, "forward", forward or mock.Mock()),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_open_proposals", return_value=[]),
        ):
            [verdict] = converge.converge(bindings, self.work, "token", dry_run=False)
        return verdict, pull

    def branches(self) -> list[str]:
        listing = self.git(self.origin, "for-each-ref", "--format=%(refname:short)")
        return listing.split()

    def test_a_half_moved_file_is_repaired_by_one_pull_request(self) -> None:
        verdict, pull = self.converge(release(NEW, OLD))
        self.assertEqual(converge.PROPOSED, verdict.state, verdict.detail)
        self.assertEqual([self.BRANCH, "main"], self.branches())
        self.assertEqual(
            "1\n", self.git(self.origin, "rev-list", "--count", f"main..{self.BRANCH}")
        )
        self.assertEqual(
            release(NEW, NEW), self.git(self.origin, "show", f"{self.BRANCH}:{RELEASE}")
        )
        pull.assert_called_once()
        body = pull.call_args.args[5]
        for label, before in (
            ("topology-acceptance.uses", NEW),
            ("topology-acceptance.with.topology_revision", NEW),
            ("topology-publication.uses", OLD),
        ):
            self.assertIn(f"| `{RELEASE} jobs.{label}` | `{before}` | `{NEW}` |", body)

    def test_a_call_that_is_no_ancestor_writes_nothing(self) -> None:
        refusal = mock.Mock(side_effect=workflow_ref.WorkflowRefError("off its branch"))
        verdict, pull = self.converge(release(OLD, OLD), refusal)
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertEqual(["main"], self.branches())
        self.assertEqual(release(OLD, OLD).encode(), (self.work / RELEASE).read_bytes())
        pull.assert_not_called()


if __name__ == "__main__":
    unittest.main()

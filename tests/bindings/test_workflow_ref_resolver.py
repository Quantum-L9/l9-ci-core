"""CI-MESH: the two workflow-ref edges onto the resolver's feedback workflow.

Founder approval 2026-12-17 (campaign cg-drain-12-16, lane CI-MESH, "real
dependency links" in the CI constellation): two consumers call
``Quantum-L9/l9-ci-debt-resolver`` ``.github/workflows/resolver-feedback.yml``
by hand-pinned SHA, and the resolver now takes that SHA as the required input
``resolver_revision`` (resolver #115). Both edges move under the binding
engine, following resolver main:

* l9-ci-debt-intelligence ``resolver-feedback-listener.yml`` job ``feedback``;
* Core itself, ``core-nightly-feedback.yml`` job ``feedback``, declared in
  Core's own ``.l9/bindings.yaml``.

Since 2026-12-29 Core calls the same workflow a second time, build-only
(``publish: false``), from ``pr-failure-harvest.yml`` job ``harvest`` (the
pull-request failure harvest, AGENTS.md section 103). It is its own admitted
edge and its own binding, ``resolver-feedback-harvest``, so the engine moves
that pin too.

These tests hold that:

* Core's policy admits exactly these four resolver edges, and refuses every
  neighbour of them by name;
* Core's own binding is the declared workflow-ref shape (call, input,
  producer-head on main, proof, auto-merge);
* Core's committed caller is a well-formed pair the engine locates, plans
  converged at its seed and moves byte-exactly;
* the intelligence caller, in its real shape (two secrets passed by name,
  never ``inherit``; an ``if:``; a seeded ``resolver_revision``), is located
  and moved the same way, with its secrets block untouched; a pin without its
  paired input still blocks;
* Core's own binding reads only the resolver as a workflow-ref producer.
"""

from __future__ import annotations

import pathlib
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
# Under test-deep discover, `tools` is tests/tools: import Core's engine by path, as
# test_workflow_ref.py does (test_ci_runtime_invariants, no dotted `tools` import).
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import converge, model, workflow_ref  # noqa: E402

CORE = "Quantum-L9/l9-ci-core"
INTELLIGENCE = "Quantum-L9/l9-ci-debt-intelligence"
RESOLVER = "Quantum-L9/l9-ci-debt-resolver"
FEEDBACK = ".github/workflows/resolver-feedback.yml"
CORE_CALLER = ".github/workflows/core-nightly-feedback.yml"
LISTENER = ".github/workflows/resolver-feedback-listener.yml"
HARVEST_CALLER = ".github/workflows/pr-failure-harvest.yml"
HARVEST_ID = "resolver-feedback-harvest"
#: A repository's own night (AGENTS.md section 113).
SELF_CALLER = ".github/workflows/self-nightly.yml"
SELF_ID = "resolver-feedback-self"
INPUT = "resolver_revision"
OLD = "9a45cb6672b28034db46c21006995b523b52f660"
# Letters included: an all-digit 40-character value is a YAML integer, not a SHA.
NEW = "5" * 39 + "e"

# (consumer, file, job, producer, workflow)
EDGES = (
    (INTELLIGENCE, LISTENER, "feedback", RESOLVER, FEEDBACK),
    (CORE, CORE_CALLER, "feedback", RESOLVER, FEEDBACK),
    (CORE, HARVEST_CALLER, "harvest", RESOLVER, FEEDBACK),
    (CORE, SELF_CALLER, "feedback", RESOLVER, FEEDBACK),
)


def declared(file: str, job: str, workflow: str = FEEDBACK) -> dict:
    return {
        "id": "resolver-feedback",
        "producer": RESOLVER,
        "channel": "v0",
        "class": "workflow-ref",
        "file": file,
        "call": {"job": job, "workflow": workflow, "input": INPUT},
        "version_source": {"kind": "producer-head", "branch": "main"},
    }


def one(consumer: str, file: str, job: str, workflow: str = FEEDBACK) -> model.Binding:
    return model.parse(
        {
            "schema": "l9.bindings/v1",
            "consumer": consumer,
            "bindings": [declared(file, job, workflow)],
        }
    ).bindings[0]


def core_bindings() -> model.Bindings:
    bindings = model.load(ROOT)
    assert bindings is not None
    return bindings


def core_workflow_refs() -> dict[str, model.Binding]:
    return {b.id: b for b in core_bindings().bindings if b.klass == model.WORKFLOW_REF}


def core_binding() -> model.Binding:
    found = core_workflow_refs()
    assert sorted(found) == ["resolver-feedback", HARVEST_ID, SELF_ID], sorted(found)
    return found["resolver-feedback"]


def harvest_binding() -> model.Binding:
    return core_workflow_refs()[HARVEST_ID]


def listener(revision: str) -> str:
    """Intelligence's resolver-feedback-listener.yml, reduced to its real shape."""
    return (
        "name: RESOLVER Feedback Listener\n"
        "on:\n"
        "  workflow_run:\n"
        '    workflows: ["L9 Lint and Test"]\n'
        "    types: [completed]\n"
        "permissions:\n  contents: read\n  actions: read\n"
        "jobs:\n"
        "  feedback:\n"
        "    if: github.event.workflow_run.conclusion == 'failure'\n"
        f"    uses: {RESOLVER}/{FEEDBACK}@{revision}\n"
        "    with:\n"
        "      run-id: ${{ github.event.workflow_run.id }}\n"
        "      attempt-number: ${{ github.event.workflow_run.run_attempt }}\n"
        f"      {INPUT}: {revision}\n"
        # Exactly the two secrets the called workflow requires, by name.
        "    secrets:\n"
        "      L9_FEEDBACK_TOKEN: ${{ secrets.L9_FEEDBACK_TOKEN }}\n"
        "      L9_FEEDBACK_PSEUDONYM_KEY: ${{ secrets.L9_FEEDBACK_PSEUDONYM_KEY }}\n"
    )


def workspace(test: unittest.TestCase, files: dict[str, str]) -> pathlib.Path:
    root = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-ref-resolver-"))
    test.addCleanup(shutil.rmtree, root, True)
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(text.encode("utf-8"))
    return root


class AdmissionTests(unittest.TestCase):
    def test_cores_policy_lists_each_resolver_edge_once(self) -> None:
        policy = yaml.safe_load(
            (ROOT / ".l9" / "binding-defaults.yaml").read_text(encoding="utf-8")
        )
        listed = [
            (e["consumer"], e["file"], e["job"], e["producer"], e["workflow"])
            for e in policy["workflow_refs"]
        ]
        onto_resolver = [edge for edge in listed if edge[3] == RESOLVER]
        self.assertEqual(sorted(EDGES), sorted(onto_resolver))
        self.assertEqual(len(set(listed)), len(listed), "an edge is listed twice")

    def test_each_resolver_edge_is_admitted(self) -> None:
        for consumer, file, job, _, _ in EDGES:
            with self.subTest(consumer=consumer):
                workflow_ref.admitted(consumer, one(consumer, file, job))

    def test_every_neighbouring_edge_is_refused_by_name(self) -> None:
        consumers = {edge[0] for edge in EDGES}
        files = {edge[1] for edge in EDGES}
        for consumer, file, job, _, _ in EDGES:
            neighbours = [(c, file, job) for c in consumers if c != consumer]
            neighbours += [(consumer, f, job) for f in files if f != file]
            neighbours += [
                (consumer, file, "other"),
                ("Quantum-L9/l9-ci-debt-lsp", file, job),
            ]
            admitted = {edge[:3] for edge in EDGES}
            for edge in neighbours:
                if edge in admitted:
                    # Core's two `feedback` jobs are each other's neighbour.
                    continue
                with self.subTest(edge=edge):
                    with self.assertRaisesRegex(
                        workflow_ref.WorkflowRefError, "not admitted"
                    ):
                        workflow_ref.admitted(edge[0], one(*edge))

    def test_another_resolver_workflow_is_refused(self) -> None:
        consumer, file, job, _, _ = EDGES[0]
        other = one(consumer, file, job, ".github/workflows/l9-lint-test.yml")
        with self.assertRaisesRegex(workflow_ref.WorkflowRefError, "not admitted"):
            workflow_ref.admitted(consumer, other)


class CoreDeclarationTests(unittest.TestCase):
    def test_the_self_nights_call_is_bound_and_pinned_as_the_others_are(self) -> None:
        binding = core_workflow_refs()[SELF_ID]
        self.assertEqual((RESOLVER, SELF_CALLER), (binding.producer, binding.file))
        assert binding.call is not None
        self.assertEqual(
            ("feedback", FEEDBACK, INPUT),
            (binding.call.job, binding.call.workflow, binding.call.input),
        )
        workflow_ref.admitted(CORE, binding)
        pins = {
            workflow_ref.locate(ROOT, bound).revision
            for bound in core_workflow_refs().values()
        }
        self.assertEqual(1, len(pins))

    def test_core_declares_the_resolver_edge_auto_merged_with_its_proof(self) -> None:
        self.assertEqual(CORE, core_bindings().consumer)
        binding = core_binding()
        self.assertEqual(RESOLVER, binding.producer)
        self.assertEqual(CORE_CALLER, binding.file)
        assert binding.call is not None
        self.assertEqual(
            ("feedback", FEEDBACK, INPUT),
            (binding.call.job, binding.call.workflow, binding.call.input),
        )
        assert binding.version_source is not None
        self.assertEqual(
            (model.PRODUCER_HEAD, "main"),
            (binding.version_source.kind, binding.version_source.branch),
        )
        self.assertTrue(binding.policy.auto_merge)
        self.assertTrue(binding.policy.requires_proof)
        self.assertEqual(".github/workflows/org-ci.yml", binding.proof)
        self.assertTrue((ROOT / str(binding.proof)).is_file())

    def test_core_reads_only_the_resolver_as_a_workflow_ref_producer(self) -> None:
        self.assertEqual([RESOLVER], workflow_ref.producers(core_bindings()))


class CoreCallerTests(unittest.TestCase):
    def test_the_committed_caller_is_one_agreeing_full_sha_pair(self) -> None:
        pin = workflow_ref.locate(ROOT, core_binding())
        self.assertRegex(pin.revision, r"^[0-9a-f]{40}$")
        text = (ROOT / CORE_CALLER).read_text(encoding="utf-8")
        self.assertEqual(1, text.count(f"{RESOLVER}/{FEEDBACK}@"))
        self.assertEqual(2, text.count(pin.revision))

    def test_the_nightly_caller_states_where_the_failure_was_seen(self) -> None:
        """The opt-in is the literal true; the build-only caller does not send it."""
        text = (ROOT / CORE_CALLER).read_text(encoding="utf-8")
        self.assertEqual(1, text.count("      include-observed-stage: true\n"))
        harvest = (ROOT / HARVEST_CALLER).read_text(encoding="utf-8")
        self.assertNotIn("include-observed-stage", harvest)

    def test_the_committed_caller_plans_converged_at_its_seed(self) -> None:
        seed = workflow_ref.locate(ROOT, core_binding()).revision
        with (
            mock.patch.object(workflow_ref, "observe", return_value=seed),
            mock.patch.object(workflow_ref, "forward") as forward,
        ):
            verdict = converge.evaluate(core_binding(), ROOT, None, consumer=CORE)
        self.assertEqual(converge.CONVERGED, verdict.state, verdict.detail)
        forward.assert_not_called()

    def test_an_advanced_head_drifts_and_moves_both_values_byte_exactly(self) -> None:
        original = (ROOT / CORE_CALLER).read_text(encoding="utf-8")
        seed = workflow_ref.locate(ROOT, core_binding()).revision
        root = workspace(self, {CORE_CALLER: original})
        with (
            mock.patch.object(workflow_ref, "observe", return_value=NEW),
            mock.patch.object(workflow_ref, "forward"),
        ):
            verdict = converge.evaluate(core_binding(), root, None, consumer=CORE)
        self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
        self.assertEqual((seed, NEW), (verdict.current, verdict.target))
        self.assertEqual(2, workflow_ref.rewrite(root, core_binding(), NEW))
        self.assertEqual(
            original.replace(seed, NEW).encode(), (root / CORE_CALLER).read_bytes()
        )
        self.assertEqual(0, workflow_ref.rewrite(root, core_binding(), NEW))


class HarvestCallerTests(unittest.TestCase):
    """Core's second, build-only caller moves under the engine like the first."""

    def test_core_declares_the_harvest_edge_like_the_nightly_one(self) -> None:
        binding, nightly = harvest_binding(), core_binding()
        self.assertEqual(RESOLVER, binding.producer)
        self.assertEqual(HARVEST_CALLER, binding.file)
        assert binding.call is not None and nightly.call is not None
        self.assertEqual(
            ("harvest", FEEDBACK, INPUT),
            (binding.call.job, binding.call.workflow, binding.call.input),
        )
        self.assertEqual(nightly.version_source, binding.version_source)
        self.assertEqual(nightly.policy, binding.policy)
        self.assertEqual(nightly.proof, binding.proof)
        workflow_ref.admitted(CORE, binding)

    def test_the_committed_harvest_caller_is_one_agreeing_full_sha_pair(self) -> None:
        pin = workflow_ref.locate(ROOT, harvest_binding())
        self.assertRegex(pin.revision, r"^[0-9a-f]{40}$")
        document = yaml.safe_load((ROOT / HARVEST_CALLER).read_text(encoding="utf-8"))
        job = document["jobs"]["harvest"]
        self.assertEqual(f"{RESOLVER}/{FEEDBACK}@{pin.revision}", job["uses"])
        self.assertEqual(pin.revision, job["with"][INPUT])

    def test_the_harvest_caller_plans_converged_at_its_seed(self) -> None:
        seed = workflow_ref.locate(ROOT, harvest_binding()).revision
        with (
            mock.patch.object(workflow_ref, "observe", return_value=seed),
            mock.patch.object(workflow_ref, "forward") as forward,
        ):
            verdict = converge.evaluate(harvest_binding(), ROOT, None, consumer=CORE)
        self.assertEqual(converge.CONVERGED, verdict.state, verdict.detail)
        forward.assert_not_called()

    def test_an_advanced_head_moves_the_harvest_pair_and_nothing_else(self) -> None:
        original = (ROOT / HARVEST_CALLER).read_text(encoding="utf-8")
        nightly = (ROOT / CORE_CALLER).read_text(encoding="utf-8")
        seed = workflow_ref.locate(ROOT, harvest_binding()).revision
        root = workspace(self, {HARVEST_CALLER: original, CORE_CALLER: nightly})
        self.assertEqual(2, workflow_ref.rewrite(root, harvest_binding(), NEW))
        moved = (root / HARVEST_CALLER).read_text(encoding="utf-8")
        # Only the uses: ref and the paired input: the header comment names no SHA.
        self.assertEqual(2, original.count(seed))
        self.assertEqual(original.replace(seed, NEW), moved)
        # The build-only literal and the other caller are untouched.
        self.assertIn("      publish: false\n", moved)
        self.assertEqual(nightly.encode(), (root / CORE_CALLER).read_bytes())


class IntelligenceCallerTests(unittest.TestCase):
    def test_the_listener_pair_is_located_and_moved(self) -> None:
        binding = one(INTELLIGENCE, LISTENER, "feedback")
        root = workspace(self, {LISTENER: listener(OLD)})
        self.assertEqual(OLD, workflow_ref.locate(root, binding).revision)
        self.assertEqual(2, workflow_ref.rewrite(root, binding, NEW))
        self.assertEqual(listener(NEW).encode(), (root / LISTENER).read_bytes())
        moved = (root / LISTENER).read_text(encoding="utf-8")
        # Both references moved together, and nothing else: the named secrets
        # and the condition are exactly as they were.
        self.assertEqual(2, moved.count(NEW))
        self.assertNotIn(OLD, moved)
        self.assertIn("L9_FEEDBACK_TOKEN: ${{ secrets.L9_FEEDBACK_TOKEN }}", moved)
        self.assertNotIn("inherit", moved)

    def test_the_fixture_matches_intelligences_named_secrets(self) -> None:
        text = listener(OLD)
        self.assertNotIn("secrets: inherit", text)
        for name in ("L9_FEEDBACK_TOKEN", "L9_FEEDBACK_PSEUDONYM_KEY"):
            self.assertIn(f"      {name}: ${{{{ secrets.{name} }}}}\n", text)

    def test_the_hand_pin_without_its_input_blocks(self) -> None:
        """A caller whose pin lost its paired ``resolver_revision`` is refused and
        left byte-for-byte as it was. Intelligence's listener is seeded today;
        this holds the refusal should the input ever be dropped by hand."""
        binding = one(INTELLIGENCE, LISTENER, "feedback")
        unseeded = listener(OLD).replace(f"      {INPUT}: {OLD}\n", "")
        root = workspace(self, {LISTENER: unseeded})
        with self.assertRaisesRegex(workflow_ref.WorkflowRefError, "missing"):
            workflow_ref.rewrite(root, binding, NEW)
        self.assertEqual(unseeded.encode(), (root / LISTENER).read_bytes())


if __name__ == "__main__":
    unittest.main()

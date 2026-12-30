"""NODE-MESH: the admitted workflow-ref edges between EIE, CEG and Constellation.Gate.

Founder approval 2026-12-17 (campaign cg-drain-12-16): each node's ``l9-release.yml``
calls the acceptance workflow of each other node, and the binding follows that
producer's main head, exactly like Meta's Topology edge. These tests hold that:

* Core's policy admits exactly these four edges beside Meta's, and nothing near them;
* edges 1 and 6 are withheld until CEG holds their producers (CEG #791), and the
  EIE attribution that would make them resolve today stays refused;
* one consumer file carries two calls (to two different producer workflows) and each
  binding locates and moves only its own pair, leaving the other byte-exact;
* the one-call rule still refuses a second call of the same producer workflow;
* two consumers calling the same Gate workflow are located independently;
* the producer read token covers both producers of one consumer.
"""

from __future__ import annotations

import pathlib
import shutil
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
# Under test-deep discover, `tools` is tests/tools: import Core's engine by path, as
# test_workflow_ref.py does (test_ci_runtime_invariants, no dotted `tools` import).
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import model, workflow_ref  # noqa: E402

RELEASE = ".github/workflows/l9-release.yml"
# CTO ruling 2026-12-18 (option A): CEG calls Gate from its own seam workflow, not
# from l9-release.yml, whose release runs only on a manual production dispatch.
NODE_SEAM = ".github/workflows/node-seam-acceptance.yml"
EIE = "Quantum-L9/Enrichment.Inference.Engine"
CEG = "Quantum-L9/Cognitive.Engine.Graphs"
GATE = "Quantum-L9/Constellation.Gate"
NODES = (EIE, CEG, GATE)
OLD = "4806492b203f8a701c6d32f1c16988b79636b0de"
# Letters included: an all-digit 40-character value is a YAML integer, not a SHA.
OTHER = "b" * 40
NEW = "5" * 39 + "e"

# (consumer, job, producer, workflow): every edge lives in the consumer's RELEASE,
# except the one FILES names.
MESH = (
    (EIE, "gate-acceptance", GATE, ".github/workflows/accept-node-seam.yml"),
    (CEG, "eie-acceptance", EIE, ".github/workflows/accept-eie-ceg.yml"),
    (CEG, "gate-seam-acceptance", GATE, ".github/workflows/accept-node-seam.yml"),
    (GATE, "eie-acceptance", EIE, ".github/workflows/accept-gate-seam.yml"),
)
#: Edges 1 and 6, withheld (Master CTO ruling 2026-12-18, option (b)) until CEG main
#: holds their producer workflows (CEG #791). Re-add them to MESH and to Core's
#: policy then, naming CEG as producer.
WITHHELD = (
    (EIE, "ceg-acceptance", CEG, ".github/workflows/accept-eie-ceg.yml"),
    (GATE, "ceg-acceptance", CEG, ".github/workflows/accept-gate-seam.yml"),
)
# CI-MESH (campaign cg-drain-12-16): the two callers of the resolver's feedback
# workflow, admitted beside the mesh (consumer, file, job, producer, workflow),
# and Core's second, build-only caller (pull-request failure harvest, 2026-12-29).
RESOLVER_EDGES = (
    (
        "Quantum-L9/l9-ci-debt-intelligence",
        ".github/workflows/resolver-feedback-listener.yml",
        "feedback",
        "Quantum-L9/l9-ci-debt-resolver",
        ".github/workflows/resolver-feedback.yml",
    ),
    (
        "Quantum-L9/l9-ci-core",
        ".github/workflows/core-nightly-feedback.yml",
        "feedback",
        "Quantum-L9/l9-ci-debt-resolver",
        ".github/workflows/resolver-feedback.yml",
    ),
    (
        "Quantum-L9/l9-ci-core",
        ".github/workflows/pr-failure-harvest.yml",
        "harvest",
        "Quantum-L9/l9-ci-debt-resolver",
        ".github/workflows/resolver-feedback.yml",
    ),
    (
        "Quantum-L9/l9-ci-core",
        ".github/workflows/self-nightly.yml",
        "feedback",
        "Quantum-L9/l9-ci-debt-resolver",
        ".github/workflows/resolver-feedback.yml",
    ),
)
# The Governance caller pilot (2026-12-29): one consumer's `pr` job, admitted with
# version_source callee-last-change (tests/bindings/test_workflow_ref_callee.py).
GOVERNANCE_PILOT = (
    "Quantum-L9/l9-ci-debt-intelligence",
    ".github/workflows/governance.yml",
    "pr",
    "Quantum-L9/.github",
    ".github/workflows/governance-pr.yml",
)
#: The same two calls attributed to EIE, which holds same-named workflows today.
#: Edge 6 so attributed would be a second call of EIE accept-gate-seam.yml in Gate's
#: release (blocking edge 5), and edge 1 would make EIE its own producer.
MISATTRIBUTED = (
    (EIE, "ceg-acceptance", EIE, ".github/workflows/accept-eie-ceg.yml"),
    (GATE, "ceg-acceptance", EIE, ".github/workflows/accept-gate-seam.yml"),
)
#: The consumer file of an edge whose call is not in RELEASE, by job.
FILES = {"gate-seam-acceptance": NODE_SEAM}


def file_of(job: str) -> str:
    return FILES.get(job, RELEASE)


META = (
    "Quantum-L9/l9-meta-injector",
    ".github/workflows/release.yml",
    "topology-acceptance",
    "Quantum-L9/l9-constellation-topology",
    ".github/workflows/accept-fed-packets.yml",
)
# Meta's second Topology call: the publication pin (Founder ruling 2026-12-21).
META_PUBLICATION = (
    "Quantum-L9/l9-meta-injector",
    ".github/workflows/release.yml",
    "topology-publication",
    "Quantum-L9/l9-constellation-topology",
    ".github/workflows/compile.yml",
)


def binding(job: str, producer: str, workflow: str) -> dict:
    return {
        "id": job,
        "producer": producer,
        "channel": "v0",
        "class": "workflow-ref",
        "file": file_of(job),
        "call": {"job": job, "workflow": workflow, "input": "producer_revision"},
        "version_source": {"kind": "producer-head", "branch": "main"},
    }


def parse(consumer: str, *declared: dict) -> model.Bindings:
    return model.parse(
        {"schema": "l9.bindings/v1", "consumer": consumer, "bindings": list(declared)}
    )


def one(consumer: str, job: str, producer: str, workflow: str) -> model.Binding:
    return parse(consumer, binding(job, producer, workflow)).bindings[0]


def call(job: str, producer: str, workflow: str, revision: str) -> str:
    return (
        f"  {job}:\n"
        "    needs: [candidate]\n"
        f"    uses: {producer}/{workflow}@{revision}\n"
        "    with:\n"
        f"      producer_revision: {revision}\n"
    )


def release(*calls: str) -> str:
    """A node's l9-release.yml, reduced: a candidate job and its acceptance calls."""
    return (
        "name: L9 Release\n"
        "on:\n  push:\n    tags: ['v*']\n"
        "jobs:\n"
        "  candidate:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo candidate\n" + "".join(calls)
    )


def workspace(test: unittest.TestCase, text: str, file: str = RELEASE) -> pathlib.Path:
    root = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-ref-mesh-"))
    test.addCleanup(shutil.rmtree, root, True)
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / file).write_bytes(text.encode("utf-8"))
    return root


class MeshAdmissionTests(unittest.TestCase):
    def test_cores_policy_lists_exactly_meta_the_four_mesh_and_the_resolver_edges(
        self,
    ) -> None:
        """Meta's two Topology edges (acceptance and publication), the four admitted
        mesh edges, CI-MESH's two resolver edges, Core's harvest edge onto the same
        resolver workflow and the Governance caller pilot: ten, nothing else. Edges 1
        and 6 stay withheld (WITHHELD).

        The resolver edges are held in detail by test_workflow_ref_resolver.py.
        """
        policy = yaml.safe_load(
            (ROOT / ".l9" / "binding-defaults.yaml").read_text(encoding="utf-8")
        )
        listed = {
            (e["consumer"], e["file"], e["job"], e["producer"], e["workflow"])
            for e in policy["workflow_refs"]
        }
        expected = (
            {META, META_PUBLICATION, GOVERNANCE_PILOT}
            | {(c, file_of(j), j, p, w) for c, j, p, w in MESH}
            | set(RESOLVER_EDGES)
        )
        self.assertEqual(expected, listed)
        self.assertEqual(11, len(policy["workflow_refs"]))
        # Every other edge follows its producer's branch head.
        self.assertEqual(
            {GOVERNANCE_PILOT[0]: "callee-last-change"},
            {
                e["consumer"]: e["version_source"]
                for e in policy["workflow_refs"]
                if "version_source" in e
            },
        )
        for consumer, job, producer, workflow in WITHHELD:
            self.assertNotIn((consumer, file_of(job), job, producer, workflow), listed)

    def test_each_mesh_edge_is_admitted(self) -> None:
        for consumer, job, producer, workflow in MESH:
            with self.subTest(consumer=consumer, job=job):
                workflow_ref.admitted(consumer, one(consumer, job, producer, workflow))

    def test_every_neighbouring_edge_is_refused_by_name(self) -> None:
        admitted = set(MESH)
        jobs = {job for _, job, _, _ in MESH}
        workflows = {workflow for _, _, _, workflow in MESH}
        refused = 0
        for consumer, job, producer, workflow in MESH:
            neighbours = (
                [(c, job, producer, workflow) for c in NODES]
                + [(consumer, j, producer, workflow) for j in jobs]
                + [(consumer, job, p, workflow) for p in NODES]
                + [(consumer, job, producer, w) for w in workflows]
            )
            for edge in neighbours:
                if edge in admitted:
                    continue
                refused += 1
                with self.subTest(edge=edge):
                    with self.assertRaisesRegex(
                        workflow_ref.WorkflowRefError, "not admitted"
                    ):
                        workflow_ref.admitted(edge[0], one(*edge))
        self.assertGreater(refused, 0)

    def test_edges_1_and_6_are_withheld_and_never_attributed_to_eie(self) -> None:
        for consumer, job, producer, workflow in WITHHELD + MISATTRIBUTED:
            with self.subTest(consumer=consumer, job=job, producer=producer):
                with self.assertRaisesRegex(
                    workflow_ref.WorkflowRefError, "not admitted"
                ):
                    workflow_ref.admitted(
                        consumer, one(consumer, job, producer, workflow)
                    )

    def test_cegs_gate_call_is_admitted_in_its_seam_workflow_only(self) -> None:
        """Option A: CEG's call of Gate is admitted in node-seam-acceptance.yml, and
        the same call in l9-release.yml (manual production dispatch only) is not."""
        job, producer, workflow = (
            "gate-seam-acceptance",
            GATE,
            ".github/workflows/accept-node-seam.yml",
        )
        workflow_ref.admitted(CEG, one(CEG, job, producer, workflow))
        in_release = binding(job, producer, workflow)
        in_release["file"] = RELEASE
        with self.assertRaisesRegex(workflow_ref.WorkflowRefError, "not admitted"):
            workflow_ref.admitted(CEG, parse(CEG, in_release).bindings[0])

    def test_a_mesh_edge_in_another_file_or_from_core_is_refused(self) -> None:
        consumer, job, producer, workflow = MESH[0]
        elsewhere = binding(job, producer, workflow)
        elsewhere["file"] = ".github/workflows/release.yml"
        with self.assertRaisesRegex(workflow_ref.WorkflowRefError, "not admitted"):
            workflow_ref.admitted(consumer, parse(consumer, elsewhere).bindings[0])
        # Core is never a workflow-ref producer: that is core-ref's edge. The model
        # refuses such a declaration outright, so admission never sees one.
        with self.assertRaises(model.BindingsInvalid):
            parse(consumer, binding(job, model.CORE_REPOSITORY, workflow))


class MeshLocateTests(unittest.TestCase):
    def test_two_calls_in_one_file_each_move_only_their_own_pair(self) -> None:
        (_, job_a, producer_a, workflow_a), (_, job_b, producer_b, workflow_b) = MESH[
            :2
        ]
        text = release(
            call(job_a, producer_a, workflow_a, OLD),
            call(job_b, producer_b, workflow_b, OTHER),
        )
        root = workspace(self, text)
        first = one(EIE, job_a, producer_a, workflow_a)
        second = one(EIE, job_b, producer_b, workflow_b)
        self.assertEqual(OLD, workflow_ref.locate(root, first).revision)
        self.assertEqual(OTHER, workflow_ref.locate(root, second).revision)
        self.assertEqual(2, workflow_ref.rewrite(root, first, NEW))
        expected = release(
            call(job_a, producer_a, workflow_a, NEW),
            call(job_b, producer_b, workflow_b, OTHER),
        )
        self.assertEqual(expected.encode(), (root / RELEASE).read_bytes())
        self.assertEqual(2, workflow_ref.rewrite(root, second, NEW))
        both = release(
            call(job_a, producer_a, workflow_a, NEW),
            call(job_b, producer_b, workflow_b, NEW),
        )
        self.assertEqual(both.encode(), (root / RELEASE).read_bytes())

    def test_a_second_call_of_the_same_producer_workflow_is_still_refused(self) -> None:
        _, job, producer, workflow = MESH[0]
        text = release(
            call(job, producer, workflow, OLD),
            call("again", producer, workflow, OLD),
        )
        root = workspace(self, text)
        with self.assertRaisesRegex(
            workflow_ref.WorkflowRefError, "jobs.again also calls"
        ):
            workflow_ref.rewrite(root, one(EIE, job, producer, workflow), NEW)
        self.assertEqual(text.encode(), (root / RELEASE).read_bytes())

    def test_two_consumers_of_one_gate_workflow_are_located_independently(self) -> None:
        shared = [edge for edge in MESH if edge[2] == GATE]
        self.assertEqual(2, len(shared))
        self.assertEqual(1, len({workflow for _, _, _, workflow in shared}))
        for index, (consumer, job, producer, workflow) in enumerate(shared):
            revision = (OLD, OTHER)[index]
            with self.subTest(consumer=consumer):
                root = workspace(
                    self, release(call(job, producer, workflow, revision)), file_of(job)
                )
                pinned = one(consumer, job, producer, workflow)
                self.assertEqual(revision, workflow_ref.locate(root, pinned).revision)

    def test_a_pair_that_disagrees_or_floats_still_blocks(self) -> None:
        _, job, producer, workflow = MESH[1]
        pinned = one(CEG, job, producer, workflow)
        split = release(call(job, producer, workflow, OLD)).replace(
            f"producer_revision: {OLD}", f"producer_revision: {OTHER}"
        )
        floating = release(call(job, producer, workflow, "main"))
        for text, reason in (
            (split, "pair must agree"),
            (floating, "only a full 40-hex"),
        ):
            with self.subTest(reason):
                root = workspace(self, text)
                with self.assertRaisesRegex(workflow_ref.WorkflowRefError, reason):
                    workflow_ref.rewrite(root, pinned, NEW)
                self.assertEqual(text.encode(), (root / RELEASE).read_bytes())


class MeshProducersTests(unittest.TestCase):
    def test_each_node_reads_each_of_its_producers(self) -> None:
        for node in NODES:
            edges = [edge for edge in MESH if edge[0] == node]
            bindings = parse(node, *(binding(j, p, w) for _, j, p, w in edges))
            with self.subTest(node=node):
                self.assertEqual(
                    sorted(p for _, _, p, _ in edges), workflow_ref.producers(bindings)
                )


if __name__ == "__main__":
    unittest.main()

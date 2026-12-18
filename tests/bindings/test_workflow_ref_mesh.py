"""NODE-MESH: the six workflow-ref edges between EIE, CEG and Constellation.Gate.

Founder approval 2026-12-17 (campaign cg-drain-12-16): each node's ``l9-release.yml``
calls the acceptance workflow of each other node, and the binding follows that
producer's main head, exactly like Meta's Topology edge. These tests hold that:

* Core's policy admits exactly these six edges beside Meta's, and nothing near them;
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
    (EIE, "ceg-acceptance", CEG, ".github/workflows/accept-eie-ceg.yml"),
    (EIE, "gate-acceptance", GATE, ".github/workflows/accept-node-seam.yml"),
    (CEG, "eie-acceptance", EIE, ".github/workflows/accept-eie-ceg.yml"),
    (CEG, "gate-seam-acceptance", GATE, ".github/workflows/accept-node-seam.yml"),
    (GATE, "eie-acceptance", EIE, ".github/workflows/accept-gate-seam.yml"),
    (GATE, "ceg-acceptance", CEG, ".github/workflows/accept-gate-seam.yml"),
)
# CI-MESH (campaign cg-drain-12-16): the two callers of the resolver's feedback
# workflow, admitted beside the mesh (consumer, file, job, producer, workflow).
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
)
#: The consumer file of an edge whose call is not in RELEASE, by job.
FILES = {"gate-seam-acceptance": NODE_SEAM}


def file_of(job: str) -> str:
    return FILES.get(job, RELEASE)



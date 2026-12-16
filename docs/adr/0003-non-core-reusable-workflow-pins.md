# 0003. Non-Core reusable-workflow pins converge through Core's binding engine

Status: Proposed

## Context

Founder ruling 2026-12-16: no more hand pinning. l9-meta-injector's
`release.yml` job `topology-acceptance` calls
`Quantum-L9/l9-constellation-topology/.github/workflows/accept-fed-packets.yml`
at a full SHA and passes the same SHA as `topology_revision` (Meta ADR-116).
Both were moved by hand. The binding engine's `core-ref` class rewrites `uses:`
pins, but only Core's own, to the revision Core main qualified. Topology
publishes no qualified release channel for this workflow.

## Decision

Add a sibling binding class, `workflow-ref` (`tools/l9_bindings/workflow_ref.py`),
inside the existing engine. No new orchestrator, schedule or merge path.

1. A consumer declares the call (`file`, `call.job`, `call.workflow`) and the
   same-revision input (`call.input`) in its `.l9/bindings.yaml`.
2. The target is `version_source: {kind: producer-head, branch: <name>}`: the
   producer branch head observed by `git ls-remote` at converge time, recorded
   in the verdict and the pull request. The current pin must be its ancestor.
3. Both values move together to the exact 40-hex SHA. Anything ambiguous or
   unpaired blocks by name; an unchanged head writes nothing.
4. **Trust boundary (narrowest version):** only an edge Core lists in
   `.l9/binding-defaults.yaml` `workflow_refs` may move. Core is never a
   producer of this class (`core-ref` owns it). The class is not an auto-merge
   default; a consumer may opt in with `auto_merge: true`, which the MC-A545
   gate then judges unchanged.
5. `core-ref` behavior is unchanged.

## Open decisions (Core maintainers)

- Which non-Core producers are admissible in general, and whether admission
  stays per edge in Core policy or moves to the producer (for example a
  producer-side declaration that a workflow may be called).
- Whether `producer-head` (an unqualified branch head) is acceptable beyond
  this first use, or a producer must publish a qualified source.
- Whether `workflow-ref` joins the MC-A545 auto-merge defaults.

## Consequences

The first use is Meta's Topology pin. Meta's existing Topology acceptance
workflow remains the gate on the proposal. Adding a producer is a reviewed
change to Core policy.

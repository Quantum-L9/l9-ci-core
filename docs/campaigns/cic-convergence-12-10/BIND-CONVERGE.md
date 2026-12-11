# BIND-CONVERGE — a contract binding may carry its coupled lock

Brief-SHA256: 4aa8e85f9234c0c1faa2904e712819afd38a98eb466769fe128d1c1478dfcb1d

Lane repository: `Quantum-L9/l9-ci-core` (base `main` @ `840f94d3`), extended
by the lane owner (CTO-CI+META) for this engine change only.
Authority: `l9.projection/coding-agent-execution@1`, bundle `acbd296b0714`,
`Quantum-L9/.github` @ `8dfbd788` (BOUND, current at fetch).

## Problem (Core `main` @ `840f94d3`)

A consumer can pin one release in several carriers. Cursor-Governance pins
`Quantum-L9/l9-graphiti-memory` in `ops/config/memory-binding.json` (the
contract document), in `pyproject.toml` (`l9-graphite-memory==X`, twice) and in
`uv.lock`. Today `l9.bindings/v1` makes these mutually exclusive:

- `tools/l9_bindings/model.py` `_check_class`: a `contract` refuses `lock`
  ("names a file, not a lock or target"), and a `library` refuses `file`.
- `tools/l9_bindings/converge.py` apply loop: `library` runs the refresh,
  everything else rewrites fields; never both.

So the engine's contract pull request moves the document and leaves the lock
on the previous release. A person must add a follow-up commit on the engine's
`l9/binding/<id>/<version>` branch, which is the manual pin work the founder's
AUTONOMOUS DELIVERY LIFECYCLE directive removes.

## Change (additive to `l9.bindings/v1`; Core owns the schema)

1. `model.py`: a `contract` may declare `lock`, `package` and `refresh`, all
   three or none. A partial triple is refused and names what is missing. The
   refresh must name `{package}`, the same rule as `library`. `environment`,
   `auto_merge` and the proof requirement on a contract are unchanged.
2. `converge.py` `evaluate`: for a coupled contract, after the field checks,
   a lock that does not pin the channel head (version or commit, `_satisfied`)
   is `drifted`. A document at the head over a stale lock is never
   `converged`.
3. `converge.py` apply loop: whenever a binding declares a refresh it runs
   first and is read back (the existing library guard). Then a contract's
   fields are rewritten. Both land on the one branch in one commit, so one
   pull request carries every carrier. A refresh that fails, or that leaves
   the wrong version, blocks before any field moves.
4. `apply.py` is unchanged: `refresh` still refuses a binding with no lock
   ("not a library binding").
5. `.l9/bindings.schema.json`: `dependentRequired` makes the triple all or
   none. A `refresh` is still refused on `deployed`. The `lock` and `package`
   descriptions name the coupled contract.

## Acceptance

- A coupled contract parses, and so does the schema. Each partial triple is
  refused by both. A refresh without `{package}`, a target, `auto_merge` and a
  missing proof are each still refused.
- Evaluate: stale lock with document at the head is `drifted`; stale document
  with lock at the head is `drifted`; both at the head is `converged`; an
  absent declared lock is `blocked`.
- Converge: one pull request whose single commit moves the manifest, the lock
  and the document. The body records the command and the rewrite, and the
  table carries the `lock` row and the field rows. No auto-merge.
- A stale refresh blocks with the document untouched and nothing pushed. A
  failing refresh blocks and quotes the command.
- No existing test is edited, skipped or weakened. The new cases are appended
  to `tests/bindings/test_converge_git.py`, which is already in self-ci's
  frozen census.

## Out of scope (census gaps, recorded with the lane owner)

- (a) YAML workflow refs: Meta → Topology `compile.yml` `meta_ref`, and Core
  `uses:@sha`. The contract writer stays JSON-only.
- (c) vendored bytes: Core binary locks in CG, and the Topology schema in Meta.
- (d) producers with no channel release: Core `release-core.json`, and
  conformance.
- The consumer-side refresh script (Cursor-Governance) is routed by the lane
  owner after this merges.

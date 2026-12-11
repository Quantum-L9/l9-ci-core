# BIND-CONVERGE — a uv git source converges by commit, not version

Brief-SHA256: 4aa8e85f9234c0c1faa2904e712819afd38a98eb466769fe128d1c1478dfcb1d

Lane repository: `Quantum-L9/l9-ci-core` (base `main` @ `56e9c493`). Authorized
by the lane owner (CTO-CI+META) as a FIX-FIRST defect fix.
Authority: `l9.projection/coding-agent-execution@1`, bundle `acbd296b0714`.

## Defect (Core `main` @ `56e9c493`)

`tools/l9_bindings/locks.py` `_uv` returned only `version` for a uv lock entry,
and `converge._satisfied` accepted that pin when it equalled the release
version or the release commit. For a git source, the version is not the pin:
a branch or an untagged commit can declare the next release's version before
that release is tagged.

Observed case: `l9-ci-debt-intelligence` and `l9-ci-debt-lsp` lock
`l9-ci 2.1.0` at SDK main `65bb58a4`. That commit is an ancestor of `v2.1.0`,
which peels to `2b5e8bd8`. The engine would report both consumers
**converged**, so no pull request would ever move them to the release.

Classification (rule 95): product defect in Core.

## Fix

- `locks._uv` reads the `#<commit>` fragment of a `source = { git = ... }`
  entry and returns that commit as the pin. A git source without a resolved
  commit is `LockUnreadable` (fail closed). An index or path source keeps its
  version.
- `converge._satisfied` compares a commit pin (40-hex, `locks.is_commit`) only
  with `identity.commit`, and a version pin only with `identity.version`.
- Hash-locked requirements archives already returned the commit and are
  unchanged. The Gate_SDK consumers (CEG and EIE uv git `tag=v1#5c1cfc20`;
  Gate requirements archive `5c1cfc20`) stay converged, because `5c1cfc20` is
  the v1.3.4 release commit.

## Acceptance

`tests/bindings/test_units.py` `UvGitSourceTests` (appended; no existing test
edited) covers:

- a git source reads as its commit, including a tag-following source;
- an index source reads as its version;
- a git source with no commit is unreadable;
- lock at `65bb58a4` declaring 2.1.0 against release `2b5e8bd8` is
  **DRIFTED**;
- lock at `2b5e8bd8` is CONVERGED;
- `_satisfied` truth table.

## Consumers

- `l9-ci-debt-lsp`: after this merges, a one-file `.l9/bindings.yaml` (library
  `l9-ci`, channel v2) in its own PR.
- `l9-ci-debt-intelligence` stays a hand rebind (REM) for v2.1.0. Besides
  `pyproject.toml:27` and `uv.lock`, it carries the SDK revision in places no
  class rewrites:
  - `src/l9_debt_intelligence/compilation/regression.py:19` `SDK_REVISION`;
  - `tests/compilation/test_reference_pipeline.py:183`;
  - the workflow pin `.github/workflows/l9-lint-test-node.yml:54`.

  Moving those needs the deferred `carriers` design (recorded in
  `Quantum-L9/l9-repo-template` `docs/campaigns/bind-converge/lanes/BIND-CONVERGE-l9-repo-template.md`).

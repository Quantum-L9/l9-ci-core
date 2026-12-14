# The whole test suite runs nightly for every declared repository (2026-12-03)

A decision record, kept outside `docs/adr/` like
[`codeql-check.md`](codeql-check.md).

## Status

Accepted 2026-12-03, operator direction: pull requests spend too much time and
compute on the whole test suite; a pull request should run only what its
change needs, and the whole suite, with its coverage floor, runs nightly. This
record covers the nightly half. Scoping a pull request's tests is a separate
change.

**Decision owner:** `Quantum-L9/l9-ci-core`.

## Decision

`.github/workflows/nightly-full-suite.yml` runs at 10:13 UTC and on dispatch
(one repository, or every one). It plans the same matrix as the nightly sink
(`tools/nightly_sink.py plan`: each repository declared in
`.l9/promotion-canary.json` with `nightly` not false, nightly-only
`"canary": false` entries included, at its main head). For
each repository it checks out Core at the run's own commit, checks out the
repository's main head into `consumer/`, and runs Core's repository
verification action on it as a `schedule` event.

| Facade | Phases on `schedule` |
|---|---|
| make-v2 | `setup validate check test`: the whole `test` phase, never `test-fast` |
| make-v1 | `setup validate check test`, as on every event |

The repository's own `test` target owns its catalog and its coverage floor;
Core decides only that it runs every night.

### Mechanism

- **`schedule` event context.** `run.py` accepted only `push` as a stated
  event. It now also accepts `schedule`, with the same honest context: the
  checked-out commit as `GITHUB_SHA`, the declared branch as `GITHUB_REF`, the
  pull-request-only refs cleared, and a payload written for that commit
  carrying `"schedule": "nightly"`. `schedule` is not in `FAST_TEST_EVENTS`,
  so `v2_run_phases` ends with `test`.
- **Enforcement.** `pass` passes; `not_applicable` (no repository contract) is
  a warning; anything else fails that repository's job, naming the phase,
  command, exit code and output tail the action recorded.
- **Receipt (CICV-A1, 2026-12-14).** After enforcement, with `if: always()`,
  each leg writes and uploads the CORE-RECEIPT Analyze receipt
  ([`analyze-receipt.md`](analyze-receipt.md), `l9.core-analyze-receipt/v4`)
  from the report the verify step already wrote: no consumer command or test
  runs again. Its subject is the planned consumer revision
  (`matrix.revision`, checked out in `consumer/`), never Core's SHA; a
  checkout of any other revision leaves `revision_bound` unsatisfied. A
  failed, skipped, cancelled or incomplete leg gets its receipt too, never a
  `pass`. Artifact: `l9-core-analyze-receipt-<run_id>-<run_attempt>-nightly-full-suite-<owner>-<name>`.
  The write, upload and confirmation steps are org-ci.yml's; a receipt that
  cannot be written or uploaded fails the leg.
- **Read-only.** Every job holds `contents: read`. The organization read token
  reaches private checkouts and the action's registry and composer steps,
  which run before and apart from the consumer's make (AGENTS.md §27).

## Consequences

- A repository's whole suite runs once a night instead of on every pull
  request, once pull requests are scoped.
- A failing night is a red job in Core's Actions for that repository. It does
  not open an issue yet.

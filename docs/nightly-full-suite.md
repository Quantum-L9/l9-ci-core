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

> **2026-12-30 (AGENTS.md §111).** Core is public, so only repositories proven public
> run here. The nightly full suite of the private ones does not run until a private
> repository hosts it. "Every declared repository" below means every public one.
> Since AGENTS.md §113 a private repository runs this workflow on itself
> ([self-nightly.md](self-nightly.md)).

> **2026-12-31 (AGENTS.md §111).** A repository that declares an external checkout
> gets it here only when that repository is proven public too. Otherwise the leg runs
> its phases without it, its receipt reads `incomplete`, and "Enforce the Analyze
> receipt" fails the leg with that reason.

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
- **Public targets only.** The plan leaves out every repository not proven public,
  each leg refuses one before its first checkout, and the last job
  (`public_targets`) reads the run's job and artifact names back
  (`tools/target_visibility.py`).
- **Read-only.** Every job holds `contents: read`; `suite`, `shadow` and
  `public_targets` also hold `actions: read`, to read runs, jobs and artifacts. The organization read token
  reaches the checkout of a private target (on a private host only) and the action's registry and composer steps,
  which run before and apart from the consumer's make (AGENTS.md §27).

### Shadow join (CICV-A2, advisory)

A same-run `shadow` job (`needs: [plan, suite]`, `contents: read` and
`actions: read`) compares an independent evaluation of each leg with that leg's
receipt, then decides each planned revision once. The comparison downloads
this run's receipts, provisions the l9-ci release its `L9_SHADOW_SDK_REVISION`
names (moved by the binding engine, `.l9/bindings.yaml` `shadow-sdk`; it must be
a supported entry in `.l9/sdk-compatibility.yaml`) with the local
`provision-sdk` action, and runs `tools/nightly_shadow.py --source
full-suite`. Each leg also records its lint and Gate SDK evidence after its verdict, and the job
projects it for the decision ([leg-evidence.md](leg-evidence.md)). For every planned leg the tool:

1. projects the leg's receipt with `l9-ci observation project-tests --mode
   shadow` into one `l9.tests` observation (the SDK derives the status from
   the receipt and refuses one that does not bind the planned subject);
2. evaluates it with the released l9-assurance and l9-harness at the nightly
   sink's pins (`tools/nightly_sink.py` `SHADOW_ASSURANCE`, `SHADOW_HARNESS`),
   twice, byte-identically;
3. compares Assurance's `L9.CI.TESTS` control, never the whole profile (whose
   other controls have no evidence here), with the receipt's
   `verdict.result`, the authoritative leg verdict (CICV-M4).

| Outcome | Category |
|---|---|
| `L9.CI.TESTS` `pass`/`fail` equal to the receipt verdict | `agreement` |
| `L9.CI.TESTS` `pass`/`fail` and the receipt says otherwise | `disagreement` |
| `L9.CI.TESTS` undecided | `missing-evidence` or `inconclusive-evidence`, from the category of the decision's `unknowns` entries its `unknownRefs` name |
| `L9.CI.TESTS` any other status | `not-comparable` |
| no receipt, or two, for the planned repository | `missing-evidence` |
| revision drift: this run's receipt for the planned repository was requested or tested at another revision (CICV-M34 A-c) | `not-comparable`, naming the planned revision and the receipt's (`comparison.plannedRevision`, `comparison.receiptRevisions`); nothing is projected |
| the SDK refuses the receipt (exit 5 or 6) | `invalid-evidence` |
| any other projector or tool behaviour outside its contract | `malfunction` |

After the comparison the same job reads one other run, the night's findings sink
run (`nightly-sink.yml`), which is what `actions: read` is for: it downloads that
run's findings observations and judges each planned revision once over both evidence
sets. [`revision-decision.md`](revision-decision.md) owns that decision.

The configuration digest of each observation is the sha256 of this workflow
file at the run's Core revision. The job uploads
`l9-full-suite-shadow-<run_id>-<run_attempt>` (the observations, each
subject's evaluation, `shadow.json` and `revision-decision/`). It is advisory only: no job needs
it, it is never a required check, it never changes a leg, and it is red only
when an input is unreadable, a download breaks or a tool malfunctions. Its one secret is the
organization read token this workflow already holds, passed only to the SDK
checkout.

### Pull-request receipt (CONNECT-INTELLIGENCE WP4, advisory)

Accepted 2026-12-19. Every `org-ci.yml` Analyze job already uploads a receipt
(AGENTS.md §64), but nothing read a pull request's receipt back: a job that
passed while collecting only part of its declared census (`verdict.result`
`incomplete`) looked the same to a reviewer as a complete pass.
`pr-receipt-shadow.yml` (manual dispatch, this repository's runs only) gives
one such receipt to the same chain as the join above, with
`tools/nightly_shadow.py --source pr-receipt`. Nothing is rerun.

- **Binding.** The dispatcher names a run and the revision it tested. The
  job reads the run from GitHub and refuses anything but a completed
  `org-ci.yml` `pull_request` or `merge_group` run; for a pull request the
  revision must be a merge commit whose second parent is the run's head, so a
  branch head is never relabelled as the merge revision it was tested in
  (`bind_run`). Nothing is bound from the receipt, and a receipt requested or
  tested at another revision is revision drift, as above.
- **Times.** The observation carries the run's own start and end, not the wall
  clock, so replaying one receipt yields the same observation, package and
  decision bytes.
- **Configuration digest.** The sha256 of `org-ci.yml` at the tested revision.
- **Tools.** The Assurance and Harness pins are read from this workflow's
  `shadow` job (`tools/nightly_sink.py` `read_shadow_pins`), so
  `.l9/bindings.yaml` still names every copy; the SDK pin is read the same way (`read_shadow_sdk`).
- **Routing.** Each record carries `routing`, the response its category calls
  for (`ROUTING`), and the job summary prints it:

| Outcome | Routing |
|---|---|
| `L9.CI.TESTS` undecided with evidence present (an incomplete green run) | investigate qualification coverage: compare once, at this revision, with the repository's own and deep test evidence |
| `L9.CI.TESTS` `fail`, receipt `fail` | diagnose the measured test failure |
| `L9.CI.TESTS` `pass`, receipt `pass` | tests demonstrated for this revision |
| disagreement | investigate the contradiction |
| drift, refusal, no receipt, two receipts | not qualified |
| malfunction | no statement about the revision |

It is advice to a reviewer. It is not a required check, no job needs it, and it
is never a rerun, a merge signal or a readiness override. `org-ci.yml` is
unchanged. To turn it off, delete `pr-receipt-shadow.yml`; the tool's other
sources do not depend on it. The first real-tool replay of three receipts is
recorded in `docs/campaigns/connect-intelligence/WP4-PR-RECEIPT-REPLAY.md`.

Last, each leg that ran its suite records what scoped tests on pull requests would have run
for the last merges ([scope-shadow.md](scope-shadow.md)). It changes no verdict.

## Consequences

- A repository's whole suite runs once a night instead of on every pull
  request, once pull requests are scoped.
- A failing night is a red job in Core's Actions for that repository, and one
  issue in that repository, closed by the next night whose receipt is accepted
  ([remediation-items.md](remediation-items.md), 2026-12-24). This workflow
  stays read-only: `nightly-remediation-items.yml` reads its finished run.

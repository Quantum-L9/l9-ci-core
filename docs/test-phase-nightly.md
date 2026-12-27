# TEST-NIGHTLY — the test phase runs nightly, for every repository

Founder decision, 2026-12-21: "does that move repository verification to
nightly? making it required for all l9 repos? upstream one rule for all!?",
answered "Nightly only". Campaign CI-SELECTIVE-REUSE-01. It supersedes the
per-repository `test-fast` tier plan and the Step 4 split of Central Core, and
it narrows `docs/pr-test-scope.md` and `docs/repository-execution-runtime.md`
(§"make-v2", §"Budgeted full suite") on the events it names.

## The rule

One top-level field of Core's scope policy, `.l9/pr-test-scope.json`:

```json
"test_phase": "nightly"
```

On `pull_request`, `pull_request_target`, `merge_group` and `push`
(`FAST_TEST_EVENTS`), repository verification runs `setup check` (`validate` too
until the amendment of 2026-12-26 below) and no test phase, under `make-v1` and `make-v2` alike, for every repository Core
verifies. No consumer edit is needed and none can opt out.

Every other event keeps its phases. The nightly full suite
(`.github/workflows/nightly-full-suite.yml`, a `schedule` event, every
repository declared in `.l9/promotion-canary.json`) runs
`setup validate check test`: the whole suite, with each repository's coverage
floor. A failure there is routed by `core-nightly-feedback.yml`, and
opens an issue in the failing repository (`remediation-items.md`).

`"pull_request"`, or no field, restores the earlier phases. The scope kill
switch does not touch the field. A value that is not one of the two, or a
policy that cannot be read, keeps the test phase: an unreadable rule never
removes testing.

## What still runs on a pull request

- Core's check, under its name (`.l9/org-runtime-contract.yaml`
  `entrypoint.required_check.name`). The founder decided on 2026-12-22 that it
  is to be required on every repository; the live ruleset has not required it since
  2026-12-21 and does so again once the operator applies the record
  (`docs/campaigns/ci-selective-reuse-01/lanes/P2-LK-REQUIRE-CORE-CHECK.md`). It fails
  on a failed `setup` or `check`, as before. Test work a consumer
  puts in those phases still runs, and the expense judge still judges it.
- Scanners and CodeQL (changed lines), unchanged.
- A consumer's own workflows, unchanged, and still judged.

## Who reads the field

| Reader | Effect |
|---|---|
| `run-repository-verification/run.py` `test_phase_nightly`, `v2_run_phases` | the phases of a judged event; `budgeted_phase` binds no budget, since no test phase runs; a scope record with `action: nightly` and the reason |
| `tools/pr_expense_guard.py` `core_defers_test_phase` | the make test phase is not pull-request expense (`TEST_PHASE_NIGHTLY`, `NOT_APPLICABLE`), only when this module's policy **and** the pinned action's policy both say `nightly` (F-690-3) |
| `tools/analyze_receipt.py` `selected_suite` | the receipt records `selected_suite.action: nightly`; `scope_recorded` is satisfied, and the test obligations stay unknown with the reason, never pass |

The verification action reads the policy at its pinned revision, so the rule
reaches consumers at the §16 pin advance; the judge's two-reading condition
keeps it unwaived until then.

## Given up, stated once

A break in a test reaches nobody before the next nightly. The founder chose
this trade. A merge then lands untested by any test phase, and the nightly
names the breaking repository. Running a test phase on demand remains
`workflow_dispatch`, and the nightly's own `workflow_dispatch` input runs one
repository.

Tests: `tests/actions/test_repository_verification_test_phase_nightly.py`.

## Amendment 2026-12-24: four repositories test on their pull requests

Founder direction (CI-SELECTIVE-ACTIVATION-01). An entry of the policy may carry
`test_phase: pull_request`: that repository's own pull requests run the tests their change can
affect (`docs/pr-test-scope.md`, amendment 2026-12-24). Cursor-Governance, l9-ci-sdk and
l9-semantic-compiler-engine set it, and Core scopes its own test jobs in `self-ci.yml`. "None can
opt out" above still holds for a consumer: the entry is Core's. A push, a merge group and every
other repository keep the rule. The judge judges the phase when its own reading or the pinned
action's brings it back. Reader: `run.py` `defers_test_phase`.

## Amendment 2026-12-26: `make validate` runs nightly, never on a pull request

Operator decision: "I don't want make validate running on every pr", and "Central core runs it.
It must not be required for every pr". On every judged event (`FAST_TEST_EVENTS`: a pull request,
the merge queue, a push) repository verification runs `setup`, `check` and the test phase the
rules above leave it. One rule for every repository, with no setting. Every other event still
runs `setup validate check test`.

**Why.** `Quantum-L9/.github` runs its suite inside `validate`. Four of its six latest pull
request runs on 2026-12-26 spent 1,387 to 1,879 s there, of 1,417 to 1,918 s in all, and its
merge queue then paid again (runs of 32 and 41 minutes). Elsewhere `validate` is short: 0 to 3 s
in Core, Cursor-Governance and l9-state.

**Where it runs.** `nightly-full-suite.yml`, for every repository it covers, and
`nightly-deep.yml` for Core, which that workflow leaves out. A release still runs every phase.

**Given up.** A pull request can merge with a failing `validate`; the nightly names it. In
`Quantum-L9/.github` that covers the SHA-pin audit and the semantic closure. Its own pull-request
workflows (projection admission, registration tools, actionlint) are unchanged.

**Receipt.** `Quantum-L9/.github` declares `validate` as the phase that measures its tests. On a
judged event that phase is not planned, so the receipt says the tests were left to the nightly
and is never a pass.

The verification action reads its own revision, so this reaches consumers when the binding
engine advances Core's action pin. Undo: revert this change. Reader: `run.py` `v2_run_phases`.

## Amendment 2026-12-27: no pull-request budget on the nightly

`pr_test_budget_seconds` bounded a make-v1 repository's `test` on every event, the nightly
included. Since this phase left the pull request, that stopped the only full run of the
suite: nightly 52093515054 ended `.github`'s at its declared 37 s. The budget now binds a
judged event only (`budgeted_phase`), under either facade.

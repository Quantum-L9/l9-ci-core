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
(`FAST_TEST_EVENTS`), repository verification runs `setup validate check` (`validate`
under a 120 s ceiling: amendments of 2026-12-26 and 2026-12-29 below) and no test phase, under `make-v1` and `make-v2` alike, for every repository Core
verifies. No consumer edit is needed and none can opt out.

Every other event keeps its phases. The nightly full suite
(`.github/workflows/nightly-full-suite.yml`, a `schedule` event, every
public repository declared in `.l9/promotion-canary.json`; the private ones have no nightly
until a private repository hosts it, AGENTS.md §111) runs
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

## Amendment 2026-12-29: `make validate` is back on a judged event, for 60 seconds

**The ceiling is 120 s since the last amendment below; the 60 s here is what it was first.**

This amends the amendment of 2026-12-26. Operator decision, 2026-12-29, verbatim: "If it is
under a minute we can add it back I removed it due to taking too long".

**The rule.** On a judged event (`FAST_TEST_EVENTS`) repository verification runs `validate`
again, in its contract position: `setup`, `validate`, `check`, then the test phase the rules
above leave it. It runs under `VALIDATE_CEILING_SECONDS` (60) in `run.py`, with the budget
mechanism the test ceiling already uses, which stops the phase's whole process group. One rule
for every repository and both facades, with no setting.

| `validate` on a judged event | Result |
|---|---|
| ends within 60 s, exit 0 | pass, as any phase |
| ends within 60 s, non-zero | the check fails, as any phase failure; later phases do not run |
| reaches 60 s | stopped and left to the nightly; `check` and the tests still run |

A stopped `validate` is not a failure and is never recorded as a pass. The log, the job summary
and a notice on the check say `make validate stopped at its 60 s ceiling; the nightly full suite
runs it (not a failure, and not a pass)`, and the verdict line repeats it. Every other event (the
nightly, a dispatch, a release) runs `validate` whole, with no ceiling, as before.

**Why.** The 2026-12-26 rule was written for one repository. Measured:

| Repository | `make validate` |
|---|---|
| l9-semantic-compiler-engine | 0.5 to 0.8 s |
| Core, Cursor-Governance, l9-state | 0 to 3 s |
| `Quantum-L9/.github` | 23 to 31 minutes (its suite runs inside it) |

So every repository but one lost a check that costs about a second. `Quantum-L9/.github` is
stopped at 60 s on each judged event, which adds about a minute to its job; its nightly still
runs the phase whole.

**Receipt.** A stopped `validate` is listed `not_run`, with unknown counts and the reason "the
phase ran and was stopped at its ceiling of 60 s". `tests_passed` is then `unknown` with that
cause, so the receipt is `incomplete`, never `pass`, whatever the tests did.

**Reuse.** A run whose `validate` was stopped is not reusable evidence. AGENTS.md §99 admits one
gap, the test phase left to the nightly, and `tools/receipt_reuse.py` `_only_tests_deferred`
refuses a receipt that lists any other unfinished phase. In `Quantum-L9/.github` a merge group
therefore verifies again where §99 reused its pull request's run: `setup`, 60 s of `validate` and
`check`, not the 23.8 minutes §99 was written against. A run whose `validate` finished is reused
exactly as before.

**Unchanged.** The expense judge already walks `validate` on every event and refuses nothing
because the phase runs. A `docs` change still skips verification (CI-CLASS). Core's own
`validate` (0.3 s) still runs in `nightly-deep.yml`; once the binding engine advances Core's
action pin it also runs in Core's own check, under the ceiling.

**Given up.** A `validate` that needs more than 60 s is not checked before merge; the nightly
names it. Up to 60 s is added to a judged run whose `validate` is that long.

The verification action reads its own revision, so this reaches consumers when the binding engine
advances Core's action pin. Undo: revert this change. Readers: `run.py` `v2_run_phases`,
`validate_ceiling`, `run_ceilinged_phase`. Tests:
`tests/actions/test_repository_verification_test_phase_nightly.py` (`ValidateCeilingTests`,
`PhaseSelectionTests`, and the receipt tests).

## Amendment 2026-12-29: three more repositories test on their pull requests

l9-ci-debt-resolver, l9-ci-debt-intelligence and l9-deploy carry `test_phase: pull_request`
too, since Core's check became required there that day. Record and evidence:
`docs/pr-test-scope.md`, amendment 2026-12-29 (AGENTS.md §104). Every other repository and
event keeps the rule.

## Amendment 2026-12-29: the ceiling of `make validate` is 120 seconds

The owner accepts up to two minutes for this phase. `VALIDATE_CEILING_SECONDS` in `run.py` is
120, one value for every repository. Everything else in the amendment that brought `validate`
back stands: what a pass, a failure and a stop mean, the receipt, and the events it covers.

**Why.** At 60 s, `Quantum-L9/.github` was stopped in 22 of 22 runs read that day (15 pull
requests, 7 merge groups; 52589947784 to 52612143680). None finished, so the condition the first
ceiling was set on, under a minute, was never met there.

**What its phase needs.** Four parts run in order:

| Part | Seconds | Source |
|---|---|---|
| `repo-setup`, the SHA-pin audit and `verify-pack.sh` | 10 to 15 | the 22 runs, before the stop |
| `scripts/validate-semantics.py` | 75 to 112, median 98 | `.github`'s own `admission-suite` job, 13 pull requests of the same hours |
| the projection-admission suite, when the change touches `ops/admission-suite-paths.txt` | 62 to 95 | the same job |

- **Without the suite:** 86 to 126 s, about 110 s in the middle. Most such runs finish; the
  margin is about 10 s, and a slow runner is still stopped.
- **With the suite:** 152 to 219 s. Every such run is still stopped. That was 11 of the 15 pull
  requests. The suite's own job proves it there (`projection-admission-tests.yml`).

A run that is stopped now costs two minutes of its job instead of one. `.github` can bring its
phase under the ceiling by leaving the suite to that job on a pull request, or by making
`validate-semantics.py` faster; Core's limit does not move for it.

**Every other repository.** No change. In nightly 52499109446, which runs the phase whole, the
other 26 took 0.1 to 14.1 s (Cognitive.Engine.Graphs 14.1, Enrichment.Inference.Engine 11.3,
l9-cognitive-runtime 7.7, l9-ci-sdk 7.0; the rest under 5). `.github` took 250 s, suite included.

**Reuse.** A `validate` that finishes leaves the test phase as the only gap in the receipt, which
AGENTS.md §99 admits. So a merge group in `.github` reuses its pull request's run again when that
run's `validate` finished. A stopped one is still never reused.

**What readers see.** The sentence keeps its shape; only the number changed: `make validate
stopped at its 120 s ceiling; the nightly full suite runs it (not a failure, and not a pass)`.
The log line reads `validate_ceiling_seconds=120`, and the receipt `its ceiling of 120 s`.

It reaches consumers when the binding engine advances Core's action pin. Tests:
`tests/actions/test_repository_verification_test_phase_nightly.py` (`ValidateCeilingTests`).

## Amendment 2026-12-29: Sonar on a pull request with no test phase

No test phase means no coverage artifact. `run-sonar` reads that from the Analyze receipt
(`selected_suite.action`), scans the pull request with coverage left out, and says so in the job
summary. An absence the receipt does not explain still fails. Record:
`docs/campaigns/cg-drain-12-16/lanes/CORE-COV.md`, amendment 2026-12-29 (AGENTS.md §109).

## Amendment 2026-12-31: a stopped test phase says how many tests did not run

A pull request's test phase that runs past 120 s is stopped and left to the nightly when no test
had failed. The limit, the selection and the events are unchanged. The stop now says what it left,
and one kind of stop is judged more strictly.

**How many did not run.** The verdict line, the job summary and the notice named the passed tests
only. They now also say what was left:

| What Core knows | The sentence |
|---|---|
| 40 selected tests have no result | `tests stopped at 120 s after 200 passed; 40 that pytest had selected did not run; the rest run in the nightly` |
| every selected test has one | `tests stopped at 120 s after 200 passed; no test pytest had selected was left; the nightly runs the full suite` |
| the selection was not recorded | `tests stopped at 120 s after 200 passed; how many did not run is unknown; the rest run in the nightly` |

- The number comes from the report plugin's session line, with and without pytest-xdist: the
  selected tests that no report named. A test that was running at the stop has no result, so it
  counts as not run.
- It is unknown when a session was stopped before or during collection, or names one test twice.
- It covers what pytest had selected by then. A phase can start pytest more than once; a run it had
  not started yet had selected nothing, and the number does not include it.
- The scope record's `stopped` entry carries it as `not_run`, and the receipt's reason repeats it.

**A session that ended itself is not deferred.** A session whose own stop condition or
`pytest.exit` ended it was not ended by Core's stop, so the phase fails as it would have without
the limit. Before, a stop condition set after the last test was deferred with several pytest-xdist
workers, and so was `pytest.exit` with the code of an interrupt where pytest-xdist is installed.

**Nothing else changes in what is deferred.** No stop is deferred that failed before. The tests
compare the judgement with the one before this change, over every state of the evidence and with
real pytest runs.

**A stop while pytest shuts down** is judged as before. With pytest-xdist installed, a session
writes its line before the shutdown (l9-ci-core#860), so a stop there is deferred when no test
failed. That answers Cursor-Governance job 164273375737 once the pin moves. Without pytest-xdist no
line exists and the phase fails. Open with pytest-xdist, as before: a plugin that changes the exit
status while the session finishes and then hangs, and a first pytest that died in its shutdown while
the command kept its failure for the end.

A stop is never a pass: the phase stays `not_run`, its counts in the receipt stay unknown, and the
nightly runs the whole suite. No reuse rule changes.

The verification action reads its own revision, so this reaches the other repositories only when the
binding engine advances Core's action pin. Until then their stops read as before.

Readers: `run.py` `_stopped_sessions`, `stopped_without_failure`, `stopped_counts`,
`stopped_sentence`. Tests: `tests/actions/test_repository_verification_receipt_report.py`
(`StoppedPhaseEvidenceTests`, `RealPytestTests`).

## Amendment 2027-01-01: a stopped test phase is never reused as proof

**What was wrong.** A test phase stopped at its ceiling rewrites its scope record to `nightly`, the
same word a phase left to the nightly by declaration has. The reuse check told them apart nowhere, so
a run that was stopped with selected tests never run was reused, and its log said it had "passed this
exact tree" (Cursor-Governance#2553, from run 53133886087, 69 tests never run).

**Now.** `tools/receipt_reuse.py` `_only_tests_deferred` admits a receipt only when every phase it
lists passed. A phase left out by declaration never began and is not listed; a stopped one is. So
reuse needs a test phase that finished, or none by declaration, on a pull request and in a merge group.

**The words.** The log names what was proved (`reuse_statement`): `passed this exact tree` only when
the tests ran, otherwise `verified this exact tree without its tests, which the nightly runs`.

**Cost.** A run on an unchanged tree after a stopped one verifies again, up to the ceiling. In a merge
group that is `setup`, `validate` and `check`; its tests are the nightly's as before.

Tests: `tests/tools/test_receipt_reuse.py` (`DeferredTestPhaseTests`, `MergeGroupTests`),
`tests/actions/test_repository_verification_test_phase_nightly.py`,
`tests/workflows/test_org_ci_receipt_reuse.py`.

# CI-LAT-2 — scope merge groups; budget only the scoped phase

Campaign `ci-core-analyze-01`, decision CL1. CTO assignment A-CL-002, which
follows CI-LAT-1's Q2 and Q3 (Cursor-Governance #1600). Builder lane, one PR in
Quantum-L9/l9-ci-core. Nothing here is active for a consumer until a Core
action pin advance, which is operator-reserved (§16) and not part of this lane.

## Where the behaviour lives (measured at `4135df7`)

| Concern | File | Today |
|---|---|---|
| Which events are scoped | `.github/actions/run-repository-verification/run.py` `TEST_SCOPE_EVENTS` | `{"pull_request"}` |
| The base of the scope | `run.py` `pull_request_base` | `pull_request.base.sha` from `GITHUB_EVENT_PATH` |
| The selection itself | `tools/pr_test_scope.py` `decide(workspace, base, head)` | event-agnostic; `changed_paths` uses `base...head`, or `base..head` (a tree diff) when the clone has no merge base |
| Which run the budget bounds | `run.py` `budgeted_phase`, `run_v2`, `run_test_phase` | the final phase on every judged event (`pull_request`, `merge_group`, `push`), scoped, unscoped and misfire rerun alike |
| What the judge accepts under a budget | `tools/pr_expense_guard.py` `_walk_budgeted_phase` | one `BUDGETED_FULL` replaces the phase's own findings: "the required workflow bounds it by time, not by selection" |
| Objects the Analyze job has locally | `org-ci.yml` "Checkout immutable event revision" | `fetch --depth=2` of `github.sha`, plus `github.event.before` on a push |

`run.py` was not in the assigned write paths, but both objectives live there.
**Q5, answered A-CL-004:** add `run.py`; add one depth-1 fetch of
`github.event.merge_group.base_sha` to the Analyze checkout, and nothing else in
`org-ci.yml`; regenerate `promotion-canary.yml` only with
`tools/promotion_canary.py render`.

## Design

### 1. Merge groups are scoped by the group's own range

- `TEST_SCOPE_EVENTS` gains `merge_group`. Policy `off`, `shadow` and `on` and the
  kill switch apply unchanged.
- The base for a `merge_group` is `merge_group.base_sha` from the event payload,
  which must be a full 40-hex SHA. A missing or malformed base raises
  `ScopeUnavailable`, and the full phase runs.
- The head is the workspace `HEAD`: the group's commit (`github.sha`).
- `org-ci.yml` Analyze checkout fetches `merge_group.base_sha` at depth 1 while
  the token is still on the remote, exactly like the existing push `BEFORE`
  fetch. In a queue with several entries, `HEAD^1` is the previous group commit,
  so the target tip is not within depth 2. If that fetch fails, the base is not
  local and `pr_test_scope.py` raises `ScopeError`, so the full phase runs.
- The two clones share no merge base at those depths, so `changed_paths` uses
  `base..HEAD`, which is a tree diff: exactly the union of every PR's change in
  the group.
- `pull_request` is untouched: the same base source, function and summary text.

### 2. The budget bounds only a scoped run

- A declared `pr_test_budget_seconds` is passed to the final phase only when that
  phase runs scoped (`action == "scoped"`) on `pull_request` or `merge_group`.
- A full phase, whether from a fallback, `off`/`shadow`, `push` or `schedule`,
  runs without it, as does the unscoped rerun after a scope misfire.
- A scoped run that overruns fails loudly (`PhaseBudgetExceeded`, never
  retried, as today). It cannot silently grow, and a fallback can never time
  out a group.

### 3. The judge under a budget (**Q6**, answered A-CL-004: keyed on scope mode)

L1 made a budget a waiver: under `pr_test_budget_seconds` the judge accepts any
required phase as `BUDGETED_FULL`, because the workflow bounds it by time.
Item 2 removes that time bound from every full run. Applied unconditionally, it
would let `Quantum-L9/.github`, which declares budget 60 with a whole-tree pytest
phase and has scope `off`, run an unbounded, unjudged suite. Recommended
resolution, to be answered by the CTO:

- In a repository whose scope mode is `off` or `shadow`, the budget keeps L1's
  meaning: the phase is the declared cheap whole suite, judged `BUDGETED_FULL`
  and bounded on every judged event. `budgeted_phase` is unchanged for those
  repositories.
- In a repository whose scope mode is `on`, a budget bounds only the scoped
  run, and it waives nothing in the judge. The literal phase must be
  `BOUNDED_FAST` on its own, because that is what a full fallback runs.

The CTO approved this as recommended. Implementation and recorded decisions:

- The judge reads Core's `.l9/pr-test-scope.json` beside itself, from the Core
  checkout at `workflow_sha` that org-ci already makes. It takes the repository
  from the runner's default `GITHUB_REPOSITORY`, so `org-ci.yml` gains no judge
  input. Its shape check is as strict as `run.py`'s `test_scope_mode`.
- Both sides fail strict, never lenient:
  - An unreadable or malformed policy grants no waiver in the judge.
  - `run.py` treats an unreadable policy as `off`, so the budget bounds every
    run (L1).
  - An unlisted repository or an empty identity is `off` on both sides, as
    documented today.
- **Corrected (auditor finding F1, CTO REMEDIATE R-CL-007).** The judge reads
  the policy at `workflow_sha`, but `run.py` reads it at the pinned action. An
  earlier version of this section said no disagreement could let an unbudgeted
  full run pass. That was false. Suppose the judge's copy says `off`, `shadow`,
  unlisted or kill switch (for example an emergency rollback on Core `main`)
  while the pinned copy says `on`. The judge waived the phase as
  `BUDGETED_FULL`, and `run.py` ran the full fallback without the budget.
- **Rule now (CTO ruling: fail closed, smallest change, no judge-input change).**
  A full run keeps the declared budget unless both of these hold:
  - this action's pinned policy says `on` for `L9_REPOSITORY_IDENTITY`;
  - it is positively established that the judge's own reading is also `on`
    for this repository, with no kill switch.
  A full run here is a fallback, `off`, `shadow`, `push`, `schedule`, or the
  rerun after a misfire.
  `run.py` establishes the judge's reading from the judge's real input: org-ci's
  "Judge pull-request test expense" step, earlier in the same job, checks Core
  out at `workflow_sha` into `$RUNNER_TEMP/l9-ci-core-expense-guard`. `run.py`
  reads `.l9/pr-test-scope.json` there for `GITHUB_REPOSITORY`, the identity
  the judge used. It does not use the consumer identity: in a canary leg the
  judge judges Core itself. Each of these keeps the budget: no such checkout,
  no `RUNNER_TEMP` or `GITHUB_REPOSITORY`, an unreadable policy, or a reading
  other than `on`.
- **Effect.** A disagreement can make a full fallback time out loudly; it can
  never pass unbounded. A kill switch on `main` can only make runs stricter.
  Scoped runs are unchanged. Proof: the auditor's
  `AuditPolicyDisagreementTests` (every judge × action pair) and
  `JudgeEvidenceBudgetTests`. The judge is unchanged, so the recorded
  baselines in EVIDENCE.md E-CI-LAT-2 (15 of 15; `.github` budget 60, scope
  off) are unchanged.

### 4. Inert until a pin advance

The consumer runs the pinned action (`6209f25`), so none of this reaches a
consumer until the operator advances the pin (CI-LAT-1 Q1). Core's own
self-CI runs this revision.

### 5. Mechanical consequences (recorded)

- `tests/workflows/test_promotion_canary.py`: the merge-group base anchor is
  present in Analyze again. The test that asserted it was retired now asserts
  every optional anchor is present. The canary still empties it in every leg
  (`MERGE_GROUP_BASE: ''`), so a leg never fetches it.
- `tests/tools/test_advance_core_action_pins.py`: the canary's SDK-revision
  mirror moved from line 3761 to 3766, because of the added checkout lines.
  #431 and #433 updated the same pinned line the same way.
- **GitHub's 500 KB workflow-file limit.** Context7 checked
  `/websites/github_en_actions`: "A workflow file larger than 500 KB will not
  start runs."
  - The first render, with a commented fetch block, was 512,075 bytes. Push run
    47904158864 failed with no jobs, and the pull-request canary never started.
  - A fresh render of unchanged `main` is already 511,498 bytes, 502 under the
    limit, because the base leg now carries #434's assurance steps.
  - The fetch is therefore uncommented in `org-ci.yml`; its rationale lives
    here. The canary is 511,770 bytes, 230 under the limit.
  - `test_the_committed_canary_fits_githubs_workflow_file_limit` now fails any
    render that crosses the limit. The hazard itself is pre-existing; see the
    finding below.
- The canary render also refreshes its base leg from the current `origin/main`
  (the #434 assurance steps). That is what `render` always does.
- `test_other_events_are_never_scoped` no longer lists `merge_group`
  (decision A-CL-002). `MergeGroupScopeTests` covers it positively.

### Fetch rationale (kept out of the workflow for size)

A merge group's `base_sha` is the target tip the group was built on. Once the
queue holds more than one entry, it lies beyond the depth-2 checkout, because
`HEAD^1` is the previous group commit. The scoped phase diffs `base..HEAD`. If
the fetch fails, a notice is printed (no fail-open `|| true`: Core's
workflow-integrity check forbids it), the base is not local, `pr_test_scope.py` reports
`full`, and the whole phase runs.

### Finding (not fixed here: `tools/promotion_canary.py` is outside this lane)

The committed canary, and any fresh render of `main`, sit within about 0.1% of
GitHub's workflow-file limit. The next `org-ci.yml` or `central-semgrep.yml`
growth stops the promotion canary from running at all. Repair options (a Core
lane): have `render` drop comment-only lines from the copied steps, or split
the head and base legs into a reusable workflow.

## Acceptance (brief A-CL-002 SPEC)

1. Tests: a `merge_group` with a readable range selects by that range; an
   unreadable or missing range selects the full set; `pull_request` is unchanged.
2. Tests: the budget is enforced on a scoped `pull_request` and `merge_group`
   run, and never applied to a full fallback, `push` or `schedule` run.
3. Every consumer's judge verdict and selection on `pull_request` is unchanged
   (fixture proof over the recorded baselines, in EVIDENCE.md).
4. Core's self-CI is green; no test weakened, skipped or deleted.

| # | Proof |
|---|---|
| 1 | `MergeGroupScopeTests` (readable range, missing or malformed base, unreadable payload, a payload carrying only a PR base, tool failure, shadow and off, PR base unchanged); `RealMergeGroupTests` (a depth-2 clone: base absent gives `full`; base fetched gives exactly the group's tests) |
| 2 | `ScopedBudgetTests` (scoped PR and group under the budget; full fallback, missing base and misfire rerun without it; overrun not retried; push, schedule and dispatch never; off, shadow, unlisted, kill switch and unreadable policy keep L1); judge `ScopedRepositoryBudgetTests` |
| 3 | EVIDENCE.md E-CI-LAT-2: 15 of 15 consumer verdicts equal |
| 4 | Core PR subset (`REPO_TEST_MODULES`): 1175 tests OK locally; every module touching `run.py`, `org-ci.yml` or the judge: 1166 tests, OK after the line-pin update; CI on the PR |

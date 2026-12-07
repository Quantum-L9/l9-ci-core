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

`run.py` is not in this lane's assigned write paths, but both objectives are
implemented there. That is CTO-QUESTION **Q5**.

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

### 3. The judge under a budget (pending CTO-QUESTION **Q6**)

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

Until Q6 is answered, item 3 is not implemented.

### 4. Inert until a pin advance

The consumer runs the pinned action (`6209f25`), so none of this reaches a
consumer until the operator advances the pin (CI-LAT-1 Q1). Core's own
self-CI runs this revision.

## Acceptance (brief A-CL-002 SPEC)

1. Tests: a `merge_group` with a readable range selects by that range; an
   unreadable or missing range selects the full set; `pull_request` is unchanged.
2. Tests: the budget is enforced on a scoped `pull_request` and `merge_group`
   run, and never applied to a full fallback, `push` or `schedule` run.
3. Every consumer's judge verdict and selection on `pull_request` is unchanged
   (fixture proof over the recorded baselines, in EVIDENCE.md).
4. Core's self-CI is green; no test weakened, skipped or deleted.

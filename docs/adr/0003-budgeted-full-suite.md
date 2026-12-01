# ADR 0003: A cheap full suite passes the expense judge under a measured budget

## Status
Accepted (2026-12-01). Operator decision D1 and master CTO approval D2, campaign
`ci-core-analyze-01`. Activation of the contract key and its enforcement is the
§16 pin advance (AGENTS.md §55), which is a separate, separately approved step.

**Decision owner:** `Quantum-L9/l9-ci-core` (the pull-request expense judge,
the Repository Execution V2 contract, and `run-repository-verification`).
**Related:** AGENTS.md §13, §14, §16, §34, §55; `docs/repository-execution-runtime.md`
§ "Budgeted full suite (2026-12-01)" and § "make-v2: a declared bounded test
phase"; `L9-SIGNAL-001`.

## Context

The required check runs the expense judge (`tools/pr_expense_guard.py`) on
every judged event. The judge passes a repository only when its required make
test phase is a bounded, literal selection it can classify (`BOUNDED_FAST`).
A repository whose whole suite is small and fast, but which runs it through a
shell script the judge cannot classify, fails with `UNKNOWN_SCRIPT make test
runs no command the judge can classify` and has no way to say "this suite is
cheap". `Quantum-L9/.github` is in exactly that state: its suite is 26 starter
suites in about seven seconds, run by `bash ops/validate-starters.sh`.

The judge is a static guard. It cannot measure cost, so it may not trust a
claim of cheapness by itself; the guarantee has to come from enforcement.

## Decision

1. **Declare a budget, enforce it, and let the judge accept only that.** The
   V2 contract gains one optional key, `pr_test_budget_seconds`: an integer
   from 1 to `PR_TEST_BUDGET_CEILING_SECONDS` = 120. The ceiling is Core's,
   defined once in `tools/l9_repo/contract.py`; the standalone judge mirrors it
   under an equality test.
2. **Judge.** Under a valid budget the findings of the required make phase
   (`test`; `test-fast` under make-v2) become one passing `BUDGETED_FULL`.
   Workflow findings, pre-commit findings, an unreadable Makefile or contract,
   and a make-v2 facade without `test-fast` keep their verdicts, and every
   failing status outranks `BUDGETED_FULL`. An invalid budget is
   `UNKNOWN_SCRIPT` naming the value. With no field the judge's output is
   byte-identical to before.
3. **Enforcement.** `run-repository-verification` runs the budgeted phase with
   the budget as its timeout in its own process group, stops the whole group
   past the budget, fails naming phase, budget and measured seconds, and
   records the measured duration either way.
   The timer covers exactly one subprocess, the required test phase's
   `make <phase>` invocation, including any make prerequisites that invocation
   re-runs; `setup`, `validate` and `check` run as before, without a timeout.
4. **Order of activation.** The judge is reached at Core `main`; the contract
   validator and the enforcement are reached at the `CORE_ACTIONS_PIN`
   revision. Until the §16 pin advance the pinned validator rejects the key, so
   the judge's new passing status cannot be reached by a consumer whose budget
   the workflow does not enforce.

## Alternatives considered and rejected

- **make-v2 for `.github`.** A bounded `test-fast` selection is the remedy for
  an expensive suite; for a seven-second suite it splits a whole suite into a
  partial one for no saving (D1a; `.github` PR #285 UPSTREAM_REPORT, D10).
  make-v2 stays available.
- **Allowlist the script, or exempt `Quantum-L9/.github`.** An allowlist makes
  unknown pass by name, and a per-repository exemption is a second policy for
  one consumer. Both are excluded (D1b).
- **Teach the judge to classify `if node "$t"; then` loops.** The parser
  defects A1, A2 and B-core from the upstream report are real, but each fix can
  flip another consumer's verdict, and classifying a loop still says nothing
  about its cost. Recorded as follow-ups.
- **No ceiling, or a per-repository ceiling.** A budget without a Core-owned
  ceiling lets any suite declare itself cheap.

## Consequences

- A repository with a cheap whole suite passes by declaring and staying within
  a budget; an overrun is a failed required check, not a silent slow pull
  request.
- The contract is no longer exactly three fields. It is three required fields
  and one optional, Core-validated key; every other key still fails.
- The budget lives in a Core-owned, stamped file, so every Core writer carries
  it, and changing it is a re-stamp.
- The ceiling is an evidence-bound number: changing it is a Core decision with
  measured wall times, not a consumer setting.

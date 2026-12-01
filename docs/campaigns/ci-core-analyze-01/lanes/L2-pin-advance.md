# L2 — §16 pin advance (activates L1's contract and enforcement)

**State: spec only, NOT approved (D2.2).** Before dispatch it returns to the
master as a CTO-QUESTION with the canary evidence: verdict before and after
for every named consumer of the required check.

## Objective

Advance every `CORE_ACTIONS_PIN` in `.github/workflows/org-ci.yml` to L1's
merge commit, so the contract that admits `pr_test_budget_seconds` and the
enforcement in `run-repository-verification` reach the fleet.

## Scope

- `python3 tools/advance_core_action_pins.py <L1 merge sha>` and only the
  lines it rewrites; then `--check`.
- Append one dated section to `AGENTS.md` ("the §16 pin advance, applied"),
  listing every action change the advance activates.

## Blast radius the PR must state

The advance activates **every** change under `.github/actions` and
`tools/l9_repo` since `7657bbfa`, not only L1. At campaign start that set is:
`0894c11` (#371), `a3ea279` (#374), `b210ed8` (#375), `20261b6` (#378),
`b0b2e16`, plus L1 and anything merged before L2. The PR lists the final set.

## Acceptance criteria

1. `advance_core_action_pins.py <sha> --check` passes; the pinned sha is on `main`.
2. Promotion canary (AGENTS.md §40) green against the fleet; any consumer
   whose verdict differs from its base run is a **blocker reported to the
   CTO**, not accepted.
3. Repository gates green.

## Non-goals

No other edits to `org-ci.yml`; no tag moves.

## Merge method

Merge commit.

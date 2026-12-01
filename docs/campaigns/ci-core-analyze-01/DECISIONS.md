# Decisions — ci-core-analyze-01

Machine ledger: the CTO's `.l9/cto-mode/decisions.json` (`l9.cto-decisions/v1`).
This file is its retained, reviewable copy.

| Id | Question | Answer | Source |
|---|---|---|---|
| D1 | How is the `.github` `Analyze (central Core)` UNKNOWN_SCRIPT resolved? | **CORE** — "Fix it in l9-ci-core (recommended): a policy change so a cheap full test suite passes the check." | Operator, relayed verbatim by master `CTO ASSIGN ci-core-analyze-01` |
| D1a | Is make-v2 the remedy for `.github`? | No — superseded for this case by D1; make-v2 stays available to other repositories. | `.github` PR #285 UPSTREAM_REPORT "Rejected alternative: make-v2" (D10) + D1 |
| D1b | Scope boundaries | Unknown stays fail-closed; no allowlist; no per-repo exemption; no `.github`/facade/consumer edits; no tag cut without GATE | master brief NON-GOALS |
| D2 | Approve the design in [LANE_MATRIX.md](LANE_MATRIX.md) and [lanes/L1](lanes/L1-budgeted-full-suite.md), with ceiling 120 s | **PENDING** (recommended: APPROVE) | asked of master |

## D2 detail

- Contract: optional `pr_test_budget_seconds` (integer, 1..`PR_TEST_BUDGET_CEILING_SECONDS`) in `l9.repo-execution/v2`.
- Ceiling: 120 s (Core-owned constant). `.github`'s suite is 26 suites in ~7 s locally.
- Judge: under a valid budget, the hits produced by walking the required make
  phase become one passing `BUDGETED_FULL`; every other hit (workflows,
  pre-commit, parse errors, an unreadable contract) keeps its verdict.
- Enforcement: `run-repository-verification` runs the required test phase
  under the declared budget and fails naming the measured duration.
- Delivery: L1 (Core change) → L2 (§16 pin advance) → `.github` declaration.

# Campaign ci-core-analyze-01 — start here

**Goal.** A repository whose required `make test` is its whole suite, and whose
whole suite is cheap, passes the pull-request expense judge — without making an
unknown or expensive script pass.

**Trigger.** Since `Quantum-L9/.github#280`, every `.github` pull request fails
the required check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`) with
`UNKNOWN_SCRIPT make test runs no command the judge can classify`
(judge `tools/pr_expense_guard.py` at Core `20261b6`). Upstream report:
`Quantum-L9/.github` PR #285, `docs/candidates/central-core-analyze-v1/UPSTREAM_REPORT.md`
at head `bd4f713a4373842fdf9d12d117e7b8e7d728147a`.

**Operator decision (D1, verbatim).** "Fix it in l9-ci-core (recommended): a
policy change so a cheap full test suite passes the check."

## Read in this order

| File | What it holds |
|---|---|
| [CAMPAIGN_CONTRACT.md](CAMPAIGN_CONTRACT.md) | objective, non-goals, roles, authority, delivery route, done criteria |
| [DECISIONS.md](DECISIONS.md) | every decision with its source; open ones marked PENDING |
| [LANE_MATRIX.md](LANE_MATRIX.md) | lanes, exclusive write paths, order, merge method |
| [lanes/L1-budgeted-full-suite.md](lanes/L1-budgeted-full-suite.md) | the Core change (builder lane) |
| [lanes/L2-pin-advance.md](lanes/L2-pin-advance.md) | the §16 pin advance that activates L1's action/contract half |
| [lanes/L4](lanes/L4-sink-issue-body.md), [L5](lanes/L5-sink-scan-scope.md) | nightly sink lanes |
| [lanes/L7](lanes/L7-gate-deep-entrypoint.md), [L8](lanes/L8-sdk-routing-rule-narrowing.md), [L6](lanes/L6-core-central-waivers.md) | Gate deep entry point; SDK rule narrowing; held central waivers |
| [EVIDENCE.md](EVIDENCE.md) | reproduction, root cause, blast radius, proofs as they land |

## Coordination

- CTO: session `session_013kCcgMJhgAbGdAQ3qtoDwH (from 2026-12-01T16:24Z; predecessor session_017xwbxvDwsnH14WuudDBcCy ended)`, reporting to master CTO
  `session_013kCcgLQDJ5e32dDYgTPMLB`.
- No lane is dispatched until its spec is on a pushed branch and D2 is answered.
- Merges only on a master `CTO DIRECTIVE` naming the PR and its head, through
  `stack_safe_merge.py`.

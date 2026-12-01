# Campaign contract — ci-core-analyze-01

## Objective

Smallest Core policy and judge change under which a repository's cheap full
suite is classified by the PR expense judge and passes, enforced by a measured
budget, without weakening the guard for expensive or unknown scripts (D1, D10
in `.github` PR #285's upstream report).

## Non-goals

- UNKNOWN never passes by default. No blanket allowlist. No per-repository
  exemption for `Quantum-L9/.github` or any other repository.
- No change to `Quantum-L9/.github`, to the `make-v1` facade bytes
  (`tools/l9_repo/facades/make-v1.mk`), or to any consumer repository.
- No release or tag cut (`v1`, `v2`, `v2.0.0`) without a master GATE.
- The parser defects A1 (followed scripts lose `test_recipe`), A2 (`if`/`elif`
  as a command word) and B-core (`/tmp` escape outside a test recipe) from the
  upstream report are **out of scope**: each can flip another consumer's
  verdict (to `BOUNDED_FAST` or to a different failure). They are recorded as
  follow-up findings in [EVIDENCE.md](EVIDENCE.md), not fixed here.
- No unrelated Core cleanup.

## Roles

| Role | Who | Authority |
|---|---|---|
| Master CTO | `session_013kCcgLQDJ5e32dDYgTPMLB` | decisions, GATE, merge directive |
| Campaign CTO | `session_013kCcgMJhgAbGdAQ3qtoDwH (from 2026-12-01T16:24Z; predecessor session_017xwbxvDwsnH14WuudDBcCy ended)` | specs, dispatch, integration proof; no merge without directive |
| Builder | one pool coding agent | lane write paths only; publishes its lane PR |
| Auditor | one pool coding agent, builds nothing | `l9-pr-audit` at exact head; findings land as failing tests in test paths only |

Builders may not weaken, skip or delete an auditor test.

## How the change reaches consumers (verified)

| Surface | Reached at | Evidence |
|---|---|---|
| `tools/pr_expense_guard.py` (the judge) | Core `main` head, on the consumer's next run | ruleset requires `org-ci.yml` at `refs/heads/main` (`Quantum-L9/.github` `rulesets/l9-canonical-ci-required.json:25-26`); the judge step fetches `github.workflow_sha` (`.github/workflows/org-ci.yml:1946-1980`) |
| `tools/l9_repo/contract.py`, `.github/actions/run-repository-verification/run.py` | the `CORE_ACTIONS_PIN` revision (`7657bbfa…` today) | `org-ci.yml:2095`; AGENTS.md §16 "Activation is a pin advance" |
| tags `v1`/`v2`/`v2.0.0` | not on this path | `v2` serves `install-consumer-ci@v2` only (AGENTS.md:372-373) |

Consequence: L1 lands the judge (live at merge) and the contract/enforcement
(inert until L2). The judge's new passing status is reachable only through a
declared budget, which the pinned contract validator rejects as an unsupported
key until L2 lands, so no consumer can hold an unenforced budget in between.
The `.github` declaration follows L2 as a separately scoped `.github` step owned
by that repository's CTO.

## Done criteria

1. L1 and L2 merged on Core `main` by master directive.
2. `Quantum-L9/.github` declares the budget (its own CTO, after L2), and PRs
   #285, #284, #286 re-run the required check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`) green with no change that
   removes coverage.
3. No other consumer's verdict changed (proof in [EVIDENCE.md](EVIDENCE.md)).

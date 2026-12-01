# Evidence — ci-core-analyze-01

## E1 Reproduction (2026-12-01, CTO session)

Judge `tools/pr_expense_guard.py` at Core `20261b6ed1f07cb2d66b4c7165b8300e5f4dc921`,
run as the required step runs it (`org-ci.yml:1946-1980`), on a `push` event
whose `before` is the checked-out commit:

```bash
GH_EVENT=push GUARD_WORKSPACE="$PWD" GUARD_BEFORE="$(git rev-parse HEAD)" \
  python3 -I <core>/tools/pr_expense_guard.py
```

| Tree | Verdict | Exit |
|---|---|---|
| `Quantum-L9/.github` `main` `d0d29272` | `UNKNOWN_SCRIPT make test runs no command the judge can classify: …`; `UNKNOWN_SCRIPT script escapes the revision /tmp/download-actionlint.bash` | 1 |
| `Quantum-L9/.github` PR #285 `bd4f713a` | `UNKNOWN_SCRIPT make test runs no command the judge can classify: …` | 1 |

Matches the upstream report.

## E2 Root cause

1. `.github` is make-v1 (`.l9/repo-workflow.json`), so the required phase is
   `test` (`required_test_phase`, `tools/pr_expense_guard.py:2178-2195`), whose
   recipe is `bash ops/validate-starters.sh` — a whole suite of
   self-running `node` scripts.
2. Those commands are unclassifiable by design (`node <script>`,
   `:1361-1393`) and, through A1/A2, are not even reached as test commands, so
   `_walk_make_test` reports `runs no command the judge can classify`
   (`:2218-2228`).
3. Even when classified, a whole suite is `REPO_TEST_FULL`, and `_decide`
   (`:156`) passes only `BOUNDED_FAST` and `NOT_APPLICABLE`. The judge
   measures cost by selection shape and has no notion of a cheap whole suite.
   Under make-v1 the only passing shape is a strict subset of the suite, i.e.
   removing required tests from the required phase.

## E3 Delivery route

See [CAMPAIGN_CONTRACT.md](CAMPAIGN_CONTRACT.md) "How the change reaches
consumers": judge at Core `main` head (ruleset `ref: refs/heads/main`), contract
and enforcement at the `CORE_ACTIONS_PIN` (`7657bbfa`), activated by L2.

## E4 Blast radius (design)

Required-check consumers: the 30-member projection in
`.github/actions/run-repository-verification/required-repositories.receipt.json`
(`rule: lifecycle == current`), including `Quantum-L9/.github`,
`Quantum-L9/Cursor-Governance`, `Quantum-L9/l9-ci-core`.

| Consumer | Verdict changes? | Why |
|---|---|---|
| every consumer without `pr_test_budget_seconds` | no | the new branch is reachable only through the field; L1 test 2 and the canary prove it |
| a consumer that already carries the key | no change in outcome | today the pinned contract rejects any unknown key, so no green consumer can carry it |
| `Quantum-L9/.github` | yes, after X1 | it declares the budget after L2; only intended change |

Baseline verdicts for the post-change comparison:

| Consumer @ revision | Judge `20261b6` verdict | Exit |
|---|---|---|
| `Quantum-L9/Cursor-Governance` @ `943a7e7` | `BOUNDED_FAST` (`bounded:6`) | 0 |
| `Quantum-L9/l9-ci-core` @ `20261b6` | `BOUNDED_FAST` (`bounded:3`) | 0 |

## E5 Follow-up findings (not fixed here)

| Id | Finding | Why excluded |
|---|---|---|
| A1 | followed scripts are scanned without `test_recipe` (`:2069-2077`); the message names a dependency's recipe line (`:2221-2228`) | changes verdicts for other consumers |
| A2 | `if`/`elif`/`while`/`until`/`!` taken as `argv[0]` (`_strip_command_prefix`, `:1709`) | same |
| B-core | `_follow_path` reports any absolute path as `UNKNOWN_SCRIPT` even outside a test recipe (`:2053-2056`) | same; `.github` fixed its side in #285 |

## E6 Proofs

Filled as lanes land: L1 head + audit, combined-revision runs of the changed
judge against `.github` (expected: `BUDGETED_FULL`, exit 0 with the field;
unchanged without it) and against the two baselines above (expected:
unchanged).

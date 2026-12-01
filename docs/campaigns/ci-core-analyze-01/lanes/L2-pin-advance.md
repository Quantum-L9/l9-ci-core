# L2 — §16 pin advance (activates L1's contract and enforcement)

**State: build for evidence only (D4 = BUILD-FOR-EVIDENCE).** The PR is opened
so the promotion canary runs every consumer with the old pins and the new pins.
It is **not** merged on a ready line: the CTO brings the per-consumer canary
verdicts and the rollback order to the master, who takes the merge decision to
the operator.

## Objective

Advance every `CORE_ACTIONS_PIN` in Core's workflows from
`7657bbfa87a2c329f4af892f416742412d352245` to L1's merge commit
`626a7440d465ef5b04667b366049f5d437ca05fa`, so the contract that admits
`pr_test_budget_seconds` and its enforcement in `run-repository-verification`
reach the fleet.

## Exclusive write paths

- The pin lines `python3 tools/advance_core_action_pins.py 626a7440d465ef5b04667b366049f5d437ca05fa`
  rewrites (today: `org-ci.yml`, `analyze-semgrep.yml`, `central-semgrep.yml`,
  `nightly-sink.yml`, `promotion-canary.yml`), and nothing else in them.
- `AGENTS.md`: append one dated section ("the §16 pin advance, applied"); no
  other edit (root files are append-only).
- Any file a repository gate regenerates because of the pin change (name it in
  the PR body).

## The AGENTS.md section must list

Activated (code under the pinned actions that changed since `7657bbfa`:
`run-repository-verification` and the `tools/l9_repo` it runs):
- #381 (L1): `pr_test_budget_seconds` (1..120) is a valid contract key;
  `run.py` runs the required test phase under that timeout.
- #374: `python3 -m tools.l9_repo … reconcile --facade` can migrate a
  consumer between released facades (acts only when a consumer runs it).
- #371: the required-repositories receipt's registry source moves from
  `08b2d07` to `d0d2927`; the member list is unchanged.

Not activated (no Core workflow pins them): #378 `resolve-service-tier`,
#375 `container-release`, `b0b2e16` `run-supply-chain --no-build`, and
`install-consumer-ci/tool-ownership.json` (served by the frozen `v2` tag).

Rollback: `python3 tools/advance_core_action_pins.py 7657bbfa87a2c329f4af892f416742412d352245`
(and `--check`) in one PR. If any consumer has declared `pr_test_budget_seconds`
by then, that consumer removes the field **first**; otherwise the rolled-back
contract rejects the key as unsupported.

## Acceptance criteria

1. `python3 tools/advance_core_action_pins.py 626a7440d465ef5b04667b366049f5d437ca05fa --check`
   passes; `626a744` is on `main`; no `7657bbfa` pin remains in a Core workflow.
2. Only the paths above change.
3. Repository gates and the promotion canary run on the PR. The CTO reports,
   per consumer named in the canary, verdict with base pins vs new pins; a leg
   that did not run is UNKNOWN, never pass. Any verdict change is a blocker to
   report, not to accept.
4. Auditor PASS at the exact head.

## Non-goals

No other edit to any workflow; no tag move; no merge without the master's
directive after the operator decision.

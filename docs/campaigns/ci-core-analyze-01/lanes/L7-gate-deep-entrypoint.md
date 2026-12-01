# L7 — admit Constellation.Gate as a deep nightly entry point (F6, D8 → M2)

**State: released (operator M2 = A, relayed by the master 2026-12-01T16:37Z).**
Tests first, written by the auditor; the builder implements; the auditor audits
the exact head. Paths are disjoint from L4/L5, so L7 runs alongside them.

## Problem (EVIDENCE F6, E13)

Constellation.Gate's `.github/workflows/l9-nightly.yml` calls the retired
`l9-ci-core/.github/workflows/nightly.yml@0d3d8d3c…`. Every run since
2026-09-06 has ended in a startup failure (87 runs). Gate has no admitted deep
entry point, so it gets no nightly at all.

## Objective

Core admits Gate in `.github/nightly/deep-entrypoints.json` with:

```json
{"repository": "Quantum-L9/Constellation.Gate", "workflow": ".github/workflows/deep-plan.yml", "contract": "gate-deep/v1", "scheduling": "dispatch"}
```

`org-nightly-dispatch` then plans Gate, and once apply is open (it is open
since 2026-11-20), it dispatches Gate on a changed night. The Gate CTO
retires the dead caller and ships the entry point, in one Gate PR in the same
change set.

## Contract Gate's PR must satisfy (relayed to the Gate CTO via the master)

One Gate PR, owned by the Gate CTO, that:

1. **Adds** `.github/workflows/deep-plan.yml`, triggered by
   `workflow_dispatch` only (no `schedule`, `push` or `pull_request`). Its
   inputs, all `type: string`, come in this order: `expected_sha`,
   `utc_slot`, `deep_contract`, `dispatch_key`, `mode`.
2. Sets `run-name: deep ${{ inputs.mode }} ${{ inputs.utc_slot }} ${{ inputs.deep_contract }} ${{ inputs.dispatch_key }}`
   exactly. Core finds history and deduplicates keys through `display_title`.
3. Admits before any heavy step. It refuses unless all of these hold:
   - the event is `workflow_dispatch` and the ref is the default branch;
   - `expected_sha` is 40 lowercase hex and equals `github.sha`;
   - `utc_slot` is a calendar date;
   - `deep_contract == gate-deep/v1`;
   - `dispatch_key` matches `^[A-Za-z0-9._:-]{8,200}$`.
4. `mode=plan` runs no heavy job. `mode=apply` runs Gate's deep suite once.
5. Concurrency is one group per slot and contract, with
   `cancel-in-progress: false`. Permissions are `contents: read`, plus only
   what the suite needs. No `checks: write` and no `security-events: write`:
   SARIF analysis stays in Gate's PR/main analysis.
6. **Deletes** `.github/workflows/l9-nightly.yml`, and carries no
   `uses: Quantum-L9/l9-ci-core/...` reference.

The source of every row is Core's
[`docs/nightly-deep-consumer-contract.md`](../../../nightly-deep-consumer-contract.md),
"What each consumer must expose". The Gate deep suite itself is Gate's choice;
it is recorded in the Core doc section the builder adds.

## Merge order

**Gate PR first, then Core L7.** `tools/nightly_apply.py`
`_read_permission` (`:198-210`) treats a missing entry-point workflow (404) as
`permission=denied`. That gives `UNKNOWN_PERMISSION`, which dispatches nothing
and **fails the apply run for every consumer**. Admitting Gate before its
`deep-plan.yml` is on its default branch would break the whole nightly.

The Core ready line is held until the Gate PR has merged. At that point the
CTO verifies `deep-plan.yml` exists and is `active` on Gate's default branch.

## Exclusive write paths (Core)

- `.github/nightly/deep-entrypoints.json`: one entry.
- `docs/nightly-deep-consumer-contract.md`: a Gate section, in the shape of the
  debt-repository sections. It also fixes the recorded drift at `:19`
  ("Closed by default", which predates the 2026-11-20 opening).
- `tests/workflows/test_org_nightly_dispatch.py`, and new test files under
  `tests/workflows/`.

## Acceptance criteria (failing tests first, by the auditor)

1. The admission file validates against `l9.nightly-deep-entrypoints/v1` and
   names Gate exactly as above. No duplicate repository; no duplicate contract.
2. Gate is a member of the registry projection
   (`required-repositories.receipt.json`). If it is not, the test fails; it
   is not skipped.
3. Plan with a Gate head that differs from its last successful apply
   → ELIGIBLE. Plan with the same head → SKIPPED_ALREADY_TESTED.
4. Apply transport fake: the entry-point workflow is 404 → `UNKNOWN_PERMISSION`
   and the run fails. This pins the merge-order reason as a test.
5. Existing dispatch tests stay green and unweakened.

## Proof after merge

The next scheduled `org-nightly-dispatch` apply lists Gate as DISPATCHED. A
Gate `deep apply` run concluding `success` follows. Both stay NOT_RUN until
observed. No dispatch by hand.

## Non-goals

No change to `nightly_dispatch.py` / `nightly_apply.py` logic, to the sink,
or to another consumer. No edit in Gate from Core. l9-pr-repair and
LLM-Router carry the same dead caller (E13); they are not in this lane.

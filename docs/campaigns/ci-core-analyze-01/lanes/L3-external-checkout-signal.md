# L3 — name the missing external read token (HELD)

**State: spec published, NOT released.** Held by the master (2026-12-01T09:44Z):
it matters only if the operator declines fix (A) for follow-up F4. Fix (A) is an
organization-admin act, outside any repository: add `L9_EXTERNAL_READ_TOKEN`
(same value) to the organization's **Dependabot** secrets, scoped to
`Quantum-L9/Cognitive.Engine.Graphs`.

## Problem (EVIDENCE F4)

A `dependabot[bot]`-triggered run receives only Dependabot-scoped secrets.
`L9_GITHUB_READ_TOKEN` is among them, `L9_EXTERNAL_READ_TOKEN` is not.
`.github/actions/checkout-external/checkout.py:136-148` then falls back to the
organization token for the non-Quantum-L9 repository `cryptoxdog/IB-Odoo_19`,
and git fails with a bare `403`. The failure is correct (fail-closed); its
message does not name the cause (L9-SIGNAL-001).

## Objective

When the declared repository's owner is outside the organization, the external
token is empty, and the fetch fails, the step's error names the cause:
`L9_EXTERNAL_READ_TOKEN is empty for this run; a Dependabot-triggered run
receives only Dependabot secrets — add it to the organization's Dependabot
secrets`. The verdict is unchanged: the step still fails.

## Exclusive write paths

- `.github/actions/checkout-external/checkout.py`
- `tests/` (new tests only)

## Acceptance criteria (tests first)

1. Owner outside the org, external token empty, fetch fails → exit 1 and the
   message names `L9_EXTERNAL_READ_TOKEN` and Dependabot secrets.
2. Owner outside the org, external token set → behaviour and messages unchanged.
3. Owner `Quantum-L9` → behaviour and messages unchanged.
4. No declaration → returns 0 as today.
5. No path skips the checkout or passes on a missing token (no Dependabot
   exemption).

## Non-goals

No change to which token is used, no skip, no workflow edit. Reaches consumers
only at a later §16 pin advance (its own canary evidence).

# L2: unit evidence

Status: first step built. No receipt, verdict or reuse decision has changed.

## Built

`pytest_report/l9_analyze_report.py` writes `outcomes` on every session line:
the node ids that failed, errored, were skipped, or were selected and never
reported. Every other selected item passed. Until now the plugin held each
test's outcome in memory and wrote only totals, so a failed run kept no record
of which of its tests had passed.

The line's schema stays `l9.analyze-pytest-session/v2`. `tools/analyze_receipt.py`
`read_sessions` accepts a line by its schema and reads named keys, so a line
with the added key and a line without it are both read as before. That matters
because the plugin ships with the pinned action and the receipt tool is read at
`workflow_sha`: for a while each sees the other's older form.

## Constraints the rest of this lane works under

Read from `Quantum-L9/.github` `semantics/receipt_catalog.yaml` (v3.61.0,
admitted) and Core's own law:

| Constraint | Source | Consequence |
|---|---|---|
| A reused receipt's own outcome must be the family's passing outcome | `currentness.reuse_rule` | A failed run is never a source. Reuse from a run that failed needs a receipt per unit, each with its own passing outcome. |
| The consumer re-derives every key coordinate from its own reads | `reuse_rule` | A unit's input digest is computed by the reusing job from its checkout, never copied from the source. |
| A receipt emitted from a reuse declares no `reuse_basis` | `reuse_rule` | A reused unit points at the run that executed it and is never a source itself. |
| Reuse does not lift an evidence age limit | `reuse_rule`; `policies/ORG_INVARIANTS.yaml` `assurance_evidence_maximum_age: P7D` | A unit receipt older than seven days is executed again. Core's pull-request reuse checks only artifact expiry today. |
| Contributions that pass independently do not prove their combination | `semantics/invariants.yaml` L9-INTEGRATION-001 | The merge group keeps running everything and reuses nothing (AGENTS.md section 77). |
| Core's receipt is not a registered family and has no `reuse_basis` | catalog `specializations`; `.l9/core-analyze-receipt.schema.json` | The v5 receipt carries `reuse_basis` per unit, and the family is registered through `.github`'s admission path. |

## Not built yet

- The unittest twin (`l9_analyze_unittest.py`) writing the same `outcomes`.
- Receipt v5 with `units[]`, the input digest of a test file's closure, and
  phase `inputs` in `l9.repo-execution/v2`.
- The SDK's vendored schema and reader (`l9-ci-sdk`
  `l9_ci/schemas/external/`, `l9_ci/integration/tests_observation.py`, locked
  to v4), Core's `.l9/sdk-compatibility.yaml`, and `.github`'s admission reader.
- The seven-day age check.

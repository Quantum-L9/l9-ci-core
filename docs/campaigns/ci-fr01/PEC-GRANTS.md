# PEC-GRANTS — campaign grant file for ci-core-pec-2026-12 (CI-FR01, lane B4-PEC-GRANTS)

Brief-SHA256: 868759126bb421165fff8fc6b4861d0036a8f5cf3f067f41ee22e677778df6f8

Repository: Quantum-L9/l9-ci-core. One PR per repository; the sibling PR carries the byte-identical
grant file on Quantum-L9/l9-ci-sdk.

## Problem

The AUD-PATCH-ROUTE (Cursor-Governance `ops/autonomy/coding_agent_binding_gate.py`
`registered_auditors`) accepts an auditor's test commit applied by a builder only when the
auditor is listed in the `auditors` field of a `docs/campaigns/<campaign>/cto-grants.json`
committed at `origin/main` of the repository the builder works in. No such file existed on
l9-ci-core or l9-ci-sdk main, so audit tests for core #465 and #466 could not reach their
branches, and the merge policy's re-read of the verdict-named tests reported
`AUDIT_TEST_MISSING` (Cursor-Governance `ops/autonomy/merge_policy.py` `audit_test_findings`).

## Change

Adds `docs/campaigns/ci-core-pec-2026-12/cto-grants.json` (sha256
`b4923e747f258867e975a91e97fd524d33565b9fd31d6220b292b6f941f54b56`), schema
`l9.cto-grants/v1` (Cursor-Governance `governance/cto-mode/schemas/cto-grants.schema.json`):

- `grants`: empty (this lane grants no paths).
- `auditors`: one entry — session `session_0144YsS13aLwZPDPVUf2n7eq`, cto_session
  `session_0144YsS5SiFVr1pYX4crX3kk` (the CI CTO), author `Claude <noreply@anthropic.com>`,
  brief_sha256 `0333eed30e89bae95553ec7d1ffd08fb8fbc851b7c9b908b156a8c4dc74293d4`.

## Decisions

- CTO ANSWER M-CI-004 (Q1, option a): only the CI CTO's auditor is listed. The prior CTO-PEC
  auditor `session_01X2K62HosK9puf815PMUYDz` and its verdicts/patches are not accepted in this
  campaign; the CI CTO's auditor re-audits #465/#466 and delivers its own tests.
- M-CI-004 Q2: `author` is this surface's git identity, `Claude <noreply@anthropic.com>`
  (`session_role.py register-auditor` records no author, so the CTO supplied it).
- M-CI-004 Q3: `brief_sha256` is the sha256 of the auditor launch brief recorded by
  `cto_mode.py launch-spec`, supplied by the CTO.
- No field beyond the schema; #465/#466 are not edited.

## Validation

Validator: Cursor-Governance `ops/scripts/validate_cto_grants.py` at `7742cc047df3ddfa2cd2187e26cf36801ca32cc3`. It needs the
schema and gate beside the files it checks, so it ran with `--root` set to a scratch root
holding copies of `governance/cto-mode/schemas/cto-grants.schema.json` and
`ops/autonomy/*.py` from that revision plus this repository's `docs/campaigns` tree:

```
$ .venv/bin/python ops/scripts/validate_cto_grants.py --root <scratch root with Quantum-L9/l9-ci-core docs/campaigns>
PASS: every campaign cto-grants.json is valid (schema and binding-gate shape)
exit=0
```

Negative control (same root, brief_sha256 corrupted to a non-hex value):

```
FAIL: docs/campaigns/ci-core-pec-2026-12/cto-grants.json: schema: 'ZZZZeed30e89...' does not match '^[0-9a-f]{64}$'
exit=1
```

## Acceptance

- [x] The grant file validates against the Cursor-Governance schema and the binding gate's
  `_valid_grant_document` (output above).
- [x] It names auditor `session_0144YsS13aLwZPDPVUf2n7eq` with brief_sha256 for its brief.
- [ ] After merge, the `AUDIT_TEST_MISSING` reason on core #465/#466 is gone when their binding
  gate re-runs. NOT RUN: this needs the merge and the CI auditor's re-delivered tests
  (M-CI-004 Q1). Evidence is recorded here once merged.

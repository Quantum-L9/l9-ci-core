# Analyze receipt v4: consumer census (2026-12-12)

Campaign `ci-activation-12-12`, lane E (P1) ANALYZE RECEIPTS v4. Operator law for
the campaign: connect, activate, integrate only; nothing new. This report records
which consumers read Core's Analyze receipt (`l9.core-analyze-receipt/v4`,
[`docs/analyze-receipt.md`](../analyze-receipt.md),
[`.l9/core-analyze-receipt.schema.json`](../../.l9/core-analyze-receipt.schema.json))
and whether each one is proven on real receipts. It changes no code, workflow or
schedule. A missing binding is routed to its owner.

## Receipts used

| Receipt | Repository / run | Artifact | sha256 | Result |
|---|---|---|---|---|
| Named source | `Quantum-L9/.github` run `48884295616` (the v3.57.0 CI evidence, Core `e0b464aa`) | `16575290202` | not read | **Not reached.** This session cannot read `Quantum-L9/.github` over the API ("GitHub access to this repository is not enabled for this session"), so the archive was not downloaded |
| Recent real run | `Quantum-L9/l9-state` run `48879732459` attempt 1, head `6186971d`, Core `e0b464aa` | `16571324360` (`l9-core-analyze-receipt-48879732459-1-org-semgrep`) | zip `377f74dd11cb12c380036b5f0ec3253a925634799b0680eb7237e60840f0e388` (equals GitHub's artifact digest); `l9-core-analyze-receipt.json` `dbf4107ebdb4fbcd7eab26f863869365f87c18f92e84dd4c3b70b1156e01fd22` | schema `l9.core-analyze-receipt/v4`; all 23 top-level keys Foundation requires are present |

Both receipts come from the same Core revision, `e0b464aa`.

## Consumers

| Consumer | File:line that reads the receipt | Receipt fields used | Proven on a real receipt | Missing binding → owner |
|---|---|---|---|---|
| Foundation admission (FND-L7 runtime) | `Quantum-L9/.github` `.claude/skills/l9-projection-admission/scripts/check_admission_closure.py:207-228` (schema `l9.core-analyze-receipt/v4`, artifact prefix `l9-core-analyze-receipt-`, file `l9-core-analyze-receipt.json`), `:3501-3518` (required keys, phase statuses, suite actions, raw-report keys, counts), `:3677` (judges one suite from one verified receipt) | every top-level key (`schema` … `errors`); `phases` with statuses `pass`/`fail`/`not_run`/`unknown`; `selected_suite` actions; `raw_report.phases`/`test_scope`/`expected_tests`; the count fields; `obligations`; `completeness`; the run, attempt, revision, Core sha and workflow path/blob binding | **Yes**, by its own suite on recorded real receipts (`tests/recorded_core_receipts/records.json`: 2 v4, 3 v3). The field contract also holds on l9-state run `48879732459`. **No** on run `48884295616`: not reached here, and not yet bound on `.github` `main` | Bind run `48884295616` / artifact `16575290202` in the FND-L7 runtime → **FND** |
| Cursor-Governance `audit_verdict.py` | none. It reads the auditor's `Required CI at <sha>: <n>/<m> success` line (`ops/autonomy/audit_verdict.py:223-239`), which comes from check-run conclusions | none | No | It does not consume the receipt. Bind the verdict's required-CI evidence to the receipt's `verdict` and `completeness` → **CG** |
| Cursor-Governance `cto_campaign.py` ready-check | none. It reads REST pull facts and required checks (`ops/autonomy/cto_campaign.py:958-981`, ready findings `:393-426`) | none | No | It does not consume the receipt. Bind ready-to-merge to the head's receipt `verdict` → **CG** |
| State / Conformance qualification | documents only. `Quantum-L9/l9-state` `docs/campaigns/state-first/OPQ/STATE-0.1.0-QUALIFICATION.md:106,200,208-239` cites receipt fields by hand, with a byte copy at `qualification/core-analyze-pr24/l9-core-analyze-receipt.json`. `Quantum-L9/l9-conformance` has no reader | `completeness.status`, the test-phase counts, `verdict`, the artifact id and sha256 (read by a person) | Yes for the record (runs `48627112236`, `48631919546`, `48632979255`), but no code reads it | No programmatic reader in the qualifier → **State CTO** |

## Routing (one line each, through the CI CTO)

- **FND:** bind Core Analyze receipt run `48884295616` / artifact `16575290202` (Core `e0b464aa`) in the FND-L7 admission runtime; the v4 reader at `check_admission_closure.py:3677` is already there.
- **CG:** `audit_verdict.py` and `cto_campaign.py` judge required CI from check-run conclusions and read no Analyze receipt; bind both to the head's v4 receipt `verdict` and `completeness`.
- **State CTO:** State qualification cites v4 receipts in documents only; bind the qualifier to read the receipt (as Foundation's admission does), not a hand-copied table.

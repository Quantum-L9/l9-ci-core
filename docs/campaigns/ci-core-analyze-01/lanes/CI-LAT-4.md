# CI-LAT-4: CI-CLASS promotion readiness and the mode-flip gate

Campaign `ci-core-analyze-01`. Builder lane, assigned by the CTO on
2026-12-08. Lane repositories: `Quantum-L9/l9-ci-core` (this spec, the checker
and the gate) and `Quantum-L9/Cursor-Governance` (its test roots). This spec is
committed in each lane PR.

## Task

Activate pull-request test scope and classification only under the existing
CI-CLASS promotion criteria: CI-CLASS spec section 8 and
SHADOW-MISMATCH-COUNTER.md. Build on the merged Core #420/#428 and CG #1600.

- **No repository's `mode` changes in this lane.** The shadow-mismatch count
  has no green count yet; CI-LAT-6 (PEC CTO) fixes that. The `mode` key is
  owned by this campaign and is unchanged here.
- **Deliverable 1, the promotion-readiness checker:**
  `tools/pr_class_promotion.py evaluate`. Given a repository's
  shadow-mismatch evidence, it prints every criterion with its evidence and a
  single `PROMOTE` or `HOLD` verdict. `HOLD` is the default.
- **Deliverable 2, the gate:** a mode flip to `on` is refused unless a
  PROMOTE receipt for that repository, judged at that time, is committed with
  it (`check`, run by a test over `.l9/pr-classes.json` on every Core PR).
- **Deliverable 3, the Cursor-Governance side:** CG's test roots are ready for
  scope, with no behaviour change while in shadow.
- **Preserved:** the optional per-repository `audit_intensity` key and its
  tests (conformance C1, l9-ci-core#446, merged `d97be5942`).

## The criteria (all must hold; any one failing is HOLD)

| Criterion | Holds when | Source |
|---|---|---|
| `shadow_mode` | the entry in `.l9/pr-classes.json` is `shadow` now | spec 8.2 |
| `evidence_present` | a shadow-mismatch snapshot (count issue `l9-shadow-snapshot`) was given and is the counter's current schema | counter |
| `evidence_fresh` | the snapshot was scanned at most 24 h before the evaluation, and not after it | counter scans every 6 h |
| `shadow_window` | at least 48 h between the first and last counted docs-classed run | spec 8.2, `EXIT_HOURS` |
| `clean_docs_prs` | at least 10 distinct clean docs-classed pull requests | spec 8.2, `EXIT_DOCS` |
| `zero_mismatches` | no mismatch, folded history included | spec 8.2 |
| `zero_unknowns` | no unknown; an unknown blocks like a mismatch | counter "Exit criterion as read" |
| `kill_switch` | `kill_switch` is a boolean, off, and setting it turns this repository to `off` (`pr_class.resolve_policy`) | spec 8a |
| `rollback_documented` | spec 8a documents the kill switch and the per-repository `mode: off` rollback | spec 8a |
| `fail_closed_fallback` | a malformed configuration, with the repository at `on`, classes it `code`, not lean, CodeQL full (`pr_class.classify`) | spec 8.1 |

The thresholds and the counting are the counter's own (`EXIT_DOCS`,
`EXIT_HOURS`, `tally`, `fold`), imported, so the checker and the counter
cannot drift. Missing, malformed, superseded (`snapshot/v1`) or stale evidence
holds. Evidence is read only through `shadow_mismatch.snapshot_of()`, never by
parsing the issue body (PEC CTO condition: CI-LAT-6-SHADOW may change how the
evidence is stored and posted; the verdict rules and counts stay the same).

## The gate

`check_promotions` refuses any repository at `mode: on` unless
`.l9/pr-class-promotions/<owner>/<name>.json` (written by `evaluate --record`
on PROMOTE) holds a receipt that:

- names that repository;
- records the entry it judged, at `mode: shadow`, and the current entry equals
  it except `mode` (no other key may change in the flip);
- carries the snapshot it judged, with matching digests;
- **re-evaluates to PROMOTE** from that snapshot at its own evaluation time,
  so a hand-edited verdict, tampered evidence or stale evidence is refused.

`CoreConfigurationGateTests.test_every_mode_on_repository_has_a_promote_receipt`
runs the gate over the shipped configuration on every Core pull request.

## Evidence today (2026-12-08)

The count issue (l9-ci-core#421) still carries a `l9.shadow-mismatch-snapshot/v1`
snapshot, scanned 2026-12-03T12:55:54Z. Both shadow repositories evaluate to
**HOLD** (`evidence_present`: no current snapshot; the v1 schema is superseded). The `mode` values
are unchanged: Cursor-Governance `shadow`, l9-ci-core `shadow`.

## Tests

`tests/tools/test_pr_class_promotion.py`:

| Requirement | Test |
|---|---|
| HOLD with missing evidence | `test_missing_evidence_holds`, `test_evaluate_without_evidence_holds_and_writes_nothing` |
| HOLD per failed criterion | `test_a_repository_not_in_shadow_holds`, `test_stale_evidence_holds`, `test_evidence_scanned_after_the_evaluation_holds`, `test_a_short_shadow_window_holds`, `test_too_few_clean_docs_prs_holds`, `test_re_runs_of_one_pr_count_once`, `test_one_mismatch_holds`, `test_a_folded_mismatch_still_holds`, `test_one_unknown_holds`, `test_the_kill_switch_on_holds`, `test_a_missing_kill_switch_holds`, `test_an_undocumented_rollback_holds`, `test_a_fallback_that_does_not_fail_closed_holds` |
| PROMOTE only when every criterion is evidenced | `test_every_criterion_evidenced_promotes`, `test_evaluate_prints_the_evidence_and_one_verdict` |
| a mode flip without PROMOTE is refused | `ModeFlipGateTests` (no receipt, HOLD receipt, forged verdict, tampered evidence, other repository, entry changed, stale evidence), `CoreConfigurationGateTests` |
| audit_intensity preserved | `tests/workflows/test_pr_class.py` `AuditIntensityTests`, `AuditIntensityIsInertTests` unchanged and passing |

## Blast radius and rollback

- No workflow behaviour changes: the checker and the gate read only. No
  consumer's run changes; `org-ci.yml`, `tools/pr_class.py`,
  `tools/shadow_mismatch.py` and `.l9/pr-classes.json` are untouched.
- The gate adds one refusal: a future `mode: on` needs a receipt.
- Rollback: revert this PR.

## Path clearance (2026-12-08)

The PEC CTO cleared every Core path, with these conditions:

- the test module is registered in Repo.mk `REPO_TEST_MODULES` (no
  `self-ci.yml` change);
- the CG entry's `test_roots` key in `.l9/pr-classes.json` mirrors
  Cursor-Governance's `ops/config/pr-class-test-roots.json` (CG #1631);
  `mode` stays `shadow` and `audit_intensity` is untouched;
- evidence is read only through `shadow_mismatch.snapshot_of()`;
- `tools/nightly_sink.py`, `tools/pr_expense_guard.py`,
  `tools/shadow_mismatch.py` and their tests are not touched.

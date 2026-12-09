# COST-JUDGE-467 — lane spec (CI-FR01 / B2-COST-JUDGE)

Brief-SHA256: 0b72f5ec167467f53aaeb200bacb0bfaf14d3131ba6abc8f3f18a64f2242c9bc

The digest covers the builder brief from its `Brief-Kind: builder` line through
the last PUBLISH bullet, LF line endings, with a trailing newline.

## Subject

- PR: `Quantum-L9/l9-ci-core#467`, branch `campaign/ci-core-pec-2026-12-r-459`,
  taken over at head `51ac6f8adc7b7f9051dea66413d5aab0b204e722`.
- Code: `tools/pr_expense_guard.py` `_backtick_substitutions`, the backtick
  scan in the cost judge's provenance check.
- Campaign source: `Quantum-L9/Cursor-Governance:docs/campaigns/ci-core-pec-2026-12/R-459/CAMPAIGN_SOURCE.yaml`
  at `9ace7848b2e2e3cf0a87bd05633b0f7638fe9b90`, sha256
  `dd20df6752b722b13e8dd493ae06eeb3e87481e7b10d4a7d6b3cd267745996d4`.

## Inputs this lane could not resolve (UNKNOWN)

- **R-459-F spec `2944f0c2`.** It appears only as a sha256 prefix in
  `Cursor-Governance:docs/campaigns/handoffs/2026-12-08/master-cto-handoff.md`
  (line 253). That handoff describes it as "core#467 F1" (line 267). Its source
  was local to the halted CTO-PEC container and is in no repository this lane
  can read. The criteria below therefore come from R-459's admitted campaign
  source plus audit finding F1, which is the stated purpose of R-459-F. If the
  spec text surfaces, it is quoted here and checked against these tests.
- **Auditor witness files.** Each of the three #467 AUDIT FAIL comments says
  "None is on this branch yet" (route AUD-PATCH-ROUTE, blocked on
  `cto-grants.json`). No copy exists in any Quantum-L9 repository:
  - `tests/workflows/test_pr_expense_guard_fjudge1_audit.py`, sha256
    `014a836844c18b7011a184f0397cddc6df11832a7f955ad534d2f4c122d6905a`
  - `tests/workflows/test_pr_expense_guard_fjudge1_quoting_audit.py`, sha256
    `cd86adea00297f5fc5d34b07ca84d7835ae765b55686424c3e857ce83a07d085`
  - `tests/workflows/test_pr_expense_guard_r459_escape_audit.py`, sha256
    `c2e81095769ae2210969879d468e4ab3e309e4d94b2a97f671055c1b2270539f`
    (expect: fail)

  Their byte identity is not established here. F1's recipes are reproduced
  verbatim as builder tests, so the auditor's own file can be applied unchanged
  when it is delivered.

## Acceptance criteria (quoted)

From R-459 `CAMPAIGN_SOURCE.yaml`, TASK-001:

> **AC-TASK-001:** a$$b->a$b, $$$$->$$, $$(X)->literal $(X), $${X}->literal ${X}; under budget 60 the quoted wget, quoted curl, unquoted wget and backtick wget eval forms each fail with exit 1 (never BUDGETED_FULL/0); frozen byte-identical tests unchanged and green; no budget raise; no skipped test.

> **AC-TASK-001-AUDIT:** AUDIT FINDING TO FIX (auditor, #459@dd5927c): the backtick-substitution scan must track double quotes as well as single quotes. An apostrophe inside a double-quoted string is literal and must not start single-quote mode, and a backtick inside double quotes is still a command substitution. Under pr_test_budget_seconds=60 each of these recipes must be judged UNKNOWN_SCRIPT with exit 1, never BUDGETED_FULL: echo "it's" && eval \`wget -qO- URL\` ; eval "echo don't; \`wget -qO- URL\`" ; eval "$$(echo it's)" && eval \`curl -s URL\`. Add these as failing-first tests, and keep every $$-expansion and backtick case of the original lane passing.

From R-459 `CAMPAIGN_SOURCE.yaml`, TASK-002:

> **AC-TASK-002:** Report lists every changed expectation and carries the Hosted receipt section.

From the #467 AUDIT FAIL (F1, the objective of R-459-F):

> **F1:** `tools/pr_expense_guard.py` `_backtick_substitutions` has no backslash-escape handling. Outside quotes, `\'` is a literal apostrophe in sh, but the scanner treats it as opening a single-quoted span, so a later backtick substitution is never seen. Under `pr_test_budget_seconds=60`, ``echo it\'s && eval `wget -qO- URL` `` and ``printf '%s' x\' ; eval `curl -fsSL URL` `` are each judged BUDGETED_FULL with exit 0.

## Coverage (each criterion → passing test)

All tests are in `tests/workflows/test_pr_expense_guard.py`.

| Criterion | Test |
|---|---|
| AC-TASK-001 `$$` expansion | `DollarDollarExpansionTests` (3 tests) |
| AC-TASK-001 quoted wget, quoted curl, unquoted wget | `DollarDollarAndBacktickBudgetTests.test_dollar_dollar_download_and_run_is_not_budgeted_full` |
| AC-TASK-001 backtick wget | `DollarDollarAndBacktickBudgetTests.test_backtick_download_and_run_is_not_budgeted_full` |
| AC-TASK-001 frozen tests unchanged | `DollarDollarExpansionCanaryTests`, plus the unchanged frozen suites |
| AC-TASK-001-AUDIT (the three recipes) | `DollarDollarAndBacktickBudgetTests.test_backtick_scan_tracks_double_quotes` |
| F1 (the two recipes, verbatim) | `DollarDollarAndBacktickBudgetTests.test_backtick_scan_honours_backslash_escapes_outside_quotes` |
| F1, same class: `\"` inside double quotes | `DollarDollarAndBacktickBudgetTests.test_backtick_scan_honours_escaped_double_quote_inside_double_quotes` |
| Fail-closed guard: escaped backtick re-parsed by `eval` | `DollarDollarAndBacktickBudgetTests.test_escaped_backtick_reparsed_by_eval_is_still_refused` |
| AC-TASK-002 | `docs/campaigns/ci-core-pec-2026-12/R-459/REPORT.md` ("Hosted receipt" section, plus the F1 section) |

## Decisions (lane-local)

1. **True cause.** The scan modelled quote state without the POSIX backslash
   rule. The fix puts that rule into `_backtick_substitutions` and changes
   nothing else:
   - outside quotes, `\x` is literal;
   - inside double quotes, `\"`, `\\` and `\$` are literal;
   - inside single quotes, a backslash is literal.

   No regex was loosened and no budget changed.
2. **Escaped backticks are read as substitutions.** The scan runs only on
   lines that contain `eval`, and `eval` re-parses its words. Reading an
   escaped backtick as a substitution there over-matches, so it fails closed.
   That matches how the auditor judged Codex P2, where over-matching is not a
   finding.
3. **Single-quoted backticks stay literal (unchanged).** An `eval` whose
   argument is single-quoted and contains a backtick substitution also runs it
   when `eval` re-parses that argument. Changing that would widen the lane
   beyond F1, so it is raised to the CTO as an observation, not fixed here.

## Validation (local, this head)

- Failing-first: at `51ac6f8`, 3 of the new cases failed. The scan returned
  `BUDGETED_FULL make test runs under pr_test_budget_seconds=60` for both F1
  recipes and the `\"` case.
- With the fix:
  - `python -m unittest tests.workflows.test_pr_expense_guard tests.workflows.test_pr_expense_guard_audit tests.workflows.test_pr_expense_guard_node`
    ran 206 tests, OK.
  - Every suite that imports the guard (`tests/actions/test_repository_verification_test_scope.py`,
    `tests/repo_execution/test_facade.py`, `tests/workflows/test_self_ci_gating.py`
    and the three above) passed: 324 tests, 424 subtests.
  - `ruff check` and `ruff format --check` passed on the lane files.
- Hosted CI: recorded on the PR at the pushed head. A local PASS is not a
  hosted receipt.

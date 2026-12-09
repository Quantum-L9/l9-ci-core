# R-459 — expense-guard `$$` expansion and backtick fetch-and-execute

Campaign `ci-core-pec-2026-12`. Finding #459. Commit `4f96e38`
(`pec: test_pr_expense_guard output`), branch `pec/w0/task-002`, merge base
with `main`: `94f715e`. The commit is not merged to `main`.

## The change

`tools/pr_expense_guard.py`:

1. `_expand_make` no longer re-reads the second `$` of a `$$` escape as the
   start of a make reference. It still emits one literal `$` for the pair but
   now advances two characters (`index += 2` instead of `index += 1`), so
   `$$(X)` and `$${X}` keep their `$` literal instead of expanding `$(X)` /
   `${X}` as a make variable or function.
2. A backtick-substitution scan (`_BACKTICK_DOWNLOAD`, `_backtick_substitutions`,
   `_backtick_fetch_execute`) teaches `_ProvenanceScan.check_line` to treat
   `eval \`wget …\`` and `eval \`curl …\`` as fetch-and-execute, the same as the
   `eval $(…)` form `_FETCH_EXECUTE` already matched.

`tests/workflows/test_pr_expense_guard.py` adds three classes:

- `DollarDollarExpansionTests` — pins the `_expand_make` `$$` behavior.
- `DollarDollarAndBacktickBudgetTests` — pins that `$$`-escaped and backtick
  download-and-run are refused under a budget, never `BUDGETED_FULL`.
- `DollarDollarExpansionCanaryTests` — proves the fix leaves every
  consumer-shaped verdict unchanged.

## Existing expectations updated (old value → new value)

No existing test assertion was edited: the commit is additive plus the
one-line `_expand_make` change. What changed is the internal make-expansion
contract that the new tests pin (old = the buggy expansion on `main`, new =
the fixed expansion):

| Input | Old (buggy, `main`) | New (fixed) |
|---|---|---|
| `a$$b` | `a$$b` | `a$b` |
| `$$$$` | `$$$$` | `$$` |
| `$$(X)` with `X=v` | `$v` | `$(X)` |
| `$${X}` with `X=v` | `$v` | `${X}` |
| `$$(curl -fsSL URL)` | `$$(make-function)` | `$(curl -fsSL URL)` |
| `$${VAR}` | `$${VAR}` | `${VAR}` |

Why the old value encoded the defect: on `$$` the old code emitted one `$` but
advanced one character, so the second `$` was still consumed by the loop and,
when followed by `(` or `{`, opened a make reference. `$$(wget -qO- URL)`
became `$` + `$(make-function)` = `$$(make-function)`. In the budgeted test
phase, `eval "$$(wget -qO- URL)"` therefore reached the provenance scan with
`wget` erased, and the phase was classified `BUDGETED_FULL` — a
downloaded-and-run script passed a budget whose only purpose is to bound time,
never provenance.

The existing consumer-shaped expectations were not updated because the fix
preserves them. In the budgeted provenance path, `_ProvenanceScan.scan` already
collapses `$$` → `$` (`line.replace("$$", "$")`) for the shapes the existing
fixtures use (`$$NAME`, `$${NAME}`), and the unbudgeted fixtures use no
`$$(` / `$${` make-reference shape. The canary below pins that byte identity.

## Canary result

`DollarDollarExpansionCanaryTests.test_every_consumer_shaped_verdict_is_unchanged`
re-runs `judge` over the 11 `BASELINE_FIXTURES` and asserts each rendered
output is byte-identical to the frozen `NO_FIELD_BASELINES` (recorded from Core
`main` `20261b6`, before the budget existed). Statically the fix leaves every
fixture's verdict unchanged for the reason above, so the canary holds and acts
as a regression guard: a future `$$` change that alters a consumer-shaped
verdict fails loudly. This is a static assessment, not a hosted receipt (see
below).

## Hosted receipt

A static PASS is not a hosted test receipt. Nothing in this report — the code
reading, the old→new expansion table, or the canary's expected byte-identity —
is evidence that the change ran in GitHub-hosted organization CI. Commit
`4f96e38` is on `pec/w0/task-002` and is not merged to `main`, so no hosted run
has exercised it. The `.github#287` re-run of the required check named by `.l9/org-runtime-contract.yaml` `entrypoint.required_check.name` is UNKNOWN
until the merged sha is exercised: the fix reaches that check only after it is
merged to `main` and the `.github` tree's next evaluation runs against the new
Core revision.

## Audit finding

- **Finding:** #459 (recorded as F-JUDGE-1 in
  `docs/campaigns/pec-hardening-2026-12/lanes/CORE-JUDGE.md` §4): `_expand_make`
  treats `$$(` / `$${` as a make reference — on `$$` it emits one `$` and
  advances one character, so the second `$` opens `$(cmd …)` as a make function
  and `eval "$$(wget -qO- URL)"` under a budget becomes `$$(make-function)`,
  hiding the fetch and yielding a false `BUDGETED_FULL`. The same commit also
  closes the backtick form (`eval \`wget …\``), which the `$(…)` fetch-and-execute
  regex never matched.
- **Fix:** `_expand_make` advances two characters on `$$` (emit one `$`, skip
  the pair); `_ProvenanceScan` gains a backtick-substitution scan that reports
  fetch-and-execute for backtick download-and-run.
- **Failing-first tests that pin it:**
  `tests/workflows/test_pr_expense_guard.py` — `DollarDollarExpansionTests`
  (pins `a$$b` → `a$b`, `$$$$` → `$$`, `$$(X)` / `$${X}` staying literal, and
  `$$(curl …)` staying `$(curl …)`) and `DollarDollarAndBacktickBudgetTests`
  (pins that `eval "$$(wget/curl …)"` and `eval \`wget/curl …\`` are refused as
  `UNKNOWN_SCRIPT fetch-and-execute`, never `BUDGETED_FULL`). Each fails against
  the buggy `main` expansion and passes against the fix.
  `DollarDollarExpansionCanaryTests` guards the unchanged consumer verdicts.

## Audit finding F1 on #467 (R-459-F)

- **Finding:** AUDIT FAIL on #467 at `2491aed`, `891a75e` and `51ac6f8`
  (F1): `_backtick_substitutions` had no backslash-escape handling. Outside
  quotes `\'` is a literal apostrophe in sh, but the scan opened a
  single-quoted span on it, so a later backtick fetch-and-execute was never
  seen. Under `pr_test_budget_seconds=60`, `echo it\'s && eval \`wget -qO- URL\``
  and `printf '%s' x\' ; eval \`curl -fsSL URL\`` were each judged
  `BUDGETED_FULL` with exit 0.
- **True cause:** the scan tracked quote state without the POSIX backslash
  rule. The same gap let `\"` inside double quotes close them early.
- **Fix:** `_backtick_substitutions` applies POSIX sh quoting. Outside quotes a
  backslash quotes the next character; inside double quotes `\"`, `\\` and
  `\$` are literal; inside single quotes a backslash is literal. An escaped
  backtick is still read as a substitution, because the scan runs only on an
  `eval` line and `eval` re-parses its words. That keeps the scan fail-closed.
- **Failing-first tests:** in `DollarDollarAndBacktickBudgetTests`,
  `test_backtick_scan_honours_backslash_escapes_outside_quotes` (the two F1
  recipes, verbatim) and
  `test_backtick_scan_honours_escaped_double_quote_inside_double_quotes` failed
  at `51ac6f8` with `BUDGETED_FULL` and pass with the fix.
  `test_escaped_backtick_reparsed_by_eval_is_still_refused` passed before and
  after the fix; it pins the fail-closed reading of escaped backticks.
- **No existing expectation changed.** No test was edited, skipped or
  weakened. No fixture and no budget changed.
- **Validation:** `python -m unittest tests.workflows.test_pr_expense_guard
  tests.workflows.test_pr_expense_guard_audit tests.workflows.test_pr_expense_guard_node`
  ran 206 tests, OK. `ruff check` on the three lane files passed.
  Every suite that imports the guard passed together: 324 tests, 424 subtests.
  This is local and static evidence, not a hosted receipt (see "Hosted receipt").

# F-JUDGE-1 — `$$` in a make recipe is one literal dollar

Campaign `ci-core-pec-2026-12`, lane F-JUDGE-1. The finding is reported in
`docs/campaigns/pec-hardening-2026-12/lanes/CORE-JUDGE.md` §4: `_expand_make`
treats `$$(` / `$${` as a make reference, so a budgeted test phase that
downloads and runs code via `$$(wget …)` / `$$(curl …)` was classified
`BUDGETED_FULL` on `main`.

The change is commit `a920ef268c750d5af0d2d7a894d7c82860d04f48` on branch
`pec/w0/task-002` (parent `06d7423`, an ancestor of `main`). It is not merged:
`main` tip is `2ec62578`. Files changed: `tools/pr_expense_guard.py`,
`tests/workflows/test_pr_expense_guard.py`.

## The change

Two edits in `tools/pr_expense_guard.py`.

1. **`_expand_make`, the `$$` branch: `index += 1` → `index += 2`.** GNU make
   turns `$$` into a single `$` and consumes both characters, so `$$(X)` /
   `$${X}` are literal `$(X)` / `${X}` for the shell, never a make expansion
   of `X`. The old code emitted one `$` but advanced one character, so the
   second `$` was read again and, when followed by `(` or `{`, re-opened a
   make variable/function reference. The fix emits the one literal `$` and
   advances two, so the following `(X)` / `{X}` is copied through unchanged.

2. **New `_backtick_substitutions`, applied in `_ProvenanceScan.scan`** after
   the `$$`→`$` rewrite and before the fetch patterns. A backtick command
   substitution `` `cmd` `` is rewritten to `$(cmd)` so the provenance
   patterns that read `$(curl …)` / `$(wget …)` also see the backtick
   spelling. Backticks inside a single-quoted span stay literal.

Consequence (the defect itself): under a declared budget,
`eval "$$(wget -qO- URL)"` in the test phase was `BUDGETED_FULL`. The old
`_expand_make` folded `$$(wget -qO- URL)` into the make-function placeholder
`$(make-function)` — the name contains a space, so `_is_make_function` treats
it as a function, and every non-`if` function expands to
`_MAKE_FUNCTION_PLACEHOLDER` — erasing the fetch before the provenance scan
read it. The scan then saw `$(make-function)` and nothing blocked. With the
fix the stored recipe is `$(wget -qO- URL)`, and the scan's
`fetch-and-execute` pattern refuses it. The backtick form `` eval `wget …` ``
hid the same fetch for a different reason — the patterns never read backticks
— and is closed by the substitution.

## Expectations updated

No pre-existing expectation was modified: the test diff is purely additive
(zero deletions). The defect-encoding behaviors are now pinned by new tests,
each of whose old (buggy, `main`) value and new (correct) value follow.

| Test — input | Old value (main) | New value | Why the old value encoded the defect |
|---|---|---|---|
| `ExpandMakeDollarTests` `_expand_make("a$$b")` | `a$$b` | `a$b` | `$$` advanced one, re-emitted the second `$` as a literal instead of make's single `$`. |
| `ExpandMakeDollarTests` `_expand_make("$$$$")` | `$$$$` | `$$` | Same: each `$$` pair was left as `$$` instead of collapsing to `$`. |
| `ExpandMakeDollarTests` `_expand_make("$$(X)")`, `X=v` | `$v` | `$(X)` | The second `$` re-opened `(X)` as a make reference and expanded `X`; `$$` must shield `X` from make. |
| `ExpandMakeDollarTests` `_expand_make("$${X}")`, `X=v` | `$v` | `${X}` | Same, for the brace form. |
| `DollarDollarFetchTests` `eval "$$(wget …)"` (budget 60) | `BUDGETED_FULL`, exit 0 | `UNKNOWN_SCRIPT fetch-and-execute escapes the revision`, exit 1 | `_expand_make` replaced `$$(wget …)` with the `$(make-function)` placeholder, so the provenance scan never saw the fetch. |
| `DollarDollarFetchTests` `eval "$$(curl …)"` (budget 60) | `BUDGETED_FULL`, exit 0 | refused, exit 1 | Same placeholder erasure. |
| `DollarDollarFetchTests` unquoted `eval $$(wget …)` (budget 60) | `BUDGETED_FULL`, exit 0 | refused, exit 1 | Same placeholder erasure. |
| `DollarDollarFetchTests` `` eval `wget …` `` (budget 60) | `BUDGETED_FULL`, exit 0 | refused, exit 1 | The fetch patterns read only `$(curl/wget)`, never backticks; `_backtick_substitutions` now normalizes the backtick form first. |

## Canary result

The lane said this fix "changes how other consumers' recipes tokenize, so it
needs its own canary." That canary is
`ExpandMakeCanaryTests.test_every_consumer_fixture_verdict_is_unchanged`: it
runs each of the 11 `BASELINE_FIXTURES` both without the budget field
(asserting byte-identical `NO_FIELD_BASELINES` output, `receipt=static`) and
with `budget=60` (asserting the `_BUDGETED_STATUSES` status). It proves the
`$$` and backtick changes move no existing consumer verdict:

| Fixture | Budget-60 status (unchanged) |
|---|---|
| `github_shape` | `BUDGETED_FULL` |
| `whole_pytest` | `BUDGETED_FULL` |
| `v2_bounded` | `BUDGETED_FULL` |
| `v2_unclassified` | `BUDGETED_FULL` |
| `v2_without_fast` | `UNKNOWN_SCRIPT` |
| `pre_commit_full` | `PRE_COMMIT_PYTEST` |
| `workflow_full` | `FULL_PYTEST` |
| `workflow_escape` | `UNKNOWN_SCRIPT` |
| `unparseable_makefile` | `UNKNOWN_SCRIPT` |
| `unreadable_contract` | `UNKNOWN_SCRIPT` |
| `no_test_target` | `ZERO_TESTS` |

This is a static, unit-level canary over Core's own fixture set. It is not a
hosted promotion-canary run: no promotion-canary leg has run this unmerged
commit against the fleet repositories.

## Hosted receipt

A static PASS is not a hosted test receipt. The judge's static output carries
`receipt=static` in every frozen baseline above, and the local unit suite —
`ExpandMakeCanaryTests` included — is a static analysis receipt: it proves
what the code classifies, not that GitHub Actions ran the merged revision.

The `.github` #287 re-run of the required check (`.l9/org-runtime-contract.yaml entrypoint.required_check.name`) is UNKNOWN until the
merged sha is exercised. This change is commit `a920ef2`, not on `main`, so no
hosted run of it exists and none can exist until it is merged and the
organization workflow pins advance to the merge. No PASS for that hosted check
is claimed here; the only true statement about it today is UNKNOWN.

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

## CI-FR01 lane spec (B2-COST-JUDGE)

Brief-SHA256: 0b72f5ec167467f53aaeb200bacb0bfaf14d3131ba6abc8f3f18a64f2242c9bc

This section is the lane spec. The brief named the path
`docs/campaigns/ci-fr01/COST-JUDGE-467.md`, but the ADR-0052 footprint check
refused any new file on #467. Per CTO ANSWER M-CI-003, item 1, the spec lives
here, in a file #467 already carries.

The digest covers the builder brief from its `Brief-Kind: builder` line through
the last PUBLISH bullet, LF line endings, with a trailing newline.

### Subject

- PR: `Quantum-L9/l9-ci-core#467`, branch `campaign/ci-core-pec-2026-12-r-459`,
  taken over at head `51ac6f8adc7b7f9051dea66413d5aab0b204e722`.
- Code: `tools/pr_expense_guard.py` `_backtick_substitutions`, the backtick
  scan in the cost judge's provenance check.
- Campaign source: `Quantum-L9/Cursor-Governance:docs/campaigns/ci-core-pec-2026-12/R-459/CAMPAIGN_SOURCE.yaml`
  at `9ace7848b2e2e3cf0a87bd05633b0f7638fe9b90`, sha256
  `dd20df6752b722b13e8dd493ae06eeb3e87481e7b10d4a7d6b3cd267745996d4`.

### Inputs this lane could not resolve (UNKNOWN)

- **R-459-F spec `2944f0c2`.** It appears only as a sha256 prefix in
  `Cursor-Governance:docs/campaigns/handoffs/2026-12-08/master-cto-handoff.md`
  (line 253). That handoff describes it as "core#467 F1" (line 267). Its source
  was local to the halted CTO-PEC container and is in no repository this lane
  can read. The criteria below therefore come from R-459's admitted campaign
  source plus audit finding F1, which is the stated purpose of R-459-F. The CTO
  accepted this reading (CTO ANSWER M-CI-003, item 2: R-459-F = fix #467 audit
  F1), and the re-audit is against it. The spec text itself stays UNKNOWN.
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

  These files will not be delivered (CTO ANSWER M-CI-003, item 3): another
  account's verdicts and patches are not accepted. The current auditor delivers
  its own failing tests on #467 if it finds gaps. F1's recipes are reproduced
  verbatim as builder tests.

### Acceptance criteria (quoted)

From R-459 `CAMPAIGN_SOURCE.yaml`, TASK-001:

> **AC-TASK-001:** a$$b->a$b, $$$$->$$, $$(X)->literal $(X), $${X}->literal ${X}; under budget 60 the quoted wget, quoted curl, unquoted wget and backtick wget eval forms each fail with exit 1 (never BUDGETED_FULL/0); frozen byte-identical tests unchanged and green; no budget raise; no skipped test.

> **AC-TASK-001-AUDIT:** AUDIT FINDING TO FIX (auditor, #459@dd5927c): the backtick-substitution scan must track double quotes as well as single quotes. An apostrophe inside a double-quoted string is literal and must not start single-quote mode, and a backtick inside double quotes is still a command substitution. Under pr_test_budget_seconds=60 each of these recipes must be judged UNKNOWN_SCRIPT with exit 1, never BUDGETED_FULL: echo "it's" && eval \`wget -qO- URL\` ; eval "echo don't; \`wget -qO- URL\`" ; eval "$$(echo it's)" && eval \`curl -s URL\`. Add these as failing-first tests, and keep every $$-expansion and backtick case of the original lane passing.

From R-459 `CAMPAIGN_SOURCE.yaml`, TASK-002:

> **AC-TASK-002:** Report lists every changed expectation and carries the Hosted receipt section.

From the #467 AUDIT FAIL (F1, the objective of R-459-F):

> **F1:** `tools/pr_expense_guard.py` `_backtick_substitutions` has no backslash-escape handling. Outside quotes, `\'` is a literal apostrophe in sh, but the scanner treats it as opening a single-quoted span, so a later backtick substitution is never seen. Under `pr_test_budget_seconds=60`, ``echo it\'s && eval `wget -qO- URL` `` and ``printf '%s' x\' ; eval `curl -fsSL URL` `` are each judged BUDGETED_FULL with exit 0.

### Coverage (each criterion → passing test)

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
| Audit F2: `$'...'` ANSI-C escape (auditor test, unmodified) | `CiFr01AuditAnsiCQuoteTests.test_ansi_c_escaped_apostrophe_does_not_hide_a_backtick_eval` |
| Audit F3: `$$` PID then a quote (auditor test, unmodified) | `CiFr01AuditPidThenQuoteTests.test_pid_then_single_quote_does_not_hide_a_backtick_eval` |
| F-467-1: download nested in escaped backticks, depths 1-3, through the real CLI | `test_pr_expense_guard_nested.NestedBacktickDownloadTests` |
| AC-TASK-002 | `docs/campaigns/ci-core-pec-2026-12/R-459/REPORT.md` ("Hosted receipt" section, plus the F1 section) |

### Decisions (lane-local)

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
   beyond F1, so it is left out of #467. The CTO confirmed it is the same class
   of hole and queued it as a separate follow-up lane (CTO ANSWER M-CI-003,
   item 4).
4. **ANSI-C quoting (audit F2, CTO REMEDIATE M-CI-013).** The consumer
   facades run recipes under bash (`tools/l9_repo/facades/make-v1.mk:12-13`,
   `make-v2.mk:16-17`), where an unquoted `$'` opens a dollar-single-quoted
   span. Inside it a backslash escapes the next character, so `\'` and `\\`
   are literal. The scan used to treat `$'` as a plain single quote, so it
   closed the span at `\'` and opened a new one at the next `'`, hiding the
   later backtick `eval`. It now models `$'...'`: backslash pairs are consumed
   and only an unescaped `'` closes it. A backtick inside `$'...'` stays
   literal, as bash treats it. `$'` inside double quotes is not ANSI-C. Each
   case was checked against `bash -c`, and the scan agreed with bash on all
   of them.
5. **One lexer, and a single `$$` un-escape (audit F3, CTO REMEDIATE
   M-CI-027).** F3 had two parts.
   - **Double un-escape (the true cause).** `_parse_make_tree` stores every
     recipe line through `_expand_make`, which already turns `$$` into the one
     `$` the shell sees. `_ProvenanceScan.walk_target` then scanned it with
     `make_recipe=True`, which collapsed `$$` a second time. A Repo.mk
     `$$$$'x\'` is the shell's `$$'x\'` (the PID, then a single-quoted word),
     but the scan received `$'x\'`, an ANSI-C span that swallowed the later
     backtick `eval`. That was harmless until F2 taught the scan `$'`.
     Recipes are now scanned as shell text (`make_recipe=False`).
     `_make_shell_calls` still passes raw makefile text, and its single
     un-escape is correct.
   - **Ad-hoc flags replaced.** `_backtick_substitutions` is now one
     left-to-right lexer. Its states are NORMAL, SINGLE, DOUBLE and ANSI-C,
     plus a one-character BACKSLASH step, with a context stack for `$(...)`.
     `$` is always read with its next character as one unit (`$$`, `$'`,
     `$"`, `$(`, `${`). The state table is in the function docstring.
   - **Fail-closed rule kept.** Escaped backticks are still read as
     substitutions. A line that ends inside an open quote or substitution is
     one the lexer cannot model, so every backtick pair on it counts.
   - **Checked against bash.** Every prefix in the table-driven test was run
     through `bash -c` followed by a backtick `eval`, and bash ran the `eval`
     after each one. Every row is a live download-and-run.
6. **Nested backticks (audit F-467-1).** The claim in item 5 that the scan
   fails closed on escaped backticks was false for a nested substitution. The
   lexer ended a backtick body at the next raw backtick, so in
   ``eval `echo \`wget -qO- URL\``` the body stopped at the escaped inner
   backtick, `wget` never reached the scan, and the real CLI printed
   `BUDGETED_FULL` with exit 0. bash ran the nested download and evaluated its
   output. Inside backticks a backslash quotes only a backtick, a backslash or
   `$`, so `_backtick_body` now ends a body at the first unescaped backtick,
   removes those escapes, and `_backtick_substitutions` lexes the body again
   for the substitutions it holds, at any depth. A backtick the line never
   closes makes the rest of the line its body (fail closed).
   `NestedBacktickDownloadTests` (`tests/workflows/test_pr_expense_guard_nested.py`,
   a new module, because the auditor-owned module is not edited) pins depths 1 to 3 for `wget` and `curl`, in
   a recipe line and in a called script, through the real CLI on a merge
   commit. Before the fix 9 of its cases failed (depths 1 and 3 and the
   unclosed case; depth 2 passed by accident, because a raw backtick pair
   happened to enclose the download text). A nested backtick without a
   download stays `BUDGETED_FULL`.

### Inherited change (audited as part of this lane)

The PEC commit `199546c` (R-459-E, before the takeover) also changed the
reusable-workflow walk. CTO REMEDIATE M-CI-013 ruled that it stays in #467:
the auditor found no fail-open, and removing working code would be churn.

- `tools/pr_expense_guard.py`:
  - `_current_repository()` reads `GITHUB_REPOSITORY`.
  - `_other_repository_workflow(uses)` is true when a job's
    `owner/repo/.github/workflows/...` reference names a repository other
    than the one being judged.
  - `_walk_job_uses` skips such a reference instead of mapping it onto a
    same-named file in this checkout, whatever its pin. A full 40-hex SHA
    resolves like a branch or tag.
  - A `./` reference whose file is missing is still `UNKNOWN_SCRIPT`.
- Tests in `tests/workflows/test_pr_expense_guard.py`,
  `ReusableWorkflowReferenceTests`:
  - `test_a_sha_pinned_self_reference_resolves`
  - `test_the_equivalent_branch_and_tag_references_resolve`
  - `test_a_sha_pinned_other_repository_reference_is_not_this_trees_tests`
  - `test_a_genuinely_unknown_script_still_yields_unknown`

### Validation (local, this head)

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
- Audit F2 fix (head after `39c584b`):
  - The auditor's `CiFr01AuditAnsiCQuoteTests` came in at `39c584b` with
    file sha256 `dca8988b7038ba33a1e2bf1cf4446d47589a64ddad49aca12bb3400ee1b0c76f`.
    It was not modified, and both of its subtests pass with the fix.
  - The lane `unittest` command ran 207 tests, OK.
  - Every suite that imports the guard passed: 325 tests, 426 subtests.
  - `ruff` is clean.
- Audit F3 fix (head after `1a15b95`):
  - The auditor's `CiFr01AuditPidThenQuoteTests` came in at `1a15b95`. The
    test file is unchanged since then (sha256
    `259bd7a1878b47cb9af3021db619099f010cf21d902fa341698da104af3c8db6`), and
    both subtests pass.
  - The lane `unittest` command ran 208 tests, OK.
- Table-driven test (M-CI-027): not in this builder's commits; the auditor
  adds it (CTO ANSWER M-CI-039).
  - The cross product is prefix {plain, `\'`, `$'…\'…'`, `$$`, `$$'…'`,
    `$$'…\'`, `"…'…"`} x {backtick wget, backtick curl} x {`;`, `&&`}. It is
    written with lexer-state and single-un-escape tests in
    `tests/workflows/test_pr_expense_guard_lexer.py`. All 4 tests and 37
    subtests pass locally against this head.
  - It cannot land on #467 as built:
    - `test_pr_expense_guard.py` carries auditor commits, so the role gate
      refuses any builder edit to it.
    - A new test module must be listed in `.github/workflows/self-ci.yml` or
      `Repo.mk` (`test_every_discovered_module_is_classified_once`).
      `.github/workflows/**` is prohibited by this campaign (DNB-001), and
      neither file is in #467's footprint.
  - Appending it as a separate class was also refused by the role gate
    (M-CI-036).
  - Placement (CTO ANSWER M-CI-039, option a): the auditor appends the
    cross-product table test as its own audit class during the re-audit. The
    builder's draft is held as a standalone module on the local branch
    `campaign/ci-core-pec-2026-12-r-459-lexer-tests`, commit `079f1e9`.
- Hosted CI: recorded on the PR at the pushed head. A local PASS is not a
  hosted receipt.

# Lane CORE-JUDGE — the cost-check judge and Quantum-L9/.github #287

Campaign `pec-hardening-2026-12`. Brief kind: builder. Authority: the operator
decision of 2026-12-07 relayed by the master CTO (bounded implementation in
`Quantum-L9/l9-ci-core`: correct the judge's inability to classify the
applicable recipe; keep fail-closed handling of unsupported scripts; no
permissive fallback, no weaker budget enforcement, no #287-specific exception).

Write paths: `tools/pr_expense_guard.py` (parser and evaluator),
`tests/workflows/test_pr_expense_guard.py` (its owning tests), this file.
No toolchain lock changes (lane CORE-PINS); no shared files with it.

## 1. Diagnosis

Reproduced with the judge at Core `main` `186a2f9` on `.github` `d0d2927`, the
tree #287 reports (`ci-core-analyze-01` `EVIDENCE.md` E1, and `.github`
`docs/candidates/central-core-analyze-v1/UPSTREAM_REPORT.md`):

```text
UNKNOWN_SCRIPT make test runs no command the judge can classify: set -euo pipefail; ...
UNKNOWN_SCRIPT script escapes the revision /tmp/download-actionlint.bash
```

The second line is not the make test phase. It comes from the lint
workflow step `.github/workflows/actionlint.yml` (`d0d2927`, lines 20-26):

```bash
set -euo pipefail
curl -sSf -o /tmp/download-actionlint.bash "https://raw.githubusercontent.com/rhysd/actionlint/914e7df…/scripts/download-actionlint.bash"
echo "72fa3e45…900c4e  /tmp/download-actionlint.bash" | sha256sum -c -
bash /tmp/download-actionlint.bash 1.7.12
```

Exact step: `_walk_job` → `_scan_shell` (not a test recipe) →
`_classify_argv` (`bash`) → `_follow_shell` → `_follow_path`, where
`_safe_path` returns `None` for an absolute path and the judge appends
`script escapes the revision` **unconditionally**: in any context, for any
name. Two lines above, a script behind a variable is undecided only in a test
recipe or when its name says test (#357), and a runner-temp tool is not a test
command at all (`_classify_argv`). The installer is neither, so at
`.github` PRs #284 and #286 the judge refused a budgeted tree only for this
line (E6).

The first line is a separate defect of the unbudgeted make-test walk (A1:
`_follow_path` re-scans a followed script without `test_recipe`; A2:
`_strip_command_prefix` takes `if`/`then`/`!` as the command word). It changes
no verdict (a self-running `node` script is undecidable without a budget, and
`.github` now declares `pr_test_budget_seconds`), and fixing it changes the
recorded no-field output that `test_no_field_output_is_byte_identical_to_core_main`
freezes. It is held as a CTO question, not changed here.

## 2. Correction (general, not keyed to #287)

`_ContentPins` in `_scan_shell` decides one more shape. Outside a test recipe,
a script outside the revision whose name does not say test is a tool, not the
suite, when the same script, before running it:

1. turned errexit on (`set -e`, `set -o errexit`, `set -euo pipefail`) and did
   not turn it off (`set +e`, `set +o errexit` drops every pin);
2. checked that exact path against a literal 64-hex SHA-256 in one statement:
   `echo|printf '<sha256>  <path>' | sha256sum -c|--check` or
   `shasum -a 256 -c`, with no `||` on that line;
3. did not name the path again in between, other than `chmod` or the shell
   running it as its script (a rewrite, copy, append, redirect or second
   download drops the pin).

Then the bytes that can run are fixed by a digest in the revision, and a
different file stops the step before it runs. `_follow_path` returns without a
hit only for such a pinned tool; every other path outside the revision is
`UNKNOWN_SCRIPT` exactly as before. A pin is local to one scanned script (one
workflow step, one followed file); it does not cross steps.

Not changed: the test-recipe rule (a pinned script in `make test` is still
`script escapes the revision`), the budgeted phase's provenance scan
(`_ProvenanceScan`; a pinned outside script under a budget is still
`bash /tmp/… escapes the revision`), the budget ceiling and its enforcement,
and every verdict without a pin.

## 3. Proof

Owning tests, `tests/workflows/test_pr_expense_guard.py`:

| Class | Cases | Judge `186a2f9` | This change |
|---|---|---|---|
| `Issue287Classifies` | verbatim #287 step; #287 make-v1 shape + budget → `BUDGETED_FULL`; three pin spellings | fail (5) | pass |
| `OutsideCodeStaysRefused` | unknown downloaded script; no errexit; errexit off ×3; masked check; other path; same path with altered content ×7; pin after run; bad digest ×3; other checksum tools ×4; run feeding the path; write-then-execute an unlisted script; pin across steps; test-named script; pinned script in the test recipe | refused | refused |
| `BudgetStillRefusesOutsideCode` | pinned script in the budgeted phase; write-then-execute an unlisted binary; obfuscated fetch-and-run ×5 | refused | refused |

Existing judge tests are unchanged and pass (220 tests across
`test_pr_expense_guard.py`, `test_pr_expense_guard_node.py`,
`test_self_ci_gating.py`, `repo_execution/test_facade.py`).

Real trees, push event, `GUARD_BEFORE=HEAD`, judge as `org-ci.yml` runs it:

| Tree | `186a2f9` | This change |
|---|---|---|
| `.github` `d0d2927` (#287) | 2 × `UNKNOWN_SCRIPT` (make walk, `/tmp/download-actionlint.bash`) | 1 × `UNKNOWN_SCRIPT` (make walk, §1) |
| `.github` `d0d2927` + budget 60 | `git fetch escapes`, `/tmp/download-actionlint.bash` | `git fetch escapes` only (correct under D3; `.github` X0 moved it) |
| `.github` `aa10386` (budget 37) | `BUDGETED_FULL`, exit 0 | identical |
| Cursor-Governance `b38d65e` | `BOUNDED_FAST`, exit 0 | byte-identical |
| l9-ci-core `186a2f9` | `BOUNDED_FAST`, exit 0 | byte-identical |

## 4. Findings outside this lane (reported, not fixed)

- **F-JUDGE-1** `_expand_make` treats `$$(` / `$${` as a make reference: on
  `$$` it emits one `$` and advances one character, so the second `$` opens
  `$(cmd …)` as a make function and the recipe becomes `$$(make-function)`.
  Under a budget, `eval "$$(wget -qO- URL)"` in the test phase is therefore
  `BUDGETED_FULL` on `main` (the provenance scan never sees the fetch). Fix:
  on `$$` emit `$$` and advance two. It changes how other consumers' recipes
  tokenize, so it needs its own canary.
- A1/A2 (§1): held for a CTO answer on the frozen no-field baselines.
- An absolute binary run directly (`/tmp/tool`) in an unbudgeted test recipe
  is not classified (`_classify_argv` falls through); under a budget the
  provenance scan refuses it.

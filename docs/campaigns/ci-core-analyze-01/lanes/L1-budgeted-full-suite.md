# L1 — budgeted full suite (Core change)

## Objective

A repository may declare `pr_test_budget_seconds` in `.l9/repo-workflow.json`.
When the value is a valid integer within Core's ceiling, the PR expense judge
accepts the required make test phase as a budgeted full suite
(`BUDGETED_FULL`, a passing status), and the required workflow enforces the
budget by running that phase under a timeout. With no field, behavior is
byte-for-byte unchanged for every repository.

## Scope

| Path | Change |
|---|---|
| `tools/l9_repo/contract.py` | optional key `pr_test_budget_seconds`: `int` (not `bool`), `1 <= v <= PR_TEST_BUDGET_CEILING_SECONDS` (= 120); the key is optional (missing-keys check unchanged for the three required keys); any other unknown key still fails |
| `tools/l9_repo/**` writers (`reconcile`, `stamp`, migrations) | preserve a declared budget when they rewrite the contract |
| `tools/pr_expense_guard.py` | read the budget beside `required_test_phase` (`:2178`); an invalid budget (wrong type, ≤0, > ceiling) is `UNKNOWN_SCRIPT` naming the value; under a valid budget, hits produced by `_walk_make_test` for the required phase are replaced by one `BUDGETED_FULL` hit naming phase and budget; `_decide` (`:156`) passes `BUDGETED_FULL`; `_STATUS_ORDER` keeps every failing status ahead of it; module docstring updated |
| `.github/actions/run-repository-verification/run.py` | when the contract declares a budget, the required test phase (`test`, or `test-fast` on judged events under make-v2) runs with `timeout=budget`; on expiry raise `PhaseError`-equivalent naming phase, budget and measured seconds (L9-SIGNAL-001); record the measured duration in the run summary either way |
| `docs/repository-execution-runtime.md` | new dated section "Budgeted full suite (2026-12-01)": declaration, ceiling, judge status, enforcement, activation at pin advance; amends the make-v2 section (make-v2 stays valid) |
| `AGENTS.md` | append one dated section (append-only, §14 of the governance law): the decision and that activation is the §16 pin advance |
| `tests/**` | new tests below; no existing assertion weakened |

The ceiling is defined once in `tools/l9_repo/contract.py`. The judge runs
standalone (`python3 -I tools/pr_expense_guard.py`), so it may mirror the
constant; a test asserts both values are equal.

## Non-goals

No change to `make-v1.mk`/`make-v2.mk` bytes, to `org-ci.yml` (L2 owns pins),
to A1/A2/B-core parser behavior, to `.github` or any consumer. Unknown stays
fail-closed.

## Acceptance criteria and required tests (write failing first)

Judge (`tests/` beside the existing expense-guard tests):

1. `.github` tree at `bd4f713a` plus `"pr_test_budget_seconds": 60` → `BUDGETED_FULL`, exit 0.
2. Same tree without the field → unchanged `UNKNOWN_SCRIPT make test runs no command the judge can classify`, exit 1.
3. Budget declared, required phase is `pytest` whole tree → `BUDGETED_FULL`, exit 0.
4. Budget declared, a **workflow** step runs a full `pytest` or an escaping script → that failing status wins, exit 1.
5. Budget `0`, `-1`, `121`, `"60"`, `true`, `60.5` → `UNKNOWN_SCRIPT`, exit 1.
6. Budget declared, Makefile unparseable or contract unreadable → `UNKNOWN_SCRIPT`, exit 1.
7. Budget declared under make-v2 → applies to `test-fast`; make-v2 without `test-fast` still `UNKNOWN_SCRIPT`.
8. `_decide` passing set is exactly `{BOUNDED_FAST, NOT_APPLICABLE, BUDGETED_FULL}`.

Contract (`tests/repo_execution/`):

9. Valid budget accepted; each invalid value in 5 rejected with a message naming it; unknown extra key still rejected; budget omitted still valid.
10. `reconcile --facade` and `stamp` preserve a declared budget.

Enforcement (`tests/` for `run-repository-verification`):

11. Phase within budget passes and records the duration; phase over budget fails naming phase, budget and measured seconds; no budget → `subprocess.run` called exactly as before (no `timeout`).
12. Ceiling constant equality between contract and judge.
13. No field → judge output byte-identical to Core `20261b6` for the recorded
    baselines (`.github` `d0d2927` and `bd4f713a`, Cursor-Governance `943a7e7`,
    l9-ci-core `20261b6`): stdout protocol and finding lines compared exactly.
14. Pre-commit hits (a pre-commit hook running a full suite) never become
    `BUDGETED_FULL` under a declared budget.

15. Under a budget, provenance escapes keep failing (D2c): literal `..`,
    absolute and home-rooted paths, download-then-run, fetch-and-execute pipes,
    and every git network operation — `git clone`, `git fetch`, `git pull`,
    `git submodule` — in a recipe, a make prerequisite or a followed script (D3).
16. Under a budget, a path rooted at a non-home variable (`"$ORG_ROOT/ops/x.js"`,
    `"$case_dir/ops/y.sh"`) is accepted as phase content (guard test).

Amendments since the first version: ADR 0003 dropped (DECISIONS D2a); the
generated `.github/actions/install-consumer-ci/tool-ownership.json` is in scope
(it digests `tools/l9_repo`); timer scope per D2b.

Evidence (in the PR body): `.github`'s measured `make test` wall time on a
plain `ubuntu-latest` runner (or the nearest reproducible equivalent, named),
so the 120 s ceiling is evidence-based; flag it if near 120 s.

Repository gates: `make setup validate check test` green; the `repository-execution` change gate green.

## Merge method

Merge commit (not squash), so L2 can pin a commit `main` contains (AGENTS.md §34).

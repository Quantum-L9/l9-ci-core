# CI-SCOPE-TIMEOUT — the full-phase fallback overran the 30-minute Analyze job

Campaign: `cic-convergence-12-10`. Lane: `CI-SCOPE-TIMEOUT` (builder).

Brief-SHA256: UNKNOWN (the brief was delivered inline by the CTO with no file
of record, so no byte-identical copy exists to hash).

## Objective

Cursor-Governance #2002 (head 3602b43c) had the required check
(`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`) cancelled
twice at the 30-minute job limit, with tests at 98% and no failures. Make a PR
whose changed files no test names finish inside the required job's limit,
without weakening selection for code changes, skipping a test, or lowering
full-phase coverage.

## Mechanism (Core main 20c35a67)

- `tools/pr_test_scope.py:702`: a changed non-Python file that no test names,
  other than `docs/**/*.md` (`is_docs`, :264), is `full`
  (`docs/pr-test-scope.md:75`).
- `.github/actions/run-repository-verification/run.py:1400` reports the full
  phase. `run_test_phase` (:1475-1482) runs it with no phase budget.
- `.github/workflows/org-ci.yml` `analyze` `timeout-minutes: 30` was the only
  bound.
- CI-CLASS (`tools/pr_class.py:609-611`, the per-repository `docs_allowlist` in
  Core's `.l9/pr-classes.json`) labels the PR `code`. It does not decide test
  scope.

## Measurements

See `docs/pr-test-scope.md`, amendment 2026-12-11: 24:17 (job 149830757477)
against about 32 minutes (jobs 149843338201 and 149859062990, cancelled at 98%).

## Decision (CTO-confirmed, option 1)

Raise the `analyze` job's limit to 45 minutes, the worst observation plus
margin. Pin it with `AnalyzeTimeoutTests` in `tests/tools/test_pr_test_scope.py` and record the
#2002 shape in `tests/tools/test_pr_test_scope.py`. Sharding is not justified
while 45 covers the worst measurement.

## Follow-up (recorded, not built)

Option 2: a consumer-declared ownership map, so that governed non-code paths
(for example `skills/**/MANIFEST.*`) select the tests that own them through
Core's selector. Option 3 (the consumer's own test map) belongs to
Cursor-Governance and is not this lane's.

## Acceptance

- This PR is ready to merge at a green live head.
- After merge, and once the Core pin reaches Cursor-Governance, CG #2002's
  Analyze re-run completes green (evidence: run id).

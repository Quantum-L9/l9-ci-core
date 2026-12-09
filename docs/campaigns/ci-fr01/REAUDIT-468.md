# Re-audit lane spec: l9-ci-core#468

Brief-SHA256: e47262f82b0cfbd02455581c20174182a05ecf90dc9b7b2d9b4edbe2054e2994
Brief: B10-REAUDIT-SPECS (CI-FR01, FACTORY-RELIABILITY-01 / W7 CI Convergence). The digest is the sha256 of the brief text as dispatched to the builder, from `Brief-Kind: docs` through its last PUBLISH bullet, UTF-8, LF line endings, one trailing newline.
Written: 2026-12-09, at the head named below. Facts are those observed at that head; anything not observed is UNKNOWN.

- PR: Quantum-L9/l9-ci-core#468, "test(codeql): list the Dependabot-path module in the unit-test inventory ([M-112])"
- Head at writing: `4d4e27df7b96d8d858131725abb9e3e2735d58d1`
- Base: `agent/claude-code/CORE-CODEQL-DEPENDABOT` (the head branch of core#462), not `main`. The PR is stacked on #462, which adds the module this PR lists.

## Intended change

Register the module `tests/workflows/test_org_ci_codeql_dependabot.py`, which #462 adds to pin the Dependabot event path of the CodeQL job, in the repository's unit-test inventory. The diff adds that path as one line to `REPO_TEST_MODULES` in `Repo.mk` and one line to the self-hosting mirror list in `tests/repo_execution/test_core_self_hosting.py`, each placed after `tests/workflows/test_org_ci_codeql_job.py`. Nothing else changes.

## Facts observed at the head

- Diff: 2 files, +2 -0: `Repo.mk` (+1) and `tests/repo_execution/test_core_self_hosting.py` (+1).
- `tests/workflows/test_org_ci_codeql_dependabot.py` exists in the head tree (blob `c6456087a513`).
- The path occurs exactly once in `Repo.mk` and exactly once in `tests/repo_execution/test_core_self_hosting.py`.
- `test_every_discovered_module_is_classified_once` is defined at `tests/workflows/test_self_ci_gating.py:290`. `python3 -m unittest tests.workflows.test_self_ci_gating` at the head: 21 tests, OK.
- `python3 -m unittest tests.workflows.test_org_ci_codeql_dependabot tests.repo_execution.test_core_self_hosting` at the head: 16 tests, OK.
- Check runs at the head: 24 success, 25 skipped, 0 failure, 0 pending. mergeable_state: clean.

## Acceptance criteria

1. `tests/workflows/test_org_ci_codeql_dependabot.py` is listed exactly once in `Repo.mk` `REPO_TEST_MODULES` and exactly once in the self-hosting mirror in `tests/repo_execution/test_core_self_hosting.py`.
2. `test_every_discovered_module_is_classified_once` (`tests/workflows/test_self_ci_gating.py`) passes at the head.
3. No other change: the diff against the base touches only those two files, one added line each.
4. Every check run at the head is green (success, skipped or neutral).
5. The listed module exists at the head (it is supplied by the base branch, core#462).

## UNKNOWN

- Whether #462 lands before #468, or whether #468 is retargeted to `main`, is outside this PR and UNKNOWN at writing.

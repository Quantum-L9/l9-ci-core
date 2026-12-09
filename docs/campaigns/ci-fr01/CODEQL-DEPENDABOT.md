# CODEQL-DEPENDABOT — lane spec (CI-FR01, B3)

Brief-SHA256: 1f375fdeba00d1d0d0938ee6e1a31d9c0dd7e2a496a8dda86307f49a992d27a9

The digest covers the lane brief as relayed by the CI CTO, from the line
`Brief-Kind: builder` through the last bullet of its `## PUBLISH` section,
UTF-8, LF line endings, with one trailing newline.

## Scope

- PR #462 (`agent/claude-code/CORE-CODEQL-DEPENDABOT`): pins the Dependabot
  event path of the central CodeQL job ([M-112]) in
  `tests/workflows/test_org_ci_codeql_dependabot.py`.
- PR #468 (`agent/claude-code/CORE-CODEQL-DEPENDABOT-INVENTORY`, based on
  #462): lists that module in the unit-test inventory (`Repo.mk`
  `REPO_TEST_MODULES` and `tests/repo_execution/test_core_self_hosting.py`).

## Acceptance

1. #462's head contains #468 by merge. There is no rebase and no
   force-push. #468 merged into #462's branch as squash 536a2cb5 (CTO
   directive M-CI-030). Its tree is byte-identical to the builder's local
   `--no-ff` fold 48a005b9, which was never pushed and is superseded. main
   was then merged into #462 as 56e5584 (a merge commit).
2. `Unit tests` and every other check are green at #462's live head.
3. Every AUDIT FAIL finding on #462 is covered by a passing test that has not
   been weakened.
4. This spec records the true required-context count for #468's branch and
   why its audit read 0/0.

## AUDIT FAIL on #462 at e2ba4ec3: root cause and fix

**Finding.** #462 added `tests/workflows/test_org_ci_codeql_dependabot.py`
without classifying it. That made
`tests.workflows.test_self_ci_gating.UnitTestsJobTests.test_every_discovered_module_is_classified_once`
fail, so `Unit tests` went red (run 48152147722, job 147781803370:
`FAILED (failures=1)`, first difference
`tests/workflows/test_org_ci_codeql_dependabot.py`).

**Classification.** This is a product defect in #462: a module was not
listed. The guard is correct and stays unchanged.

**Fix.** #468 (4d4e27d) adds the module to both inventories, directly after
its sibling `test_org_ci_codeql_job.py`. It landed on #462's branch as squash
536a2cb5, so #462 now classifies its own module.

**Covering test.** `test_every_discovered_module_is_classified_once` is the
existing, unmodified guard, and it now passes. Local run on the merged tree:
`python3 -m unittest tests.workflows.test_self_ci_gating tests.repo_execution.test_core_self_hosting tests.workflows.test_org_ci_codeql_dependabot tests.workflows.test_org_ci_codeql_job`
ran 67 tests, OK, 1 skipped. The skip is the existing end-to-end CodeQL test,
which needs `codeql` on PATH. It is an environment condition, unchanged by
this lane.

## Required contexts for #468's branch: what the 0/0 reading meant

The audit of #468 at 4d4e27df reported `Required CI: 0/0 success`. Taken
literally the count is correct, but it says nothing about #468's code.

- **Applicable to #468 as published: 0 contexts.** #468's base is #462's
  branch, `agent/claude-code/CORE-CODEQL-DEPENDABOT`.
  `GET /repos/Quantum-L9/l9-ci-core/rules/branches/<that branch>` returns no
  rules, and classic branch protection is off (`protected: false`).
- **Why it is 0.** l9-ci-core's only required-CI source is the organization
  ruleset 21895545, "L9 canonical CI required". Its condition is
  `ref_name.include: ["~DEFAULT_BRANCH"]`. It therefore applies only to PRs
  whose base is `main`. A PR stacked on another feature branch matches no
  ruleset, so its required set is empty, and an empty set reads as a vacuous
  0/0. Ruleset 27801869, "main-protection", also targets only `main` and
  carries no status checks.
- **Applicable once the work targets `main`.** Ruleset 21895545 requires:
  - 1 required status context: the check named by
    `.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`
    (`strict_required_status_checks_policy: false`);
  - 1 required workflow, `.github/workflows/org-ci.yml@refs/heads/main`.

  After the fold, #468's commits sit on #462, which targets `main`, so those
  are the requirements that gate them. The FIX-FIRST bar for this lane is
  still every check green at #462's live head, required or not.

## Decisions

- **The fold went through `stack_safe_merge`, not a builder push.** The
  builder's push of the fold was refused by the ADR-0052 footprint check:
  `Repo.mk` and `tests/repo_execution/test_core_self_hosting.py` are outside
  #462's footprint. The CTO chose path (b) (M-CI-005): audit #468, then merge
  it into #462's branch.
- **This spec ships as a docs-only stacked child PR.** #462 has no Markdown
  file in its footprint, so committing the spec there would be another
  footprint expansion (M-CI-005, M-CI-030).

# TEST-COLLECTION — lane spec (CI-FR01 / B14, CTO ASSIGN M-CI-057)

Brief-SHA256: f1404bc2585c299e8aefdd79084dc0d09caab6e6aa28e5704691f9a929138034

The digest covers the ASSIGN brief from its `Brief-Kind: builder` line through
the last PUBLISH bullet, with LF line endings and a trailing newline. HTML
entities in the delivered text (`&lt;n&gt;`) were decoded to `<n>`.

## Problem

`ready-check` refused core#467 at `f4c6e76`, a head that carries AUDIT PASS:

```
NOT READY Quantum-L9/l9-ci-core#467@f4c6e76f36ec6d1bb52ede2652fb32899db82f10: AUDIT_TEST_UNCOLLECTED: tests/workflows/test_pr_expense_guard.py is collected by no required check at f4c6e76f36ec6d1bb52ede2652fb32899db82f10 (REPO_TEST_FAST_PATHS or a literal node --test line of the repo-test-fast recipe in Repo.mk, governance-self-check)
```

There were two causes:

1. **The modules really ran in no required check.** The only required check
   on Core `main` is the one named by `.l9/org-runtime-contract.yaml`
   `entrypoint.required_check.name`. It runs `make test`, which is `repo-test`
   over `REPO_TEST_MODULES`. `test_pr_expense_guard.py` was listed only in
   the "Unit tests" job of `.github/workflows/self-ci.yml`, and that job is
   not required on `main`.
2. **The ready-check cannot see Core's collection.** The merge policy
   (`Cursor-Governance:ops/autonomy/merge_policy.py` `audit_test_findings`)
   counts a test as collected only through one of three routes:
   - a `REPO_TEST_FAST_PATHS` entry in `Repo.mk`;
   - a pytest path that `governance-self-check.yml` names;
   - a literal `node --test` line in the `repo-test-fast` recipe.

   Core is make-v1. It has no `repo-test-fast` and never declared
   `REPO_TEST_FAST_PATHS`, so the ready-check reads every Core module as
   uncollected, including the ones the required check really runs.

## Change

- `Repo.mk`:
  - The five modules below are added to `REPO_TEST_MODULES`, so the required
    check runs them. They are inserted right after the self-hosting mirror's
    prefix (after `test_security_scan_outcomes.py`), not at the end. Open PR
    #463 appends at the end, and the publish overlap gate blocked an
    end-of-list insert as a textual conflict with it. This placement merges
    cleanly with #463's head `55fa7eb` (`git merge-tree`).
  - The same five are declared in `REPO_TEST_FAST_PATHS`, the name the merge
    policy reads. A comment there states that Core has no `repo-test-fast` and
    that every entry must also be a `REPO_TEST_MODULES` file.
- `tests/repo_execution/test_core_self_hosting.py`: new
  `RequiredAuditCollectionTests`. It is in `REPO_TEST_MODULES`, so it runs in
  the required check too. It fails if `REPO_TEST_FAST_PATHS` is empty or has a
  duplicate, or if any entry:
  - is not a literal `tests/**/test_*.py` file;
  - does not exist;
  - is not in `REPO_TEST_MODULES`;
  - is not in the `make -n test` command.

  That keeps the declaration true: nothing can be listed for the ready-check
  without also running.
- `.github/workflows/self-ci.yml` and its mirror
  `tests/workflows/test_self_ci_gating.py` (`UNIT_TEST_MODULES`) drop the five
  from the "Unit tests" list. `test_every_discovered_module_is_classified_once`
  requires each module in exactly one list.
  - No module leaves collection. The five now run in the required check, and
    in self-ci's "Repository contract" job, which runs `make repo-test` under
    coverage.
- The `test_core_self_hosting.py` `REPO_TEST_MODULES` mirror is a contiguous
  prefix of the `make -n test` command. The modules were inserted after that
  prefix, so the mirror stays valid unchanged.

## Modules screened

Criterion: modules under `tests/` that run in no required check (the 95
listed only in self-ci "Unit tests") and that hold auditor-contributed tests
or the security regression suite of a guard. Auditor tests are found by
explicit markers (an auditor-written header, "by the auditor", an audit
class). Of the modules a keyword scan flagged (`audit`, `secret`,
`provenance`, `fail-open`), only the cost-judge suite is a security regression
suite. The others test product behaviour that mentions those words.

| Module | Why | Tests | Local time | Added |
|---|---|---|---|---|
| `tests/workflows/test_pr_expense_guard.py` | security provenance regressions (#467 F1-F3, `CiFr01Audit*`, `A1Budget*Audit*`) | 156 | 9.3 s | yes |
| `tests/workflows/test_pr_expense_guard_audit.py` | CORE-JUDGE auditor file | 17 | 0.1 s | yes |
| `tests/workflows/test_pr_expense_guard_node.py` | same guard, consumer regression cases | 19 | 0.2 s | yes |
| `tests/publication/test_render_publication.py` | L11 auditor tests (`L11GateSchemaVersionTests`) | 13 | 0.1 s | yes |
| `tests/workflows/test_org_nightly_dispatch.py` | L7 auditor tests (Gate deep entry point) | 32 | 0.8 s | yes |

`tests/tools/test_nightly_sink.py` also carries auditor tests (R-457). It was
already in `REPO_TEST_MODULES`.

## Time

- **Before.**
  - Required check at #467 `66bbe82` (job 147996038693):
    - `make test`: 1422 tests in 95.5 s;
    - the job: 2 min 02 s (02:30:54Z to 02:32:56Z).
  - Local `make repo-test`: 1422 tests in 166 s.
- **After.**
  - Local `make repo-test`: 1661 tests in 178 s, OK (+239 tests, +12 s, about
    7%).
  - Required check at this PR's head `ca33616` (job 148018658024):
    - `make test`: 1661 tests in 125.0 s, OK (skipped=10);
    - the job: 2 min 33 s (03:22:20Z to 03:24:53Z).
  - That is +29.5 s on `make test` and +31 s on the job.
  - The job's own log lists every module's tests:

    | Module | Tests that ran |
    |---|---|
    | `test_pr_expense_guard` | 156 |
    | `test_pr_expense_guard_audit` | 17 |
    | `test_pr_expense_guard_node` | 19 |
    | `test_render_publication` | 13 |
    | `test_org_nightly_dispatch` | 32 |

  - The cost judge still bounds the phase (`BOUNDED_FAST`).

The job's limit is `timeout-minutes: 30` (`.github/workflows/org-ci.yml`,
analyze job). At 2 min 33 s, all five fit.

## Combined proof with core#480 (CTO ANSWER M-CI-058)

core#480 (B3, head `5b24d7d`) also edits `Repo.mk` `REPO_TEST_MODULES` and
`tests/repo_execution/test_core_self_hosting.py`. Its hunk is
mid-list, after `test_org_ci_codeql_job.py`. This PR's hunks are elsewhere in
both files.

- `git merge-tree --write-tree ca33616 5b24d7d` is clean (tree `076408d4`).
- I committed the same merge locally on a throwaway branch (never pushed;
  merge commit `f3bb9ce8`, tree `076408d4`). On it:

  ```
  tests/workflows/test_self_ci_gating.py::UnitTestsJobTests::test_every_discovered_module_is_classified_once PASSED
  tests/repo_execution/test_core_self_hosting.py::RequiredAuditCollectionTests::test_every_fast_path_is_a_literal_repo_test_module PASSED
  tests/repo_execution/test_core_self_hosting.py::RequiredAuditCollectionTests::test_make_test_invokes_every_fast_path PASSED
  combined make repo-test: rc=0 170s
  Ran 1665 tests in 168.684s
  OK (skipped=7)
  ```

Core is make-v1 and has no `repo-test-fast`. `repo-test`, the phase `make
test` runs in the required check, is the equivalent proof. Either merge order
works. The other open overlap, #463, also merges cleanly with this head
(`55fa7eb`).

## Ready-check evidence

- **Merge policy run directly, before publishing.** I ran
  `merge_policy.audit_test_findings` from `Cursor-Governance@main` against git
  trees, for #467's audit test `tests/workflows/test_pr_expense_guard.py`
  sha256 `efb8777b…6bd`:
  - at #467 head `f4c6e76`: `AUDIT_TEST_UNCOLLECTED` (as quoted above);
  - at the merge of this branch into `f4c6e76` (`git merge-tree`, clean,
    tree `2369a39`): no findings.
- **Ready-check after the merge.** The live output is recorded here once
  `main` is merged into #467.

## Hosted receipt

A local PASS is not a hosted receipt. The required check's hosted time is
recorded above. ready-check's output on #467 after `main` is merged into it
stays UNKNOWN until this PR is on `main` and that merge has run.

## Decision on the policy reader

The merge policy reads only `REPO_TEST_FAST_PATHS` (and
`governance-self-check`, and `repo-test-fast` `node --test` lines). It cannot
see a make-v1 repository's `REPO_TEST_MODULES`. CTO ANSWER M-CI-058 (approved
by the master, M-CI-015) rules that collection goes only through
`REPO_TEST_FAST_PATHS`, never through an allowlist. So Core declares that name
and guards the declaration, and the merge policy is not changed.

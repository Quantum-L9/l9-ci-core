# L26-TEST-SELECT — Core impact-scoped test selection, qualified against Cursor-Governance

Campaign: `cic-convergence-12-10`. Lane: `L26-TEST-SELECT` (builder).

Brief-SHA256: UNKNOWN (the brief was an in-session CTO dispatch with no file of
record; its exact bytes cannot be reproduced here, so no digest is claimed).

## Objective

Founder directive (P1, swarm velocity): qualify Core's impact-scoped test
selection against Cursor-Governance. Phase 1 is read-only: locate the selector
and the expense guard, compare what they selected on real recent
Cursor-Governance pull requests with the tests that own the changed paths, and
report classification mismatches, unsafe fallback and redundant validation.
Phase 2 fixes each demonstrated defect class in Core, one bounded pull request
per class with tests that reproduce it. Fallback must fail safe: it may select
more, never silently select nothing.

## Acceptance

1. A Phase 1 report citing real run and job ids.
2. Each fix PR is ready to merge (green at its live head, clean, not behind),
   carries tests that reproduce the defect, and never reduces detection
   coverage.
3. No test is skipped or weakened, and no baseline is reset.

Non-goals: new features or architecture, writing Cursor-Governance, retiring
checks. Each redundant-validation candidate goes to the CTO as a question.

## Where the selection lives

| Concern | Owner |
|---|---|
| Selection (import graph, string references, `full` / `scoped` / `none`) | `tools/pr_test_scope.py` (`decide`) |
| Per-repository mode | `.l9/pr-test-scope.json` (Cursor-Governance: `on`) |
| Base, invocation, and the final phase | `.github/actions/run-repository-verification/run.py` (`scope_base`, `compute_test_scope`, `plan_test_scope`, `run_test_phase`, `full_suite_argv`) |
| Static expense judge (is the phase bounded; it selects no tests) | `tools/pr_expense_guard.py` |
| Diff class (`lean` / CodeQL depth) | `tools/pr_class.py`, `.l9/pr-classes.json` (Cursor-Governance: `shadow`) |

## Phase 1 evidence (20 merged Cursor-Governance PRs, 2026-12-10/11)

Each row is Core's required check (`.l9/org-runtime-contract.yaml`
`entrypoint.required_check.name`) on the PR head, replayed locally
with `tools/pr_test_scope.py` using base = PR base and head = PR head.
"Expected" is checked independently of the selector: tests named for a changed
module, and tests that name a changed file literally.

| CG PR | changed paths | selected (CI) | expected | verdict | run / job |
|---|---|---|---|---|---|
| 1926 | 2 docs/*.md | full (cites #1913's `rebind.patch`) | none | **D1** | 48687313498 / 149653501440 |
| 1929 | 2 docs/*.md | none | none | ok | 48684197899 / 149642570100 |
| 1924 | 1 docs/*.md | none | none | ok | 48678944763 / 149624344583 |
| 1903 | 2 docs/*.md | none | none | ok | 48665985595 / 149579129899 |
| 1931 | 5 | 246/1030 | owned tests all selected | ok | 48685761791 / 149647963449 |
| 1925 | 3 | 43/1030 | all selected | ok | 48682108562 / 149635380037 |
| 1917 | 5 | 240/1030 | all selected | ok | 48678385697 / 149622381402 |
| 1919 | 5 | 15/1030 | all selected | ok | 48674393290 / 149608482065 |
| 1912 | 3 | 5/1030 | all selected | ok | 48669678592 / 149592098077 |
| 1914 | 9 | 149/1030 | all selected | ok | 48670959042 / 149596547491 |
| 1905 | 3 | 241/1030 | all selected | ok | 48667529409 / 149584545726 |
| 1904 | 5 | 41/1030 | all selected | ok | 48664240401 / 149572974923 |
| 1901 | 3 | 2/1030 | all selected | ok | 48657116841 / 149547843223 |
| 1900 | 4 | 2/1030 | all selected | ok | 48651081083 / 149526368605 |
| 1884 | 3 | 10/1030 | all selected | ok | 48641468393 / 149491867660 |
| 1913 | 2 (docs/…/rebind.patch) | full (no test names a non-md docs file) | full | ok (safe) | 48675595232 / 149612645520 |
| 1911 | 8 (skills, registry) | full | full | ok | 48669864721 / 149592930898 |
| 1916 | 34 (generated/governance) | full | full | ok | 48670337839 / 149594389771 |
| 1873 | 3 (deleted .sh) | full | full | ok | 48637127064 / 149476423501 |
| 1859 | 38 (conftest.py) | full | full | ok | 48629793339 / 149450285878 |

No under-selection was found. Every error path goes to `full`, and on a scoped
event `full` runs the facade's whole `make test`. Docs-only `none` is safe for
Cursor-Governance: no test or module globs the repository's `docs/` markdown,
and the one test that reads a lane document names it literally, so the selector
selects it.

## D1: a stale pull-request base attributes the base branch's own commits to the PR

`scope_base` diffed from the event payload's `pull_request.base.sha`. The
checkout is GitHub's merge commit, whose first parent is the base branch tip
when the merge was built, and that tip can be ahead of the payload base. On
#1926 the merge commit `8478cc6` had first parent `dba112a5`, while the payload
base `fe40ee09` was 22 commits behind. The diff picked up #1913's files, and a
two-file documentation change ran the full suite (14,655 tests) instead of
`none`. The diff is a superset, so this fails safe, but it costs time and the
selection is wrong.

Fix (minimal, at the owner): `scope_base` takes the workspace. For a pull
request it returns HEAD's first parent when HEAD has exactly two parents and
the second is the payload's `pull_request.head.sha`. Anything else (not a
merge, an unrelated second parent, no head in the payload, an unreadable
repository) keeps the payload base and its superset diff. A payload with no
base is still the full phase. Merge groups are unchanged.

Tests: `tests/actions/test_repository_verification_pr_merge_base.py`
reproduces the #1926 shape in a real repository. The stale base selects main's
module test, and the merge-commit base gives `none` for the docs-only change
while still selecting the PR's own module test. It also covers every fallback.
On unmodified `main`, 9 of its 10 tests fail and the stale-base reproduction
passes.

## Qualification evidence: Cursor-Governance's local selector against Core's

CTO routing (META-Q34 Q4-2). Cursor-Governance's local publication gate picks
pytest targets with `ops/scripts/select_pr_pytest_paths.py`
(`select_pr_pytest_paths`): an inferred `test_<name>.py`, tests that name a
changed non-Python file, and, as a fallback, every `owned_paths` root of the
`ops/config/python-contract.json` suite that owns the path. Core's
`tools/pr_test_scope.py` `decide` is the authoritative selection and follows
the static import graph. Each selector was run at the PR head on the PR's own
changed files. Cursor-Governance directory targets were expanded to the
collected test files beneath them, so the two sets compare file for file.

| CG PR | Core | CG local | only CG | only Core |
|---|---|---|---|---|
| 1926, 1929, 1924, 1903 | none | none | 0 | 0 |
| 1913, 1873 | full | none | 0 | whole suite |
| 1911, 1916, 1859 | full | 20 / 48 / 20 | 0 (Core runs everything) | rest of the suite |
| 1931 | 246 | 3 | 0 | 243 |
| 1925 | 43 | 1 | 0 | 42 |
| 1905 | 241 | 2 | 0 | 239 |
| 1917 | 240 | 37 | 1 | 204 |
| 1914 | 143 | 29 | 1 | 115 |
| 1904 | 41 | 20 | 0 | 21 |
| 1919 | 15 | 16 | 2 | 1 |
| 1912 | 5 | 57 | 55 | 3 |
| 1884 | 10 | 9 | 2 | 3 |
| 1901 | 2 | 2 | 0 | 0 |
| 1900 | 2 | 1 | 0 | 1 |

Every test only the CG selector picks was checked by hand. None is a test Core
misses; each one is CG over-selecting:

- 1917 `tests/environment/program-execution/test_pec_velocity_audit.py`: the
  docstring names `governance/lcto-pec-mode/MODE.yaml`, a different file from
  the changed `governance/cto-mode/MODE.yaml`; CG matched the basename.
- 1919 `tests/ops/scripts/test_ci_changed_file_selector.py`: it names
  `ensure_uv_environment.sh` in a docstring and reads only the workflow file.
  `ops/scripts/tests/test_user_scope_settings.py` names
  `session_deps_cloud.sh` only in a comment.
- 1914 `tests/ops/autonomy/test_l4_generated_heal_rebind.py`: it names
  `.claude/settings.json` only in a comment.
- 1884 `tests/ops/scripts/test_authority_order_emitters.py` (comment) and
  `tests/ops/scripts/test_core_contract.py` (docstring) mention
  `ops/config/root-file-protection.json` but do not read it.
- 1912: no inferred test exists for `skills/l9-plan-simple/scripts/admit_plan.py`,
  so CG fell back to the owning suite's root `skills`, which is the whole skills
  tree (55 files). The two `tests/skills/l9_plan_simple/` files among them do
  not reach `admit_plan.py`. `run_plan_pipeline.py` invokes it by subprocess,
  and Core selects `test_plan_pipeline.py`, which exercises that path.

Tests only Core selects are transitive importers of a changed module, which
name matching cannot see. On 1925 only 4 of Core's 42 extra tests name
`hosted_hook_transport` at all. Where Core falls back to the full suite (1913
`rebind.patch`, 1873 a deleted `session_init.sh`), the CG selector selects
nothing. The CG local gate therefore under-selects relative to Core on every
code PR in the sample, and its extras are prose matches. Core's required check
stays the authoritative selection. Aligning or retiring the CG selector is the
CTO's decision, routed as a question; this lane does not write
Cursor-Governance.

## Redundant validation (reported to the CTO, not retired here)

On the same head, `ruff check .` and `ruff format --check .` run both in
Core's `make check` (in the required check named by
`entrypoint.required_check.name`) and in Cursor-Governance's
`Lint and Type Check` (l9-lint-test.yml). Both use the same uv.lock-pinned ruff,
root and configuration, and both report "2739 files already formatted" on
#1931 (jobs 149647963449 and 149647962130). Retiring either is the
Cursor-Governance owner's decision.

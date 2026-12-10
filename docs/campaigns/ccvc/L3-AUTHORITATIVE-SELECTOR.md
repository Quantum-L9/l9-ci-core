# L3: one authoritative selector, which can add tests

Brief-SHA256: 4d3d73215005ec7eb8b47b9444f0e8a3ad96a015adb272faf66fe669424bad98

Campaign CENTRAL-CORE-VERIFICATION-CONSOLIDATION (CCVC), lane L3. It builds on
F-001 (`F001-COUNTEREXAMPLE.md`, witness #514) and on L2 F-006
(`L2-F006-EXECUTABLE-SCOPE.md`, #517).

Operator target, verbatim: "one authoritative selector: repos declare
topology, Core resolves affected tests and can ADD them." "Core should
orchestrate verification, not accumulate independent implementations."

The design was raised as a CTO-QUESTION before any code was written. The CTO
answered (B24, L3 design): "all four parts approved, as proposed." That answer
is recorded in the ledger.

## What is true now

Before this change, three mechanisms each decided part of what ran, and none
could add a test. Now one selector decides the test set, and the receipt holds
the run to it.

| Part | Before | After |
|---|---|---|
| (1) Selection | `tools/pr_test_scope.py` wrote only `--ignore`/`--deselect`/`--no-cov`, which subtract from the consumer's `test-fast` paths | The argsfile opens with the **absolute path of every selected test file**, as positional arguments, followed by the same subtracting options |
| Contract input | `PYTEST_ADDOPTS=@<argsfile>` | The same input, with no new consumer interface. The consumer's final test phase must run pytest once, from the workspace, honouring `PYTEST_ADDOPTS` |
| (4) Fail-safe | a `full` scope ran `make test-fast`, the consumer's catalog | On `pull_request`/`merge_group` in a repository Core has `on`, a `full` scope, or a scoped run that misfires, runs the facade's **`make test`** (whole suite) under make-v2 (`run.py` `full_suite_argv`) |
| Record | `test-scope.json` | Adds `selection: "authoritative"` for a `scoped` or `none` decision, and `full_suite` where the fail-safe applies |
| (2) Receipt | `l9.core-analyze-receipt/v3`: `complete`, `incomplete` or `unknown`; every scoped run was `incomplete`; the step always exited 0 | **`l9.core-analyze-receipt/v4`**, with states `complete_scoped`, `omitted`, `unscoped` and `unknown`; `verdict.omission_gate` is `fails`, `reported` or `null`; an authoritative `omitted` run makes `write` exit 1 after writing |
| (3) F-001 witness | strict `@unittest.expectedFailure` | the marker is removed and it is an ordinary passing regression test |

The selection channel is backed by real pytest, version 9 in CG's locked venv:

- pytest unions positional arguments from `PYTEST_ADDOPTS` (including those
  from an `@argsfile`) with the command line's, and collects a file named in
  both once.
- `tests/tools/test_pr_test_scope.py` pins three behaviours:
  - `test_the_selection_is_added_to_a_call_that_names_none_of_it`: 2 passed,
    1 deselected;
  - `test_a_selected_failing_test_outside_the_named_paths_fails_the_run`;
  - `test_a_selected_file_the_command_line_also_names_runs_once`.

These tests skip where pytest is absent, as in Core's unittest CI. They were run
locally with pytest 9 and pass.

Topology is declared where it already lives, so no new declaration was added.
The consumer's pytest configuration (python_files, norecursedirs,
addopts --ignore and --ignore-glob, read in L2 through
`expected_tests.pytest_options`) bounds what can be selected. Core's
per-repository `test_roots` in `.l9/pr-classes.json` bound what is expected.
The source-to-test mapping is Core's import graph, plus literal file references
and conftest reach.

### Receipt v4 states

| `completeness.status` | When | `complete` | Gate |
|---|---|---|---|
| `complete_scoped` | `scoped` run that collected every selected test, or `none` (empty selection, nothing expected) | `true` | none, so it can pass |
| `omitted` | `scoped` run with `missing > 0` (selected but not collected) | `false` | `fails` when `selected_suite.selection == "authoritative"` (`verdict.result: fail`, `write` exits 1); otherwise `reported` (`verdict.result: incomplete`) |
| `unscoped` | `full` run | `true` only when nothing expected is missing, no declared root is uncovered and the run was not partial | never: what it misses is reported |
| `unknown` | anything that cannot be established | `"unknown"` | never `pass` |

Updated readers in Core:
- `tools/analyze_receipt.py` (writer and `validate`);
- `.l9/core-analyze-receipt.schema.json` (`$id` `.../analyze-receipt/v4`);
- `docs/analyze-receipt.md`, `docs/pr-test-scope.md`;
- the receipt tests;
- the `org-ci.yml` receipt-step comment and its rendered copy in
  `promotion-canary.yml` (`tools/promotion_canary.py render`, `render --check`
  green).

### What still reads v3 (outside Core)

| Repository | Where | Effect |
|---|---|---|
| `Quantum-L9/.github` | `.claude/skills/l9-projection-admission/scripts/check_admission_closure.py:212` `CORE_RECEIPT_SCHEMA = "l9.core-analyze-receipt/v3"`; `:3645` refuses any other `schema`; `:3577` reads `status == "complete"` | **It refuses a v4 receipt.** Core `main` is the production CI runtime (AGENTS.md §16), so receipts are v4 fleet-wide from this PR's merge. This checker must accept v4 (`complete_scoped`/`unscoped` with `complete: true` in place of `complete`) before, or together with, that merge. This is a `.github` change, routed by the master. |
| `Quantum-L9/l9-ci-debt-resolver` | `src/l9_debt_resolver/acquisition/subject.py:53,163` | Comments only. It reads GitHub REST, not the receipt. No effect. |

## When the `selection: authoritative` condition lifts, and who lifts it

- **At this PR's merge.**
  - `org-ci.yml` runs from Core `main`, so the v4 receipt writer is live for
    every governed repository.
  - `run-repository-verification` is still the one at `CORE_ACTIONS_PIN`
    `ca586f3`, which writes no `selection` and still subtracts from the
    catalog.
  - Every record therefore lacks the marker, so an omission is `reported` and
    no job turns red. The verdict reads as it did before (`incomplete`).
- **At the §16 pin advance.** This is the next `CORE_ACTIONS_PIN` advance in
  `org-ci.yml` (with the rendered `nightly-sink.yml` and `promotion-canary.yml`)
  to a revision that contains this PR.
  - The authoritative selector and the full-suite fail-safe go live for every
    repository Core has `on` (today only `Quantum-L9/Cursor-Governance`).
  - Every scoped record from then on carries the marker, and `omitted` fails
    the job. In effect, the gating lifts at that point.
  - **Who:** the CI CTO's pin-advance lane in `Quantum-L9/l9-ci-core`, the same
    route as #509 and §68.
- **The marker condition itself stays in the code.** Once the pin has advanced
  it is a no-op for every live run. It still keeps the promotion canary's
  base-pin legs, which run an older pinned action by design, from failing on an
  omission the old selector could not avoid. Removing it would be a separate
  Core PR by the same lane, with a CTO ruling, only if no pinned-older executor
  remains. This PR does not remove it.

## End-to-end proof on a real Cursor-Governance checkout

- CG `d950b823fea260f164131aac238f904ae49a2a37` (main, 2026-12-10), with
  locally built `.venv` (pytest 9).
- **Change C** (F-001): local commit `c14ca56a327b9c2c7e719ad2513282f02493542d`,
  never pushed. In `ops/scripts/pr_threads.py` `execute`, the `comment` action
  no longer posts.
- **Clean change**: local commit `dbca61b5b94d0f0fdc771bf3b2c380f89a3f1223`, a
  trailing newline in the same file.
- **How the phase was run:** the runner's own `plan_test_scope` and
  `run_reported_test_phase` (`run.py`) drove the real `make test-fast`, with
  `GITHUB_EVENT_NAME=pull_request` and `pull_request.base.sha=d950b82`.
  `setup`/`validate`/`check` were recorded `not_run`. The receipt came from
  `tools/analyze_receipt.py write` against the same report directory, then
  `validate`.
- **Before:** Core main `5ca51971`. **After:** this branch.

| Run | Core | Selected | Collected (executed) | Result | Phase time | Receipt |
|---|---|---|---|---|---|---|
| C, before | `5ca51971` | 3 of 996 files | 6 tests, all from `test_pr_threads_cited_commits.py` | **pass**: 6 passed in 9.75s, and T never ran | 18.7s | v3 `incomplete`, 6 of 25 expected collected, 19 missing; exit 0 |
| C, after | this branch | 3 of 996 files | **32 tests**: T, `test_memory_record_reuse_lanes.py` and the catalog file | **fail**: `FAILED ops/scripts/tests/test_pr_threads.py::test_comment_posts_issue_route`, `...::test_receipt_present_still_decides_without_a_live_get`; 2 failed, 30 passed in 10.68s | 21.7s | v4 `complete_scoped`, 25 of 25; verdict `fail` (tests failed); `omission_gate: null` |
| C, deliberately broken selection (positional lines stripped from the argsfile; record still `authoritative`) | this branch | 3 of 996 files | 6 tests | **pass**: 6 passed in 10.01s | 20.2s | v4 **`omitted`**, 6 of 25, 19 missing; `omission_gate: fails`; verdict `fail`; **`write` exited 1** with `::error title=Analyze receipt::the selected test set was not run: 19 selected test(s) not collected (...)` |
| Clean change, after | this branch | 3 of 996 files | 32 tests | **pass**: 32 passed in 10.97s | 21.0s | v4 **`complete_scoped`**, 25 of 25; verdict **`pass`**, every obligation satisfied; `validate`: valid `l9.core-analyze-receipt/v4`; exit 0 |

The argsfile for C after this change has 1,990 lines. The first three are the
selection:

```
<cg>/environment/agents/adapters/claude-code/tests/test_memory_record_reuse_lanes.py
<cg>/ops/scripts/tests/test_pr_threads.py
<cg>/ops/scripts/tests/test_pr_threads_cited_commits.py
--ignore=<cg>/autonomy/tests/chaos/test_lease_identity.py
...
--no-cov
```

The cost of adding the omitted tests on this change is +26 executed tests and
about 3s of phase time (18.7s to 21.7s).

**Not run end to end:** the full-suite fail-safe (`make test`) against CG.
CG's whole suite is far longer than a chat turn, and a whole-catalog run is
CI's. It is covered by `tests/actions/test_repository_verification_test_scope.py`
`FullSuiteFailSafeTests`:
- a `full` decision runs `["make", "test"]`, as does a tool error;
- a misfire reruns `["make", "test"]`;
- `shadow`, `off` and `push` keep `test-fast`;
- make-v1 keeps `test`.

The driver used for the proof calls `run_reported_test_phase` directly, so its
scope records carry `selection` but not `full_suite`, which only `run_v2`
writes.

## The F-001 witness

`tests/actions/test_f001_selection_catalog_omission.py`
`test_scoped_required_phase_runs_every_affected_test`:
- **With #514's marker on this branch:** `FAILED (unexpected successes=1)`,
  `wasSuccessful() == False`. The strict expected failure goes red, as #514
  designed.
- **This PR:** the marker is removed and the test passes. It now also asserts
  `record["selection"] == "authoritative"`.

## Tests

The targeted run covered 13 modules (430 tests, OK):
- the selector, the runner scope, the receipt and its completeness;
- receipt workflow and report, the F-001 witness;
- Core self-hosting, unittest collectability, promotion canary;
- workflow integrity, required check name, nightly full suite.

`tools/check_workflow_integrity.py` is clean. The full Core suite was not run
locally (the gate refuses it); CI runs it.

Test changes that encode the approved v4 contract:
- `complete` becomes `unscoped` with `complete: true`.
- "a scoped run is never complete" becomes
  `test_a_scoped_run_that_ran_its_selection_is_complete_scoped`.
- "a skipped phase misses everything" becomes
  `test_a_scope_that_selects_nothing_expects_nothing`.
- "every file deselected reports no tests ran" becomes "the selection is
  added".

New tests:
- the authoritative omission fails; an older record's omission is reported;
- `write` exits 1 or 0 accordingly;
- validator rules for every new state and for the gate;
- the runner's full-suite fail-safe and the authoritative marker.

## CG lane text

> **CG-CCVC-L3: stop deciding the pull-request test set in Cursor-Governance.**
> (Route: master → CG CTO. Depends on Quantum-L9/l9-ci-core L3, merged, and its
> §16 pin advance.)
>
> From the Core pin advance that contains CCVC L3, Core's `Analyze (central
> Core)` decides the pull-request and merge-group test set for
> Cursor-Governance:
> - it selects affected tests from Core's import graph, within CG's own pytest
>   configuration;
> - it passes them to `make test-fast` as positional paths in the
>   `PYTEST_ADDOPTS` argsfile;
> - it runs `make test` whenever it cannot resolve a scope;
> - its receipt fails the job if a selected test was not collected.
>
> 1. **Keep the contract `test-fast` relies on.** `repo-test-fast` must stay one
>    pytest invocation, run from the repository root, that honours
>    `PYTEST_ADDOPTS`. Never set, clear or override `PYTEST_ADDOPTS` in it, and
>    never split it into several pytest calls or a non-pytest runner. `make test`
>    must stay the whole suite.
> 2. **Retire `REPO_TEST_FAST_PATHS` as a selection authority.** It no longer
>    decides what a pull request or merge group runs; Core adds every selected
>    test outside it. It remains only the bounded set an unscoped `test-fast`
>    runs (`push`, and any event Core does not scope).
>    - Stop adding literal paths to it so that a lane's tests run on its own
>      pull request (the P-CI, A5, W4-DOG, MAIN-RED, CI-MAIN and similar
>      `Repo.mk` additions).
>    - Do not add new ones for that purpose.
>    - Re-scope or shrink it deliberately under its own decision record. Do not
>      grow it per lane.
> 3. **Retire the duplicate PR-coverage obligation.** The "every collected
>    test directory is a required-check obligation" rule (#1721) and the
>    shrink-only `ops/config/pr-test-coverage-baseline.json` guard
>    (`tests/ops/scripts/test_pr_ci_test_coverage.py`) existed because a
>    pull request could not otherwise reach a test outside the catalog. Core
>    now resolves and adds that test, and its receipt fails an omission, so that
>    guard is a second mechanism deciding what to test. Retire it, or reduce it
>    to the push and unscoped path only, under a CG decision record.
> 4. **Declare topology in the one place Core reads it.** CG's
>    `[tool.pytest.ini_options]` (python_files, norecursedirs, addopts
>    `--ignore`/`--ignore-glob`) is what Core's selector honours (L2 F-006).
>    Keep exclusions there, not in `conftest.py` `collect_ignore`, which Core
>    does not read: `collect_ignore` stays wider-is-safe and is not a selection
>    input. Two zero-item `*self_test.py` files listed only in `collect_ignore`
>    are fine as they are.
> 5. **No CG edit is needed for L3 to work.** CG's current `repo-test-fast`
>    already satisfies (1). Items 2 to 4 remove the now-duplicate mechanisms.
>    Prove each with the Core receipt on a CG pull request: a scoped run should
>    show `completeness.status: complete_scoped` and
>    `selected_suite.selection: authoritative`.

## Merge-order dependency (for the CTO)

`Quantum-L9/.github`'s admission checker accepts only
`l9.core-analyze-receipt/v3`. Because Core `main` is production, this PR's merge
makes every new receipt v4. `.github` must accept v4 before or together with
that merge, or any admission that reads a receipt produced after the merge
fails closed on "not a v3 receipt".

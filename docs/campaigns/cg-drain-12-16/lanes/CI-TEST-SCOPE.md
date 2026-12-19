# Lane CI-TEST-SCOPE: pull requests run their scoped tests, the merge queue runs every test, and bytecode is off, org-wide

Campaign `cg-drain-12-16`, lane `CI-TEST-SCOPE`. Master CTO session
`session_0144YsS2LFjbsxeV43XGghwv`. Repositories: `Quantum-L9/l9-ci-core`
(PR 1, this one) and `Quantum-L9/Cursor-Governance` (PR 2, consumer adoption,
which references this spec).

## Founder direction (2026-12-18, verbatim)

"fix CI configuration at the upstream-most location for org wide benefit …
PR runs: only tests mapped to the changed paths … Full suite with coverage:
only in the merge queue and nightly … every test runs in the merge-queue check
… PYTHONDONTWRITEBYTECODE=1 for test runs". Plan approved: "Approve second
plan launch new coding agent own it."

## Defect

Cursor-Governance #2208's "Test Suite" took 15 m 52 s (run 50336184787).
`make test-fast` ran 16,340 tests in 934 s with `--cov=.`; on Nov 23 it was
3,117 tests in 150 s. It failed on a `.pyc` race:
`tests/skills/l9_pr_audit/test_self_test.py` found
`skills/l9-pr-audit/scripts/__pycache__`, written by a parallel worker.
`REPO_TEST_FAST_PATHS` keeps growing because "every test runs on some PR" and
the expense judge's "bounded = literal list" both push lanes to append to it.
Core's Analyze already scopes the consumer's tests (PR-TEST-SCOPE), so the
consumer's own unscoped "Test Suite" duplicates it.

## Spec

1. Core sets `PYTHONDONTWRITEBYTECODE=1` for every consumer phase; a test
   proves it.
2. merge_group is always full; a test proves it.
3. PR-TEST-SCOPE defaults to `on`, with a working opt-out and kill switch;
   tests prove both.
4. The expense judge accepts a Core-scoped test phase and still refuses an
   unscoped one on pull_request; tests prove both.
5. Cursor-Governance PR runs have exactly one pytest run (Core's, scoped), and
   the merge queue runs the full suite; the PR 2 body shows a run for each.
6. No coverage threshold is lowered, and the coverage guard counts merge-queue
   or nightly runs.

## What PR 1 changes (Core)

| Spec | Where | Proof |
|---|---|---|
| 1 | `run-repository-verification/run.py`: `apply_consumer_environment` in `run_v1` and `run_v2` | `BytecodeEnvironmentTests` (every v2 phase on every event; caller value replaced; v1 path), `BytecodeReachesTheProcessTests` (a real phase process sees it and writes no `__pycache__`) |
| 2 | `run.py`: `FULL_SUITE_EVENTS = {merge_group}`; `plan_test_scope` returns `full` without running the scope tool; `full_suite_argv` then runs `make test` in an `on` repository | `MergeGroupFullSuiteTests`; `ScopedBudgetTests.test_on_a_merge_group_runs_its_whole_suite_without_the_budget` |
| 3 | `.l9/pr-test-scope.json` `default_mode: "on"`; `test_scope_mode` (runner) and `scope_mode` (judge) read it the same way | `DefaultModeTests`; `ShippedPolicyTests`; `CoreScopedPhaseTests.test_scope_mode_reads_default_mode_like_the_runner` |
| 4 | `tools/pr_expense_guard.py`: `core_scopes_phase`, `_walk_scoped_phase` | `CoreScopedPhaseTests` (scoped whole-tree phase is `BOUNDED_FAST`; the same phase in shadow, off, unlisted-without-default, kill switch, on a push, or without the pinned action's `on` reading, a consumer workflow's own pytest, and unittest or Node suites are still refused) |
| docs | `docs/pr-test-scope.md` amendment 2026-12-18; `tools/l9_repo/contract.py` comment | — |

## Decisions (lane-local, recorded)

- **The policy gains an optional field instead of changing the meaning of v1.**
  `default_mode` is absent means `off`, which is the earlier meaning. A reader
  that predates it refuses the field as an unexpected shape. Its existing
  fail-safe then applies: the whole phase runs, and the budget is kept.
- **The budgeted repositories stay `off`, explicitly.** `.github`,
  `l9-constellation-ingest`, `l9-constellation-topology`, `l9-state`,
  `SplitWisely.ai` and `l9-node-template` declare `pr_test_budget_seconds`.
  Under `on` the budget stops waiving their phase (CI-LAT-2), and their
  required verdict would change with no shadow evidence. `l9-ci-core` and
  `l9-semantic-compiler-engine` stay `shadow`. The brief allows a shadow-to-on
  move only with evidence that no tests are missed, and none is recorded.
- **A merge group in `shadow`, `off` or under the kill switch is unchanged.**
  The opt-out means "exactly as before". In the default (`on`) a group runs
  `make test`.
- **The judge accepts the scope on `pull_request`, and the whole suite on a
  merge group.** A pull request is where Core scopes. A merge group runs the
  facade's whole suite on purpose, so a whole-tree pytest in its required phase
  (`test-fast`) is accepted there too and names the merge queue (F-690-4,
  2026-12-19; this replaces "judged exactly as before").
- **Both readings must say `on` (F-690-3, 2026-12-19).** The judge accepts
  only with the pinned action's own policy as evidence
  (`L9_PINNED_SCOPE_POLICY`). The export in the judge step lands with the §16
  pin advance in `org-ci.yml`; until then the acceptance is never granted and
  the judge refuses as on the base.
- **`tools/l9_repo/facades/make-v2.mk` is not edited.** It is reproduced
  byte-for-byte into every consumer's Makefile, and a released facade is
  immutable, so any change would be fleet-wide facade drift. The new meaning of
  `test-fast` is stated in `tools/l9_repo/contract.py` and the docs.

## Finding: Analyze does not report on stacked pull requests

Org ruleset 21895545 ("L9 canonical CI required") attaches Core's `org-ci.yml`
with `conditions.ref_name.include: ["~DEFAULT_BRANCH"]`. A pull request whose
base is another branch gets no required check (the name in
`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`) until it is
retargeted to main, and then org-ci's `edited` trigger runs it. Evidence:

- Cursor-Governance #2207 heads `ee4df5b`, `3329679`, `c118983`: no org-ci run.
  `a7d8adb` (after `automatic_base_change_succeeded` 17:41:30Z): Analyze success.
- #2208 heads `5a8b7df` and `0e7cc37`: no org-ci run. `b5c4bed` (after the base
  change at 17:41:50Z): Analyze success, run 50352265894.

The attachment is organization settings, not a Core file, so PR 1 cannot
change it. PR 2 keeps one pytest run for a stacked pull request (base ≠ main)
and none where Core reports. The ruleset question goes to the CTO.

## Verification

Targeted Core suites run locally: `tests/actions/*` (506 OK),
`tests/workflows/test_pr_expense_guard*` (230 OK), and the other suites listed
in the PR body. The full suite is NOT RUN (gate); CI runs it.

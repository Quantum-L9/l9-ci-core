# L4: qualifying Core's impact scope on Cursor-Governance

Brief-SHA256: b9b7ce769571ab0b5a4a52cb435bacae269360d331c93e30f2c76cc1727b6713

Campaign CENTRAL-CORE-VERIFICATION-CONSOLIDATION (CCVC), lane L4. This lane
only qualifies the selector. It enables no rollout, and `.l9/pr-test-scope.json`
is unchanged. Machine-readable results are in
[`L4-QUALIFY-IMPACT-SCOPE.results.json`](L4-QUALIFY-IMPACT-SCOPE.results.json)
(`l9.ccvc-l4-qualification/v1`).

## Verdict

| Criterion | Result |
|---|---|
| Scoped mode catches every seeded defect | **6 of 6 caught.** Every defect's witness test was selected, collected, and failed the scoped phase. |
| No `omitted` on a correct selection | **Met with the receipt fix in Quantum-L9/l9-ci-core#523.** Without it, Core `main` `6581cdad` reported a false `omitted` for 2 of 6 defects (finding 1). |
| Scoped catches every defect the full suite catches | **Full mode NOT RUN.** It is blocked by finding 2: Cursor-Governance's full `make test` does not complete within its own suite timeout, so "caught by full" cannot be measured. |
| Time saved, retained coverage | The scoped side is measured and the full side comes from CI baselines; see "Time and coverage". |

**The CG pin advance stays held.** Cursor-Governance is paused (CTO answer B24
L4 (2)), and the L3 fail-safe (`make test` when a scope cannot be resolved)
would hit finding 2 on Cursor-Governance. L3's fail-safe design is unchanged
here; finding 2 has gone to the master.

## Method

- **Core:** `main` `6581cdad7529b6628ea267ebaf3ed465a9623707`, unmodified
  (extracted with `git archive`). The receipt re-runs for finding 1 use #523
  (`0f9b4170`), which differs from `main` only in `tools/expected_tests.py`.
- **Consumer:** Cursor-Governance `main` `ea891a4180b2b617569a3af70bc860328f16c951`
  in a scratch clone, with its locked venv (`make venv`, pytest 9).
- **Defects:** each is a one-line text replacement, committed locally on top of
  the base, never pushed, and dropped after its run. Its witness test passes at
  base and fails with the defect.
- **Scoped mode:** Core's real
  `run-repository-verification/run.py` `plan_test_scope` and
  `run_reported_test_phase` drive the real `make test-fast` with
  `GITHUB_EVENT_NAME=pull_request` and `pull_request.base.sha` set to the base.
  `tools/analyze_receipt.py write` then reads the same report directory.
  - Phase seconds include `make test-fast`'s own `make venv` check, which is a
    cached no-op.
  - `setup`, `validate` and `check` are recorded `not_run`.
  - The receipt is written as for a job whose verification failed, because
    every defect's phase failed.

## Seeded defects

| ID | Area of the impact graph | File | Change | Witness (test) |
|---|---|---|---|---|
| D1 | `ops/scripts`, F-001 class: the witness is **outside `REPO_TEST_FAST_PATHS`** | `ops/scripts/pr_threads.py` | the `comment` action no longer posts | `ops/scripts/tests/test_pr_threads.py` |
| D2 | **shared module**: a change reaches `environment`, `ops`, `tests/adapters`, `tests/environment`, `tests/ops`, `tests/workflows` (42 test files) | `ops/scripts/lib/workspace_roots.py` | `projection_roots` drops the container root | `tests/ops/scripts/test_workspace_roots.py` |
| D3 | `ops/autonomy` | `ops/autonomy/memory_lane_exemption.py` | `command_is_memory_lane` returns `False` for a plain memory command | `tests/ops/autonomy/test_memory_lane_exemption.py` |
| D4 | `environment/program-execution`; witness also **outside the catalog** | `environment/program-execution/compiler/architecture_coverage.py` | the coverage verdict is always `PASS` | `environment/program-execution/compiler/tests/test_architecture_coverage.py` |
| D5 | `ops/memory`, **shared**: a change reaches 59 test files in 5 areas | `ops/memory/receipts.py` | `partial` no longer counts as usable | `tests/ops/memory/test_receipts.py` |
| D6 | `ops/skill_routing` | `ops/skill_routing/route_prompt.py` | `normalize` no longer lower-cases | `ops/skill_routing/tests` |

Every witness passed at base (21, 18, 36, 21, 17 and 110 tests) and failed with
its defect.

## Scoped mode results (Core `main` `6581cdad`)

| ID | Selected (of 1,009 files) | Collected files / tests | Failed | Caught | Phase seconds | Receipt on `main` | Receipt with #523 |
|---|---|---|---|---|---|---|---|
| D1 | 3 | 3 / 32 | 2 | yes | 21.6 | `complete_scoped` (25/25) | unchanged |
| D2 | 42 | 42 / 958 | 9 | yes | 47.4 | **`omitted`** (29 missing; gate `fails`; `write` exit 1) | **`complete_scoped`** (738/738), exit 0 |
| D3 | 4 | 4 / 190 | 1 | yes | 21.3 | `complete_scoped` | unchanged |
| D4 | 3 | 3 / 41 | 4 | yes | 21.6 | `complete_scoped` | unchanged |
| D5 | 59 | 59 / 1,532 | 8 | yes | 60.6 | **`omitted`** (29 missing; gate `fails`; `write` exit 1) | **`complete_scoped`** (1,162/1,162), exit 0 |
| D6 | 11 | 11 / 206 | 7 | yes | 32.0 | `complete_scoped` | unchanged |

For every defect, the selection contained the witness, every selected file was
collected, and the phase failed on the witness. Both out-of-catalog witnesses
(D1, D4) were added positionally and failed the phase, as L3 intends. The
`failing_files` per defect are in the results file. The shared-module defects
also failed tests in other packages, for example D2 in
`tests/ops/memory/test_cli.py` and
`tests/ops/scripts/test_claude_projection_multi_repo.py`.

## Finding 1: a false `omitted` from xdist group ids (fixed in #523)

- **What happened:** Cursor-Governance's `test-fast` runs pytest-xdist with
  `--dist=loadgroup`. Tests marked `xdist_group` are reported as
  `<nodeid>@<group>`, for example
  `tests/workflows/test_gmp_executor_authorized.py::test_authorized_finalize_cursor_stops_without_make_pr@gmp_executor_authorized`.
  `tools/expected_tests.py` `identity()` kept the suffix, so those 29 tests
  (23 in `test_gmp_executor_authorized.py`, 6 in `test_gmp_executor_todos.py`)
  were counted missing although all were collected.
- **Effect:** a correct authoritative selection was reported `omitted`, and
  `write` exited 1. After the pin advance this would fail any Cursor-Governance
  pull request whose selection reaches those files.
- **Classification:** a receipt identity defect, not a selector miss. The
  selection was correct.
- **Fix:** #523 makes `identity()` drop a trailing `@group` after the test name
  or its `[param]`; an `@` inside a parametrization is kept. The two regression
  tests in `tests/tools/test_receipt_completeness.py` fail on `main`
  (`('omitted', 0, 2)`) and pass on #523.

## Finding 2: Cursor-Governance's full suite exceeds its own timeout (CG; held)

Core's nightly full suite, run 48280210504, job 148220564714, tested
Cursor-Governance `1ee1c9d1`:

```
[runner] END   suite=repo-root result=FAIL(exit=124)
[runner] overall: FAIL(exit=124)
make: *** [ops/make/quality.mk:99: pytest-suites] Error 124
```

- **The cap:** the `repo-root` suite stops at `SUITE_TIMEOUT_SECONDS = 1800`
  (`ops/scripts/run_python_test_suites.py:110`). The job ran 10:21:19Z to
  10:51:46Z, 1,827s.
- **Consequences:**
  1. The full mode of this qualification cannot complete on Cursor-Governance.
  2. After the pin advance, the L3 fail-safe (`make test` on a scope that
     cannot be resolved) would fail Cursor-Governance pull requests on the
     timeout instead of testing them.
- **Routing:** this is Cursor-Governance-side, so it goes to the master. L3's
  fail-safe is unchanged. The Cursor-Governance pin advance stays held;
  Cursor-Governance is paused.

## Full mode: NOT RUN

Full mode was not run, for two reasons:
- **Finding 2.** It makes full mode unmeasurable on Cursor-Governance today:
  the suite ends at its own 1,800s cap.
- **The local execution gate.** It refuses a whole-catalog run in a chat turn.
  Verbatim: "Validation path: `make test` runs the whole test catalog, which
  belongs to CI, not to a chat turn. … Human/ops override:
  L9_FULL_PYTEST_AUTHORIZED=<reason>". The override was not used (CTO answer
  B24 L4 (3)).

So "scoped catches every defect the full suite catches" is **not established**.
What is established is that scoped mode caught every seeded defect. Each
witness is a test file under Cursor-Governance's own pytest discovery scope
(L2), so it is in the set the full suite would collect. That is a statement
about scope, not a measured full-mode catch.

## Time and coverage

| Measure | Scoped (local, this lane) | CI `test-fast` catalog (#521 canary, run 48464556266, CG legs) | CI full suite (nightly run 48280210504) |
|---|---|---|---|
| Wall time | 21.3s to 60.6s per defect (median about 27s) | pytest 771.95s, 943.86s and 1,223.01s | over 1,800s (killed by the cap, exit 124) |
| Tests run | 32 to 1,532 | about 14,100 (2 failed, 14,055 passed) | not completed |
| Seeded-defect detection | 6 of 6 | not measured (D1 and D4's witnesses are outside the catalog, so a catalog-only run could not catch them) | not measured |

- **Time saved:** against the catalog run, roughly 12 to 20 minutes per pull
  request. Against the full suite, at least 29 minutes. The local and CI
  hardware differ, so this is an estimate, not a controlled comparison.
- **Retained coverage, measured:**
  - Every seeded defect was caught.
  - Each selection contained its defect's witness.
  - The receipt held every collected selected test, at 100% with #523.
  - The selections ran 0.2% to 10.9% of the catalog's test count.
- **Not measured:** code (line) coverage. A scoped run turns coverage off
  (`--no-cov`) by design (`docs/pr-test-scope.md`). It is not comparable
  without a full run, which finding 2 blocks.

## Reproduction

- **Driver:** `docs/campaigns/ccvc/L3-AUTHORITATIVE-SELECTOR.md` "Reproduction"
  (the same `plan_test_scope` and `run_reported_test_phase` driver), run per
  defect against the Core extract. The receipt is written with the
  `RECEIPT_*`/`GITHUB_*` environment in `tools/analyze_receipt.py`.
- **Defect texts:** the exact `old`/`new` text of every defect is in the
  results file under `defects[].change`.
- **Local commits:** the defect commits are local to the scratch clone (ids in
  `defect_commit_local`) and were never pushed.

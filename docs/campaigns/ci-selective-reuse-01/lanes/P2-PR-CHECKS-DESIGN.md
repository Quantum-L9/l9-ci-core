# Small pull-request checks and scoped tests: design and measurements (2026-12-22)

**Status: proposal. Nothing here is on.** Founder decision 2026-12-23: **rule A.** When it is
unclear which tests a change reaches, they are left to the nightly. Rule B below is not
taken. The shadow that measures rule A is #756. Founder direction of 2026-12-22: after the
single required `Analyze` check is replaced, every repository gets light, cheap, fast
checks on a pull request, scoped to the change, with long tests kept for the nightly. It
would amend AGENTS.md §85 (TEST-NIGHTLY), which runs no test phase on a pull request.

## The checks

| Check | Runs | Measured today |
|---|---|---|
| Lint | always, on the changed files (lane P3) | ruff 0.0 to 0.6 s, eslint 9.4 s on a whole tree |
| Scanners | always; unchanged | 12 s |
| CodeQL | on a changed analysed language; unchanged | 6 to 175 s |
| Repository checks | always: `setup`, `validate`, and `check` without its linters | see below |
| Scoped tests | when the change selects tests that fit the budget | see below |

- **Five, not one per tool.** GitHub bills each job a full minute and each needs its own
  checkout. The Founder merged six scanner jobs into one for that reason (CICV-M68).
- **Repository checks and scoped tests stay two jobs,** so a slow or failing test does not
  hide a broken contract, and each can be required alone. The cost is one repeated `setup`,
  2 to 30 s in 25 of the 26 repositories timed and 213 s in Website-Bot.
- **Receipts, reuse, the change class and the expense judge** keep working per job. No new
  framework.
- **Names.** The organization ruleset requires the `org-ci.yml` workflow and the
  check named by `.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`. During
  the change `Analyze` stays as a last job that only reads the others' results. Requiring the new names is a ruleset change, so it is the Founder's.

## Where the time goes

Seconds per phase in nightly run 51031810112:

- **Tests.** The whole suite takes under 100 s in 17 of 26 repositories. The long ones are
  Cursor-Governance 1,834, l9-semantic-compiler-engine 1,577, Cognitive.Engine.Graphs 553,
  l9-conformance 465, Enrichment.Inference.Engine 265, l9-graphiti-memory 224,
  l9-ci-debt-resolver 217 and Website-Bot 208. l9-meta-injector is at 179.
- **Everything else** is under 40 s together, except Website-Bot's `setup` and where tests hide in `validate`:
  `.github` 1,419 s and l9-graphiti-memory 327 s. Those run on every pull request once the
  check is required, and no test selection changes that.

## What the selection does when it is not sure

Today's selector (`tools/pr_test_scope.py`) answers any doubt with the whole suite. That was
right while a pull request had the last word. Now the nightly has it, and the direction says
a whole-suite selection is deferred. Two rules were replayed over the last merges of twelve
repositories, 136 of them in eleven with pytest suites:

| Rule | Tests run | No test affected | Deferred to the nightly |
|---|---|---|---|
| A. Doubt means the whole suite, so it is deferred (today, relaxed) | 31 | 2 | 103 |
| A, with a changed workflow followed to its readers (#740) | 64 | 2 | 70 |
| B. Run what the change is shown to reach, and name what cannot be judged | 112 | 24 | only over budget |

Under A the main cause is a changed workflow file, mostly release workflows: 56 of the 128
whole-suite answers across all twelve repositories. A lock or manifest change is 22.

**Would it have caught real failures?** 57 distinct pull-request versions whose tests failed
between 12-05 and 12-22 (Cursor-Governance 48, Enrichment.Inference.Engine 8,
Constellation.Gate 1):

| Rule | Every failing file run | Some | None | Deferred |
|---|---|---|---|---|
| A | 19 | 4 | 19 | 15 |
| B | 24 | 3 | 30 | 0 |
| B, and eight guard tests that always run | 44 | 3 | 10 | 0 |

The eight are repository-wide guards that no import reaches, such as
`test_required_ci_collects_all_tests.py`. Choosing them from the same failures flatters the
result. Chosen from the earlier half only, they take the later 29 from 15 to 19.

**Limits.** A failing file is not always the change's fault: 42 of the 54 missed cases also
failed on another base, so part of "none" was already broken. The sample is mostly one
repository. The nightly has recorded single test outcomes on two nights only, so misses
against the nightly itself cannot be measured yet.

## Budget

- **120 s of tests,** the ceiling Core already has (`PR_TEST_BUDGET_CEILING_SECONDS`). The
  prediction is the nightly's phase seconds times the share of test files selected.
- Under B, 68 of the 96 selections with a known duration fit it, and the median is 11 s.
- Cognitive.Engine.Graphs fits 7 of 20: most of its changes reach all 522 test files, so it
  mostly defers until its shared `conftest` is split.
- Over budget, or stopped at it: the job says `deferred to the nightly, N test files not run`,
  its receipt records `deferred`, and nothing reads it as a pass of those tests.
- vitest repositories have no selector, so their tests stay nightly.

## Next steps

1. **Shadow first, from the nightly,** for all declared repositories (#756): replay the day's
   merges and record selection size, predicted seconds, and each newly failing test file no
   merge would have run. It costs no pull-request minute. Two weeks, then the numbers come
   back to the Founder, who decides whether scoped tests are turned on.
2. **The selector fix in #753** merges first: a changed data file did not reach the tests of
   the code that loads it. The tables above were measured before it.
3. **`.github`'s 843 tests** leave `make validate` for the nightly, except when a change
   touches files they read (Quantum-L9/.github#447).
4. Then split the job, with `Analyze` kept as the reader until the ruleset names the rest.

**Still open:** whether a repository whose whole suite fits the budget (17 of 26) may simply
run it. Until it is decided, every whole-suite selection is left to the nightly, and the
shadow records the suite's seconds.

## How it was measured

`tools/pr_test_scope.py` at main and at #740 over up to 25 first-parent merges per repository
since 12-15, each in a clone at that merge. Rule B is a prototype over the same file's import
graph and name matching, not Core code; it took 11 s on Cursor-Governance against under 1 s,
so it needs work before it runs on a pull request. Failing files come from the job logs of
failed pull-request runs, compared at the base each branch had before it merged.

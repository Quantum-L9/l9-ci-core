# Small pull-request checks and scoped tests: design and measurements (2026-12-22)

**Status: proposal. Nothing here is on.** Founder decision 2026-12-23: **rule A.** When it is
unclear which tests a change reaches, they are left to the nightly. Rule B below is not
taken. The shadow that measures rule A is #756. Founder direction of 2026-12-22: after the
single required `Analyze` check is replaced, every repository gets light, cheap, fast
checks on a pull request, scoped to the change, with long tests kept for the nightly. It
would amend two sections of AGENTS.md: §85 (TEST-NIGHTLY), which runs no test phase on a
pull request, and §87, which decides that the single check is required again as it runs
today, without a test phase.

## The checks

| Check | Runs | Measured today |
|---|---|---|
| Lint | always, on the changed files: Ruff for Python (#749, lane N-5), Biome for JS, TS and JSON (already in `org-ci.yml`) | ruff 0.0 to 0.6 s on a whole tree |
| Scanners | always; unchanged | 12 s |
| CodeQL | on a changed analysed language; unchanged | 6 to 175 s |
| Repository checks | always: `setup`, `validate` and `check`, whole | see below |
| Scoped tests | when the change selects tests that fit the budget | see below |

- **Five, not one per tool.** GitHub bills each job a full minute and each needs its own
  checkout. The Founder merged six scanner jobs into one for that reason (CICV-M68).
- **Repository checks and scoped tests stay two jobs,** so a slow or failing test does not
  hide a broken contract, and each can be required alone. The cost is one repeated `setup`,
  2 to 30 s in 25 of the 26 repositories timed and 213 s in Website-Bot.
- **`check` stays whole.** Its recipe belongs to each repository (`Repo.mk`), and Core has no
  way to leave the linters out of it. So a repository's own lint steps, ESLint among them
  (AGENTS.md §26), run there as they do now. The repeat costs under a second where the
  linter is Ruff. A repository that wants it gone removes the step itself.
- **Receipts, reuse, the change class and the expense judge** keep working per job. No new
  framework.
- **Names.** Today the live organization ruleset requires no check and no workflow: both were
  removed on 2026-12-21. Requiring the check again is decided and waits for the operator
  (AGENTS.md §87, Quantum-L9/.github#441), so no merge gate protects a repository while the
  jobs are split unless that happens first. The check's name is `.l9/org-runtime-contract.yaml`
  `entrypoint.required_check.name`. During the change `Analyze` stays as a last job that only
  reads the others' results. Requiring the new names is a ruleset change, so it is the
  Founder's.

## Where the time goes

Seconds per phase in nightly run 51031810112:

- **Tests.** The whole suite takes under 100 s in 17 of 26 repositories. The long ones are
  Cursor-Governance 1,834, l9-semantic-compiler-engine 1,577, Cognitive.Engine.Graphs 553,
  l9-conformance 465, Website-Bot 445, Enrichment.Inference.Engine 265, l9-graphiti-memory
  224 and l9-ci-debt-resolver 217. l9-meta-injector is at 179.
- **Everything else** is under 40 s together, except Website-Bot's `setup` and where tests hide in `validate`:
  `.github` 1,419 s and l9-graphiti-memory 327 s. Those run on every pull request once the
  check is required, and no test selection changes that.

## What the selection does when it is not sure

Today's selector (`tools/pr_test_scope.py`) answers any doubt with the whole suite. That was
right while a pull request had the last word. Now the nightly has it, and the direction says
a whole-suite selection is deferred. Two rules were replayed over the last merges of twelve
repositories, 136 of them in eleven with pytest suites. This first replay counts merges by
what the selector answers:

| Rule | Tests named | No test affected | Whole suite, so deferred |
|---|---|---|---|
| A. Doubt means the whole suite, so it is deferred (today, relaxed) | 31 | 2 | 103 |
| A, with a changed workflow followed to its readers (#740) | 64 | 2 | 70 |
| B. Run what the change is shown to reach, and name what cannot be judged | 112 | 24 | not counted |

"Tests named" is not "tests run": the 120 s budget comes after it. With it, 18 of rule A's 31
fit, and 32 of the 64 with workflows followed. (Three of the 31 and five of the 64 are in
repositories without a nightly time and count as not fitting.) A second replay, on 2026-12-23,
applied the budget over 142 merges in the seven pytest repositories named under "How it was
measured":

| Rule A | Tests named | Within 120 s, so run | Over budget, so deferred | No test affected | Whole suite, so deferred |
|---|---|---|---|---|---|
| Today's selector | 40 | **25** | 15 | 5 | 97 |
| With a changed workflow followed | 87 | **37** | 50 | 5 | 50 |
| Today's selector with #753 | 40 | **20** | 20 | 5 | 97 |

- **So rule A runs tests on about one merge in six,** 25 of 142, and one in seven with #753.
- **Following workflows mostly renames the whole suite.** It adds 47 merges, and each of them
  names every test file or all but one or two. Only 12 fit the budget, all in
  Constellation.Gate, whose whole suite takes 99 s.
- **#753 lowers the count because it is more careful:** 14 of the 40 name more tests, none
  fewer.

**The two readings of rule A.** The Founder's decision names rule A and does not mention
following a changed workflow, so that reading is still open (below). Until it is decided, rule
A means today's selector. docs/pr-test-scope.md allows following for Core's own test jobs
only, because a consumer's workflow can decide which of its tests run. #756 records both.

In the first replay the main cause under A is a changed workflow file, mostly release
workflows: 56 of the 128 whole-suite answers across all twelve repositories. A lock or
manifest change is 22.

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
   the code that loads it. The first replay was measured before it; the second shows both.
3. **`.github`'s 843 tests** stay in `make validate`, because only Core's receipt of that phase
   proves an admission, and are skipped there on a pull request that changes none of the files
   they read (Quantum-L9/.github#447, open). Of its last 60 merges 23 would have skipped them,
   so most pull requests there still run them.
4. Then split the job, with `Analyze` kept as the reader until the ruleset names the rest.

**Still open:**

- **A small whole suite.** May a repository whose whole suite fits the budget (17 of 26) simply
  run it? Until it is decided, every whole-suite selection is left to the nightly, and the
  shadow records the suite's seconds.
- **A changed workflow.** May a consumer's changed workflow be followed to the tests that read
  it? That would change the limit in docs/pr-test-scope.md ("Who may use it"). Until it is
  decided, a changed workflow defers the tests. The numbers above say it would gain 12 merges
  in one repository.

## How it was measured

- **First replay (2026-12-22):** `tools/pr_test_scope.py` at main and at #740 over up to 25
  first-parent merges per repository since 12-15, each in a clone at that merge. The 136
  merges, newest to oldest: .github 19 (`5d5f78c9` to `86e6061e`), Cognitive.Engine.Graphs 25
  (`4c50afd1` to `4ee503ca`), Constellation.Gate 25 (`2a6b9e5d` to `bdc97b40`),
  Cursor-Governance 25 (`7a67c7f5` to `fdccfa56`), Enrichment.Inference.Engine 25 (`15afb3cb`
  to `bee79895`), l9-assurance 6 (`b263bf76` to `58d78b65`), l9-ci-sdk 4 (`2bb8fb29` to
  `8d866bc0`), l9-harness 3 (`214015af` to `2849072d`), Mack-5.0 2 (`749a2e0b` and `78566099`),
  Gate_SDK 1 (`8cbbf01e`) and IdeaOS 1 (`fdf51428`). The twelfth repository, l9-meta-injector,
  has no pytest suite and is not in the 136.
- **Second replay (2026-12-23):** the selector at main `4be5753` and at #753 `770436c`, with
  `--relaxed`, and at main also with `--follow-workflows`, each merge against its first parent.
  Up to 25 first-parent merges per repository from 2026-12-15 to 2026-12-22 22:35 UTC, newest
  to oldest: Cursor-Governance 25 (`7a67c7f5` to `fdccfa56`), Cognitive.Engine.Graphs 25
  (`7487a404` to `b439de1b`), Enrichment.Inference.Engine 25 (`15afb3cb` to `bee79895`),
  Constellation.Gate 25 (`2a6b9e5d` to `bdc97b40`), l9-graphiti-memory 25 (`15e79d78` to
  `e5400e34`), l9-semantic-compiler-engine 16 (`d2488487` to `466826d1`) and Gate_SDK 1
  (`8cbbf01e`). Seconds are the test phase of nightly run 51031810112 times the share of test
  files named.
- **Rule B** is a prototype over the same file's import graph and name matching, not Core code.
  It took 11 s on Cursor-Governance.
- **Today's selector costs about the same there.** It takes 12 to 13 s to name tests on a
  Cursor-Governance merge (`f8988583`, 41 of 851 files), and well under a second only when it
  gives up at once. Reading the import graph is nearly all of it. In the other repositories it
  takes under 5 s. A pull request would wait for that under either rule.
- **Failing files** come from the job logs of failed pull-request runs, compared at the base each
  branch had before it merged.

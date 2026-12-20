# L1: selection correctness

Status: built, in shadow. Nothing that runs has changed. Consumers write the
first form of the record since the pin advance of #702; the form below reaches
them with the next pin advance.

## Built

| Change | Where | Effect |
|---|---|---|
| The shadow record | `tools/pr_test_scope.py` (`_select`, `_shadow`, `docs_data_readers`, `make_path_list_change`), `run-repository-verification/run.py` (`_record_shadow`) | A `full` decision for one of three reasons also records the scope it would have had. Rule and fields: `docs/pr-test-scope-docs-data.md`. |
| Make recipes expanded after the tree is read | `tools/pr_expense_guard.py` (`_parse_make_tree`) | The expense judge sees a path appended below the rule that runs it (merged, #701). |

## What the receipts say

Scope decisions of 60 Cursor-Governance pull-request runs, read from their
Analyze receipts on 2026-12-20: 38 ran the whole suite, 19 were scoped (13 to
297 test files), 3 selected nothing.

| Reason for the whole suite | Runs |
|---|---|
| A Make file changed (`Repo.mk` 19, `ops/make/command-center.mk` 6) | 25 |
| A non-Python file no test names | 7 |
| A path added inside a test directory | 5 |
| A `conftest.py` changed | 1 |

The repository lists each new test in `Repo.mk`. The change that adds a test
therefore changes a Make file, and the whole suite runs for it.

## How the rule was found

1. The first rule asked whether anything reads a docs data file, and kept
   `full` when something might. On the real tree, 0 of 41 sampled files came
   out unread: prose and records mention every directory. The file that started
   this campaign (`intelligence-index.json`, Cursor-Governance #2241) is read by
   `ops/scripts/intelligence_index.py` and 22 other Python files. `full` was not
   wrong that it is read. It was wrong about how much to run.
2. The rule became: follow a Python reader to the tests that reach it.
3. The receipts then showed docs data is the small case, and Make files the
   large one.
4. The replay below showed a third of the commits ran everything for a
   Markdown file under `skills/`, so the rule stopped depending on `docs/`.
5. A workflow or shell file that names a path was first treated as blocking.
   `Repo.mk` names every test directory, so every added test would have stayed
   `full`. A runner file is now judged by how a test could depend on it.

## Replay (Cursor-Governance, last 36 mainline commits, 822 candidate test files)

| | Commits |
|---|---|
| Scoped or nothing selected today | 10 |
| Whole suite today, and the record would be scoped | 19 |
| Whole suite today, and still the whole suite | 7 |

The 19 would run 8 to 822 test files, median 100. The 7 are a lock or
`pyproject.toml` change (2), a `conftest.py` change (2), a workflow change (1),
a `Repo.mk` change that is more than a list (1) and more than 50 paths to
follow (1).

Two limits of this replay. It reads each commit's diff against the import
graph of today's tree, not of that commit's. And it says how much would run,
not whether that is enough: no historical run was re-executed. That second
question is what the shadow records answer.

## Retro-qualification against real failures (2026-12-20)

The replay says how much would run. This asks whether it would have been
enough, on runs that already happened. Method: every failed pull-request run of
the two test workflows in Cursor-Governance since 2026-12-17 (38 runs, 20
heads); the failing test files read from the job logs; the relaxed selection
recomputed at each head, in a clone checked out at that head.

| Head | Would run | Failing test files | Verdict |
|---|---|---|---|
| `d5362543` | 106 of 811 | `test_merge_policy.py` | covered |
| `323fb1b6` | 812 of 812 | `test_pr_board_queue.py` | covered |
| `6b01b849` | 37 of 813 | `test_pr_ci_test_coverage.py`, `test_required_ci_collects_all_tests.py` | covered, after the fix below |
| `8b28511a` | 35 of 785 | the same two guards | covered, after the fix below |
| `56b934b1` | 36 of 812 | `test_stack_safe_merge_nonqueue_fixtures.py` | not covered; see below |

The other 15 heads could not be judged: already merged (no diff left to read,
7), still the whole suite for a lock, workflow or `conftest.py` change or more
than 50 paths (7), or scoped today (1).

**A real miss, found and fixed.** On `6b01b849` and `8b28511a` the first form
of the rule left out `tests/ops/scripts/test_pr_ci_test_coverage.py`. That
guard finds every test file with `git ls-files` and a `test_*.py` pattern. It
names no directory, so nothing marked it as a reader of a newly added test. A
file that lists the whole tree and holds a glob for the path's name is now a
reader (`_walks_docs_for`, `TREE_LISTING`). Without the retro check this would
have surfaced only as a mismatch after activation.

**`56b934b1` is not attributed to the change.** The same test failed in the
merge queue on 2026-12-18 (`48793458`) and on three other heads in the same
hours, and Core's own whole-suite run on this head passed. It reads as a test
failing on the base or unstable at the time, which the mismatch rule excludes
("passes at the base"). It is recorded here, not counted as covered.

Five heads is a small sample. It moves the rule from untested to
tested-once; the shadow window is still the qualification.

## What this found about the duplicate suite (MB-12)

On 9 heads only the repository's own `test-fast` failed.

- 6 had **no Core pull-request run at all**. They are pull requests whose base
  is not the default branch, where the organization workflow does not run. The
  repository's own suite is the only test owner there. Retiring it on every
  pull request would leave those untested until the merge queue.
- 2 failed a test that was failing on `main` or in the merge queue at the time.
- 1 (`38862c96`) is unexplained: Core selected nothing for 2 changed paths, and
  the local suite failed `test_surface_profile.py`.

Consequence for L6: the duplicate is retired only for pull requests into the
default branch, and the unexplained head is resolved first.

## Activation

Built, inert:

- `tools/scope_shadow_mismatch.py` reads each run's `shadow` record and its own
  per-test outcomes from the Analyze receipt artifact, and gives the run a
  verdict: `candidate` (a failed test file outside the would-be selection),
  `clean`, `unknown` or `not_applicable`. Run on 30 live Cursor-Governance
  receipts on 2026-12-20 it read all 30 and found none applicable yet: the
  unified record reaches consumers with the pin advance of #704.
- The optional `relaxed: on` of a policy entry, read by both policy readers
  (`run.py` `_scope_policy_entries`, `pr_expense_guard.py` `scope_mode`), and
  `pr_test_scope.py --relaxed`, which makes the relaxed selection the decision.
  No shipped entry sets it.

Still to do, in order:

1. Pin advance past the readers above (AGENTS.md section 16).
2. A clean window of `scope_shadow_mismatch` verdicts on real runs: zero
   candidates that pass at the base, and no unknowns left unexplained.
3. Set Cursor-Governance `relaxed: on` in `.l9/pr-test-scope.json`, with the
   record of that window beside it.

## Not built yet in this lane

- A schedule and rolling issue for the counter, like `shadow-mismatch.yml`.
- Scope for Core's own unittest suite to leave `shadow`.

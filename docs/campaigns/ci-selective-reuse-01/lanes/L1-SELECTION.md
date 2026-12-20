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

## Activation (not done here)

1. Advance the Core action pins past this change (AGENTS.md section 16).
2. Collect records over the qualification window. A record is a mismatch when
   its run's whole suite failed a test the would-be selection left out and that
   test passes at the base. The per-test outcomes of #701 make that readable
   from the receipt artifact.
3. With zero mismatches, add the per-repository mode reader-first (both policy
   readers reject an unknown key today: `run-repository-verification/run.py`
   `_scope_policy_modes` and `tools/pr_expense_guard.py` `scope_mode`), then
   set Cursor-Governance on.

## Not built yet in this lane

- The mismatch counter that reads the records (step 2).
- Scope for Core's own unittest suite to leave `shadow`.
- The per-repository mode (step 3).

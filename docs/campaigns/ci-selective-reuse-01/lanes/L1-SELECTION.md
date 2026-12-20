# L1: selection correctness

Status: first increment built, in shadow. Nothing that runs has changed.

## Built

| Change | Where | Effect |
|---|---|---|
| Docs data shadow record | `tools/pr_test_scope.py` (`docs_data_readers`, `decide`), `run-repository-verification/run.py` (`_record_docs_data`) | A `full` decision caused only by non-Python files under `docs/` that no test names now records the scope the change would have had. Rule and fields: `docs/pr-test-scope.md`, amendment 2026-12-20. |
| Make recipes expanded after the tree is read | `tools/pr_expense_guard.py` (`_parse_make_tree`) | The expense judge now sees a path appended below the rule that runs it. Cursor-Governance `REPO_TEST_FAST_PATHS += tests/ops/command_center` was run by make and unseen by the judge. |

## Finding that changed the design

The first rule asked whether anything reads a docs data file, and kept `full`
when something might. On the Cursor-Governance tree that rule was either
useless or unsafe: prose and records mention every directory, and 0 of 41
sampled files came out unread. The file that started this campaign
(`docs/campaigns/Daily Brief Intelligence/intelligence-index.json`, #2241) is
read by `ops/scripts/intelligence_index.py` and 22 other Python files. `full`
was therefore not wrong about it being read. It was wrong about how much to
run: the tests that reach those readers are the tests the file can affect.

The rule now follows a Python reader to the tests that reach it. Only a
reference the graph cannot follow (a workflow, Make, shell or tool
configuration file), or a reader no test reaches, keeps `full`.

## Measured (Cursor-Governance tree, 2026-12-20, 41 of 569 candidate files)

| Would-be decision | Files |
|---|---|
| `full` (a shell script names the directory) | 11 |
| scoped to 8 to 11 test files | 17 |
| scoped to 281 to 342 test files | 13 |

The repository tracks 1,139 test files. Reader detection took 4.6 seconds for
41 files; the import graph it rides on takes 7 seconds already.

## Activation (not done here)

1. Advance the Core action pins past this change (AGENTS.md section 16), so
   consumers write the record.
2. Collect records over the qualification window. A record is a mismatch when
   its run's full suite failed a test the would-be selection left out and that
   test passes at the base.
3. With zero mismatches, add the per-repository mode in a reader-first order
   (both policy readers reject an unknown key today:
   `run-repository-verification/run.py` `_scope_policy_modes` and
   `tools/pr_expense_guard.py` `scope_mode`), then set Cursor-Governance on.

## Not built yet in this lane

- Scope for Core's own unittest suite to leave `shadow`.
- The per-repository mode above.

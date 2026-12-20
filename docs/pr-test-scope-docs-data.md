# PR test scope: the shadow record (CI-SELECTIVE-REUSE L1)

Amends `docs/pr-test-scope.md`. The file keeps its name from the first case it
was written for, documentation data.

**Nothing that runs changes.** For three of the reasons that document gives
for running the whole suite, `tools/pr_test_scope.py` now also records what the
scope would have been if the reason were judged more closely. The decision and
its reason are unchanged. `run-repository-verification` copies the record into
`test-scope.json` (uploaded with the Analyze receipt) as `shadow`, and prints
one summary line.

## Why

Scope decisions read from the receipts of 60 Cursor-Governance pull-request
runs (2026-12-20): 38 ran the whole suite.

| Reason for the whole suite | Runs |
|---|---|
| A Make file changed (`Repo.mk` 19, `ops/make/command-center.mk` 6) | 25 |
| A path was added inside a test directory | 5 |
| A non-Python file no test names (4 of them under `docs/`) | 7 |
| A `conftest.py` changed | 1 |

In that repository a new test is listed in `Repo.mk` (`REPO_TEST_FAST_PATHS`),
so the change that adds a test also changes a Make file, and the rule "a Make
file can change how every test runs" answers with the whole suite.

## The three re-judged reasons

`shadow.causes` names which applied.

**`make_paths`.** Every Make file the change touches (`Makefile`, `Repo.mk`,
`*.mk`) only adds or removes lines that list test paths. A line counts when,
after an optional `NAME :=`, `NAME +=`, `NAME ?=` or `NAME =` and without its
continuation backslash, every word is a candidate test file or a directory
holding one; blank and comment lines count and list nothing. A recipe, a rule,
a variable reference or any other word makes the change more than a list. The
listed tests would be selected, a removed line's included.

**`added_paths`.** A path added inside a `tests`/`test` directory. The rule it
re-judges exists for coverage guards that glob the test tree, which no import
reaches. The path is followed to its readers (below): a guard that globs the
tree is one, and would be selected.

**`unnamed_files`.** A changed non-Python file that no test names, below a
top-level directory, outside every test directory, and not itself a workflow,
Make, shell or tool configuration file (a changed runner file is never
followed). Documentation data under `docs/` was the first case; a skill's
reference page or a configuration record is judged the same way. Followed to
its readers the same way.

## Readers

A path is read by:

- a Python file with a string literal that names the path, its basename as a
  path component, one of its directories below its top-level directory (the
  directory itself or a glob inside it, not one other file there), or a glob
  over that top-level directory that matches it; or that holds both the
  top-level directory's name and a glob carrying the file's suffix
  (`Path("docs").rglob("*.json")`). Under `docs/`, a Python file is not a
  reader of documentation data;
- a Python file that names a workflow, action, shell or tool configuration
  file whose text names the path. Such a file reaches a test only through a
  Python file that names it; named by none, it is run by no test.

The tests that are, or transitively import, a reader would be selected.

The record stays at `full`, with the `reason`, when:

- a Make file names the path in anything but a list of test paths, a Python
  file `ast` cannot parse exists, or a runner file is too large or unreadable
  to search: nothing can be followed through them;
- a reader exists that no test reaches: it is untested by this evidence, not
  proven irrelevant;
- more than 50 paths would have to be followed;
- the rest of the change is the whole suite for any other reason.

Prose and records that mention a path do not read it.

## Fields

| Field | Meaning |
|---|---|
| `causes` | The re-judged reasons that applied |
| `would` | `scoped`, `none` or `full` |
| `would_select` | The number of test files, when not `full` |
| `would_paths` | Those test files, when not `full` |
| `reason` | Why it would still be `full` |
| `paths` | The added and unnamed paths that were followed |
| `readers` | For each such path, up to five of its Python readers |
| `listed` | The number of tests the Make files list |

## Activation

An entry of `.l9/pr-test-scope.json` may carry `relaxed`: `shadow` (what an
entry without it means) or `on`. With `relaxed: on`, and only for a repository
whose `mode` is `on`, `run-repository-verification` asks the tool for the
relaxed selection (`--relaxed`) and runs it: the decision is then `scoped` or
`none`, marked `relaxed` with the reasons it re-judged, and the scope record
carries `relaxed` beside `shadow`. A change the record keeps at `full` runs the
whole suite as before. The policy's default never activates it, the kill
switch turns it off with everything else, and RECEIPT-REUSE R2's delta stays
strict. The expense judge reads past the key: its budget keys on the mode.

No shipped entry sets it (`ShippedPolicyTests`). Setting one is a separate
change that rests on the qualification below, and reaches a consumer only
after the Core action pins advance past the readers that accept the key.

## Why shadow

Reader detection is static. It is qualified against real runs before it may
narrow anything: a record is a mismatch when its run's whole suite failed a
test the would-be selection left out and that test passes at the base.
Activation is a later change, per repository, judged on these records. The
merge queue runs the whole suite either way.

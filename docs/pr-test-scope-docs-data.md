# PR test scope: documentation data, recorded in shadow (CI-SELECTIVE-REUSE L1)

Amends `docs/pr-test-scope.md` (2026-12-20). The rule it amends is that
document's "a changed non-Python file no test names" runs the whole suite.

**Observed.** Cursor-Governance #2241 changed 23 files under `docs/`, among them
a JSON index and a ZIP archive. No test names either, so the rule above ("a
changed non-Python file no test names") decided `full`, and the whole suite ran
for a change with no executable content.

**What changed.** Nothing that runs. When the only unnamed files of a change
are non-Python files under `docs/`, outside any `tests`/`test` directory, the
decision is still `full` with the same reason, and now carries `docs_data`:

- `paths`: the unnamed files;
- `readers`: for each file, up to five tracked Python files outside `docs/`
  that may read it. A Python file is a reader when a string literal names the
  file, its basename as a path component, one of its directories below `docs`
  (the directory itself or a glob inside it, not one other file there), or a
  glob over `docs` that matches it, or when the file holds both the literal
  `docs` and a glob carrying the file's suffix (`Path("docs").rglob("*.json")`);
- `runners`: for each file, up to five files a reference cannot be followed
  from: a workflow, action or Make file (`tools/pr_class.py`
  `REFERENCE_GLOBS`), a shell script, or a hook or tool configuration file
  whose text names the file or one of those directories; a Python file `ast`
  cannot parse; a runner file too large or unreadable to search;
- `unreached`: the files whose readers no test reaches;
- `would`: `full` when any file has a runner or is unreached, when a changed
  Python file reaches no test, or when more than 50 files are unnamed;
  otherwise the rest of the change's selection plus every test that is, or
  transitively imports, a reader (`scoped` or `none`), with `would_select`.

A record, a manifest or prose that mentions the path does not read it, and is
not a reader.

`run-repository-verification` copies the record into `test-scope.json` (uploaded
with the Analyze receipt) and prints one summary line. A scanner that judges
the file (Biome, gitleaks) is not a test and is unaffected either way.

**Why shadow.** The rule exists because data under `docs/` is read by tools
(DOC-CLASS, Cursor-Governance run 48206228780). Reader detection here is
static, so it is qualified against real runs before it may narrow anything:
activation is a later change, per repository, judged on these records.

**Measured on the Cursor-Governance tree (2026-12-20, 41 of its 569 candidate
files, sampled).** 11 would stay `full` (shell scripts name their directory);
the other 30 would run 8 to 342 of 1,139 test files. The index file of #2241
has 23 Python readers and no runner. Reader detection for 41 files took 4.6
seconds beside the 7 seconds the import graph already takes.

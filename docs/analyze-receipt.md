# The Analyze receipt (CORE-RECEIPT, #447)

Every job of the required check (`.l9/org-runtime-contract.yaml`
`entrypoint.required_check`, org-ci.yml's `analyze` job) uploads one machine-readable receipt. It
binds the run to the revision, suite and per-phase test counts it judged, and
proves that the run collected every test the tested revision defines in the
selected scope, so a consumer
(Foundation's D7 admission closure, Quantum-L9/.github#333) does not have to
read the job log. Logs expire, and they echo `REVISION` and `CORE_SHA` once per
env block, so a log is not a single unambiguous record.

## What runs

1. **`run-repository-verification`** writes the structured report to
   `RUNNER_TEMP/l9-analyze-report/`:
   - **`phases.json`**: every phase the contract plans (`setup`, `validate`,
     `check`, `test` or `test-fast`), each with its status (`pass`, `fail`,
     `not_run`) and report state. A phase after a failing one stays `not_run`.
   - **`pytest-sessions-<phase>.jsonl`**: one line per pytest session of that
     phase (`l9.analyze-pytest-session/v2`), from the `l9_analyze_report`
     plugin, which every phase runs with and which reads pytest's own hooks.
     A session line also names its selected items (`items`, their node ids)
     and pytest's `rootdir`.
     - The plugin is loaded through `PYTEST_PLUGINS` and `PYTHONPATH`, never
       through `PYTEST_ADDOPTS`, which the test scope owns.
     - A pytest a test starts records nothing, and never sees the plugin:
       once loaded, the plugin drops its name from `PYTEST_PLUGINS`, so a
       test that starts pytest with its own `PYTHONPATH` is unaffected. Only
       a controller distributing to pytest-xdist workers keeps it until
       they start; each worker drops it in turn.
     - A named file the pull-request scope deselects whole is not collected, so its
       tests count neither as `collected` nor as `deselected`
       (`docs/pr-test-scope.md`, 2026-12-31).
     - Under pytest-xdist each worker records its deselection. The session line is
       written before xdist ends its workers (2026-12-31), so a process killed while it
       waits for them has already said what its tests did.
     - `stopped` says what ended a run early: `interrupt`, `exit` (`pytest.exit`),
       `collection` (collection errors) or `limit` (`--maxfail`, `-x`). pytest's own
       message is never copied.
     - From its start to its end a session keeps an empty file beside its line:
       `pytest-sessions-<phase>.jsonl.<pid>.open`, renamed to `.ending` once the line is
       written. One that is left belongs to a session that did not end. Once every
       selected test has reported, the `.open` file holds the line with
       `exitstatus: null`; `run.py` reads it for a phase Core stopped at its ceiling
       (`docs/test-phase-nightly.md`, 2026-12-31).
     - A phase whose pytest cannot import the plugin runs again without it.
       That run decides the verdict, and that phase's counts are `unknown`.
   - **`test-scope.json`**: the phase, the scope mode, the action (`full`,
     `scoped` or `none`), the file counts, the list of selected test files
     when scoped (`selected_paths`), the phase status, `selection:
     authoritative` when the scope tool's decision is the test set itself
     (CCVC L3), and `full_suite` (the command a full run uses) where the
     fail-safe applies.
2. **`org-ci.yml` `Write the Analyze receipt`** runs with `if: always()`. It
   fetches Core at `github.workflow_sha` and runs
   `tools/analyze_receipt.py write`. The writer always writes a receipt. The
   step fails when Core at that revision cannot be fetched, and, since v4,
   when the omission gate fails (see "Collection completeness"): the receipt
   is written and uploaded first.
3. **`Upload the Analyze receipt`** runs with `if: always()` and uses the
   pinned `actions/upload-artifact`.
4. **`Confirm the Analyze receipt artifact`** runs with `if: always()` and
   fails the job when the upload named no artifact (`artifact-id` empty).

All three receipt steps fail closed, like every Core step. A job whose receipt
cannot be written or uploaded, or that ends without its artifact, is red.

## The artifact

- **Name:** `l9-core-analyze-receipt-<run_id>-<run_attempt>-<matrix_id>`. The
  `matrix_id` is `org-semgrep` on an ordinary run. Promotion-canary legs use
  `canary-<side>-<slug>`, because they share one run. Nightly full-suite legs
  (`nightly-full-suite.yml`, CICV-A1) use `nightly-full-suite-<owner>-<name>`,
  lowercased.
- **Files:**
  - `l9-core-analyze-receipt.json`: the receipt;
  - `phases.json`, `test-scope.json` and each `pytest-sessions-<phase>.jsonl`,
    when they exist: the raw report, also named in the receipt with their
    sha256;
  - `l9-core-analyze-receipt-job.json` (`l9.core-analyze-receipt-job/v1`,
    2026-12-29): the job that wrote the receipt, by the id GitHub's REST API
    gives it (`check_run_id`), with the run and the receipt's sha256. A reader
    binds a receipt to one job of a run with it. It is absent on older
    receipts and when the runner names no check run; the receipt itself is
    unchanged ([spec](specs/RECEIPT-JOB-IDENTITY-AND-RUNNERS.md));
  - `expected-tests.json` (`l9.analyze-expected-tests/v1`), when the
    expected set was derived: the revision, root, scope, collection rules,
    test files, every expected test id and every missing one.
- **Schema:** `l9.core-analyze-receipt/v4` (CCVC L3; v3 until then)
  (`.l9/core-analyze-receipt.schema.json`). To validate a receipt:
  `python3 tools/analyze_receipt.py validate <file>`, which also checks the
  job identity beside it.
- **Retention:** 90 days, the longest GitHub keeps an artifact. A repository
  or organization setting below 90 days shortens it. If D7 needs a run
  resolvable after 90 days, that is an operator item: copy the receipt to
  durable storage. It is not a code change.

## Fields

| Field | Source |
|---|---|
| `repository`, `run_id`, `run_attempt`, `job`, `matrix_id`, `event` | The GitHub context |
| `tested_revision` | `git rev-parse HEAD` of the checked-out workspace |
| `requested_revision` | `${{ github.sha }}` (retargeted in a canary leg) |
| `base` | The event payload (`pull_request.base.sha`, `merge_group.base_sha`, `push.before`). It is set only when the event describes the tested revision; otherwise `null` with a reason, as in a canary or nightly leg. |
| `core_sha` | `${{ github.workflow_sha }}` |
| `workflow_path`, `workflow_blob` | `GITHUB_WORKFLOW_REF`, and that file's blob in Core at `core_sha` |
| `class`, `mode` | The CI-CLASS step's outputs (no new decision) |
| `selected_suite` | `test-scope.json`: `action`, `phase`, `scope_mode`, `selection` (`authoritative` or `null`), `selected_files`, `total_files`, `reason`. The action is `nightly` when the event runs no test phase and leaves it to the nightly full suite (`docs/test-phase-nightly.md`); such a receipt reads `incomplete`, never `pass`, whichever phase the repository declares and whatever tests its earlier phases ran, and both validators refuse one that says otherwise. The action is `generated_site` when the repository holds only generated site output and so no test suite (`docs/generated-site.md`); `reason` lists the validations that ran, and it too is never `pass`. The action is `not_run` when verification was skipped, and `unknown` without a record. |
| `phases` | One entry per planned phase, in order: `phase`, `status`, `report`, `raw_report`, and `counts` summed over that phase's session lines (`collected`, `executed`, `passed`, `failed`, `errored` with collection errors included, `skipped`, `deselected`, `sessions`, `partial`) |
| `phases_reason` | Why `phases` is empty (no phase record: an action pinned before v2, a V1 contract, or skipped verification); `null` otherwise |
| `completeness` | `status` (`complete_scoped`, `omitted`, `unscoped`, `unknown`), `complete` (`true`, `false`, `"unknown"`), `reason`, `phase`, `scope`, `partial`, `expected`, `collected`, `missing`, `missing_sample` (at most 50 ids), `declared_roots`, `uncovered_roots` and `empty_roots`. See "Collection completeness". |
| `obligations` | In order: `revision_bound`, `scope_recorded`, `expected_derived`, `collection_complete`, `tests_passed`, each `satisfied`, `unsatisfied` or `unknown` with a detail. `revision_bound` is unsatisfied when there is no tested revision, or when `requested_revision` is set and differs from `tested_revision` (the run tested another subject than it is bound to; CICV-A1). `tests_passed` is `unknown`, unless a test failed, when the declared external checkout was withheld (`external-checkout.json` in the report, AGENTS.md §111). |
| `verdict` | `result` is `pass` only when every obligation is satisfied; `fail` when the job or its test phase failed, or the omission gate fails; `cancelled`; `incomplete` for a green job whose receipt cannot prove the run whole; `unknown` otherwise. `job_status` is `${{ job.status }}` at the receipt step, with the verification step's typed outputs. `omission_gate` is `fails`, `reported` or `null` (see "Collection completeness"). |
| `raw_report` | The attached report files and their sha256 |
| `errors` | Anything the writer could not resolve |

A phase is never left out. A phase that ran no pytest or unittest session the
report saw (it ran no tests, or ran them with node, a container or a custom
unittest runner) is listed with
`counts.status: unknown` and that reason; so is a phase that did not run. A phase Core
stopped at its ceiling also stays `not_run` with unknown counts; its reason says it ran
and was stopped, with the passed count its sessions recorded (2026-12-29,
`docs/pr-test-scope.md`). A `validate` stopped at its
120 s ceiling on a judged event is listed the same way, and `tests_passed` is then `unknown`:
the receipt reads `incomplete` and is not reusable (`docs/test-phase-nightly.md`, amendment
2026-12-29).
There is no total across phases: one phase's counts never stand for another's.

**Follow-up in another repository.** `Quantum-L9/.github`'s admission checker
(`.claude/skills/l9-projection-admission/scripts/check_admission_closure.py`)
keeps its own list of actions, `CORE_SUITE_ACTIONS`, without `nightly`, so it
refuses a deferred receipt as malformed. It has to admit `nightly`, as a value
that never satisfies a suite, before it can read a receipt of a pull request,
the merge queue or a push. Until then it refuses these receipts, as it refused
the fallback receipts before them.

A phase's `counts.partial` is `true` in any of these cases:

- the suite was scoped or skipped;
- tests were deselected;
- fewer tests executed and skipped than were collected, for example a `-x`
  stop;
- a session was stopped, or its process died after its last test and before the
  session ended. `counts.reason` then says which, and how many selected tests never
  ran, and so do the completeness reason and `tests_passed`.

A session that started and left no line was killed or died. That phase's counts are
`unknown` and say so, whatever its other sessions recorded: it is never read as a phase
that ran no pytest.

A session file that is unreadable gives that phase `counts.status: unknown`,
with every count `null` and a reason. Counts are never read from log text, and an
unknown is never a pass.

## Collection completeness

Clean counts do not prove a whole run: a run that collects only the passing
tests reports every test it ran as passed, nothing deselected and exit 0; a
full command that names a subset (`pytest tests/unit`, a narrowed
`testpaths`, a `collect_ignore`) does the same. The receipt therefore
compares what the test phase collected with a set the run cannot narrow.

- **Declared roots:** the repository's `test_roots` in Core's
  `.l9/pr-classes.json`, read at `core_sha` (PEC-CORE-5). That is the
  independent declaration of where tests must come from. A repository with no
  declared roots gets `complete: "unknown"`, never `true`.
- **Expected:** derived by `tools/expected_tests.py` from the source tree at
  `tested_revision` (`git ls-tree`/`git cat-file`, never the working tree):
  every test in a test file under a declared root, by pytest's conventions
  (module-level test functions, methods of `Test*` classes without
  `__init__`, nested ones too, and `test*` methods of `unittest.TestCase`
  subclasses; never fixtures or anything `__test__ = False` turns off). The
  run's configuration (`pytest.ini`, `pyproject.toml`, `tox.ini`,
  `setup.cfg`, at its rootdir) can only widen what counts as a test
  (`python_files`, `python_classes`, `python_functions` add to pytest's
  defaults). Nothing narrows the set: not `testpaths`, `norecursedirs`,
  `addopts` (`-k`, `-m`, `--ignore`, `--deselect`) nor `collect_ignore`.
- **Scope (v4, CCVC L3):** the scope's selection is the test set. A scoped run
  is held to the files the scope selected (`selected_paths`); a run the scope
  skipped (`none`) selected nothing and expects nothing.
- **An authoritative empty selection (#575, CICV-M34 A-d):** when the scope
  tool authoritatively selected no test (`selected_suite.action: none`,
  `selection: authoritative`), the runner skips the test phase and records it
  truthfully as `not_run`. The receipt keeps that status and records known
  zero counts (`executed: 0`), completeness `complete_scoped` with nothing
  expected, every obligation satisfied (`tests_passed`: "authoritative empty
  selection: no test was selected and none ran") and verdict `pass`. This is
  receipt v4's existing shape, so no schema changes. It needs a successful
  job; a `none` with no authoritative selection, a cancelled or failed job,
  and a test phase never reached keep unknown counts and are never `pass`.
- **Collected:** the test phase's `items`, with a parametrized item counted as
  its test.
- **Several session rootdirs (CICV-M34 A-b):** a phase may run pytest
  sessions from more than one rootdir (a nested project with its own
  configuration). Sessions sharing a rootdir are merged. With several
  rootdirs, each rootdir's configuration is applied to its whole subtree and
  the expected set is the union, so a configuration still only widens it: an
  outer rootdir's rules apply to a nested project's files too. Collected and
  expected ids are made relative to the workspace (`<rootdir>/<path>::<test>`),
  so a test is one id whichever session collects it, and same-named files
  under different rootdirs stay distinct; a file under no session's rootdir is
  expected of none, as with one session. The attached
  `expected-tests.json` then has `root: ""` and a `session_roots` list naming
  each rootdir and the collection rules read there (`rules` is the first's).
  A single rootdir keeps ids relative to it, unchanged.
- **Fields:** `missing = expected − collected`; `uncovered_roots` are the
  declared roots that hold expected tests but contributed no collected one;
  `empty_roots` hold no test at the revision (for example `**/conftest.py`);
  `partial` is the test phase's own.
- **States (v4):**
  - `complete_scoped`: a scoped run (`scoped` or `none`) that collected every
    selected test. `complete: true`; it passes like any whole run.
    `uncovered_roots` is empty, since a declared root the selection does not
    reach is not a gap of the run.
  - `omitted`: a scoped run that did not collect a selected test
    (`missing > 0`). `complete: false`.
  - `unscoped`: a full run (`full`). `complete` is `true` only when nothing
    expected is missing, no declared root is uncovered and `partial` is false;
    otherwise `false`, with the reasons, and the verdict is never `pass`. What
    an unscoped run misses is reported, never gated.
- **The omission gate:** `omitted` fails the job (`verdict.omission_gate:
  fails`, `verdict.result: fail`, and `write` exits 1) only when the scope
  record says `selection: authoritative`. That marker is written by a
  `run-repository-verification` that passes the selection to pytest
  positionally, so a selected test cannot be left out by the consumer's own
  test paths. A record without it comes from an action pinned before that
  selector, which can only subtract from the consumer's paths; its `omitted`
  is `reported` and the verdict stays `incomplete`. See the L3 campaign record
  (`docs/campaigns/ccvc/L3-AUTHORITATIVE-SELECTOR.md`) for when this condition
  is lifted.

Completeness is `unknown` whenever it cannot be established: no tested
revision, no phase or scope record, no declared roots, a scoped run without
its file list, no report for the test phase or unknown counts, a session line
without `items` (before v2), a session that names no rootdir or one outside
the workspace, an unreadable configuration or test file, or a
revision that defines no test under the declared roots.

**A declared test phase** (FND-EVIDENCE, 2026-12-09). By default the final
phase (`test`, or `test-fast` under make-v2) measures completeness. A
repository whose suite runs in an earlier phase declares it beside its roots:
`"test_phase": "validate"` in its `.l9/pr-classes.json` entry (a make phase
name; it needs `test_roots`). That phase's sessions are then the collected set
and `completeness.phase` names it; an earlier phase always runs whole, so its
`scope` is `full` whatever the final phase's scope. `tests_passed` reads the
declared phase's counts and still requires the final phase to pass: a failure
in either fails the receipt. A declared phase that was not planned, or a
declaration that is not a phase name, makes completeness `unknown`, never
complete. Quantum-L9/.github declares `validate`: its projection-admission
suite runs there with unittest, and its whole suite cannot fit the test-phase
budget.

**unittest test phases** (CORE-UNITTEST-HOOK). A phase that runs
`python -m unittest`, directly or under `python -m coverage run -m unittest`
(Core's own `REPO_TEST_RUNNER`), writes the same session line as pytest: a
`sitecustomize.py` in the report directory, on `PYTHONPATH` only during a
reported phase, loads `l9_analyze_unittest`, which wraps
`unittest.TextTestRunner.run`. It names each test `path::Class::method`, as
pytest does, counts a module that fails to import as a collection error,
counts a subtest failure once for its test, and leaves a test the run never
started without an outcome (the counts read partial). It does nothing in any
other process, records nothing for a unittest run started inside another
reported process, and runs the consumer's own `sitecustomize` after its own.
A unittest runner other than `TextTestRunner`, or an interpreter started with
`-I`/`-S`, writes no line, and its phase stays `complete: "unknown"`.

**JavaScript test phases** (CI-RECEIPT-INTEGRITY). A repository declares
`"test_runner": "node-test"` or `"vitest"` in its `.l9/pr-classes.json` entry,
and its completeness is then measured by test file. node:test needs nothing in
the consumer: Core attaches `l9_analyze_node_test.mjs` through `NODE_OPTIONS`.
vitest accepts a reporter only from its own config, so a vitest repository opts
in with one line under `test`:

```ts
reporters: [...configDefaults.reporters, process.env.L9_ANALYZE_VITEST_REPORTER ?? ""].filter(Boolean),
```

Core sets `L9_ANALYZE_VITEST_REPORTER` to `l9_analyze_vitest.mjs` for a
repository declared `vitest`. Everywhere else it is unset and the config means
what it did. Extend `configDefaults` (from `vitest/config`): a list naming only
`"default"` drops the `github-actions` reporter vitest adds on GitHub Actions.
The line needs **vitest 5 or later**. Before that `configDefaults.reporters` is
empty, so the line would drop the normal output, and vitest before 3.2 cannot
load a reporter from outside the project.
The reporter prints nothing and never fails a run. It counts a
module that failed before defining a test as a collection error, a test whose
suite's `beforeAll` failed as errored, a test left out by a filter (`-t`,
`--tags-filter`, `file:line`) as deselected, and leaves a test the run never finished without an outcome.
Without the line the phase's counts stay unknown.

A test file run directly as a script, which `unittest.main()` runs through the
same `TextTestRunner`, writes the same line (CICV-M116). The file must be named
as pytest names test files (`test_*.py` or `*_test.py`), and the interpreter's
own command line must run it as its script (`python -B scripts/tests/test_x.py
-v`, not `-c` or `-m`). Each such process is one session whose rootdir is its
working directory, so a suite that runs every test file in a fresh process from
a subdirectory (Cursor-Governance's controller suite, `cd
…/program-execution-controller-template && python -B scripts/tests/test_*.py`)
is counted, where before every test it ran read as not collected. A script with
any other name records nothing.

## Activation

- **The receipt steps:** live wherever `org-ci.yml` runs at this revision.
- **The structured report:** written by `run-repository-verification`, which
  `org-ci.yml` pins at a Core SHA (`CORE_ACTIONS_PIN`, §16). Until the pin
  advance that follows this change, the receipts record no phases, with
  `phases_reason` saying there is no phase record, and completeness is
  `unknown`, so no receipt is `pass` before that advance.

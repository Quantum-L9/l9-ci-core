# A pull request runs the consumer tests its change can affect, without coverage (2026-12-03)

A decision record, kept outside `docs/adr/` like
[`codeql-check.md`](codeql-check.md).

## Status

Accepted 2026-12-03, operator direction: on a pull request, `Analyze (central
Core)` runs only the consumer's pytest files the change can affect, with
coverage off, and no consumer edits. The whole suite with its coverage floor
runs nightly (`nightly-full-suite.yml`, a separate change). Shipped in
`shadow` for `Quantum-L9/Cursor-Governance` only; every other repository is
`off`.

**Decision owner:** `Quantum-L9/l9-ci-core`. **Related:** AGENTS.md §59
(CI-CLASS, the same rollout pattern), [`repository-execution-runtime.md`](repository-execution-runtime.md).

## Why

The required check (`.l9/org-runtime-contract.yaml`
`entrypoint.required_check.name`) runs the consumer's `make setup validate check
test-fast` (make-v2) or `... test` (make-v1). pytest is nearly all of it:
Cursor-Governance ran 7,282 tests with coverage in 6 m 03 s of a 6 m 16 s
step, for every pull request, whatever it changed.

## Decision

| Where | What runs |
|---|---|
| `pull_request`, repository `on` in `.l9/pr-test-scope.json` | the final test phase with `PYTEST_ADDOPTS=@<argsfile>` (appended to any existing value): every unaffected test file `--ignore`d and `--deselect`ed, and `--no-cov` when the repository uses pytest-cov; or no test phase at all when nothing is affected (`scope: no affected tests`) |
| `pull_request`, repository `shadow` | the test phase exactly as before; the step summary says what `on` would have done (`would run N of M test file(s)`) |
| repository `off` or unlisted, `kill_switch: true` | exactly as before; the scope tool does not run |
| `merge_group`, `push` (the promotion canary's push context included), `schedule`, `workflow_dispatch` | exactly as before |

Only the consumer's final test phase is touched, and only a V2 contract's
(`run_v2`); `setup`, `validate` and `check` never see the variable, and it is
restored after the phase.

### What a change affects (`tools/pr_test_scope.py`)

Standard library only, run as `python3 -I`, importing nothing from Core (like
`tools/pr_expense_guard.py`). The change is `git diff --name-only
--no-renames base...HEAD`: HEAD is the checked-out revision (GitHub's merge
commit), and the base is that merge commit's first parent when HEAD has exactly
two parents and the second is the payload's `pull_request.head.sha`, so the
three-dot diff is exactly the change even in org-ci's two-commit checkout.
Otherwise the base is the event payload's `pull_request.base.sha`, which can be
behind the merge commit's first parent; its diff is then a superset that
includes the base branch's own newer commits (L26-TEST-SELECT D1). A payload
with no base is still the full phase. Renames are split so a deleted module's
importers are still found.

A tracked `test_*.py` / `*_test.py` is selected when:

- it is changed itself;
- it transitively imports a changed `.py` module (a static `ast` import graph
  over every tracked `.py`, module names relative to the repository root and to
  `src/`; `import a.b`, `from a.b import c`, relative imports, a dotted module
  name as a string literal; an import that names no module of the repository
  matches by dotted suffix, so `sys.path`-style imports such as
  `l9_repo.contract` reach `tools/l9_repo/contract.py`; importing a module also
  depends on its parent packages' `__init__.py`);
- a `conftest.py` in one of its directories does;
- one of its string literals names a changed file, by its repository path or
  as its basename (`ACTION / "run.py"` names `.../run.py`); or
- the changed file is not Python, and the test imports (as above) or names a Python
  file whose string literals may read it: by its path or basename, a directory it is
  in, a glob that matches it, or a glob for its name beside the bare name of a
  directory it is in (`(HERE / "resources").glob("*.yaml")`). A basename several
  tracked files share counts only with a place: the file's own directory,
  `directory/name`, a directory above it, or a glob with a directory in it. Product
  code can load a data file that only one test names (l9-graphiti-memory `93ea56b`
  selected 3 of 343 test files for two files the product reads its grants from).

**Not followed.** A changed data file does not select the tests that depend on it only
through one of these, and the selection still reads as complete:

- a shell script or Make recipe that reads the file, even when a Python file runs that
  script;
- a path or file name built at run time;
- a folder read whole, without a glob for the file's suffix, by code that joins the
  folder from its parts or names only a top-level one
  (`(ROOT / "config").iterdir()`);
- a script a test loads by its path, when it is a module the script imports that reads
  the file.

A `docs/**/*.md` file no test names still selects nothing.

The whole suite runs (`full`) when any of these holds:

- a changed `conftest.py`, `pyproject.toml`, `setup.cfg`, `setup.py`,
  `pytest.ini`, `tox.ini`, `uv.lock`, `poetry.lock`, `requirements*.txt`,
  `Makefile`, `Repo.mk`, any `*.mk` or `.python-version`, anywhere;
- a changed CI workflow (`.github/workflows/**`), or an added test file or any
  added path inside a `tests`/`test` directory, a rename's new side included:
  either can change what CI collects. A repository's coverage guards check
  exactly that, and no import or literal reaches them (L26-SEL-1:
  Cursor-Governance #1959 added `tests/skills/l9_coding_agent/`, ran a scoped
  selection without its guards, and failed them on `main`);
- more than 300 changed paths;
- a changed non-Python file no test names, other than a `docs/**/*.md`, which
  selects only the tests that name it and nothing by itself;
- a changed, test or conftest file `ast` cannot parse (any other unparseable
  file is assumed to import every changed module);
- no tracked test file, an unknown base, an unreadable diff, or any error.

Every approximation selects more tests, never fewer.

### Why both `--ignore` and `--deselect`

`--ignore=<file>` stops a directory-collected file from being imported, but
does not remove a file named on the command line, and consumer Makefiles name
files explicitly (Cursor-Governance's `REPO_TEST_FAST_PATHS`).
`--deselect=<file path>` removes those (a prefix match on the node id).
Since 2026-12-31 Core's report plugin also keeps pytest from importing them (amendment below).
`PYTEST_ADDOPTS` is read after the config file's `addopts` and before the
command line, and `@argsfile` (pytest 8.2+, one argument per line) works
inside it, so the list never meets an environment-size limit.

Since 2026-12-27 a folder that holds no selected file is one `--ignore-glob=<folder>/*`
(the outermost such folder; pytest's `*` crosses `/`). Files beside a selected one keep
their own `--ignore`. pytest resolves every ignore option again for every path it visits,
in every xdist worker: on Cursor-Governance#2410 (run 52144291998) that was 1,095
options and 41.6 s before the first test. Replayed on the small change of that pull
request, 329 options collect the same 30 tests in 5.8 s instead of 17.0. The glob names
what is under the folder because pytest never ignores a folder its command names. Anything
else pytest would collect in such a folder, a doctest text file for example, is skipped too.

### `--no-cov` only where pytest-cov is used

`--no-cov` turns measurement off and lifts `--cov-fail-under`, but is a usage
error where pytest-cov is not installed. It is added only when `--cov` appears
in `Makefile`, `Repo.mk`, a `*.mk` at the root or in `ops/make`,
`pyproject.toml`, `pytest.ini`, `setup.cfg` or `tox.ini`.

**The bounded catalog runs without it too (2026-12-26).** In a repository whose pull
requests test under Core's 120 s ceiling (`test_phase: pull_request`), an unclear change
runs the catalog, and that run now also gets `--no-cov`. Coverage took most of the ceiling
before the first test: the Cursor-Governance catalog starts in 65 to 70 s with coverage and
39 to 40 s without (two alternating local pairs, 4 workers). Of the 29 test phases read from
2026-12-25 and 2026-12-26 all 29 were stopped at the ceiling, and a stopped run reports no
coverage. A catalog that would finish inside the ceiling no longer applies the repository's
`--cov-fail-under` on the pull request; no run read did.

### A scope that misfires runs the whole phase

pytest exits 5 ("no tests ran") when every test of one call is deselected, as
when a Makefile's explicit paths hold no affected test. A scoped phase that
fails with that, with `N deselected in` as its result, with `unrecognized
arguments`, or with pytest not reading `@argsfile` (older than 8.2) runs again
unscoped, and that run decides. Any other failure of the scoped phase is the
phase's failure: those tests are affected and failed. A budget overrun
(`pr_test_budget_seconds`) is never retried.

### Rollout

`.l9/pr-test-scope.json` (`l9.pr-test-scope/v1`) is Core's, read from the
pinned action's own checkout: a `kill_switch` and, per repository, `mode`
(`off`, `shadow`, `on`; more optional fields since, see the amendments). A repository not listed is `off`; a malformed policy
is the whole phase, with a summary line. Consumers declare nothing. Move a
repository to `on` after its `shadow` lines agree with what its changes
should run.

## Consequences

- A pull request no longer runs the consumer's coverage floor; the nightly
  full suite does.
- A test that reaches code only dynamically (a path built from pieces, a
  plugin loaded by entry point) is not selected by a change to that code. The
  nightly full suite and the unscoped `merge_group` run catch it before and
  after merge.
- Core's own `make test` is unittest, not pytest. Core is listed in `shadow`
  (amendments 2026-12-18 and 2026-12-22).

## Amendment 2026-12-03: Cursor-Governance on, pins advanced

Operator instruction, verbatim: "advance the Core action pin and turn off
shadow mode". `.l9/pr-test-scope.json` sets `Quantum-L9/Cursor-Governance` to
`on`, and the Core action pins in `org-ci.yml` (with the rendered copies in
`nightly-sink.yml` and `promotion-canary.yml`) advance to `6209f25`, the merge
of #424, so the scoped test phase reaches the fleet. Every other repository
stays `off`. The fallbacks above are unchanged: an unmappable change, a missing
base or a tool failure runs the whole suite, and `merge_group` and the nightly
full suite always run it whole.

## Amendment 2026-12-10: the selection is authoritative (CCVC L3)

Operator target, verbatim: "one authoritative selector: repos declare
topology, Core resolves affected tests and can ADD them." CCVC F-001
(`docs/campaigns/ccvc/F001-COUNTEREXAMPLE.md`) proved that an argsfile that only
subtracts can leave an affected test out. Cursor-Governance's `test-fast` names
a literal catalog, and a selected test outside it was never collected, so the
phase passed over a defect.

What changed (`docs/campaigns/ccvc/L3-AUTHORITATIVE-SELECTOR.md`):

- **The selection is positional.** The argsfile now opens with the absolute
  path of every selected test file. pytest unions positional arguments from
  `PYTEST_ADDOPTS` with the consumer's own command line and collects a file
  once. A selected file the consumer's test target does not name is therefore
  added, and one it names is not run twice. The `--ignore`/`--deselect` lines
  for every other candidate are unchanged. No new consumer input exists: the
  contract is that the consumer's final test phase runs pytest once, from the
  workspace, honouring `PYTEST_ADDOPTS`.
- **The candidates are executable tests.** This came in L2 F-006
  (`docs/campaigns/ccvc/L2-F006-EXECUTABLE-SCOPE.md`): the consumer's own
  pytest configuration bounds what can be selected. Topology stays where it is
  declared today: the consumer's pytest configuration, plus Core's per-repository
  `test_roots` in `.l9/pr-classes.json`.
- **The fail-safe is the whole suite.** On a `pull_request` or `merge_group`
  in a repository Core has `on`, a scope that cannot be resolved (`full`), or
  a scoped run that misfires, runs the facade's `test` (make-v2), never the
  consumer's bounded `test-fast` catalog alone. `none` still skips. `push`,
  `shadow`, `off` and make-v1 are unchanged.
- **The record says so.** `test-scope.json` carries `selection:
  authoritative` for a `scoped` or `none` decision, and `full_suite` where the
  fail-safe applies. The Analyze receipt (v4, `docs/analyze-receipt.md`) holds
  such a run to its selection. A selected test that was not collected is
  `omitted` and fails the job.
- **Superseded in this record:** "Run only the selected test files" was
  previously achieved only by subtraction. The section "A scope that misfires
  runs the whole phase" now means the whole suite (`test`) under make-v2.

## Amendment 2026-12-11: the Analyze limit fits the full phase (CI-SCOPE-TIMEOUT)

Lane: `docs/campaigns/cic-convergence-12-10/CI-SCOPE-TIMEOUT.md`.

**Defect.** Cursor-Governance #2002 changed three governed non-code files that
no test names: two skill manifests and one lane doc. `tools/pr_test_scope.py`
decided `full` ("no test names the changed file …"), as this record requires.
An unscoped phase has no phase budget (`run_test_phase`: `full_budget = None`
under `budget_scoped_only`, so that a fallback is never cut short). The only
bound left was the `analyze` job's `timeout-minutes: 30`, and the full suite no
longer fits inside it.

**Measured** (Cursor-Governance, `ubuntu-24.04`, pytest `-n auto` with
coverage, 14,748 tests collected):

| Run | Job | Outcome | Job time | pytest |
|---|---|---|---|---|
| 48740297183 | 149830757477 | success | 24:17 | 1407 s (23:27) |
| 48744112693 (attempt 1) | 149843338201 | cancelled at the limit | 30:18 | 98% done, no failure |
| 48744112693 (attempt 2) | 149859062990 | cancelled at the limit | 30:18 | 98% done, no failure |

Setup, validate and check take about 1:20 before pytest starts. Identical
inputs therefore take about 24 to 32 minutes. The old limit lay inside that
range, so a rerun could not reliably pass.

**Change.** The `analyze` job is now `timeout-minutes: 45`: the worst
observation plus margin, and the same limit as the CodeQL job.
`AnalyzeTimeoutTests` in `tests/tools/test_pr_test_scope.py` keeps it at or above the worst
measurement times the observed spread (43 minutes) and at or below 60.
`tests/tools/test_pr_test_scope.py` records the #2002 shape as a `full`
decision. Selection, the full-phase fail-safe and coverage are unchanged.

**Follow-up (not built here).** A consumer-declared ownership map would let a
governed non-code path such as `skills/**/MANIFEST.*` select the tests that
own it, instead of the whole suite.

## Amendment 2026-12-12: semantic compiler engine in shadow (P1-E, advisory)

Master M-ASN-CI-211, lane P1-E IMPACT-SCOPED-TESTS: roll the existing selector
out one consumer at a time (semantic compiler engine, CI SDK, CEG, EIE), each
first in advisory mode. `.l9/pr-test-scope.json` lists
`Quantum-L9/l9-semantic-compiler-engine` as `shadow`. Its pull-request test
phase still runs whole. The step summary only reports what `on` would run.
`merge_group` and the nightly full suite are unchanged.

Offline proof, before this change: `tools/pr_test_scope.py` at Core
`6d5e866`, replayed over the consumer's seven latest first-parent commits on
`main` (`0f3e789` back to `5226b02`).

| Commit | Decision | Why |
|---|---|---|
| `3d94c71` | scoped, 5 of 145 test files | 2 changed paths reach 5 test files; those files ran 79 tests, all passed |
| `1b416f3` | scoped, 1 of 144 | 3 changed paths reach 1 test file |
| `0f3e789`, `2b315b9`, `ef04920`, `5226b02` | full | a change to `pyproject.toml` or `Repo.mk` can change every test (fail-safe) |
| `eb102b9` | full | no test names the changed `.gitignore` (fail-safe) |

Like every policy entry, this one reaches the fleet only when the Core action
pins in `org-ci.yml` advance past it (AGENTS.md §16). `on` follows only after
the consumer's shadow lines agree with what its changes should run.

## Amendment 2026-12-16: merge groups are scoped (correction)

Four statements above predate #439 (CI-LAT-2) and are wrong for the pinned
`run-repository-verification`:

- the Decision table row "`merge_group` … exactly as before";
- the Consequences item "the unscoped `merge_group` run";
- the 2026-12-03 amendment "`merge_group` and the nightly full suite always run
  it whole";
- the 2026-12-12 amendment "`merge_group` and the nightly full suite are
  unchanged".

Since #439, `TEST_SCOPE_EVENTS` in
`.github/actions/run-repository-verification/run.py` contains `merge_group`.
A merge group is scoped by its own range, from `merge_group.base_sha` to
`HEAD` (`scope_base`). The rules for `off`, `shadow`, `on` and the kill switch
are the same as for a pull request. The pin advance in AGENTS.md §63
(`f750d4b`) activated it. Only `push`, `schedule` and `workflow_dispatch`
still run the test phase as before.

This changes one Consequence. In a repository Core has `on`, a test that only
dynamic reach selects is caught by neither the pull request nor the merge
group. The nightly full suite (`docs/nightly-full-suite.md`) is the only
backstop for such a test.

## Amendment 2026-12-18: merge groups run the whole suite, scope defaults on, bytecode off (CI-TEST-SCOPE)

Lane: `docs/campaigns/cg-drain-12-16/lanes/CI-TEST-SCOPE.md`. Founder
direction, verbatim: "PR runs: only tests mapped to the changed paths … Full
suite with coverage: only in the merge queue and nightly … every test runs in
the merge-queue check … PYTHONDONTWRITEBYTECODE=1 for test runs".

**Supersedes** the 2026-12-16 correction. A merge group is no longer scoped.

| Where | What runs |
|---|---|
| `pull_request`, repository `on` (now the default) | unchanged: the scoped final phase (or none) |
| `merge_group`, repository `on` | the scope decision is always `full`, and the scope tool does not run. A make-v2 consumer runs the facade's whole suite (`make test`, with `L9_CORE_TEST_SCOPE=full`, unbudgeted); a make-v1 consumer runs its `test` |
| `merge_group`, `shadow`, `off`, kill switch | the phase exactly as before |

- **Default mode.** `.l9/pr-test-scope.json` may carry `default_mode` (`off`,
  `shadow`, `on`), and Core ships `"default_mode": "on"`. An unlisted
  repository takes it; when the field is absent the default stays `off`. A
  listed repository's own `mode` is the opt-out, and `kill_switch: true` is
  still `off` for every repository. The runner (`test_scope_mode`) and the
  expense judge (`scope_mode`) read it identically. An older reader refuses the
  new field as an unexpected shape, which is its existing fail-safe: the whole
  phase runs, and the budget is kept.
- **Explicit `off` entries.** Six repositories declare `pr_test_budget_seconds`:
  `.github` (37 s), `l9-constellation-ingest` (60), `l9-constellation-topology`
  (120), `l9-state` (90), `SplitWisely.ai` (120) and `l9-node-template` (60),
  per a code search on 2026-12-18. In `on`, a budget stops waiving the phase
  (CI-LAT-2) and their verdicts would change. They keep their earlier mode, now
  written explicitly as `off`. `l9-ci-core` and
  `l9-semantic-compiler-engine` stay `shadow`, because no shadow evidence that
  they miss no tests has been recorded. A repository moves from `shadow` to `on`
  only with that evidence.
- **Expense judge.** On a `pull_request` of a repository Core has `on` with an
  `l9.repo-execution/v2` contract, a whole-tree pytest selection in the
  required phase (`pytest`, `pytest tests`, `pytest .`) is Core's candidate
  set, so it is `BOUNDED`. The finding names the scope. A unittest or Node whole
  suite, a consumer workflow's own pytest, and the same phase on a push, or in
  `shadow` or `off`, keep their verdict (`pr_expense_guard.core_scopes_phase`).
- **The judge needs both readings (F-690-3).** The judge is read at
  `workflow_sha`; the phase is run by the `run-repository-verification`
  revision `org-ci.yml` pins, which reads its own copy of the policy. The two
  disagree from a policy change until the pins advance (AGENTS.md §16). The
  judge accepts only when its own policy and the pinned action's policy both
  say `on`. It reads the pinned copy from the path in `L9_PINNED_SCOPE_POLICY`
  (`pr_expense_guard.pinned_scope_mode`). The judge step in `org-ci.yml`
  exports it: it reads the one `run-repository-verification` pin from the
  workflow revision's own `org-ci.yml`, fetches that revision and writes its
  `.l9/pr-test-scope.json` to `RUNNER_TEMP` before the judge runs. Unset,
  absent or malformed is no evidence, and the phase is judged as before:
  refused. While the pinned revision predates `default_mode`, an unlisted
  repository is `off` there and gets no acceptance; the acceptance starts
  with the §16 pin advance, so the judge never passes a whole-tree phase
  that the running action does not scope.
- **Merge group (F-690-4).** Where the same two readings say `on`, a merge
  group's whole-tree pytest in the required phase is also `BOUNDED`, and the
  finding names the merge queue. Core runs the facade's `test` there, not the
  required phase, so a tree that passed on its pull request is not ejected by
  the judge in the queue (`pr_expense_guard.core_runs_full_suite`). In
  `shadow`, `off` or under the kill switch a merge group keeps its verdict.
- **A malformed mode (F-690-6).** A `default_mode` or a repository `mode` that
  is not one of the three strings, a list or an object included, is
  `ScopeUnavailable` in the runner and unreadable (`None`) in the judge. It
  does not raise.
- **`test-fast`** (make-v2) is the repository's whole pull-request candidate
  set, and Core scopes it per pull request. Completeness is proven where `test`
  runs: the merge queue and the nightly full suite. The released facade text
  `tools/l9_repo/facades/make-v2.mk` is byte-pinned in every consumer and
  immutable, so its comment is not reworded. The meaning is recorded in
  `tools/l9_repo/contract.py`.
- **Bytecode.** `run-repository-verification` sets `PYTHONDONTWRITEBYTECODE=1`
  for every consumer phase (`run_v1` and `run_v2`, `apply_consumer_environment`).
  Core owns the value and replaces a caller's. This removes the
  `__pycache__` race between parallel pytest workers (Cursor-Governance #2208,
  run 50336184787).

**Consequence.** In a repository Core has `on`, a test that only dynamic reach
selects is now caught by the merge queue before merge, and not only by the
nightly. The `analyze` job limit stays at 45 minutes. The CI-SCOPE-TIMEOUT
measurement (about 24 to 32 minutes for Cursor-Governance's whole suite) is the
evidence that the whole suite fits inside it.

**Fleet reach.** Like every change here, this reaches a consumer only when the
Core action pins in `org-ci.yml` advance past it (AGENTS.md §16). The expense
judge is read at `workflow_sha`, and its `on` reading already keys the budget
(R-CL-007).

## Amendment 2026-12-19: l9-ci-sdk is listed, in shadow (CI-SDK-SCOPE)

`.l9/pr-test-scope.json` lists `Quantum-L9/l9-ci-sdk` with `mode: shadow`. The
shadow set is now `l9-ci-core`, `l9-semantic-compiler-engine` and `l9-ci-sdk`
(the 2026-12-18 amendment above names the first two). In shadow the SDK's
pull-request test phase runs exactly as before, and the step summary says what
`on` would have selected. Nothing is scoped for it. It moves to `on` only with
recorded shadow evidence that no test is missed, as for Core.

Reach: the entry is read by the `run-repository-verification` revision
`org-ci.yml` pins, so it takes effect for the SDK only after a Core action pin
advance past this change (AGENTS.md §16). Until then the pinned policy does not
list the SDK and it takes that policy's default.

## Amendment 2026-12-20: the whole suite runs nightly, per repository (founder decision D6)

Supersedes, for a repository that sets it, the 2026-12-18 rule above that a
merge group always runs the whole suite. The founder, 2026-12-20: "I don't want
merge Que running the 30 minutes of tests either that defeats the purpose. Save
it for nightly" (CI-SELECTIVE-REUSE-01).

- A policy entry may carry `full_suite`: `merge_group` (an entry without it,
  the rule above) or `nightly`. With `nightly`, and `mode: on`, a merge group
  is scoped like a pull request: the scope tool diffs the group's commit from
  `merge_group.base_sha` and the test phase runs the selection on the merge
  commit, so the affected area is still tested where the changes combine.
  Receipt reuse stays off in the merge group.
- A group whose scope cannot be resolved still runs the whole suite (the
  fail-safe of `full_suite_argv` is unchanged).
- The whole suite then runs where it already runs every night:
  `nightly-full-suite.yml` for every declared repository, Core's own catalog
  in `nightly-deep.yml`. Their failures reach the Resolver through
  `core-nightly-feedback.yml`.
- The expense judge treats such a group as scoped, not as Core's whole suite,
  only when its own policy and the pinned action's both say `nightly`.

Cursor-Governance is the first repository set to `nightly`, together with
`relaxed: on` (docs/pr-test-scope-docs-data.md, Activation). What is given up:
a change no selection can bound merges without the whole suite having run, and
a break it causes is found by the next nightly.

## Amendment 2026-12-21 — TEST-NIGHTLY

Founder decision: the scope this document selects is not run on a judged
event while the policy's top-level `test_phase` is `nightly`. No test phase
runs on a pull request, a merge group or a push, for any repository, and the
nightly full suite runs every test. The selection, the relaxed rule and the
`full_suite` setting stay in force for the moment the field returns to
`pull_request`. Record: `docs/test-phase-nightly.md`.

## Amendment 2026-12-22: a changed workflow can select its readers (P2 L-C)

`tools/pr_test_scope.py --follow-workflows`, off by default. A changed workflow
then selects the tests that reach a file that may read it, instead of every test. Core's tests read workflows as data, so an edit to one is not an
unknowable change there.

- **Who may use it:** Core's own test jobs only. No consumer's decision passes
  the flag, and `run-repository-verification` does not know it. A consumer's
  workflow can decide which tests run.
- **Still the whole suite:** `org-ci.yml` and `self-ci.yml`, which start Core's
  test jobs; any other forcing change beside the workflow; a workflow no test
  can read.
- **A reader** is any tracked file, of any type or size, whose text names the
  workflow, names `.github` or `workflows` as a directory, holds a glob the
  workflow matches, or lists the tracked tree (`git ls-files`). It need not list
  files itself: another module, a script or `grep -r` may. A file that cannot be
  read is a reader. A path to one other workflow, or to another directory of
  `.github`, is not.
- **A user of a reader** imports it or names it: a test that runs a shell or Node
  script, a script that runs another script, a test that loads a data file. The
  tests among the users are selected. A record or prose file (`.json`, `.yaml`,
  `.md` and the like) that only names a reader runs nothing and is not a user.
- **Known misses**, to weigh before any job passes the flag: a walk over the
  whole tree that names no directory, no glob and no `ls-files` (`copytree(ROOT)`,
  `grep -r x .`); a data file found by a glob and not by its name; a workflow
  name put together from parts, with its directory named nowhere; a command
  inside a YAML or JSON file that runs a script which reads the workflow.

**Replay of the last 30 mainline commits** (to `749e823`): 21 full before, 15
after. Of the 15, 11 change `org-ci.yml` or `self-ci.yml`, 3 more change
`Repo.mk` and 1 adds a test fixture. The 6 that moved select 181 to 184 of about 212
files; before readers were followed through scripts, data and helpers (F-740-1)
they selected 134 to 142, and none of those tests is dropped.

**Replay of real failures.** The last 300 failed self-ci pull-request runs give
130 heads whose logs name failing test modules. 23 change a workflow without
touching `org-ci.yml` or `self-ci.yml`: 9 are full, 14 are scoped. In 11 of the
14 every failing module of the repository is selected. The other 3 share the
base `d50e4fad`, where the unselected failing modules
(`test_blocking_check_classification`, `test_org_nightly_dispatch`) already
failed. The first version of this rule missed two real cases, tests that run a
reader by its path; following users by name (`workflow_users`) is the fix. This
replay was not repeated for F-740-1, which only adds readers.

**Not on.** Nothing in CI passes the flag yet. Next is a shadow record in
self-ci's two test jobs: run everything, and count a failing module the
selection left out. It turns on only after that count is zero over real pull
requests.

## Amendment 2026-12-24: on for four repositories (CI-SELECTIVE-ACTIVATION-01)

Founder direction, 2026-12-24. Evidence and limits:
`docs/campaigns/ci-selective-activation-01/QUALIFICATION.md`.

- **`test_phase: pull_request` in an entry** brings that repository's test phase back on its
  own pull requests, scoped, while the top-level `test_phase` stays `nightly`. It needs `mode:
  on`; the kill switch ends it. Cursor-Governance, l9-ci-sdk and l9-semantic-compiler-engine
  set it. Its only value is `pull_request`.
- **Rule A (Founder, 2026-12-23).** With `full_suite: nightly`, a pull request whose scope is
  unclear runs the bounded `test-fast` and leaves the whole suite to the nightly
  (`whole_suite: nightly` in the record). This supersedes the 2026-12-10 fail-safe for those
  repositories' pull requests only. A misfire counts as unclear.
- **120 s.** Those tests are stopped at `PR_TEST_BUDGET_CEILING_SECONDS`. The record is then
  `action: nightly`, and only when every pytest
  session wrote its report and none shows a failure.
- **Core's own suite is unittest**, so `self-ci.yml` scopes it with the same selector and
  `--follow-workflows` (`tools/render_test_modules.py --select`). It reads Core's `mode` and
  the kill switch. This turns on what "Not on" in the 2026-12-22 amendment left off; the
  replay there stands in for the shadow record it asked for.
- **Selector fixes.** A Make file's readers are selected beside the tests it lists, and a test
  that names a script by its path is selected when that script imports a changed module. A test
  helper's names count for the tests that import it, and a changed Python file no test reaches is
  unclear whatever else the change selects.

## Amendment 2026-12-26: a merge group may reuse its pull request's run (AGENTS.md §99)

"Receipt reuse stays off in the merge group" (2026-12-20) no longer holds. A
merge group whose pull request already passed the same tree from the same base,
unscoped, reuses that run. What a merge group runs when it does not reuse is
unchanged. Conditions: `docs/receipt-reuse.md` § Merge group.

## Amendment 2026-12-27: the selection is bounded before it runs (AGENTS.md §100)

Founder direction, 2026-12-27: "Enforce this before test execution begins. The existing
timeout remains the last safety boundary, not the normal selection mechanism."

**What was wrong.** Nothing limited the selection. Cursor-Governance #2404 selected 901 of
901 files and #2399 410 of 900; pytest was then stopped at 120 s, wherever it had got to
(runs 52042639830, 52054177564). The replay before activation counted which failures were
*selected*, not which would have *run*.

**What runs now.** For a repository under the ceiling, `--max-files 40`
(`PR_TEST_FILE_LIMIT`):

- A selection of at most 40 files is unchanged.
- A wider one, or a change the selector cannot resolve, keeps only tests one step from the
  change: a changed test, one that imports a changed module, names a changed file with its
  directory, reads a changed data file, or sits beside a changed `conftest.py`. Changed
  tests come first; then each changed file takes a turn.
- If a wide selection has no such test, the nearest ones run. If an unresolved change has
  none, the repository's own `test-fast` runs, unscoped, as before.
- The record carries `bounded: {limit, reached, deferred}` and `whole_suite: nightly`, and
  the step summary names the number left. For receipt reuse the run is narrowed, so it
  never stands in for a merge group (§99).
- An error while bounding runs `test-fast`, never the wide selection.

Merge groups, pushes, the nightly, R2's delta and Core's own suite pass no limit.

**What it costs.** Replay on 42 distinct Cursor-Governance pull-request heads whose tests failed
between 2026-12-08 and 2026-12-27, with the change to Cursor-Governance's quick set that
goes with this one:

| Outcome | Heads |
|---|---|
| Every failing file runs | 16 |
| Some failing file runs, so the pull request is still red | 15 |
| No failing file runs; the nightly finds it | 11 |

Of the 11, the unbounded selection could name the failing file in 6, missed it in 1 and was unresolved in 4.
Naming it was not running it: 120 s covered part of such a selection. The heads were replayed at the
pull request's own commit, not the merge commit, and 47 heads that `main` contains as
they are were skipped.

**Speed.** Each file is parsed once, for its text and its imports, and once for both
selections. On #2399 the decision took 8 s instead of 19 on the same machine; it is the same decision.

### Addendum 2026-12-27: tests the bound could not see

The first hosted run under the bound (Cursor-Governance#2410, run 52071958716) selected 2
of 902 files for a one-line change, then collected 144 files and 2,019 tests and hit the
120 s stop. Those files are under paths Cursor-Governance's root `conftest.py` names in
`collect_ignore` and its `Repo.mk` also lists for `test-fast`. pytest collects a path its
command names whatever `collect_ignore` says, so they ran on every scoped pull request,
and the selector counted them as excluded.

A test only `collect_ignore` excludes is now a candidate when a Make file lists the path
it is under, in a line that is nothing but test paths. An entry below the listed path
still hides its tests, and a path no Make file lists stays excluded, as before. On the
same change pytest now collects 2 files and 30 tests, and every file Cursor-Governance's
`test-fast` command collects is a candidate.

**Why 40 and not fewer.** The same 42 heads replayed at lower limits, counting
Cursor-Governance's quick set: some failing file still runs in 31 at 40, 25 at 20 and 23 at
10. On hosted runners a 40-file selection ran its tests in 30 to 60 s; the rest of the
phase was pytest starting, which the folder option above shortens.

**Half as many when nothing says what the change affects (2026-12-28).** A runner,
dependency or unreadable file "can change every test", so its nearest tests are the only
evidence and the last places went to loosely related ones. Such a change now fills half
the limit (20), or every test it changes itself when that is more, never above 40. In the replay,
the 11 unresolvable heads gave the same answer at 20 as at 40 (a failing file runs in 7), while the 31
resolved ones lost 6 at 20, so those keep 40. On Cursor-Governance#2410 (run 52246740147) one line of
`pyproject.toml` ran into the 120 s stop with 40 files; its 20 nearest finish locally
in 60 s instead of 90.

**A file at the repository's root (2026-12-29).** The direct link asked whether a test
names the file "with its directory". A root file has none, and an empty name is found in every
text, so any test containing the word `pyproject.toml` was a direct link: tests that write
one of their own in a temporary folder filled the places of those that read the
repository's. A root file is now named when a test joins it onto a path made from
`__file__` (`ROOT / "pyproject.toml"`). On Cursor-Governance#2410 the same one-line change
keeps 9 files instead of 20 (run 52472315026, stopped at 120 s). In the replay a failing
file now runs in 33 of the 42 heads instead of 31, and no head lost one: the two gained are
changes to `pyproject.toml` and `uv.lock` whose failing files had all been crowded out.
A root file no test opens that way is unresolvable as before and runs `test-fast` unscoped.

**A stop is said in plain words (2026-12-29).** All nine pull-request runs of
l9-semantic-compiler-engine from 2026-12-25 to 2026-12-29 stopped at 120 s after 76 to 975
of about 7,300 tests. Each read "PASS (… test-fast, stopped; the rest is left to the
nightly)", and the receipt said the phase "did not run (an earlier phase failed or the job
stopped)". The verdict is unchanged; the words are not:

- The verdict line, the job summary and a notice on the check say
  `tests stopped at 120 s after N passed; the rest run in the nightly`. `N` is the passed
  count of the phase's own pytest sessions (`stopped_counts`). When it cannot be read the
  line says the count is unknown; it is never estimated. Since 2026-12-31 the sentence also
  says how many selected tests did not run (`docs/test-phase-nightly.md`).
- The scope record carries `stopped` (`ceiling_seconds`, `elapsed_seconds`, `passed`). The
  receipt keeps the phase `not_run` with unknown counts, and gives the reason "the phase
  ran and was stopped at its ceiling" with that count (`tools/analyze_receipt.py`
  `stopped_reason`). No schema value, obligation, verdict or reuse rule changes.

`tests/actions/test_repository_verification_test_scope.py`, `tests/tools/test_analyze_receipt.py`
(`PhaseTests`).

## Record 2026-12-29: would a cost-aware test order finish more? (shadow, changes nothing)

**This is a record only.** No pull request, merge group or push selects, orders, runs or
judges anything differently because of it, and no decision to change the order exists.

**Why.** In l9-semantic-compiler-engine the three pull-request runs under the 40-file bound
finished 76, 150 and 167 tests in 120 s, while the bounded catalog finished 474 to 975 in the
same time. The files nearest a change can be the slow ones. Whether running the cheaper
affected files first would finish more of them is not known. This measures it.

**Where the seconds come from.** In every run that is not a pull request, a merge group or a
push, Core's pytest report plugin writes `pytest-file-seconds-<phase>.jsonl` beside its
session lines: for each test file, the summed setup, call and teardown seconds of its tests,
as pytest reports them. It names no test. The session lines, the receipt and its schema are
unchanged, and no receipt reader opens the new file. On a judged event the plugin is not
asked for it (`L9_ANALYZE_FILE_SECONDS` is unset) and writes nothing.

**What each nightly leg records.** `tools/scope_shadow.py record`, the existing step, adds
`order` to `scope-shadow.json` and writes `file-seconds.json` beside it (same artifact). For
each merge it already replays, it asks the selector for what a pull request under the ceiling
gets (`--relaxed --max-files 40`) and, with `--proximity`, each selected file's distance from
the change. Then, from that night's seconds:

| Field | Meaning |
|---|---|
| `current` | the selection in today's order: by path, as the argsfile lists it |
| `candidate` | the same files in the cost-aware order below |
| `finished_files`, `finished_tests` | what ends inside the budget; a file the stop interrupts is not counted |
| `failing_reached` | tests that failed that night in the finished files; `null` when the night does not say how every test ended |
| `left` | the files the order leaves to the nightly |
| `undetermined` | the files from the first one with no recorded seconds on: nothing is said about them |
| `unknown_duration` | selected files with no recorded seconds |

**The candidate order, exactly.** Sort the selected files by:

1. proximity tier: 0 the change touches the test file itself, 1 the test is one step from the
   change as the bound reads it (it imports, names or reads a changed file, or sits beside a
   changed `conftest.py`), 2 further;
2. inside a tier, a file with recorded seconds before one without;
3. fewest recorded seconds first;
4. the path.

Proximity stays the first key: a slow test the change touches still runs before a fast one a
step away. Which files are selected does not change, only their order.

**Budget.** 120 s, or the repository's `pr_test_budget_seconds`. No start-up time is
measured, so none is subtracted, and `startup_assumption` says so; both orders therefore
finish at least as much here as on a pull request. `--startup-seconds` subtracts a measured one.

**Not evaluated, never a number.** A night with no per-file seconds, an unreadable file, a
merge whose selection is the repository's own bounded phase, a selection without proximity,
or a merge not reached in time is recorded with `evaluated: false` and its reason.

**Limits.** The seconds are the night's, at the night's revision, in a serial sum: a suite
that runs in parallel workers, or a test whose cost the merge changed, differs. A file with a
test the night never reported has no seconds. Under pytest-xdist a pull request does not run
files in argsfile order, so `current` is not what ran there.

**Reading several nights.**

```bash
python3 -I tools/scope_shadow.py order <directory>
```

One row per repository: changes evaluated, the median tests and files finished under each
order, the failing tests each reaches, the changes where the cost-aware order reaches fewer,
and the share of files without recorded seconds. Medians and failing counts use only changes
where neither order met an untimed file.

**What switching it on would need.** None of it exists yet: at least a week of these
records; no evaluated change where the cost-aware order reaches fewer failing tests than
today's; and an operator decision. It would also need a mechanism, since the argsfile is
sorted by path today.

Tests: `tests/tools/test_scope_shadow.py` (`OrderRuleTests`, `OrderRecordTests`,
`OrderReportTests`), `tests/tools/test_pr_test_scope.py` (`BoundTests`),
`tests/actions/test_repository_verification_receipt_report.py`.

## Amendment 2027-01-01: six public repositories test on their pull requests

l9-assurance, l9-ci-debt-lsp, l9-harness, l9-node-template, l9-observability-core and l9-pr-repair
get the entry of 2026-12-29 (next section). l9-node-template was `off` since 2026-12-18, because it
declares a budget; its `test-fast` is its whole suite and takes 10 s.

All six declare `make-v2` and `test_roots: tests/**`. Whole suite: Core's nightly run 53124463136,
setup included, each green. The rest was measured on 2027-01-01 on four cores, in a local run of
Core's own runner with the entry on.

| Repository | Whole suite | `test-fast`, unscoped | Its last 12 merges |
|---|---|---|---|
| l9-assurance | 30 s | 3.7 s | 8 scoped, 4 unclear |
| l9-ci-debt-lsp | 90 s | 51 s | 10 scoped (1 to 20 files), 2 none |
| l9-harness | 16 s | 9 s | 12 scoped (3 to 15) |
| l9-node-template | 12 s | 10 s | 6 scoped, 6 unclear |
| l9-observability-core | 17 s | 1.2 s | 4 scoped, 8 unclear |
| l9-pr-repair | 18 s | 5 s | 8 scoped (1 to 20), 4 unclear |

"Unclear" runs the repository's `test-fast`. In each repository a broken test in an existing file
and a broken new test file turned the check red; five of the six broken files lie outside
`test-fast`. No changed test file was left out of a selection.

**Duplicates.** Four of them run some tests on a pull request into `main` themselves: l9-harness
(two workflows), l9-observability-core (its `test-fast` files), l9-pr-repair (`test-fast`) and
l9-assurance (`tests/cross_repo`). No workflow is removed here.

Undo: remove the five new entries and set l9-node-template back to `off`. Tests:
as in the next section.

## Amendment 2026-12-29: three more repositories test on their pull requests (AGENTS.md §104)

l9-ci-debt-resolver, l9-ci-debt-intelligence and l9-deploy carry `mode: on`,
`full_suite: nightly` and `test_phase: pull_request`. No new mechanism: this is the entry of
2026-12-24, without `relaxed`.

**Why now.** Organization ruleset 30479387 was widened on 2026-12-29. Operator, verbatim:
"i added  repo's to ruleset 30479387". Read from `rules/branches/main` of each of the three at
2:42 PM EST: it requires `org-ci.yml` from Core `main` and Core's check
(`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`).
Their own workflows run no test on a pull request into `main` (each test job's `if:` admits a
dispatch or another base only), and Core left the phase to the nightly. So a pull request there
ran setup, validate, lint and types, and no test. l9-ci-debt-resolver #141 to #143 and
l9-ci-debt-intelligence #230 and #231 merged that day with tests run by hand dispatch only.

**Evidence, per repository.** All three declare `l9.repo-execution/v2` with facade `make-v2`,
so the phase is `test-fast`, and the expense judge passes it (`BOUNDED_FAST`) with this policy,
also while the pinned action still reads the previous one. Their `test_roots` (`tests/**`) were already declared. A search of
their tests found none that starts a nested pytest or `make`, which would inherit `PYTEST_ADDOPTS`. Whole suite:
nightly 52499109446, each leg `pass` and complete.

| Repository | Whole suite (nightly) | `test-fast`, unscoped | Selector on its last 12 merges |
|---|---|---|---|
| l9-ci-debt-resolver | 846 tests, 86 files, 242.7 s | 126 s (dispatch 52584822444) | 12 scoped, 1 to 20 files |
| l9-ci-debt-intelligence | 707 tests, 83 files, 111.1 s | 3 s (dispatch 52578742796) | 7 scoped (1 to 20), 3 none, 2 unclear |
| l9-deploy | 1836 tests, 85 files, 172.8 s | not measured without coverage; 83 s with it on 2026-12-23 | 11 scoped (2 to 20), 1 unclear |

No whole suite fits 120 s with room, so the selection and the ceiling both matter. "Unclear" runs
the repository's `test-fast` (rule A).

**Not `relaxed`.** That selection is activated per repository on its own records
(`docs/pr-test-scope-docs-data.md`), and these three have none. They stay in its shadow, which
records what it would have run. In the replay it differed twice, both in l9-deploy: once it
would run no test where the strict selection runs `test-fast`.

**Known cost.** l9-ci-debt-resolver's `test-fast` takes about 126 s. An unclear change there is
stopped at 120 s and reported `tests stopped at 120 s after N passed; the rest run in the
nightly`: green, never a pass. The fix is a shorter `repo-test-fast` in that repository's
`Repo.mk`. l9-deploy's `test-fast` names every test layer and may meet the ceiling the same way.

**What a pull request there shows**, once the binding engine has advanced Core's action pin past
this change (the runner reads the policy at its own revision):

- The job summary has a line `pr-test-scope: run N of M test file(s) (...)`, or `skip the test
  phase (scope: no affected tests; ...)`, or `run the bounded catalog; the whole suite is nightly
  (...)`.
- The log has `+ make test-fast` and `phase test-fast took ... s`, and no longer
  `TEST-NIGHTLY: no test phase on pull_request`.
- The receipt's scope record has `scope_mode: on` and `action` `scoped`, `none`, `full` or
  `nightly`; a bounded selection adds `bounded` and `whole_suite: nightly`.
- A failing selected test fails Core's required check.

A merge group, a push and the nightly are unchanged. Change classes stay `off` for the three
(`.l9/pr-classes.json`): the selector does not read them, and `on` needs receipts
`tools/pr_class_promotion.py` accepts.

**Duplicate.** l9-ci-debt-intelligence's `phase-1-contracts.yml` and `phase-5-compilation.yml`
still run their suites on binding pull requests (`l9/binding/resolver-feedback/*`,
`l9/binding/ci-sdk/*`). Core now runs the affected tests there too.

Undo: remove the three entries. Tests:
`tests/actions/test_repository_verification_test_phase_nightly.py` (`ShippedPolicyTests`),
`tests/actions/test_repository_verification_test_scope.py` (`ShippedPolicyTests`).

### Repositories without pytest files (2027-01-01)

The selector (`tools/pr_test_scope.py`) knows pytest files only. For a repository without any it
answers `full` for every change. What then runs depends on `full_suite`:

- with `full_suite: nightly`, the repository's own `test-fast` under 120 s, and only the files it
  lists: a broken test in any other file stays green;
- without it, `make test`, the whole suite, without Core's ceiling.

So such a repository gets `mode: on` and `test_phase: pull_request` and **no** `full_suite`, and only
when its whole suite is short, since nothing stops it. It needs its `test_runner` declared in
`.l9/pr-classes.json`, so that its counts reach the receipt, and a nightly that runs green.

| Repository | Whole suite | `test-fast` |
|---|---|---|
| SEO-Bot | 206 files, 3,500 tests, 38 s | 103 files, 1,942 tests, 20 s |

Measured 2027-01-01 on four cores, in a local run of Core's own runner with the entry on: unchanged
it is green with 3,500 counted, and a broken new test outside `test-fast` turns it red. Its live
tests (`tests/live/**`) stay out, as `test_exclusions` declares.

## Amendment 2026-12-31: a deselected file the command names is not imported (CORE-DESELECT)

pytest applies `--ignore` to what it finds in a folder, never to a file its command names.
A `test-fast` that names its files therefore imported every one of them, and `--deselect`
then dropped their tests. l9-semantic-compiler-engine names 159 files: a scoped run spent
about 20 s there before its first test.

**What changes.** The report plugin (`pytest_report/l9_analyze_report.py`), which already runs
in every phase, takes those files out of pytest's arguments before collection. An argument
goes only when all of this holds:

- pytest is version 9 or later, and says so;
- `PYTEST_ADDOPTS` names Core's argsfile, and pytest took its `--deselect`;
- the argument's file exists, and its node id is exactly a deselected path;
- it is the phase's own pytest or one of its xdist workers, not one a test starts.

`file.py::test` counts as naming `file.py`. A folder is never taken out: `--ignore` already
works there. When no argument would be left, all of them stay.

**Why pytest 9.** Before it, what stands between two arguments matters: `FILE` directly
followed by `FILE::test` collects that one test only. With the deselected file between them
gone, 8.2.2, 8.3.5 and 8.4.2 lost selected tests, and a run with a failing one exited 0. On
those versions the plugin leaves the arguments alone: nothing is saved and nothing is lost.

**What does not change.** The selection, the tests that run and their order. Without a scope,
the nightly included, the plugin leaves the arguments alone.

**What a pull request no longer reports.** Both now show in the nightly whole suite only, as
they already did for a file found through a folder:

- an import error in a deselected file, which failed the scoped run;
- a named test that does not exist in a deselected file.

**The change itself can cause that import error.** The scope can leave out a test file the
change breaks: one beyond the limit of 40 files, or one whose dependency the change removes
from `pyproject.toml`. Only the nightly reports it then, after the merge.

**A selected test can now fail that passed before.** With pytest's default import mode,
importing a file puts its folder on `sys.path`. A selected test that relied on a deselected
file doing that fails visibly, as it does when run alone. Give the test its own import path.

An import error in a selected file fails the run as before.

**Measured**, `main`'s plugin against this one on the same selection. The collected ids were
identical in every row.

| Selection | Before | After |
|---|---|---|
| l9-semantic-compiler-engine `4828e6a` (194 tests), collection | 19.8 s | 2.2 s |
| `8805bf1` (1,124 tests), collection | 19.6 s | 6.5 s |
| `c3bf715` (986 tests), collection | 19.5 s | 4.3 s |
| `4828e6a`, whole call | 97.6 s | 81.0 s |
| Cursor-Governance run 53018118403 (666 tests), collection | 10.4 s | 8.8 s |
| Cursor-Governance run 53015921756 (1,226 tests), collection | 12.4 s | 9.6 s |
| Cursor-Governance run 53018118403, whole call with 4 workers | 36.6 s | 36.7 s |

Method: one local machine with 4 cores; collection is the faster of two runs, a whole call is
one run. Cursor-Governance names 26 files, and its whole call shows no gain.

Undo: remove `_drop_deselected_files` from the plugin. Tests:
`tests/actions/test_report_plugin_deselected_files.py`.

## Amendment 2027-01-01: quick tests for three more repositories (CORE-QUICK, AGENTS.md §116)

The operator approved targeted tests under 60 seconds on pull requests for exactly three
repositories: Cognitive.Engine.Graphs, l9-state and l9-command-center. Every other repository
keeps the rule of 2026-12-21. This adds to the mechanism above; there is no second one.

**All three are prepared and off.** Their entries carry `full_suite: nightly`,
`test_phase: pull_request` and `test_ceiling_seconds: 60`, with `mode: off`
(Cognitive.Engine.Graphs also `test_file_limit: 20`). Each is switched
on by its own later change of one line, `mode: on`. Until then nothing changes for them or
for anyone else: `ShippedEntriesTests` compares what every listed repository reads from the
policy before and after, event by event.

**When it arrives.** The runner reads the policy, the exclusions and this code at the revision
`org-ci.yml` pins. A repository gets any of it only with the next move of that pin. A switch
works the same way: merged is not yet on.

### A repository's own limit: `test_ceiling_seconds`

A whole number from 1 to 120. It replaces Core's 120 s for the pull-request tests of that
repository only, and every message and record names the real limit. An invalid value is
refused by the judge (`pr_expense_guard.scope_mode`) and by Core's own tests. Should one reach
a run all the same, 120 holds and the summary says why: no test is removed and no run gets
longer.

### A repository's own file limit: `test_file_limit`

A whole number from 1 to 40, for that repository in place of the 40 of 2026-12-27, with the same
rule for an invalid value. Cognitive.Engine.Graphs has 20: its owner measured over 130 s for a
change that selects 40 files, and 30 s with 20, always-run files included. A change nothing can
resolve still gets half the limit. The record's `bounded` names the limit and how many affected
files were left to the nightly.

### Tests that always run: `.l9/pr-always-run.json`

```json
{"schema": "l9.pr-always-run/v1", "tests": ["tests/unit/test_example.py"]}
```

One to fifteen test files (ten until later on 2027-01-01; the number was a choice, nothing
depends on it), each by its full repository path. No folder, glob or `::`. The file is
the repository's own, because this one is public and a path may not be.

- **They run first**, before the selected tests, so that a stop cuts the others, and on top of
  the file limit: one the change also reaches takes no selected file's place. They run when only documentation or data changes, too. Where the change is unclear
  and the repository's own `test-fast` runs, they run before it in a call of their own, inside
  the same limit: added to a bare `pytest` they would replace everything it collects.
- **Read from the base commit.** A pull request cannot drop its own guard: what it changes in
  the list counts after its merge, and has to be valid before it.
- **A file it names that is gone fails the check.** Removing a guard takes two pull requests:
  the first takes it off the list, the second deletes the file.
- **A broken list fails every pull request**, except one that brings a valid list.
- **A failure stays a failure.** A scoped run that looks like a misfired scope is normally run
  again unscoped. Not when it holds these tests, since the unscoped run may not.
- **A stop that cut one of them is red** and names the test: an unfinished guard is not a passed
  one. A stop that cut only selected tests is left to the nightly as before. Keep the list far
  below the limit.
- **A green run without one of them is red** and names the file. One pytest session must have
  selected at least one test of each listed file and reported every one it selected there. So the
  check fails when the repository's own options deselect the file (`-m unit` and no such mark),
  when the pull request deselects or empties it, or when no session report says what ran. A
  skipped test counts as reported. List only files whose tests your `test-fast` really runs.

Any repository that tests on its pull requests may have such a file. None had one on
2027-01-01.

### Excluded folders are not selected

`test_exclusions` in `.l9/pr-classes.json` says which tests a repository's suite leaves out on
purpose. So far only the receipt read it. Now, in a repository that tests on its pull requests:

- A test file in a declared **folder** (`…/**`) is never selected and takes no place under the
  file limit. An always-run file there is refused.
- A path that names **one file** leaves the file selectable: only some of its tests do not run.
- In the receipt, a scoped run no longer owes a test that only a declared exclusion explains.
  The reason names it and no count holds it. Any other selected test that did not run still
  fails the job, and so does any missing test of an always-run file: no exclusion excuses one.

A full run is judged as before.

Tests: `tests/actions/test_pr_always_run.py`, `tests/actions/test_pr_always_run_green.py`,
`tests/tools/test_receipt_completeness.py`
(`DeclaredExclusionTests`).

## Amendment 2027-01-01: the changed test files first (TEST-GAP-1, AGENTS.md §118)

**What was wrong.** A pull request stopped at its limit is left to the nightly and its check is
green. Nothing said whether the tests the pull request itself changes were among those that ran. In
Cursor-Governance#2556 and #2550 none of them had: the one changed test file ran 0 of its tests, and
the check was green.

**Now**, in every repository that tests on its pull requests (`test_phase: pull_request`, `mode: on`):

- **Order.** The selector (`--changed-first`) puts the test files the change touches right after the
  always-run ones and before every test the change only reaches. Nothing else about the selection
  changes, and the limit stays. Core's report plugin then puts those tests first after collection
  (`L9_ANALYZE_TESTS_FIRST`), because the argument order does not decide: since 9.0 pytest drops a
  file argument that a later folder argument covers, and a command such as Cursor-Governance's
  names folders. So until now the always-run files were not first there either.
- **A cut one is red.** When the stop leaves a test of a changed file without a result, or no session
  says which tests the file holds, the check fails and names the file. It did not finish, so it is
  not passed, and the nightly's answer would come after the merge.
  A test that several pytest calls of the command select has to end in one of them. A cut in the
  teardown of a test or its module counts as not finished.
- **What to do is said.** From the seconds its finished tests took, what its unfinished ones had
  already run and the speed of the whole run: `this file alone needs about N s; its owner splits it`
  when that is over the limit, otherwise `it needs about N s and did not get them before the limit`.
  The number is never below what one unfinished test had run; where that decides, it reads `at least
  N s`. One test that ran half the limit or longer is named as the cause, since a split does not help.
  Where nothing was measured it says so.
- **A stop that cut only other tests** is left to the nightly, as before.
- **A green run** that left a selected test of a changed file unreported is red too. So is one whose
  pytest ended without saying what it ran, for example after `os._exit(0)` in a test.
- **Named, not red:** a changed file that ran no test in a green run (a helper, or the repository's own
  options deselect it), one that holds no test at all in a stopped run, and the changed files that did
  not fit the file limit or lie in an excluded folder. The summary and a notice name them.

The repositories on 2027-01-01: Cursor-Governance, l9-ci-debt-intelligence, l9-ci-debt-resolver,
l9-ci-sdk, l9-deploy and l9-semantic-compiler-engine; each other one from the day its entry is on.

**Then the repository's own fast tests.** Behind the changed files come the tests that the
repository's own `test-fast` names, and last the ones only the selection adds. Where a change
reaches slow files outside `test-fast`, they no longer use up the limit first. The plugin reads the
names from the arguments of pytest's own command, so this needs no setting. A command that names
whole folders orders as before within them. Replay of l9-conformance's last merges on 2027-01-01,
tests finished in 120 s: 34 became 573 and 572, 105 became 492, 163 and 180 became 357 and 356.

**Limits.** Under pytest-xdist the order is a start order, since workers run side by side. xdist
starts its larger groups first; from 3.8 on, that is off for a run with always-run or changed tests. A
run without any keeps it, so there the repository's own tests are not sure to come first. What the command
runs before the selection (Cursor-Governance's quick set) still comes before them. A
change whose selection could not be made at all runs the repository's own `test-fast`, and then no
changed file is known or named.

**Switched on by the pin.** The verification action reads its own revision, so a repository has this
when the binding engine advances its action pin.

Readers: `tools/pr_test_scope.py` `with_changed_first`; `run.py` `_unproven_changed_tests`,
`_time_needed`; `l9_analyze_report.py` `pytest_collection_modifyitems`. The scope record holds `changed_tests`, `changed_tests_left` and
`changed_tests_unfinished`. Tests: `tests/actions/test_pr_changed_tests_first.py`.

### A changed vitest or node:test file that did not run is named (2027-01-01)

The selector knows pytest files only, so where a repository runs vitest or node:test
(`test_runner` in `.l9/pr-classes.json`), its own command decides what runs, and a changed test file
outside that command stayed green without a word. Now, on a pull request whose tests run
(`mode: on`, `test_phase: pull_request`):

- **What changed:** the added, edited or renamed files named `*.test.*` or `*.spec.*`, in every
  folder. A deleted one does not count.
- **What ran:** the session lines Core's own reporter writes. A file that no session proves did not
  run. Without a report nothing is proven, which is the case for vitest until the repository's config
  names the reporter.
- **Said, still green:** a notice and a line in the summary name the files. This is the default.
- **Red:** with `"unrun_changed_tests": "red"` in the repository's entry, the check fails and names
  them. Any other value than `named` or `red` is refused, by the runner and the judge.
- **A change Core cannot read** (a file name that is not UTF-8, a git that fails) is said in a notice,
  and is red only with the switch.
- **A declared exclusion** (a folder in `test_exclusions`) is named on its own and never red.

Replay of the last 30 merges of each, on 2027-01-01: how many would be red with the switch.

| Repository | Merges that change a test file | The command is `test-fast` | The command is the whole suite |
|---|---|---|---|
| Website-Bot | 25 | 22 | 7 |
| SEO-Bot | 15 | 15 | 0 (9 name a file under `tests/live/**`) |
| LLM-Router | 5 | 4 | 2 |

The reasons: with `test-fast`, its fixed file list. With the whole suite, files outside what it runs:
in Website-Bot `tests/cross-repo`, `tests/quality`, `tests/e2e-replay`, `tests/unit/recursive` and
`packages/`, in LLM-Router `packages/`. So `red` fits a repository that runs its whole suite. With
`test-fast` alone it would stop almost every change to a test.

No shipped entry has the switch. Readers: `run.py` `_plan_script_tests`, `_unrun_script_tests`. The
scope record holds `changed_script_tests`, `changed_script_tests_excluded` and
`changed_script_tests_unrun`. Undo: remove the switch from an entry, or the two functions. Tests:
`tests/actions/test_pr_unrun_script_tests.py`.

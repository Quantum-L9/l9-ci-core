# DEEP-GUARD — run the integration tests a pull request changes (Enrichment.Inference.Engine)

**State: BUILT.** The CTO approved placement A on 2026-12-02. The Core part is built in this PR; the EIE part is in Enrichment.Inference.Engine branch `ci-core-analyze-01/deep-guard`, with its own gates before/after table in `docs/ci/CI-DEDUP-EIE.md`. Master ruling
DEEP-GUARD = A (2026-12-02 09:24Z): build (c′) and design (d). Do not build (c″),
the whole integration suite on any engine or test change.

## 0. What is true today (EIE `main` `22fe0b81`)

- **Pull requests run `make test-fast` inside Core's `analyze`.** That is
  `tests/unit`, `tests/contracts`, `tests/ci` and three named files
  (`Repo.mk` `repo-test-fast`). It runs no integration test.
- **EIE's own `ci.yml` job `pg-integration` runs on every pull request.** It
  runs `tests/integration/*_pg.py` against a `postgres:16-alpine` service, as
  a literal glob, so Core's expense judge (PEG) calls it `BOUNDED`.
- **Every other `tests/integration` file runs only in the deep plan.** That is
  `ci.yml` job `integration`, which runs only on `schedule` /
  `workflow_dispatch` with deep admission, never on `pull_request` or `push`.
  It needs:
  - Redis (`redis:7-alpine`);
  - Neo4j Enterprise (`neo4j:5.18-enterprise@sha256:745cfda6…`);
  - Postgres;
  - the pinned peers: Cognitive.Engine.Graphs at `tests/contracts/ceg_revision.py`
    `CEG_REVISION`, and Constellation.Gate at `GATE_SUBJECT_SHA`, each with its own
    hash-locked venv.
- **So a pull request that breaks a non-`_pg` integration test passes PR CI.**
  Today that covers 13 of the 24 `tests/integration/test_*.py` files (11 are `_pg`);
  two of the 13 are the seam modules, which stay deep-only (section 1).
- **The deep plan is itself red.** Its last 8 dispatched runs failed at "Run
  the full catalog once" (job ids 139756050634 … 143456754397). Only one of
  them reached "Run Integration Tests" (job 143296436154: 136 s). Deep-only
  coverage is therefore weaker than its schedule suggests.
- **Requiredness.** EIE's default branch has no required status check of its
  own. Only the org rule requires Core's `analyze` and the whole `org-ci.yml`
  run (CI-CLASS spec section 6). A job in EIE's `ci.yml` blocks nothing
  unless the owner makes it required (section 4).

## 1. The selection rule (c′)

Input: the pull request's merge commit, first parent to second
(`git diff --name-only HEAD^1 HEAD^2`), the same diff Core's judge receives.

1. **An integration test file** is a regular file matching
   `tests/integration/test_*.py`.
2. **Selected:**
   - every added or modified integration test file that exists at head;
   - minus the `*_pg.py` files, which `pg-integration` already runs on every
     pull request (no double run);
   - minus the two seam modules, `test_l5_guard_seam.py` and
     `test_two_writer_companion_resync_seam.py`. The deep job runs each in its
     own configuration passes (`L9_SEAM_*`). One plain pass turns the other
     configuration's skips into failures, so v1 leaves them deep-only.
3. **Renames.** `--name-only` lists only the new path of a rename, which is
   selected; the old path has nothing to run.
4. **Deletions.** A deleted integration test file selects nothing by itself.
   It is listed in the summary as "deleted, not run".
5. **Fail closed to the full integration set** (all of `tests/integration`,
   every non-`_pg` file) when the diff touches any of:
   - `tests/integration/conftest.py`, `tests/integration/__init__.py`, or any
     other non-`test_*.py` file under `tests/integration/` (shared fixtures
     and helpers);
   - `tests/conftest.py` (it provides `skip_or_fail_unavailable`);
   - `pyproject.toml`, `uv.lock`, or `tools/deps/` (how the suite is
     collected or installed; the whole of `pyproject.toml`, because a glob
     cannot see one table);
   - `tests/contracts/ceg_revision.py` (the pinned CEG peer);
   - the job's own workflow file, and the selector `tools/changed_integration.py`.

   It also fails closed when the diff cannot be listed. The jobs run only on
   `pull_request`.
6. **Nothing selected means nothing runs.** `changed-integration` is skipped
   (`CI Gate` expects it skipped), and no service starts. It never selects the full set because of an
   empty selection.
7. **Exact and declared.** The job summary lists every selected file, every
   deleted one, the fail-closed reason if any, and the literal line
   "deep suite not run: this is a changed-file selection, not full coverage".

The same rule, run in Core's judge, is how the judge declares the selection
(section 3).

## 2. Services and how they start

A selected run starts the deep job's services and peers, as the deep job does,
so a selected test cannot skip for lack of a dependency:

- Redis, Neo4j Enterprise and Postgres as job services, with the deep job's
  health checks;
- the CEG and Gate peers checked out at their pins and built into their own
  venvs;
- `EIE_REQUIRE_INTEGRATION=1`, so a missing service fails the test instead
  of skipping it (`tests/conftest.py` `skip_or_fail_unavailable`).

**Not started when nothing is selected.** A selection job runs first. The
integration job runs only when it selected something. The service containers
start at job initialisation, so the gate must be the job's own `if:`. That is
allowed in EIE's own workflow: the CI-CLASS ban on job-level `if:` covers
required org-ci jobs only.

## 3. Placement

| Option | What runs where | Verdict |
|---|---|---|
| **A. EIE consumer workflow, declared to Core's judge (recommended)** | EIE's `ci.yml` gains `changed-select` (no services) and `changed-integration` (services and peers; job `if:` on the selection). The test step is one literal command, `python -m pytest tests/integration …`. Its literal root keeps PEG `BOUNDED`. A `pytest_collection_modifyitems` hook in `tests/integration/conftest.py` deselects everything `L9_CHANGED_INTEGRATION` did not name (a no-op without it). | The services and pins live in EIE, so it is buildable in EIE alone. One Core change is needed, below |
| B. A Core judge hook running the tests | Core's `analyze` would have to start Neo4j Enterprise, Redis, Postgres and two pinned peers for every consumer | Rejected: Core would own EIE's service matrix and peer pins (AGENTS.md §1, a repository describes itself) |

**The Core change under A: PEG must declare, never pretend (built).** As it
stands, PEG would judge the EIE step `BOUNDED tests/integration`, which reads
as the whole directory. A pytest step now declares its selection in its own
env:

| Env | Meaning |
|---|---|
| `L9_PR_SELECTION: changed-files` | the only accepted value; any other is `UNKNOWN_SCRIPT` |
| `L9_PR_SELECTION_EXCLUDE: "<glob> ..."` | never selected (EIE: `tests/integration/*_pg.py` and the two seam modules) |
| `L9_PR_SELECTION_FULL_ON: "<glob> ..."` | a change here selects every test file under the directory (EIE: the fail-closed list of section 1.5) |

On a declaring step, PEG enforces the shape and reports the selection:

- **Shape.** The step must run pytest on exactly one literal directory below
  the full roots. A file, two paths, a full root, a `$` selection, or no
  pytest at all is `UNKNOWN_SCRIPT`.
- **Globs.** They must be literal and relative. An `_EXCLUDE` or `_FULL_ON`
  without `L9_PR_SELECTION` is `UNKNOWN_SCRIPT`.
- **What PEG computes.** From the diff evidence it already receives
  (`changed_files`), with the same rule as section 1
  (`tools/pr_expense_guard.py` `changed_selection`):
  - a changed non-test file under the directory, or a `_FULL_ON` match, means
    the full set;
  - otherwise, the changed `test_*.py` files that exist at head, minus
    `_EXCLUDE`;
  - deleted ones are listed separately.
- **What PEG writes.** One line in the job summary (`GITHUB_STEP_SUMMARY`) and
  in the log: `- Pull-request test selection (declared, <workflow:job:step>):
  <changed|full> under <dir>: <n> file(s): <exact files>[; full set because
  <reason>][; deleted, not run: …]; deep suite not run: this is a changed-file
  selection, not full coverage`.
- **What does not change.** The verdict stays `BOUNDED` and the status set
  (`_PASSING`) is unchanged. A workflow without the env is judged exactly as
  before, and nothing is written to the summary.
- **Live on merge.** PEG is fetched at `github.workflow_sha`, so the change is
  live on merge for every consumer. No step carries the env today.
  `org-ci.yml` is not changed.
- **One source for both sides.** EIE's `changed-select` job (job env) and its
  pytest step (step env) carry the same values, and EIE's tests hold them
  equal. The selection job carries them at job level because PEG reads a
  declaring step as a pytest step, and that step runs no pytest. EIE
  computes the selection with the same rule.

**Requiredness is the owner's.** The EIE job blocks a merge only if EIE's
ruleset requires its check. That is a GitHub settings change, which is
owner-reserved. Until then, the job is visible and fails red, but it is
advisory. The Core declaration makes the selection visible inside `analyze`,
which is required.

## 4. Cost on the last 20 EIE pull requests (#473-#495, read 2026-12-02)

| Measure | Value |
|---|---|
| PRs touching `tests/integration/` at all | 5 of 20 (#473, #474, #485, #486, #488) |
| PRs that would select at least one file | **1 of 20** (#488: `test_converge_api.py`). #473 and #474 (`test_l5_guard_seam.py`) and #485 (`test_two_writer_companion_resync_seam.py`) changed only seam modules, which v1 excludes; without that exclusion it would be 4 of 20 |
| PRs where only `_pg` files changed (already run by `pg-integration`) | 1 (#486) |
| PRs that would fail closed to the full set | 0 of 20 (no conftest, pyproject test config, pin or workflow change among them) |
| Selection job, every PR | ~10-15 s (a checkout and a `git diff`; no services), projected |
| Integration job, selecting PRs only | setup ~70-90 s (service init 29-50 s, peer venvs 12-20 s, EIE venv 4-7 s, checkouts ~3 s; measured on 8 deep runs) plus the selected files. The full set took 136 s across 24 files in the one deep run that reached it, so one or two selected files take ~10-30 s. About 1.5-2 min of runner time, in parallel with the existing jobs |
| Full set when failing closed | setup plus ~136 s, about 3.5-4 min |

Every figure except the measured step times is a projection (NOT RUN) until
the build's first pull requests measure it. The median pull request selects
nothing and pays only the selection job.

## 5. (d) The merge_group full deep run (designed, not built)

No merge queue is live on EIE (CI-CLASS spec section 5), and EIE's
`required_linear_history` (ruleset 18487091) rules out a MERGE-method queue.
When a queue exists:

- **Trigger:** `merge_group` only, never `pull_request`. The group's head is
  what merges, so the deep suite runs once per group, not once per PR.
- **Body:** the deep job's plan as it stands (`make test-deep`'s three
  stages: the catalog, `tests/integration` under `EIE_REQUIRE_INTEGRATION=1`,
  then the converge e2e rail), with the same services and peers.
- **Admission:** `deep-admit` keeps its Core-scheduler ledger for schedule and
  dispatch. A `merge_group` run is admitted without a slot, because it gates a
  merge.
- **Failure:** a red deep run fails the group. GitHub then removes the failing
  PR and re-tests the rest (standard queue behaviour).
- **Prerequisite:** the deep plan must first go green on `main`. It is red
  today (section 0), and a queue gated on a red deep run merges nothing.
- **Requiredness:** the group's check must be required in EIE's ruleset (the
  owner's decision).

## 6. Residual

**(c′) would NOT have caught the CEG ValueError regression at 1f849d23,
because that came from an engine change with no change to an integration
test file.** Cognitive.Engine.Graphs `1f849d23` is the cited revision. A pull
request that changes only engine code selects nothing under (c′), so the
integration tests that exercise that engine do not run on it.

Only the following would catch it:
- (c″), the whole suite on engine changes, which the ruling excludes;
- the deep plan (section 5's (d), or the scheduled run) once it is green.

Further residual:
- the two seam modules (section 1) stay deep-only; adding their
  per-configuration passes to the pull-request job is a follow-up;
- tests outside `tests/integration` that need services, such as
  `tests/e2e`'s converge rail, stay deep-only;
- a test whose fixture changed in a non-`tests/integration` helper selects
  nothing, unless the helper is on the fail-closed list.

## 7. Build plan (after the CTO's go)

1. **EIE PR** (CI-DEDUP-WRITER A): `ci.yml` jobs `changed-select` and
   `changed-integration`; a `tests/integration/conftest.py` collection hook
   (a no-op without `L9_CHANGED_INTEGRATION`); `tools/changed_integration.py`
   (the selection rule); and tests of the rule.
2. **Core PR**: `tools/pr_expense_guard.py` declares the selection (section 3);
   `DeclaredSelectionTests` in `tests/workflows/test_pr_expense_guard.py`; and
   this spec. It is
   live on merge. It must merge before the EIE PR, or EIE's `analyze` judges
   the new step without the declaration. Both PRs go through AUDIT-FLOW.

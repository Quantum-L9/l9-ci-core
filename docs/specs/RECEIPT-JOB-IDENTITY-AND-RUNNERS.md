# RECEIPT-JOB-IDENTITY-AND-RUNNERS: which job wrote a receipt, several test runners, locked installs (2026-12-29)

Mandate items A2 and A3, `Quantum-L9/l9-wip` `strategic-plan/CI_Intelligence_Audits_2026-12-29/MANDATE.md`
at `413e261dff37e2abc633c3854c54bda443695b5e`. Contract: [`docs/analyze-receipt.md`](../analyze-receipt.md).

| Slice | Subject | Status |
|---|---|---|
| 1 | The job that wrote a receipt | implemented |
| 2 | One repository, several test runners (A2, #770) | investigated; not implemented, needs changes outside this lane |
| 3 | Locked installs and the rpds-py incident (A3) | diagnosis confirmed; the fix belongs in the consumers' `repo-setup` |

## Slice 1: job identity

### Gap

`l9.core-analyze-receipt/v4` names `job` (`GITHUB_JOB`, the same key in every matrix leg) and
`matrix_id`. Neither is the id GitHub's REST API gives the job, and no REST job record carries
either. A reader holding a run's failed jobs could therefore bind a receipt only when the run
had one failed job and one receipt (`l9-ci-debt-resolver`
`docs/specs/RES-RECEIPT-CLASSIFY.md`).

### What is written

`analyze_receipt.py write` puts one more file in the receipt artifact,
`l9-core-analyze-receipt-job.json`:

| Field | Value |
|---|---|
| `schema` | `l9.core-analyze-receipt-job/v1` |
| `run_repository` | `GITHUB_REPOSITORY`: the repository the run belongs to. A nightly or canary leg's receipt names the repository it tested instead |
| `run_id`, `run_attempt` | The run, equal to the receipt's |
| `check_run_id` | `job.check_run_id`: the job's id in `GET /repos/{owner}/{repo}/actions/jobs/{job_id}` |
| `receipt_sha256` | The receipt this document names the job of |

- **Source.** The three writers' `Write the Analyze receipt` step passes
  `RECEIPT_CHECK_RUN_ID: ${{ job.check_run_id }}`: `org-ci.yml` (pull request, merge group and
  push), each `nightly-full-suite.yml` leg, and the promotion canary's head legs, which are
  rendered from `org-ci.yml`. It needs no permission and no request. GitHub documents the
  property for github.com (contexts reference, `job` context), and the pinned actionlint knows it.
- **It is the REST job id.** The jobs of nightly run `52499109446` list a `check_run_url` that
  ends in the job's own `id` (4 of its jobs read, 2026-12-29).
- **Absent, never guessed.** A missing or malformed value writes no file, and the step's summary
  says so. A receipt without one is as valid as before, and nothing here fails a job.
- **Checked.** `analyze_receipt.py validate FILE` also checks the document beside `FILE` when
  there is one: its shape, its digest and its run.
- **Privacy.** A run id and a job id, which whoever can download the artifact can already list.

### Why a document beside the receipt, not a receipt field

The receipt contract is closed: the schema says `additionalProperties: false`, and a deployed
reader this repository does not control enforces it. A new key inside v4, or a new receipt
version, would make it refuse every new receipt:

| Reader | How it reads a receipt | A new key in v4 | A new version | The document beside it |
|---|---|---|---|---|
| `l9-ci-sdk` `l9_ci/integration/tests_observation.py` (called by `tools/nightly_shadow.py`) | its own copy of the v4 schema, closed | **refused** (shown on a recorded receipt: "Additional properties are not allowed") | **refused** | unchanged |
| `tools/receipt_reuse.py`, `tools/l9_release/suite_receipt.py`, `enforce` | `validate()` at the running Core revision, exact keys | needs an optional key | must accept both versions | unchanged: files are read by name |
| `tools/nightly_shadow.py` | `schema` equals v4 | read | refused | unchanged |
| `tools/remediation_items.py`, `tools/leg_evidence.py`, `tools/scope_shadow_mismatch.py` | named files | read | read | unchanged |
| `Quantum-L9/.github` `check_admission_closure.py` | required keys, `schema` v4 (or v3 by Core revision) | read | refused | unchanged |
| `l9-ci-debt-resolver` | named fields, `schema` equals v4 | read | refused | read by the paired change |

The reuse key (`l9-core-reuse-key.json`, AGENTS.md §76) set the precedent: beside the receipt,
its own schema, receipt unchanged. So `l9.core-analyze-receipt/v4` keeps its version and its
bytes, old and new receipts read alike everywhere, and a later change to the identity moves its
own version only.

### Reader rule

A reader binds a receipt to the job `check_run_id` names when `run_repository`, `run_id` and
`run_attempt` are the run it is reading and `receipt_sha256` is the receipt's. A document that
fails any of these binds nothing. A receipt with no document names no job.

### Not claimed

- That a hosted run has written the document: the value is taken from GitHub's documentation and
  the REST listing, and first proven by the first run after this change merges.
- Anything for a job that ends before its receipt step, or whose upload fails.

Tests: `tests/tools/test_analyze_receipt.py` `JobIdentityTests`,
`tests/workflows/test_analyze_receipt_workflow.py`, `tests/workflows/test_nightly_full_suite.py`.

## Slice 2: one repository, several test runners

Status: investigated 2026-12-29, nothing changed. The complete fix needs files this lane does
not own (below). Issue #770.

### How the counts get there

`run-repository-verification` gives each phase one report file and attaches a reporter per
runner. pytest and `python -m unittest` are attached in every repository; node:test (through
`NODE_OPTIONS`) and vitest (through `L9_ANALYZE_VITEST_REPORTER`) only where Core's
`.l9/pr-classes.json` declares that `test_runner`. Every reporter appends the same session line
to the same file, and `analyze_receipt.py` sums the lines. So the counts already hold several
runners. Two things hold only one:

- the declaration: `test_runner` is one value, so a Python repository's node:test run gets no
  reporter;
- the expected set: `_derive_for_root` derives it with that one runner's rules.

### Why l9-ci-debt-lsp's receipt lacks its TypeScript suite

At `5dcf68563c1360566d849091eb97091888870b8a`:

1. **Core never runs it.** `Repo.mk` `repo-test` runs pytest only. `vscode/package.json` `test`
   (`tsc -p ./ && node --test dist/telemetry.test.js`) runs in that repository's
   `phase-1-boundary.yml`, on dispatch or a pull request into another base. No receipt can hold
   a suite that no phase runs.
2. **Core would not see it.** The repository declares `test_roots: ["tests/**"]` and no runner,
   which means pytest.
3. **Core would not miss it.** Nothing declares that the suite exists, so its absence is not a
   shortfall.

### Measured

Receipts built by this revision's `analyze_receipt.py` for a repository declared as
l9-ci-debt-lsp is, one Python test and one node:test session line:

| Sessions of the test phase | Counts | `completeness.complete` | `tests_passed` | Verdict |
|---|---|---|---|---|
| both pass | 2 sessions, 2 passed | true | satisfied | `pass` |
| the node:test run fails | 1 passed, 1 failed | true | unsatisfied | `fail` |
| no node:test session | 1 session, 1 passed | **true** | satisfied | **`pass`** |

The third row is the defect Core can fix: the missing suite is not noticed.

The real suite, compiled in a scratch copy and run once with Core's reporter attached (Node
22.24), writes 5 tests, 5 passed. Its ids name `dist/telemetry.test.js`, a build product no
revision contains. With `--enable-source-maps` they name `src/telemetry.test.ts`, the committed
file, because the repository's `tsconfig.json` writes source maps.

### The smallest shared fix

Several declared suites per repository, with the reporters and session lines that exist. The
receipt keeps its schema: `declared_roots`, `uncovered_roots` and `missing` already say what is
absent.

| Change | File | In this lane |
|---|---|---|
| Admit an optional list of further suites, each a runner and its roots, for example `"test_suites": [{"runner": "node-test", "roots": ["vscode/src/*.test.ts"]}]` | `tools/pr_class.py` (refuses unknown keys today) and its tests | no |
| Declare it for l9-ci-debt-lsp, then l9-graphiti-memory | `.l9/pr-classes.json` | no |
| Attach the reporter of every declared runner, with `--enable-source-maps` for a compiled suite | `run-repository-verification/run.py` | yes |
| Derive the expected set per suite, compare it with the sessions of that runner, and take the union, as `_measure` does per rootdir | `tools/analyze_receipt.py` | yes |
| Activate: advance the action pin (AGENTS.md §16) | pins | no |
| Run the suite in `make test`, once, after pytest, and install its Node dependencies in `make setup` | l9-ci-debt-lsp `Repo.mk` | no |

The two in-lane rows alone would read a key that `pr_class.py` refuses, so they are not written
here. Selective execution is unaffected: a pull request runs no test phase, and `test-fast`
does not change. The last row is needed for qualification, so "qualified without changing that
repository" cannot be met while no Core phase runs the suite.

### Not checked

- Whether l9-graphiti-memory's compiled tests (`node --test dist/tests/*.test.js`) carry source
  maps.
- Whether `--enable-source-maps` changes any other Node process of a consumer's phase beyond
  its stack traces.

## Slice 3: locked installs

Status: diagnosis **confirmed** 2026-12-29, nothing changed. The install step is each
consumer's own `Repo.mk` `repo-setup`; no Core file installs these projects.

### Evidence

rpds-py 2026.12.2 (2026-12-24) writes its stub in Python 3.12 syntax. mypy checks these three
packages as Python 3.11 and stops on it. In nightly run `51768979678` (2026-12-25) `make check`
failed that way in l9-ci-debt-resolver (job `160041637931`), l9-ci-debt-intelligence
(`160041637879`) and l9-ci-debt-lsp (`160041637980`).

| Repository, commit before its fix | `repo-setup` | rpds-py in `uv.lock` | Fix |
|---|---|---|---|
| l9-ci-debt-resolver `cacccb64` | `pip install -e ".[dev]"` | 2026.6.3 | #137, a mypy override for rpds |
| l9-ci-debt-intelligence `d9a8a374` | the same | 2026.6.3 | #220, the same |
| l9-ci-debt-lsp `6cc19740` | the same | 2026.6.3 | #151, the same |

All three committed a lock with an earlier rpds-py, and none installed from it. Reproduced
2026-12-29 on two of those trees, with Python 3.12 and mypy 2.3.0 in both environments:

| Tree | `uv sync --locked --extra dev` | `pip install -e ".[dev]"` |
|---|---|---|
| l9-ci-debt-resolver `cacccb64` | rpds-py 2026.6.3, mypy passes 107 files | rpds-py 2026.12.2, mypy fails on the stub |
| l9-ci-debt-lsp `6cc19740` | rpds-py 2026.6.3, mypy passes 89 files | rpds-py 2026.12.2, mypy fails on the stub |

l9-ci-debt-intelligence was not reproduced; its log and its lock say the same. The run's other
failed suites (.github, Cursor-Governance, Gate_SDK) show no such stub error.

### Where the fix belongs

- `repo-setup` in the three repositories: install from `uv.lock`. l9-repo-template already does
  (`uv sync --locked --extra dev` when uv is present), and l9-conformance, l9-deploy and
  l9-command-center install uv first when it is absent. No uv is set up before a consumer's
  `make setup` in Core's jobs, so the fallback has to install uv, not fall back to pip.
- l9-assurance, l9-harness and l9-state commit a `uv.lock` and install without it as well.
- The three rpds overrides can be dropped only when the lock is known to hold a stub mypy can
  read. A lock does not remove the incompatibility: it moves it from an unrelated nightly to the
  pull request that updates the lock.
- Cost: an unlocked nightly is also what notices a broken upstream release early. With locked
  installs, only lock updates do.

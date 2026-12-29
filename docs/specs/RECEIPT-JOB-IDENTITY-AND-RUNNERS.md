# RECEIPT-JOB-IDENTITY-AND-RUNNERS: which job wrote a receipt, several test runners, locked installs (2026-12-29)

Mandate items A2 and A3, `Quantum-L9/l9-wip` `strategic-plan/CI_Intelligence_Audits_2026-12-29/MANDATE.md`
at `413e261dff37e2abc633c3854c54bda443695b5e`. Contract: [`docs/analyze-receipt.md`](../analyze-receipt.md).

| Slice | Subject | Status |
|---|---|---|
| 1 | The job that wrote a receipt | implemented |
| 2 | One repository, several test runners (A2, #770) | not started |
| 3 | Locked installs and the rpds-py incident (A3) | not started |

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

Scope: a repository with a Python and a TypeScript suite gets one receipt in which both are
represented, without running a test twice and without a consumer-specific parser. Issue #770.
Status: not started.

## Slice 3: locked installs

Scope: confirm or refute that an unlocked install caused the rpds-py incident, before any change.
Status: not started.

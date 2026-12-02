# Lane SHADOW-MISMATCH-COUNTER

Campaign: ci-core-analyze-01. Assigned by the CTO on 2026-12-02 and approved
by the master. This lane gates the actual CI-CLASS saving: CI-CLASS spec
section 8.2 lets a repository leave `shadow` only after at least 48 hours and
at least 10 docs-classed pull-request runs with zero lean-versus-full
mismatches. Until this lane, nothing counted them (Shadow opt-in 1, #412).
This spec is committed in the same PR (SPEC-IN-PR).

## Choice: a small scheduled Core workflow plus a tool

The counter is `tools/shadow_mismatch.py`, run by
`.github/workflows/shadow-mismatch.yml` on a schedule (every 6 hours, at :41)
and on dispatch. I did not extend the promotion canary's differential model,
for three reasons:

- **The canary runs at the wrong time and asks the wrong question.** It runs
  on a Core pull request, against consumers' main heads, with every leg forced
  to class `code`. The comparison needs the consumers' own docs-classed
  pull-request runs, which happen whenever those pull requests happen.
- **The evidence already exists.** In shadow every job runs in full and its
  class step logs what `on` would have done (#412). The counter only has to
  read those runs back, not run anything twice.
- **It does not touch `org-ci.yml`.** Nothing reaches a consumer's pull
  request, and the counter is live on merge only for itself.

## Back-read: feasible

Feasibility was checked on 2026-12-02 before this was built.

- **Runs.** `GET /repos/<r>/actions/runs?event=<e>&status=completed&created=>=<since>`
  lists Core's org-ci runs in each consumer under the path
  `.github/workflows/org-ci.yml`, for `pull_request` and `merge_group`.
- **Jobs.** `GET …/actions/runs/<id>/jobs` gives each job's conclusion.
- **Logs.** `GET …/actions/jobs/<id>/logs` redirects to the raw log, which
  carries the class step's lines:
  - `CI-CLASS <job>: class=… reason=… mode=… lean=… codeql=…`
  - and, in shadow, `CI-CLASS <job>: shadow: would be lean=… codeql=…; ran full`.

  These lines were checked against Cursor-Governance run 46858121610.
- **Job summaries cannot be read.** GitHub has no REST endpoint for a step
  summary's content. The counter therefore reads logs only. Every class fact
  the summary shows is also printed to the log.
- **Retention.** The setting was not readable from the building session (the
  proxy blocks it). Observed: a 2026-10-19 Cursor-Governance log is still
  readable, and runs before 2026-09-15 have no jobs left. Shadow runs exist
  only from #412's merge, so the back-read window is days.
- **The 48 h clock** therefore starts at the first shadow run (#412's merge),
  not at this counter's merge. `BACK_READ_SINCE` is `2026-12-02T00:00:00Z`,
  before #412.
- **A read run is never re-read.** Its record is kept in the issue's snapshot,
  keyed by run id, so it survives log expiry. Each scan re-reads only from one
  day before the previous scan onward.

## What counts as a mismatch

The counter takes every completed org-ci run of every repository Core has in
`shadow`, from `.l9/pr-classes.json`, the one declared source. A kill switch
means none. Each run gets one verdict.

| Verdict | Counted | When |
|---|---|---|
| `mismatch` | yes | A docs-classed shadow run whose full run **failed** (any job's conclusion is `failure`), or whose full run produced a **finding the lean run would not have produced**. |
| `unknown` | yes | A docs-classed (or unclassifiable) shadow run whose evidence is missing or unreadable: a job log, a class line, the would-be verdict, the verification result or the CodeQL verdict. Also when the jobs disagree on the class, or a job concluded anything but `success`, `skipped` or `failure` (`timed_out`, `startup_failure`, …): such a run did not complete its full body. Never folded into `clean`. |
| `clean` | yes | A docs-classed shadow run with none of the above. |
| `not_docs` | no, listed | A shadow run of another class. |
| `superseded` | no, listed | A cancelled run, replaced by a newer event on the same pull request (CI-CONCURRENCY, #409). |
| `not_shadow` | no, not listed | Every class line says `off` or `on`. |

The comparison sources, per job:

| Source | What lean or short skips | Read from | Mismatch | Unknown |
|---|---|---|---|---|
| Every job's conclusion | — | jobs API | any job `failure` | — |
| `analyze`: repository verification | `Run repository verification contract`, which lean skips | analyze log line `repository verification: <RESULT>` | `<RESULT>` is not `PASS`, **and** analyze's would-be lean is `true` | no such line, or no would-be line |
| `codeql`: CodeQL analysis and verdict | scope, install, analyze and verdict steps, which short skips | codeql log line `- CodeQL (…): pass: N new result(s)` or `findings: N …` | `N > 0` new results (warnings included) or `findings`, **and** codeql's would-be mode is `short` | no such line, or no would-be line |
| The other seven jobs (gitleaks, pip-audit, npm-audit, no-bytecode, sha-pins, actionlint, Biome) | nothing: they run in full in every mode | jobs API | job `failure` | log unreadable |

The analyze and CodeQL findings follow the would-be verdict. A finding counts
as a mismatch only where `on` would have skipped the step that produced it. A
docs change to an analysed-language file is one example: CodeQL's would-be
mode is `full`, so its results would appear under `on` too and are not a
mismatch. A missing would-be line makes the run unknown. Before the jobs are
read, they are matched by the job id their own class line names
(`CI-CLASS analyze: …`), never by a display name.

The seven jobs that are never lean still count:
- A failure in any of them is counted as a mismatch, as the master's
  definition says.
- An unreadable log from one of them makes the whole run `unknown`.

## Where it is published

The count is published in two places.

1. **One rolling issue in l9-ci-core, "CI-CLASS shadow mismatch count".** It
   holds:
   - per repository: docs-classed runs, clean, mismatches, unknowns, the
     window in hours (first and last docs run), not-docs runs, superseded
     runs, and whether the exit criterion is met;
   - the list of runs: run id (linked), repository, PR, head, class, verdict
     and reasons;
   - the snapshot that keeps the records.
2. **The workflow's job summary**, with the same per-repository counts.

Why an issue rather than an artifact:
- It outlives artifact retention.
- Anyone in the organisation can read it without downloading anything.
- It is one place across all repositories and all scans.
- It follows the nightly sink's rolling-issue pattern.

The issue is opened and edited by the nightly App
(`<app-slug>[bot]`).

## Exit criterion as read

A repository meets the criterion when **all** of these hold:
- at least 10 **distinct** clean docs-classed pull requests. The criterion
  counts pull requests, not runs: a pull request's re-runs and its
  merge-group run count once, keyed by PR number, or by head when GitHub
  lists no PR. Mismatches and unknowns from merge-group runs still count
  against the criterion;
- at least 48 h between its first and last docs-classed run;
- mismatches = 0;
- unknowns = 0.

An unknown therefore blocks exactly as a mismatch does until it is explained.
**The counter changes no class and no mode.** No repository moves to `on`
without the master's ruling on this evidence.

## Access (owner setting)

The workflow mints two tokens of the nightly App. Each is used only where it is
needed, and neither carries any other permission (master's merge condition,
auditor note a).

| Token | Permission | Repositories | Used for | Variable |
|---|---|---|---|---|
| read | `actions: read` only | the shadow repositories only | listing and reading runs, jobs and logs | `L9_SHADOW_READ_TOKEN` |
| write | `issues: write` only | `Quantum-L9/l9-ci-core` alone | finding, opening and editing the count issue | `L9_SHADOW_WRITE_TOKEN` |

The tool enforces the split as well:
- the read transport accepts only a `GET` whose path is
  `/repos/<owner>/<repo>/actions/…`. The check is by path segment, not
  substring, so `/repos/…/issues?q=/actions/` or `/orgs/…/actions/…` is
  refused;
- the write transport is bound to `/repos/Quantum-L9/l9-ci-core/issues`;
- logs are read with the read token.

With no shadow repository (a kill switch, or none opted in), no read token is
minted, because an empty repository list would mint one for the whole
installation. Nothing is then read, and the issue still records the empty
count.

If the App's installation lacks `actions: read`, a shadow repository, or
`issues: write` on l9-ci-core, minting fails and the run is red: never a
silent zero. A missing read token while a shadow repository is configured is
also an error. Granting `actions: read` to the App is an owner setting, and
nothing here widens it. It is **UNKNOWN** whether the App already holds it.
The first scheduled run answers that.

## Transient failures (SHADOW-COUNTER-RETRY)

The first scheduled run, 46885940656, failed: job 143477005015 reported
"cannot list the jobs of Quantum-L9/Cursor-Governance run 46868392134
(HTTP 502)". Both tokens had minted. One transient GitHub gateway error was
enough to fail the whole count.

A GET is now retried, through `retrying()` for the API and
`http_log_reader()` for logs, under these rules:

| Answer | Retried? |
|---|---|
| 502, 503, 504 | yes |
| connection failure (reset, refused, timed out; `nightly_apply` status 0) | yes |
| 401, 403, 404, 422 and every other 4xx | **no**, it fails at once |
| any write (`POST`, `PATCH`) | **no** |

- **Attempts:** 3 in all. The tool sleeps 2 s after the first failure and 4 s
  after the second. `RETRY_BACKOFF` is `(2, 4, 8)`: under a 3-attempt budget
  the 8 s step is never reached. It would apply only if `RETRY_ATTEMPTS` were
  raised to 4.
- **After the last attempt** the last answer is returned unchanged. The caller
  then fails the run red, naming the run and the status, for example "cannot
  list the jobs of <repo> run <id> (HTTP 502)". Nothing is published, a run is
  never skipped, and a count is never zero by omission.
- **A log that stays unreadable** after its retries is `None`, which makes the
  run `unknown`, never `clean`.

## Tests

`tests/tools/test_shadow_mismatch.py`. The run, jobs and other log lines are
recorded from Cursor-Governance run 46858121610
(`tests/fixtures/shadow_mismatch/`). The shadow lines are produced by the real
`tools/pr_class.py`, so a change in what the class step prints breaks the
tests.

| Requirement | Test |
|---|---|
| a mismatch from a failed full job | `test_a_failed_full_job_is_a_mismatch` |
| a mismatch from an extra finding | `test_an_extra_codeql_finding_is_a_mismatch`, `test_a_verification_finding_is_a_mismatch` |
| an unknown from an unreadable log | `test_an_unreadable_log_is_unknown_never_clean`, `test_a_missing_verdict_line_is_unknown` |
| a clean docs run | `test_a_clean_docs_run` |
| a non-docs run not counted | `test_a_non_docs_run_is_listed_and_not_counted` (also superseded and off) |
| back-read over recorded fixtures | `test_back_read_over_recorded_runs`: the recorded off run is read and dropped; a shadow run is recorded, published and never re-read on the next scan |

Review findings on #413 (Codex) are covered by `ReviewFindingTests`:
- a job that did not finish is unknown;
- CodeQL results count as a mismatch only where CodeQL would be short;
- a missing would-be verdict is unknown;
- the exit count is distinct pull requests.

The token split is covered by `TokenScopeTests`:
- the read path uses only the read token, and the issue write only the write
  token;
- the write token is `issues: write` on exactly `l9-ci-core`;
- the read token is `actions: read` only and carries no write permission;
- the read token is not minted for an empty scope;
- a missing read token is red, never a silent zero.

The retry is covered by `RetryTests` and `ActionsGuardTests`:
- a 502 then a 200 succeeds;
- three 502s fail red, naming the run and the status;
- a 403 (and 401, 404, 422) fails at once without a retry;
- 0, 503 and 504 are retried, and a write is never retried;
- a run whose jobs cannot be read fails the count, with nothing published;
- log reads retry a 502 and a reset, both before and after the redirect;
- the `/actions/` guard judges path segments.

There are also tests for:
- the exit criterion: 10 clean runs over 48 h; one unknown or one mismatch;
  too few runs; too short a window;
- the one configuration source and the kill switch;
- a malformed snapshot, which fails closed;
- #412's would-be line format.

## Blast radius and rollback

- **Blast radius:** the scheduled workflow itself only. It reads; its only
  write is the count issue in l9-ci-core. `org-ci.yml` is not touched, so no
  consumer pull request changes.
- **Rollback:** revert this PR, or disable the workflow.

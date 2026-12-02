# Lane CODEQL-BASE-REUSE — reuse a verified base CodeQL result

Campaign: ci-core-analyze-01. Assigned by the CTO on 2026-12-02 (CTO ANSWER
CODEQL-BASE-REUSE: option (a); master ruling BASE-REUSE-SOURCE = A, 11:22Z).
This file is the spec, committed in the same PR as the change (SPEC-IN-PR).

## Permission change

The `codeql` job of org-ci.yml gains `actions: read`, and nothing else. It is
read-only: L9-CI-CORE-005 ("Central CI must not move write-scoped SaaS, CodeQL
or vendor publication credentials into untrusted read-only pull-request
execution") holds. The L9-CI-CORE-005 checker (`tools/ci_runtime_invariants.py`)
allows exactly this scope on exactly this job.

## Problem

`.github/workflows/org-ci.yml`'s `codeql` job ("Analyze with CodeQL
(security-extended)") builds and analyses a database for the evaluated revision
**and** for the event's base on every run, then judges only results the base
does not have. The base half is recomputed on every push of a pull request even
when the base sha has not moved.

Measured on Cursor-Governance PR #1347 (job 143188115639): the CodeQL job took
545 s; its base half (`CodeQL base actions|python|javascript: analyzed`,
03:20:47 → 03:25:10) took about 263 s. Cursor-Governance averages 7.5 pushes per
PR. In a sample of 8 recent Cursor-Governance org-ci pull-request runs, 6 had a
base an earlier run had already analysed, and all 4 consecutive pushes of the
same PR kept their base (small sample; the live watch measures the real rate).

## Threat model

The `analyze` job of the same org-ci run executes pull-request code (`make
setup/validate/check/test-fast`). That code can reach that job's Actions runtime
token, so it can upload artifacts and write caches for the run's ref; and a pull
request can add workflows of its own, which run on `pull_request`. A reused base
result that marks a new finding as known would let a pull request (or a planted
result shared by every PR on the same base) pass CodeQL with a new high finding.
So the reuse source must carry provenance the CodeQL job itself can verify
against facts a pull request cannot control.

### Sources considered

| Source | Verdict | Why |
|---|---|---|
| Actions cache, PR scope | rejected | GitHub docs (dependency caching, "Restrictions for accessing a cache"): "When a cache is created by a workflow run triggered on a pull request, the cache is created for the merge ref (`refs/pull/.../merge`)". Any job of that PR's runs (the `analyze` job's PR code) or a workflow the PR adds can write keys there; "Multiple workflow runs in a repository can share caches" and no per-workflow or per-job key isolation is documented. A key proves nothing about who wrote it. |
| Actions cache, default-branch scope | rejected | Consumer repositories run no Core org-ci on push to the default branch (Cursor-Governance: no push-event "Organization CI (Core)" run exists), so there is nothing to read; and the consumer's own push workflows (e.g. Cursor-Governance `codeql.yml`, `l9-lint-test.yml`) can write default-branch keys. |
| Code scanning analyses (`/code-scanning/analyses`) | rejected | Needs `security-events: read`; uploads are attributed by client-supplied category/analysis key, and consumer workflows upload SARIF on push (Cursor-Governance `codeql.yml`), so an analysis's producer cannot be told apart. |
| Earlier run of the same required workflow: artifact + digest in its CodeQL job's own log | **chosen** | Every link below is a fact the pull request cannot set. |

### Provenance chain (all must hold, per language)

1. **Same required workflow, same repository, a source event.** The artifact's
   run has the same `workflow_id` as this run (GitHub assigns it to Core's
   required workflow; it is not in the consumer's own workflow list, and a
   workflow a pull request adds gets a different id), its `head_repository` is
   this repository (no fork run is a source), and its event is in
   `SOURCE_EVENTS` (`pull_request`, `merge_group`, `workflow_dispatch`; one
   marked constant in `tools/codeql_base_reuse.py`).
2. **The CodeQL job and its base half succeeded.** That run has exactly one
   job named `CodeQL`, of that run, with conclusion `success`, and its step
   "Analyze with CodeQL (security-extended)" concluded `success`. A run whose
   base was itself reused publishes nothing for that language (staging skips
   reused languages), so every published result chains to an analysed run with
   the same key.
3. **The job's own log binds the result.** The log of that job, fetched by its
   job id (never a scan of the run's logs: the `analyze` job runs author code
   and can print anything), contains, at the start of a runner log line, exactly one line
   `L9-CODEQL-BASE v1 key=<key> sha256=<digest> run=<run id> head=<head sha>`
   for the key, where run id and head sha equal the candidate run's own.
   Binding the run id and head sha closes a log-forgery path: the CodeQL job's
   log also carries text derived from repository content (CodeQL stderr naming
   files, the CI-CLASS classifier's path list), and git paths may contain
   newlines. Repository content cannot name its own run id (assigned after the
   commit exists) or its own commit sha (a commit cannot contain its own hash).
   Two digests for one key is doubt, and the language is analysed.
4. **The bytes match.** The artifact (`l9-codeql-base-<base sha>`) member
   `<key>.sarif` hashes to the logged sha256 and parses as a one-run SARIF.

The CodeQL job executes no consumer code (`build-mode=none` on a worktree of the
base), so the SARIF it logs is Core's own output.

### Key

`key = sha256(canonical JSON {schema, base, bundle_version, bundle_sha256,
language, suite, workflow_blob, tool_blob})`, where the bundle version and checksum are
read from the `codeql_install` step and `workflow_blob` is the git blob sha of
org-ci.yml itself, both at the workflow's own revision (`github.workflow_sha`),
so any change to the required workflow is a new key; and the suite is
`codeql/<language>-queries:codeql-suites/<language>-security-extended.qls`. Any
part different gives a different key, so nothing is found and the base is
analysed. Before fetching, the installed CodeQL's version must equal the pinned
bundle version.

### Tool interface

`tools/codeql_base_reuse.py` takes every input from the step's environment
(`L9_CODEQL_BASE`, `L9_CODEQL_LANGUAGES`, `L9_CODEQL_VERSION`, `L9_CODEQL_SKIP`),
never from argv, and reads and writes only fixed names under `RUNNER_TEMP`; a
language must be one of the seven the scope step can name. The installed CodeQL
version comes from `codeql version` in the step's shell. org-ci.yml's blob sha
is `git hash-object --stdin` of the exact bytes fetched (one constant command,
the file on stdin), so the tool computes no SHA-1 itself. The reuse step hands
the analyse step a `codeql-base-reused` record file, so the analyse step names
no other step (the nightly sink copies it alone). A candidate whose archive
member fails its CRC is rejected alone; older candidates are still examined.

### Fail closed

Any miss, mismatch, expired artifact, non-zip, missing member, corrupt SARIF,
API 403 / 5xx / timeout, redirect off HTTPS, or a response over 64 MiB rejects
that candidate (at most 5, newest first). Nothing verified means the base is
analysed in full, exactly as before this lane. The reuse step never fails the
job. The token is sent to the GitHub API only; signed download redirects are
followed without it.

### Why a pull_request run's base half is not author-controlled

1. **Base-sha worktree.** The base half analyses `git worktree add --detach
   <base sha>`: the base commit, never the pull request's tree.
2. **build-mode none.** CodeQL extracts sources without building; no
   repository code is executed in the CodeQL job.
3. **Core's pinned suite and bundle.** The checksum-pinned bundle and
   `codeql/<language>-queries:codeql-suites/<language>-security-extended.qls`;
   no consumer CodeQL configuration is read.
4. **Author code only in `analyze`.** Pull-request code runs only in the
   `analyze` job, which cannot write the CodeQL job's log; the digest is read
   from the CodeQL job's log by its job id.
5. **Digest bound to the full key, bytes verified.** The line binds the key
   (base, bundle, suite, language, workflow blob) plus run id and head sha to
   the SARIF's sha256, and the artifact's bytes must hash to it.

### Kill switch

`L9_CODEQL_BASE_REUSE: "on"` in the reuse step's env. Any other value reuses
nothing anywhere and every run reports `base: analysed` (tested).

### Summary line

Every run's job summary states, per language, `CodeQL <language> base: reused
from run <id>` or `CodeQL <language> base: analysed` (or `CodeQL base: none for
this event`); a CI-CLASS `codeql: short` run, which skips the analysis, writes
`CodeQL base: not run (class short)` from its own report-only step.

### Residual risks

- **Upload failure.** The upload step (`actions/upload-artifact`, pinned
  v4.6.2) cannot be `continue-on-error` (Core forbids it). It uses
  `overwrite: true`, so a job re-run or a same-name artifact another job planted
  does not fail it; a transient artifact-service failure can still fail the
  CodeQL job, as artifact uploads already can in other required jobs.
- **Planted overwrite.** PR code may overwrite the artifact after the CodeQL job
  uploads it. The bytes then fail the logged digest and the next push analyses
  the base: a lost saving, never a false pass.
- **Required-workflow identity (link 1 is the sole defence here).** A workflow
  that shared the required workflow's `workflow_id` could define its own job
  named `CodeQL` that prints a matching line and uploads matching bytes, so
  links 2 to 4 would not stop it. Link 1 alone separates them. The separation
  was verified live (#416 audit, 2026-12-02): Cursor-Governance's required
  org-ci runs carry `workflow_id` 346276019, for which
  `GET /repos/Quantum-L9/Cursor-Governance/actions/workflows/346276019` returns
  404 (it is not a consumer workflow record, so a consumer-added file cannot
  carry it); in Core, required runs carry 346942669 while the in-repo
  `org-ci.yml` workflow is 339562269.
- **Zip members.** A member is refused before reading when its stated size is
  over 64 MiB or a stored member's sizes disagree, and after reading when the
  bytes read differ from the stated size. Any read error (bad CRC, corrupt
  deflate stream, encrypted member, truncation) rejects that candidate only.
- **Tool changes.** The key binds the tool's own blob sha (it imports only the
  standard library), so a fix to staging or verification invalidates every
  result an older version published.

## Change

- `org-ci.yml`, job `codeql` (and the generated `promotion-canary.yml` and
  `nightly-sink.yml`, re-rendered by their tools):
  - `permissions` gains `actions: read` (the only change outside the
    base-analysis steps; read-only, so L9-CI-CORE-005 holds).
  - **Reuse a verified base CodeQL result** (`codeql_base_reuse`), after the
    install: fetches `tools/codeql_base_reuse.py` and `org-ci.yml` from Core at
    `github.workflow_sha` and writes verified `base-<language>.sarif` files.
  - **Analyze with CodeQL** skips the base analysis for a reused language (and
    the base worktree when every language is reused).
  - **Stage / Upload / Record** (`codeql_base_stage`, `codeql_base_upload`, then
    a record step): stages the analysed base under its key, uploads it, and only
    after a successful upload prints the provenance lines.
  - Untouched: the judge step (`codeql_verdict`, owned by JUDGE-FINGERPRINT) and
    the CI-CLASS class steps from #410. The new steps gate on
    `steps.codeql_install.outcome`, never on `pr_class`.
- `tools/ci_runtime_invariants.py`: the L9-CI-CORE-005 checker allows exactly
  `actions: read` on job `codeql` and nothing else; its witnesses now also prove
  `actions: read` on any other job, and `actions: write` on `codeql`, are
  reported.
- `tests/tools/test_advance_core_action_pins.py`: the canary SDK-revision
  mirror moved from line 3646 to 3750 with the re-render (the same update #410
  made).

## Tests

`tests/workflows/test_org_ci_codeql_job.py`:

| Case | Expected |
|---|---|
| all key parts equal, every link verifies | reuse, exact bytes |
| base / language / bundle version / bundle checksum / workflow blob differ | different key, analyse |
| stale bundle key (result keyed under an older bundle) | analyse |
| tampered artifact (results removed) | analyse |
| fork source run (`head_repository` differs or absent) | analyse |
| source event outside `SOURCE_EVENTS` (push, schedule, pull_request_target) | analyse |
| digest line printed by the `analyze` job | never read; analyse |
| same-named artifact from a PR-added workflow (other `workflow_id`) | analyse |
| base-analysis step skipped or failed in the source run | analyse |
| kill switch not `on` | analyse, `reused=` |
| different `workflow_id` | analyse |
| CodeQL job missing, failed, or two of them | analyse |
| planted artifact, no logged digest | analyse |
| digest mismatch | analyse |
| line for another run or head, not at line start, or with trailing text | analyse |
| two digests for one key | analyse |
| corrupt SARIF, missing member, not a zip, expired, own run only | analyse |
| API 403 on any call | analyse (the command still exits 0, `reused=`) |
| real HTTP 403 / 502 / non-HTTPS redirect | `ReuseError`; token sent to the API only |
| recorded fixture (`tests/fixtures/codeql-base-reuse/base-python.sarif`, a real CodeQL 2.27.4 python security-extended result) | judge input byte-identical, and the judge's exit, annotations and summary identical, reused vs analysed |

## Expected saving

On a reuse hit: the base half, about 263 s per push on Cursor-Governance
(48 % of the 545 s CodeQL job), less about 10 s to fetch and verify. A miss
costs the same fetch-and-verify overhead plus the upload (seconds). The first
push on a new base always analyses it.

## Live on merge, watch and rollback

Org-ci is the organization's required check, so this is live for every consumer
on merge.

- **Watch (1 hour after merge):** on consumer pull-request runs, the CodeQL job
  log shows `CodeQL base reuse: <languages>` or `none (<reason>)`; verdicts on
  re-pushes must match the analysed path; any CodeQL job failure in the upload
  step is a rollback trigger.
- **Rollback:** revert the merge commit. Nothing else holds state: artifacts
  expire in 7 days and are never read without verification.

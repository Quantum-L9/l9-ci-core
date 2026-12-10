# CCVC L0 — CI check inventory and duplicate census

Campaign CCVC, lane L0-INVENTORY. This lane measures only: it changes no
workflow. Data: [`L0-INVENTORY.json`](L0-INVENTORY.json), schema
`l9.ccvc.l0-inventory/v1`.

Operator intent, verbatim:

- "The problem appears to be less about having too many tests and more about
  having multiple overlapping mechanisms deciding what to test, when to test
  it, and how to enforce the result."
- "Fewer executions with equal or stronger evidence, not merely fewer tests."
- "Some repeated executions provide legitimately different guarantees."
- `make pr` is excluded entirely.

`{required_check}` stands for the organization required check, named only in
`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name` (org-ci job
`analyze`).

## Revisions and sources

| Repository | Revision |
|---|---|
| Quantum-L9/l9-ci-core | `72bb0c4f58af3b3f3e28418da3b639db8e45881c` |
| Quantum-L9/l9-ci-sdk | `5c17d038eec57bd4ff3e69795c7a0893480d60e6` |
| Quantum-L9/Cursor-Governance (CG) | `86db90c8f0a7f74c2ba47d41b660d7d435e04638` |
| Quantum-L9/Cognitive.Engine.Graphs (CEG) | `c01fd5573ac584024d5e62437c9bcf6d69fe7eea` |
| Quantum-L9/Enrichment.Inference.Engine (EIE) | `54654027f9da525fa36ea79208b9e1ba9d48135a` |
| Quantum-L9/Constellation.Gate (Gate) | `1b599afb19e82d973463f85f999cd690e258bc79` |

**Static inventory.** Every workflow job and every enumerable matrix leg in
these six repositories, 426 records in `checks[]`. Each record gives repo,
event, revision, tool, version, configuration and assertion, and cites a
file:line for every version and config value. A value that cannot be
determined statically is marked `UNKNOWN` with the reason.

**Run data.** GitHub Actions REST, created 2026-11-26..2026-12-09. Complete
run lists: Core 4,284 runs, CG 18,517, Gate 959. Job timings cover every
schedule, dispatch and Gate run. For high-volume events they come from a
whole-SHA random sample (seed 42):

| Repo and event | Sampled |
|---|---|
| Core pull_request | 84 of 327 SHAs |
| CG pull_request | 72 of 1,488 SHAs |
| CG merge_group | 80 of 317 SHAs |
| push (Core and CG) | 300 most recent runs |

The exact sampling is recorded per repo in
`measurements.<repo>.sampling`.

**Gap: run data for SDK, CEG and EIE is UNKNOWN.** This session cannot read
their Actions REST API without a push attach. They are inventoried from their
workflow files only.

**Provenance.** Read-only helper agents gathered the static records and the
run data. The lane owner re-read every finding and every census group below
against the source files, REST job records and job logs. The verified items
are listed in `provenance.verified_by_lane_owner`.

## How checks are wired

- **org-ci is not called by consumers.** No consumer calls `org-ci.yml` with
  `uses:`. It runs as an organization-required workflow (ruleset 21895545)
  bound to `org-ci.yml@refs/heads/main`
  (`.l9/org-runtime-interface.yaml:188-198`), on pull_request and
  merge_group. Each consumer therefore runs whatever Core main is at that
  moment.
- **org-ci jobs.** It has nine: gitleaks, pip-audit, npm-audit, no-bytecode,
  sha-pins, CodeQL, actionlint, Biome, and "{required_check}".
- **"{required_check}" runs the consumer's own phases.** It runs
  `make setup validate check test-fast` (or `test` under make-v1) through
  repository verification. So Ruff, mypy and pytest inside org-ci are the
  consumer's own tools, at its own versions. Gate is a case in point: it runs
  ruff 0.15.22 (`constellation-gate/requirements-dev.lock:38`), not Core's
  0.16.1.
- **Required checks.** "{required_check}" is required for every governed
  repository (`.l9/org-runtime-contract.yaml:27-29`). Core's own required set
  is listed in `docs/release/rulesets/core-main-protection.json:42-66`; its
  live application is UNKNOWN (applying it is an org-admin action).

## Semantic duplicate census

A group is a **duplicate** only if it runs the same tool, at the same version,
with equivalent configuration and scope, on the same revision. A group marked
**keep** gives a different guarantee. Per-group detail, with check ids, is in
`duplicate_census[]`.

| Group | Verdict | What runs twice or more | Why grouped / why kept apart |
|---|---|---|---|
| D1 | duplicate | CG Ruff: native `l9-lint-test.yml:99-102` and org-ci Analyze → `Repo.mk:168` → `ops/make/quality.mk:79-81` | Same ruff 0.16.1 (`uv.lock:2039`), config, `.` scope and PR head. The native job also has steps org-ci lacks (manifest guard, conflict-marker scan, advisory mypy). |
| D2 | duplicate | Core PRs run ruff+mypy three times (Lint and Type Check, Repository contract, Analyze) and the 80-module `repo-test` twice | Same version, config and head SHA. Unit tests (90 modules) is disjoint from repo-test and is kept. |
| D3 | duplicate | CG full suite twice nightly: Core `nightly-full-suite` leg (10:13 UTC) and CG `l9-lint-test` schedule (06:37 UTC) | Both test main nightly. Main can move in the 3.5 h between them, and suite-selection equivalence is UNKNOWN. |
| D4 | duplicate (static) | CEG full suite twice nightly: Core leg (10:13) and CEG `nightly.yml` `make test` (09:41) | Same target. No run data. |
| D5 | duplicate (static) | EIE `ci.yml` test and org-ci Analyze both run `make test-fast` on the PR head | Same target and event. No run data. |
| D6 | partial (static) | CEG `ci.yml` precommit (ruff, mypy, pytest-unit, gitleaks) and security (gitleaks) against org-ci gitleaks/Analyze | Same tools on the same PR. Versions are sourced differently (pre-commit vs Core floating tag `v2`). |
| D7 | keep (superset) | Gate Baseline Ratchet Required Tests (full suite) and org-ci Analyze `test-fast` | Different guarantee: full suite vs bounded selection. The selection is the redundant part on PRs where both run. |
| D8 | duplicate + weaker copy | SDK pinned blocking ruff (`ci.yml`), advisory ruff with an unpinned fallback (`l9-self-ci.yml:330`), and Analyze `make check` | Three ruff runs; one is unpinned and advisory. |
| D9 | duplicate (subset) | CG `validate-org-policy` (`tests/org_policy`) inside org-ci `test-fast` | Subset of an already-required run. |
| K1 | keep | CG CodeQL: org-ci gate (PR, 2.27.5, security-extended, changed lines), native push (2.27.6, default suite, alert upload), nightly (2.27.6, security-extended) | Different events, suites and outputs. Native PR CodeQL ended at `b45fe775b` (#1358, 2026-12-02T10:01Z). |
| K2 | decision needed | GitHub CodeQL default setup on Core and Gate, alongside org-ci CodeQL | Default setup keeps code-scanning alerts current per push; org-ci gates changed lines and uploads nothing. Core is also covered daily by nightly-sink SARIF; Gate is not. |
| K3 | keep | CG merge_group re-runs org-ci on the queue tip | Different revision from the PR head. |
| K4 | keep | promotion-canary head/base legs; nightly-sink whole-tree scans | Test Core pin changes, or the whole tree, rather than a PR diff. |

## Before-state measurements (2026-11-26..2026-12-09)

Wall-clock and job-minute figures are minutes per run, median/p90. "Est.
job-min" is the event total, scaled from the sample where sampled. Per-SHA
job-min sums every workflow run for one head SHA.

| Repo | Event | Runs | SHAs | Wall | Job-min | Est. job-min | Per-SHA job-min |
|---|---|---|---|---|---|---|---|
| Core | pull_request | 2,754 | 327 | 0.5/3.9 | 0.45/6.5 | ~14,000 | 13.9/102.9 |
| Core | push | 1,007 | 424 | 0.3/2.4 | 0.28/4.7 | ~1,321 | – |
| Core | schedule | 120 | 24 | 0.8/25.7 | 0.72/30.3 | 1,247 | – |
| Core | dynamic (CodeQL default setup) | 397 | 385 | 1.4/1.6 | 2.07/2.35 | 807 | – |
| CG | pull_request | 14,207 | 1,488 | 0.35/4.6 | 0.38/5.5 | ~29,300 | 21.1/27.7 |
| CG | merge_group | 1,585 | 317 | 0.27/9.3 | 0.33/13.8 | ~5,290 | 16.4/22.5 |
| CG | push | 2,367 | 335 | 1.2/4.0 | 0.51/2.9 | ~4,170 | – |
| CG | schedule | 102 | 43 | 0.3/11.4 | 0.24/11.5 | 302 | – |
| Gate | pull_request | 477 | 119 | 0.8/2.6 | 1.05/4.1 | 822 | 6.1/9.0 |
| Gate | dynamic (CodeQL default setup) | 348 | 173 | 1.3/1.5 | 1.57/2.2 | 563 | – |

Workflow_dispatch and other events are omitted from this table; they total
under 400 job-min across all three repositories and are in the JSON.

- **Measured total: about 58,300 job-minutes in 14 days** (Core 17,531;
  CG 39,201; Gate 1,585).
- **No repeated runs on an unchanged SHA.** org-ci re-ran on an unchanged SHA
  8 times in Core, once in CG and never in Gate.
- **Cost follows revision volume.** CG tested 1,488 PR head SHAs and 317
  merge-queue SHAs at a median ~21 and ~16 job-min each. org-ci is the largest
  single workflow on CG PRs: 1,335 runs, median 13.3 job-min, of which
  "{required_check}" is about 7 min and CodeQL about 4.
- **Retained coverage:**
  - Core: `self-ci.yml` uploads `coverage-unit-tests` and
    `coverage-repository-contract` on pull_request and push (SonarCloud
    consumes them).
  - CG: coverage only from `sonarcloud.yml` on workflow_dispatch (13 runs). No
    coverage artifact appeared in 20 sampled runs; the org-ci `test-fast` run
    computes `--cov` but keeps no artifact.
  - Gate: none.
- **Nightly runs failed in the window.** Every Core `nightly-sink` and
  `nightly-full-suite` run in the window ended in failure.

## Evidence-assessment overlaps

**F-003 (Ruff): confirmed, citation corrected.**
- `org-ci.yml` never invokes ruff. Line 3177 is the repository-verification
  step, now at `:3175-3181`. It runs CG `make check` → `Repo.mk:168` →
  `ops/make/quality.mk:79-81`. The native leg is `l9-lint-test.yml:99-102`.
  Both use ruff 0.16.1 from the same `uv.lock`.
- Same head SHA `316d5da33227`: runs 46586240243 / 46586240166, jobs
  142432719253 (0.18 min) / 142432719280 (3.43 min).
- Still current: PR #1826 (base `main`), head `df7e2dfe2e5e`, jobs
  148805301142 / 148805304335, 2026-12-10.
- Logs 148753051124 and 148577685607 show both ruff commands.

**F-004 (two nightly suites): confirmed for CG.**

| Date | Core nightly-full-suite CG leg | CG `l9-lint-test` schedule |
|---|---|---|
| 12-05 | 145638231401, 21.57 min | 145581620694, 19.03 min |
| 12-08 | 147380440323, 31.78 min | 147268802537, cancelled |
| 12-09 | 148220564714, 30.45 min | 148109307077, 20.03 min |

The same pattern exists for CEG (D4) from the workflow files alone.
Correction: Core `nightly-sink`'s per-repo leg runs scanners, not tests, so
the suite runs twice per night, not three times.

**F-005 (CodeQL): confirmed with correction.**
- Core org-ci pins CLI `2.27.5` (`org-ci.yml:1882`) and runs
  `security-extended` (`:1934`) on PR changed lines.
- CG native uses codeql-action v4.39.3. Job log 148753110777 shows "Using
  CodeQL CLI version 2.27.6 from toolcache". It runs the default suite on
  push:main and `security-extended` nightly.
- They have not run on the same PR revision since `b45fe775b`. The last
  same-SHA pair was `316d5da33227`, jobs 142432719249 (org-ci) /
  142432747372 (native).
- The version skew is real.
- Core and Gate also run GitHub default-setup CodeQL (2.27.6,
  security-extended), census group K2.

## Estimated savings (ESTIMATES)

Basis: the 14-day job-minutes above. These are estimates, not measurements.

| Group | Est. job-min / 14 d | Change |
|---|---|---|
| D2 | ~520 | One of Repository contract / Analyze on Core PRs |
| D2 (lint) | ≤140 | Third ruff/mypy copy on Core PRs |
| D3 | ~270 | One CG full suite per night |
| D1 | ≤360, likely <100 | Ruff steps in the CG native lint job (the job keeps unique steps) |
| K2 | up to 1,359, conditional | Retire default-setup CodeQL on Core (796) and Gate (563), only if per-push alert freshness is not required |
| K1 | ~137, conditional | CG runs whole-tree CodeQL three times a day on main |
| D4–D6, D8, D9 | UNKNOWN | No run data |

Total identified: about 1,300 job-min of clear duplicates, plus up to about
1,500 that need a guarantee decision. That is roughly 2–5% of the measured
58,300.

**The larger lever is structural.** The overlap between mechanisms deciding
when to test (Core required workflows, consumer native workflows, Core
nightlies, consumer nightlies) costs less than the per-revision fan-out. Every
CG PR SHA triggers about ten workflows, and the queue re-runs org-ci. L1
should weigh consolidating the deciders, so there is one selection authority
per event, ahead of trimming individual checks.

## UNKNOWN

- Run data for l9-ci-sdk, CEG and EIE (Actions REST not reachable from this
  session).
- Whether `--profile ci` and `make test` select the same CG suites (D3).
- The live state of the Core and organization rulesets.
- Whether CEG, EIE and Gate use merge queues.
- The CodeQL CLI version under native codeql-action runs, except where a job
  log was read.
- Four Core runs have no job data because their fetch failed
  (46880948462, 46904299217, 48239166519, 47960870613); the errors are in
  `api_errors`.

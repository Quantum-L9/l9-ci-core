# C0-BINDING-CHECKOUT — lane spec (CCVC / CI-FR01 B25)

Brief-SHA256: f195c862f891d7dfe7f63c7f867ae23badf65922a1bc8ffa4f222d9fb76077e4

The digest covers the ASSIGN brief from its `Brief-Kind: builder` line through
the last PUBLISH bullet, with LF line endings and a trailing newline.

## Problem

`Quantum-L9/l9-repo-template` `.github/workflows/binding-schedule.yml`
(cron `41 6 * * *`) calls
`Quantum-L9/l9-ci-core/.github/workflows/binding-converge.yml@ae793cbf8a52f982e247ca6f6f802535e9e2b8fb`
with `core-ref: ae793cbf8a52f982e247ca6f6f802535e9e2b8fb`. Every scheduled run
fails (48247568368, 48005009606, 47767918399, 47619409302, 47490480047).
Run 48247568368 (`event: schedule`, `conclusion: failure`,
2026-12-09T06:55:02Z), job 148109734609, step `Run actions/checkout`:

```
2026-12-09T06:55:07.8377319Z   ref: ae793cbf8a52f982e247ca6f6f802535e9e2b8fb
2026-12-09T06:55:07.8378697Z   repository: Quantum-L9/l9-repo-template
2026-12-09T06:55:08.0843224Z Syncing repository: Quantum-L9/l9-repo-template
2026-12-09T06:55:08.6366691Z ##[error]fatal: remote error: upload-pack: not our ref ae793cbf8a52f982e247ca6f6f802535e9e2b8fb
2026-12-09T06:55:45.5078606Z ##[error]The process '/usr/bin/git' failed with exit code 128
```

## Root cause

`binding-converge.yml` is `workflow_call` only. Its plan-job checkout and the
converge job's "Check out Core at the requested commit" set
`ref: ${{ inputs.core-ref }}` but no `repository:`.

- `actions/checkout` at the pinned commit
  `34e114876b0b11c390a56381ad16ebd13914f8d5`, `action.yml`:
  `repository: … default: ${{ github.repository }}`.
- GitHub, "Reusing workflow configurations": "the `github` context is always
  associated with the caller workflow".

So under a caller the checkout asks the caller repository for a Core sha.

## Fix

`.github/workflows/binding-converge.yml`:

- plan job checkout: `repository: Quantum-L9/l9-ci-core`.
- converge job "Check out Core at the requested commit":
  `repository: Quantum-L9/l9-ci-core`.
- converge job: new step "Prove the Core checkout is the requested Core
  commit" (`git rev-parse HEAD` in `core/` must equal `inputs.core-ref`), the
  same proof the plan job already carries. Before this the converge job's Core
  checkout was unproven.

Core is public, so the caller's `GITHUB_TOKEN` reads it; `release-runner.yml`
and `settings-runner.yml` already check out Core this way.

## Defect-class inventory

Every `actions/checkout` step in `.github/workflows/*.yml` and
`.github/actions/*/action.yml` was enumerated (YAML parse, not grep). A Core
checkout is one whose `ref` reads `inputs.core-ref`, whose `path` is `core`, or
whose step name says it checks out Core.

| File | Trigger | Result |
|---|---|---|
| `binding-converge.yml` | workflow_call | **DEFECT** — plan + converge Core checkouts had no `repository`; fixed here |
| `release-runner.yml` | workflow_call | OK — discover + release name `Quantum-L9/l9-ci-core` |
| `settings-runner.yml` | workflow_call | OK — Core checkout names `Quantum-L9/l9-ci-core`; second checkout is `<owner>/.github@main` (not Core) |
| `release-validation.yml` | push tags, workflow_dispatch | N/A — not reusable; fetches `github.repository` (Core itself) in a run step |
| `sdk-contract-check.yml` | pull_request, merge_group, push, workflow_dispatch | N/A — not reusable; checks out the Core event revision |
| `nightly-full-suite.yml`, `nightly-sink.yml` | schedule, workflow_dispatch | N/A — not reusable; default checkout is Core itself |
| `nightly-deep.yml`, `org-nightly-dispatch.yml` | schedule / dispatch | N/A — no `actions/checkout` step |
| `org-ci.yml`, `security.yml` | workflow_call (+ own events) | N/A — checkouts take no ref; they intentionally check out the caller (the consumer under scan) |
| `self-sonar.yml` | workflow_call (from Core self-CI) | N/A — checks out caller, which is Core |
| `analyze-semgrep.yml`, `central-semgrep.yml`, `normalize-semgrep-report.yml`, `profile-normalize-semgrep.yml`, `publish-analysis.yml`, `publish-sarif.yml` | workflow_call | N/A — no `actions/checkout`; `github.repository` references are the caller under analysis, and Core code arrives via `sdk-revision`, not a Core ref |
| `promotion-canary.yml` | pull_request, workflow_dispatch | N/A — checkouts name `matrix.repository` explicitly |
| `shadow-mismatch.yml`, `self-supply-chain.yml`, `self-toolchain-audit.yml` | Core-only events | N/A — checkout of Core itself, no ref input |
| remaining workflows | — | N/A — no `actions/checkout` step |
| `.github/actions/*/action.yml` | composite | N/A — no `actions/checkout` step |

Only `binding-converge.yml` carried the defect.

## Regression test

`tests/workflows/test_core_checkout_repository.py`, listed in both
`REPO_TEST_FAST_PATHS` and `REPO_TEST_MODULES` (`Repo.mk`), so the required
check (`make test` → `repo-test`) collects it. It fails if any Core checkout
in any workflow or composite action lacks `repository: Quantum-L9/l9-ci-core`
(literal; `${{ github.repository }}` is rejected). It also asserts the scan
finds the five known Core checkouts, so it cannot pass by finding nothing, and
carries a pre-fix fixture of `binding-converge.yml` that the detector must
flag.

Pre-fix tree (`origin/main` 72bb0c4 workflow, new test):

```
AssertionError: {} != {'.github/workflows/binding-converge.yml':[73 chars]ne']}
- {}
+ {'.github/workflows/binding-converge.yml': ['plan[checkout 0] repository=None',
+                                             'converge[checkout 1] '
+                                             'repository=None']}
Ran 6 tests in 0.842s
FAILED (failures=1)
```

Post-fix tree:

```
Ran 6 tests in 0.844s
OK
```

## End-to-end proof

`binding-converge.yml` is `workflow_call` only (no `workflow_dispatch`), and a
test caller in another repository is out of scope, so the checkout was
reproduced with `actions/checkout`'s own fetch
(`git -c protocol.version=2 fetch --no-tags --prune --no-recurse-submodules --depth=1 origin +<sha>:<ref>`,
then checkout and `git rev-parse HEAD`, the proof step's check), once against
the repository the pre-fix step resolves under the template's call and once
against the repository the fixed step names:

```
== repository: Quantum-L9/l9-repo-template
fatal: remote error: upload-pack: not our ref ae793cbf8a52f982e247ca6f6f802535e9e2b8fb
rev-parse HEAD: HEAD
== repository: Quantum-L9/l9-ci-core
 * [new ref]         ae793cbf8a52f982e247ca6f6f802535e9e2b8fb -> origin/core-ref
rev-parse HEAD: ae793cbf8a52f982e247ca6f6f802535e9e2b8fb
```

The first reproduces the scheduled failure byte for byte; the second is what
the fixed step fetches, and its HEAD equals the requested `core-ref`, so the
proof step passes. A live scheduled run lands only after the template's pin
moves to this PR's merged sha (follow-up template lane; this lane does not
edit `l9-repo-template`).

## Out of scope

- `l9-repo-template` `binding-schedule.yml` pin (`ae793cbf`) — the CTO's
  follow-up template lane moves it to the merged sha.

# Receipt reuse (RECEIPT-REUSE)

Compute once, publish immutable evidence, let a bounded consumer reuse it.
Authority: AGENTS.md §76. Code: `tools/receipt_reuse.py`; wiring:
`.github/workflows/org-ci.yml` (`analyze` job). Tests:
`tests/tools/test_receipt_reuse.py`, `tests/workflows/test_org_ci_receipt_reuse.py`.

## What it removes

The required check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check`,
org-ci.yml's `analyze` job) verified the same thing twice in two common cases:

1. **Merge queue.** A pull request passes its own run, is enqueued, and the
   queue builds a merge group on a base that did not move. The group's tree is
   the pull request's tested tree, and the queue re-ran the whole repository
   verification on it.
2. **Re-runs on an unchanged tree.** org-ci runs on `pull_request` `edited`
   and on re-requests; a body edit re-ran the full verification of a tree that
   had just passed.

When an earlier run of the same pull request already passed the exact same
verification, the job now skips repository verification and the steps that
only serve it (Core's locked Python, the venv, the apt cache), records the
source run, and the enforce step accepts the skip.

## The key

`(repository, pull request, tested tree, core_sha, matrix id, runner image)`.

| Element | Read by this run from |
|---|---|
| repository, pull request | the event payload: `pull_request.number` (head in this repository, never a fork) or the merge group's `head_ref` (`gh-readonly-queue/<base>/pr-<n>-<sha>`) |
| tested tree | `git rev-parse HEAD^{tree}` here; the source's tree from GitHub's git database (`git/commits/<tested_revision>`), never from the source's word |
| core_sha | `github.workflow_sha` (Core's tools, workflow and pinned actions are all fixed by it) |
| matrix id | the runtime step |
| runner image | `ImageOS`/`ImageVersion` |

A source run must be this same required workflow (`workflow_id` read from this
run), event `pull_request`, conclusion `success`, for this pull request, from
this repository. Its artifact `l9-core-analyze-receipt-<run>-<attempt>-<matrix>`
must hold a receipt that `analyze_receipt.validate` accepts with verdict
`pass` and repository verification `pass`, whose raw report files match their
recorded sha256, and the reuse key `l9-core-reuse-key.json`
(`l9.core-reuse-key/v1`) agreeing on every element. A run that reused evidence
records `reused_from` and is never a source: evidence is not laundered through
a chain. At most five source runs are examined, newest first.

## Fail-safe

Anything unreadable, missing, malformed, expired or different is **no reuse**,
with the reason in the step log and `$RUNNER_TEMP/l9-receipt-reuse.json`
(`l9.core-receipt-reuse/v1`). The job then verifies exactly as before. The
reuse step never fails the job. Reuse never turns a failure into a pass and
grants no authority.

The enforce step accepts a skipped verification only when the reuse step
reported `reused=true` **and** named a source run; any other skip fails as
before. The job summary carries the source run and its receipt sha256.

## Trust

The source receipt was produced in a job that ran the same pull request's code
this job would run, so it can claim nothing this job could not claim itself;
fork pull requests are never bound. The token (`actions: read`, `contents:
read`) is held by the reuse step alone, before any consumer code runs. The
check re-derives the tree independently rather than trusting the recorded
verdict alone, as `Quantum-L9/.github` `receipt_catalog.yaml`
(`verification_must_not_depend_only_on_the_recorded_verdict`) requires.

## What it does not do

- It never reuses across a changed tree: a merge group whose base moved, or a
  group of more than one pull request, verifies in full (or scoped, under
  `docs/pr-test-scope.md`).
- It never applies to `push`, `schedule`, dispatch, or the promotion canary's
  legs (their condition names an event that never happens).
- The receipt of a reusing job is honest: verification `skipped`, so its
  verdict is not `pass`, and it is never a source.

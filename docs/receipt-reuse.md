# Receipt reuse (RECEIPT-REUSE)

Compute once, publish immutable evidence, let a bounded consumer reuse it.
Authority: AGENTS.md §76. Code: `tools/receipt_reuse.py`; wiring:
`.github/workflows/org-ci.yml` (`analyze` job). Tests:
`tests/tools/test_receipt_reuse.py`, `tests/workflows/test_org_ci_receipt_reuse.py`.

## What it removes

The required check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check`,
org-ci.yml's `analyze` job) verified the same thing twice in one common case:

- **Re-runs on an unchanged tree.** org-ci runs on `pull_request` `edited`
  and on re-requests; a body edit re-ran the full verification of a tree that
  had just passed.

**A merge group never reuses (2026-12-19, CI-TEST-SCOPE).** The merge queue
runs the complete required suite on every entry
(`docs/pr-test-scope.md`, amendment 2026-12-18). The earlier rule reused the
pull request's own run for a merge group whose base did not move. That run's
test phase may have been scoped to the changed paths, so reusing it would let
a merge skip the tests the queue exists to run. `REUSE_EVENTS` in
`tools/receipt_reuse.py` is `pull_request` only. The reuse step still runs on
a merge group; the tool answers "never reused" for it without a GitHub read,
so repository verification is never skipped there.

When an earlier run of the same pull request already passed the exact same
verification, the job now skips repository verification and the steps that
only serve it (Core's locked Python, the venv, the apt cache), records the
source run, and the enforce step accepts the skip.

## The key

`(repository, pull request, tested tree, core_sha, matrix id, runner image)`.

| Element | Read by this run from |
|---|---|
| repository, pull request | the event payload: `pull_request.number` (head in this repository, never a fork). A merge group binds no pull request here and never reuses |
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

- It never reuses across a changed tree.
- It never reuses, and R2 never narrows, on a merge group: every merge group
  verifies in full.
- It never applies to `push`, `schedule`, dispatch, or the promotion canary's
  legs (their condition names an event that never happens).
- The receipt of a reusing job is honest: verification `skipped`, so its
  verdict is not `pass`, and it is never a source.

## R2: test only what changed since the proven tree (2026-12-17)

When no earlier run proves this exact tree, the reuse step still records the
newest earlier run of the pull request that passes every check except the
tree: same repository, pull request, Core, matrix leg and runner image, a
valid passing receipt, never itself a reuse, and a tree GitHub's git database
confirms for its tested revision. That run is the decision's `delta`
(`source_run_id`, `source_receipt_sha256`, `prev_revision`, `prev_tree`) and
the step outputs `delta-revision`. `reused` stays false: the job verifies.

The step then fetches `prev_revision` into the workspace at depth 1, with the
step's token in a masked header, never a URL. A failed fetch is a notice.

`run-repository-verification` reads the decision once, before its first phase.
The phases run the repository's own make recipes, which can write
`RUNNER_TEMP` and create local commits; a decision written or replaced after
that read is never used.

`run-repository-verification`, in a repository whose scope mode is `on`,
computes two sound selections and runs the smaller:

| Selection | Diff | Sound because |
|---|---|---|
| `current_base` (today) | scope base to HEAD (`docs/pr-test-scope.md`) | scope law |
| `delta_scope` | `prev_revision..HEAD`, two trees (`pr_test_scope.py --tree-diff`) | a verified passing receipt proves `prev_tree` |

`none` wins, then `scoped` beats `full`, then fewer selected files; a tie
keeps today's. This applies to a `pull_request` only: a merge group has no
reuse decision and no delta, and runs the whole suite. The scope record (`test-scope.json`) carries `rule`,
`delta_source_run_id`, `delta_action`, `delta_selected_files` and
`delta_reason`.

Fallbacks, each keeping today's selection: no decision file, an unreadable or
foreign decision, no delta, a delta naming no full source, a revision not in
the workspace or without the proven tree, a delta scope error. `shadow`
reports the delta and changes nothing. `off`, the kill switch, an unreadable
policy, a merge group and every event that is never scoped do not open the
decision file at all (`read_reuse_delta`, F-682-13).

Trust stays one link: a job that ran the delta selection writes
`l9-receipt-reuse-delta-used.json` to `RUNNER_TEMP`, so its reuse key records
`reused_from` with `rule: delta_scope` and it is never a source. A job that
was offered a delta and did not use it stays a source. The marker is first
written before the final phase, whose recipes can delete or rewrite a file in
`RUNNER_TEMP`, so `run_v2` writes it again from memory after every phase has
ended: present with its source when the delta selection ran, removed
otherwise (`_seal_delta_used`, F-682-14). The key step reads it after that.

Activation: the `receipt_reuse.py` and `org-ci.yml` halves run at
`workflow_sha` and are live on merge, where they only add the `delta` block
and the fetch. The selection itself is in `run-repository-verification`, so it
acts only after Core's action pins advance (AGENTS.md §16, §34). Rollback is
reverting that pin advance.

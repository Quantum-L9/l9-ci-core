# Lane CI-CONCURRENCY — cancel superseded pull-request runs of org-ci

Campaign: ci-core-analyze-01. Assigned by the CTO on 2026-12-02 as the top
priority of the cut-CI-time-per-PR campaign. This file is the spec, committed
in the same PR as the change (SPEC-IN-PR).

## Problem

Before this lane, `.github/workflows/org-ci.yml` used one concurrency key for
every event:

```yaml
concurrency:
  group: >-
    l9-core-${{ github.repository }}-${{ github.sha }}-${{ github.event_name }}
  cancel-in-progress: false
```

The key contains the head SHA, so each new head of a pull request landed in a
new group. Nothing cancelled the run still evaluating the superseded head, and
it ran to completion: all 9 jobs, CodeQL included, on a head that can no longer
be merged.

## Change

The workflow-level `concurrency` block is the only thing that changes.

```yaml
concurrency:
  group: >-
    ${{ (github.event_name == 'pull_request' && github.event.pull_request.number > 0)
    && format('l9-core-{0}-pr-{1}', github.repository, github.event.pull_request.number)
    || format('l9-core-{0}-{1}-{2}', github.repository, github.sha, github.event_name) }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' && github.event.pull_request.number > 0 }}
```

### 1. pull_request: one group per pull request, cancel-in-progress

- Group: `l9-core-<repository>-pr-<number>`. `cancel-in-progress` is `true`.
- A newer `pull_request` event on the same pull request cancels the older
  in-flight run. The events are `opened`, `synchronize` (a new head),
  `reopened`, and `edited` (a base retarget or a title or body edit).
- **`edited`.** The key does not read `github.event.action` or
  `github.event.changes`, so an `edited` run joins the pull request's group like
  any other activity type:
  - If a run is in progress, the `edited` run cancels it.
  - If a run is pending, the `edited` run replaces it (GitHub cancels a pending
    run when a newer one joins its group).
  - The `edited` run itself evaluates the pull request's current head in full.
    org-ci deliberately never skips a title or body edit (see the `on:` comment
    and `tests/workflows/test_org_ci_base_retarget.py`). Nothing is skipped and
    nothing reports success without running.
  - Cost: a title or body edit made while a run is in flight cancels that run
    and starts a full run on the same head. The verdict on the head is the same,
    and the edit's run supplies it.
- **A cancelled run belongs to a superseded head or a superseded event.** The
  run that superseded it is in the same group and evaluates the current head.
  The required `analyze` check on the current head therefore always comes from a
  run that completed. A cancelled run's checks conclude `cancelled`. That is not
  one of GitHub's successful required-check states (`success`, `skipped`,
  `neutral`), so cancellation can never make a required check pass.
- **Bound.** At most one run is running and one is pending per pull request.
  Today a pull request can have one run per head in flight at once.

### 2. Every other event keeps today's key and is never cancelled

`merge_group`, `workflow_dispatch`, and a called `push` (from
`org-ci-default-branch-push.yml`) keep
`l9-core-<repository>-<sha>-<event_name>` with `cancel-in-progress: false`. A
merge-queue run is never cancelled. A merge-queue or push evaluation of an
immutable SHA must still complete and stay citable, as before.

### 3. Fail closed

The pull-request branch applies only when the event is `pull_request` and
`github.event.pull_request.number > 0`. An event that resolves no pull-request
number gets a null number, and null compares as 0, so it falls back to today's
SHA key with `cancel-in-progress: false`. Any other event never selects the
pull-request group, even if it carries a pull-request number. The group and
`cancel-in-progress` use the same condition, so a run can never be cancellable
under the SHA key.

### 4. Scope

There are no changes to jobs, steps, check names, triggers, or permissions.
This lane touches only the `concurrency` block and its comment, so it stays
disjoint from the CI-CLASS lane, which works on the same file's job steps.

## GitHub documentation (official docs GET, 2026-12-02)

Context7 was unavailable on this surface (the server needs authorization), so
these quotes come from official pages fetched directly.

From <https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/control-the-concurrency-of-workflows-and-jobs>:

- "there can be at most one running job or workflow in a concurrency group at
  any time."
- "By default, any existing `pending` job or workflow in the same concurrency
  group will be canceled and the new queued job or workflow will take its
  place."
- "To also cancel any currently running job or workflow in the same concurrency
  group, specify `cancel-in-progress: true`."
- "you can specify `cancel-in-progress` as an expression with any of the
  allowed expression contexts." Example given:
  `cancel-in-progress: ${{ !contains(github.ref, 'release/')}}`.

From <https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax>:

- The workflow-level concurrency expression "can only use github, inputs and
  vars".

From <https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/troubleshooting-required-status-checks>:

- "Successful check statuses are `success`, `skipped`, and `neutral`."

**UNKNOWN in the pages read:** none of them names the conclusion of a cancelled
run. The `cancelled` conclusion is the check-run API's value. It was observed
on this campaign's own PR #408: the promotion canary on superseded head
`6eb98ffc` reported "the head legs concluded cancelled". It is not among the
successful states quoted above.

## Residual risk

- **`workflow_call` from a pull_request caller.** A caller's `github` context
  flows into a called workflow, so a consumer calling `org-ci.yml` from a
  `pull_request` workflow would land in the pull request's group. Two such calls
  from one pull request would cancel each other. A code search of the
  organization's default branches found no workflow that calls `org-ci.yml`
  (2026-12-02). The only caller is Core's own `org-ci-default-branch-push.yml`,
  which runs with event `push`.
- **Lost attestation of a superseded head.** A superseded head's run no longer
  completes, so no verdict is recorded for a head nobody can merge. The required
  check on the current head is unaffected.

## Tests

The tests live in `tests/workflows/test_org_ci_base_retarget.py`
(`ConcurrencyTests`). They evaluate the two expressions with a narrow model of
GitHub's evaluator, which raises on any expression it cannot read. They check:

- the group and the cancel flag per event;
- that every activity type and every head of one pull request share a group;
- that different pull requests never share a group;
- that `merge_group`, `workflow_dispatch`, and `push` keep the SHA key and are
  never cancelled, even when a pull-request number is present;
- that a missing number falls back to today's key;
- that `cancel-in-progress` is true exactly for the pull-request group;
- that jobs, triggers, and permissions are unchanged.

`tests/workflows/test_org_runtime_contract.py` now pins the
`cancel-in-progress` expression. `tests/workflows/test_required_check_name.py`
and actionlint are unchanged and clean. Against `main`'s `org-ci.yml`, the new
tests fail.

## Saving

For each pull request, the saving is the sum, over every superseded-head run
that was still in flight, of the runner minutes it would have used after the
moment it was superseded. In aggregate:

    saved ≈ Σ_PR Σ_{superseded runs r} (T_full(r) − t_elapsed_at_supersede(r))

where T_full(r) is the summed job runtime of a complete org-ci run (all 9 jobs,
CodeQL dominant). The baseline measurement the CTO is running quantifies T_full
and the number of superseded runs per pull request.

## Blast radius

Core's own pull requests see the change from merge. Every consumer repository
sees it from the next §16 pin advance, because the org ruleset runs `org-ci.yml`
from Core at the pinned revision. Merge-queue, dispatch, and default-branch push
behaviour do not change anywhere.

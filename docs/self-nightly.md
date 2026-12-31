# A repository's own night

Law: AGENTS.md §113. Core is public and its nightlies run public targets only (§111). A
private repository runs the same workflows on itself, in its own run, through one Core
file, [`self-nightly.yml`](../.github/workflows/self-nightly.yml). Its job names, logs,
step summaries, annotations and artifacts stay in it. Core holds every step; the
repository holds a schedule and one call.

## What a repository adds

One file, under exactly this name. Nothing else: no list, no `.l9/bindings.yaml` entry, no
`workflow_run` listener.

```yaml
# .github/workflows/l9-nightly.yml
name: L9 nightly
on:
  schedule:
    - cron: "37 9 * * *"
  workflow_dispatch:
permissions:
  contents: read
jobs:
  night:
    permissions:
      contents: read
      actions: read
      issues: write
      security-events: write
    uses: Quantum-L9/l9-ci-core/.github/workflows/self-nightly.yml@0000000000000000000000000000000000000000
    secrets:
      L9_GITHUB_READ_TOKEN: ${{ secrets.L9_GITHUB_READ_TOKEN }}
      L9_EXTERNAL_READ_TOKEN: ${{ secrets.L9_EXTERNAL_READ_TOKEN }}
      L9_FEEDBACK_TOKEN: ${{ secrets.L9_FEEDBACK_TOKEN }}
      L9_FEEDBACK_PSEUDONYM_KEY: ${{ secrets.L9_FEEDBACK_PSEUDONYM_KEY }}
```

The zeros stand for the revision Core qualified (the SHA every Core pin in
`org-ci.yml` on Core `main` names). It must contain `self-nightly.yml`. After the first
commit the binding engine moves it; nobody edits it.

| Input (`with:`) | Default | Use |
|---|---|---|
| `suite` | `true` | `false` when a qualified nightly of the repository already runs its whole suite |
| `findings` | `true` | The scanners, the dependency audit and the ratchet |
| `harvest` | `true` | The last day's failed pull-request runs, recorded only |
| `project-dir` | `.` | The Python project's directory, when it is not the root: the dependency audit and the Python scan look there |

Add no `concurrency`, no second Core pin and no other job that calls Core to this file: a
file with any other Core surface is not admitted, and the binding census reports it.

## Permissions

| Job of `self-nightly.yml` | `contents` | `actions` | `issues` | `security-events` | Why |
|---|---|---|---|---|---|
| `sink` | read | read | write | write | Rolling issue, security items, SARIF, alerts for the ratchet |
| `suite` | read | read | | | Runs the repository's own code, so it holds no write |
| `harvest` | read | read | | | Lists the repository's own failed runs |
| `items` | read | read | write | | One issue per failed leg of the sink and the suite |
| `feedback` | read | read | | | Reads this run's failed jobs |

The caller grants the union. A called workflow can only keep or lower what its caller
grants (GitHub, reusing workflow configurations). When the caller grants less, GitHub does
not start the run and names the job and the permission; the dead `nightly.yml` callers of
[nightly-deep-consumer-contract.md](nightly-deep-consumer-contract.md) failed that way. When
an organization policy takes a permission away at run time, the API answers 403, and the sink
or the items job fails and prints the answer.

## Credentials

Every write is the run's own `github.token`. The nightly App's id and key are not a secret of
the call, and the step that mints its token runs in Core's own nightly only.

| Secret | Needed for | Level |
|---|---|---|
| `L9_GITHUB_READ_TOKEN` | Private organization dependencies of the suite and the scan, as in the organization's required check | Organization (AGENTS.md §27) |
| `L9_EXTERNAL_READ_TOKEN` | Packages outside the organization; optional | Organization |
| `L9_FEEDBACK_TOKEN`, `L9_FEEDBACK_PSEUDONYM_KEY` | Feedback and the harvest. The key must be the one every other publisher uses | Must be visible to the repository |

The repository itself is read with `github.token`.

## What stays the same

- **One target.** The calling repository at the run's own commit, on its default branch. A
  run on any other ref is refused in the plan. Every job of the night judges that commit.
- **Ratchet.** Its state is the snapshot in the rolling issue "Nightly findings (Core central
  scan)". Core's App opened that issue; the own night finds it, reads its baseline and goes on
  with it. No second issue, no new first night.
- **Core's code.** `job.workflow_sha`, the commit GitHub resolved the caller's pin to. The
  `items` job runs it with a token that writes issues, so it fetches it with
  `trusted-checkout`, which refuses a commit that is not on Core's default branch.
- **Remediation items.** Security items are keyed by repository. A leg's item keeps the key
  Core's run gave it (`remediation_items.run_key`), so an item the App opened is updated, and
  closed on green.
- **Harvest legs open no item** (AGENTS.md §103). The harvest is part of the night's one run,
  so `items` recognizes its legs and skips them: the run calls Core's `pr-failure-harvest.yml`
  (`referenced_workflows`), and the job's name is
  `<calling job> / harvest / Harvest <the repository's own slug> <run id>`, with at most the
  Resolver's job after it. Every other failed job is an item, the harvest's own plan and record
  jobs included. `items` waits for the harvest and writes in the run's summary how many legs
  failed; the nightly record (`pr-failure-harvest-record-<run id>-<attempt>`) holds the reasons.
  The run stays red. Until 2026-12-31 each failed leg opened an item that no later job could
  close, because its name carries the harvested run's id. The next night closes those itself,
  as not planned and with the reason: only an open issue of its own creator whose marker holds
  the key of exactly that leg.
- **Coverage floor.** The repository's own `test` target owns it, as in Core's nightly.
- **Receipts.** `l9.core-analyze-receipt/v4`, with Core's workflow path and blob
  (`job.workflow_ref`), `core_sha` from `job.workflow_sha`, and the tested revision. The job
  identity beside it (`l9-core-analyze-job.json`) names the run's repository: equal to the
  receipt's `repository` in an own night, Core's in Core's nightly.
- **Reuse.** `receipt_reuse.py`, `sink_reuse.py` and the release's `suite_receipt.py` accept an
  own run only from the default branch, and the receipt readers only when GitHub's
  `referenced_workflows` names Core's nightly at the receipt's Core revision and nothing of
  Core at another. The release also wants the run at the release commit.
- **Decision.** The suite's job reads the night's findings from its own run.
- **Feedback.** The same Resolver workflow and event as Core's listener: the repository is an
  HMAC pseudonym (l9-ci-debt-resolver ADR-RESOLVER-022). The harvest builds and sends nothing.

## Why there is no listener

Core's two listeners exist because its nightlies are separate runs. An own night is one run,
so `items` and `feedback` are its last jobs and read its finished ones. What this gives up: a
run that never starts, or is cancelled as a whole, publishes no item and no event. GitHub
notifies the workflow's last editor of a failed scheduled run.

## The pin

`.l9/release-plane.yaml` `self_nightly_workflow` is a standing admission, like the release
workflow's (§93): in any organization repository `.github/workflows/l9-nightly.yml` may pin
exactly Core's `self-nightly.yml`. Discovery, the derived binding, the narrowing and the census
read that one rule. It names no repository.

## Artifacts another reader needs

| Artifact in the repository's own run | Content |
|---|---|
| `l9-semgrep-nightly-<slug>-<run id>-<attempt>` | The finding bundle, as in Core's sink |
| `l9-core-analyze-receipt-<run id>-<attempt>-nightly-full-suite-<owner>-<name>` | The receipt, its reuse key and job identity |
| `l9-core-leg-evidence-…`, `l9-core-scope-shadow-…`, `l9-full-suite-shadow-…` | As in Core's full suite |

A reader finds the run as the newest completed `schedule` run of `l9-nightly.yml` on the
default branch, and needs `actions: read` on that repository.

## Known limits

- The issue lookup trusts issues that `github-actions[bot]` opened. Any workflow of the
  repository with `issues: write` can open one, which was not so of the App.
- The Resolver matches a sink job by the exact name `Nightly <owner>/<name>`. GitHub puts the
  calling jobs' names first (`night / sink / Nightly …`) and no setting removes them, so until
  the Resolver accepts the prefix the event of a failed scan carries no finding bundle.
- Whether GitHub serves a finished job's log while its run is still going, which `feedback`
  needs, is not proven here until the first own night fails.

Tests: `tests/workflows/test_self_nightly.py`, `tests/tools/test_target_visibility.py`,
`tests/tools/test_nightly_sink.py`, `tests/tools/test_remediation_items.py`,
`tests/tools/test_receipt_reuse.py`, `tests/release_engine/test_release_test_receipt.py`,
`tests/bindings/test_standard_release.py`.

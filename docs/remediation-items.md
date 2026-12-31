# Remediation items

A failed nightly run used to end as a red job. Now each failure a person or an
agent can fix on its own becomes one GitHub issue, and later evidence that the
failure is gone closes it. Tool: `tools/remediation_items.py`. Decision:
founder, 2026-12-24 (Nightly Failure-to-Remediation Convergence).

The rolling "Nightly findings (Core central scan)" issue is unchanged. It says
how much is open. A remediation item is one unit of work.

## What becomes an item

| Feed | One item per | Opens in | Closed by |
|---|---|---|---|
| Run | workflow and job that did not succeed | the repository the leg ran for, else the workflow's repository | the next run in which the same job succeeds |
| Security | repository, scanner and rule; or package and advisory | the scanned repository | the first successful scan that finds none |

- **Run items** come from `nightly-remediation-items.yml`. It fires when a
  scheduled Core workflow completes, reads that run's jobs through the API and
  publishes. It reads the run after the fact, so a failure before any verdict
  or receipt exists is published like any other. `failure`, `timed_out`,
  `cancelled` and `startup_failure` are failures. A job that names itself
  `(advisory)` is not.
- **A nightly full suite leg** is judged by its Analyze receipt
  (`analyze_receipt.enforce`), never by `verdict.result` alone. The item names
  the class (`contract`, `command`, `infrastructure`, `receipt-incomplete`,
  `missing-evidence`, `timed-out`, `cancelled`), the failed command and the
  failed tests. A green leg closes its item only on an accepted receipt of a
  suite that ran: a leg with no receipt, or with no verification contract,
  closes nothing.
- **Security items** are written by the sink's report step, after the rolling
  issue. Advisory findings and findings a live waiver covers make no item. At
  most five new items open per repository per night, highest severity first.
  An incomplete dependency audit neither opens nor closes dependency items.

## Identity and dedupe

An item is found by a hidden marker,
`<!-- l9-remediation-item/v1 kind=<kind> key=<sha256> -->`, and by its creator,
across every page of the repository's issues, open or closed. The key is a
SHA-256 over fixed fields: for a run item the workflow's repository, the
workflow path and the job name. The failed step is not part of the key, so a
job that fails at a different step tomorrow is still the same item.

- The body is rewritten in place. A comment is written only when an item is
  reopened or closed.
- A recurrence reopens the same issue.
- Labels are applied only when the repository already has them (`ci`, `bug`,
  `security`).
- The marker and title differ from the rolling issue's, so the issue
  remediation skill does not treat an item as a standing tracker.

## Which runs are read

`workflow_run` matches a workflow by name, and the listener holds Core's App
key. The tool reads a run only when its event is `schedule`,
`workflow_dispatch` or `repository_dispatch`, on the default branch, with the
repository as its own head. Anything else is skipped with a notice.

The listener's own log is public, so before it reads a run it checks the run's job and
artifact names (`tools/target_visibility.py run`). A run that names a repository not proven
public is refused whole, and the listener fails (AGENTS.md §111).

## Other repositories

A repository publishes its own failed runs with the same tool. It adds a
`workflow_run` listener over its own workflows, fetches Core at a commit it
pins in a workflow `env:` key, and runs `tools/remediation_items.py run` with
its own token (`issues: write`, `actions: read`). Issues then open only in
that repository. A `workflow-env` binding on Core lets the binding engine move
the pin. l9-deploy is the first consumer (`failure-items.yml`).

A repository that runs Core's nightlies on itself needs no listener: `self-nightly.yml`
runs the tool as the last job of the night, with `--current`
([self-nightly.md](self-nightly.md)). The legs of the failure harvest in that run open no
item.

## Replay

`workflow_dispatch` with `run-id` publishes a completed run again. Publishing
is idempotent: a second replay of the same run changes nothing. Locally,
`--dry-run` prints each repository's plan and reads and writes no issue.

## Tests

`tests/tools/test_remediation_items.py`,
`tests/workflows/test_nightly_remediation_items.py`,
`tests/tools/test_nightly_sink.py`.

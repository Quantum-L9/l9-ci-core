# Core's nightlies in a private host

Law: AGENTS.md §113. Core is public and runs public targets only (§111). A private
repository of the organization, the **host**, runs the same workflows for the
targets Core may not name. The host's runs hold the job names, logs, step
summaries, annotations and artifacts. Core holds the code and no name.

## What a host calls

| Core workflow | Called from, in the host | Secrets passed by name |
|---|---|---|
| `nightly-full-suite.yml` | `schedule`, `workflow_dispatch` | `L9_GITHUB_READ_TOKEN`; `L9_EXTERNAL_READ_TOKEN` (optional) |
| `nightly-sink.yml` | `schedule`, `workflow_dispatch` | `L9_GITHUB_READ_TOKEN`, `L9_NIGHTLY_APP_PRIVATE_KEY` |
| `pr-failure-harvest.yml` | `schedule`, `workflow_dispatch` | `L9_GITHUB_READ_TOKEN`, `L9_FEEDBACK_TOKEN`, `L9_FEEDBACK_PSEUDONYM_KEY` |
| `core-nightly-feedback.yml` | `workflow_run` of the first two | `L9_FEEDBACK_TOKEN`, `L9_FEEDBACK_PSEUDONYM_KEY` |
| `nightly-remediation-items.yml` | `workflow_run` of the first two | `L9_NIGHTLY_APP_PRIVATE_KEY` |

The host also needs the variable `L9_NIGHTLY_APP_ID`: a called workflow reads the
caller's variables. Never `secrets: inherit`.

```yaml
# .github/workflows/nightly-sink.yml in the host
on:
  schedule:
    - cron: "17 11 * * *"
jobs:
  sink:
    permissions:
      contents: read
      actions: read
    uses: Quantum-L9/l9-ci-core/.github/workflows/nightly-sink.yml@<full commit sha>
    with:
      targets-file: .l9/<list>.json
    secrets:
      L9_GITHUB_READ_TOKEN: ${{ secrets.L9_GITHUB_READ_TOKEN }}
      L9_NIGHTLY_APP_PRIVATE_KEY: ${{ secrets.L9_NIGHTLY_APP_PRIVATE_KEY }}
```

- **Same file names.** Each file in the host has the name of the Core workflow it
  calls. `revision_decision.py`, `receipt_reuse.py`, `sink_reuse.py`,
  `suite_receipt.py` and `remediation_items.py` find a run by
  `.github/workflows/<name>`, and the pin admission below goes by it too.
- **`targets-file`** is a path in the host, in the shape of
  `.l9/promotion-canary.json`. Its entries say `"private": true` and
  `"canary": false`. It is required: a host never runs Core's own list.
- **No `concurrency` in the caller** with the called file's group. Both levels
  resolve in the host, and a run that waits for its own group never starts.
- **The caller grants `contents: read` and `actions: read`.** A called job cannot
  hold more than its caller.

## Which revision runs

In a called workflow `github` is the caller's, `github.sha` and
`github.workflow_sha` included. `job.workflow_sha` is the commit of the file that
defines the job (GitHub's contexts reference, `job` context). Every checkout of
Core, the receipts' `core_sha` and the sink tool therefore use `job.workflow_sha`,
which in Core's own runs is the run's commit as before. A step's
`uses: ./.github/actions/...` resolves in the workspace, where Core is checked out.

The pins move like any other Core pin, class `core-ref`, to the revision Core
qualified. `.l9/release-plane.yaml` `nightly_host_workflows` admits each of the
five files for the one Core workflow of its name, in any organization repository
(`tools/l9_bindings/standard_release.py`). It names no repository, because it is
public.

## Visibility

`tools/target_visibility.py` reads the host from `GITHUB_REPOSITORY`, which is the
caller. A private host runs every target of its list. A public or unreadable one
still leaves out what is not proven public, and prints counts only.

## Readers

| Reader | Where it looks |
|---|---|
| `receipt_reuse.py nightly`, `sink_reuse.py` | The repository the run belongs to. Core's trees are always read from Core. |
| `revision_decision.py`, `pr_failure_harvest.py`, `remediation_items.py` | The same |
| `l9_release/suite_receipt.py` | Core, or the repository named by `L9_NIGHTLY_HOST` |

A host's run counts as evidence only when GitHub's `referenced_workflows` of that
run names Core's nightly full suite at the Core revision its receipt states.

`release-runner.yml` does not set `L9_NIGHTLY_HOST`. Its token holds
`contents: read`, and a private host's artifacts need `actions: read` there; the
caller must grant it before Core asks for it, or no release run starts. Until
then a release of a private target runs its own test phase, as it does today.

## Known limits

- The Analyze receipt of a hosted leg has `workflow_blob: null`, and `errors` names
  the reason: `analyze_receipt.py` reads `GITHUB_WORKFLOW_REF`, which is the
  host's. No verdict reads the field.
- An open remediation item from a run in Core has another key than the item of the
  same leg in a host (the key holds the run's repository). It is never closed by
  the host's runs.
- GitHub joins the caller's job name to the called one (`sink / Nightly
  <owner>/<name>`). Core's readers accept that. The Resolver's `resolver-feedback.yml`
  looks for a job named exactly `Nightly <owner>/<name>` before it reads the sink's
  finding bundle, so a hosted sink failure becomes an event without that bundle until
  the Resolver accepts the prefix.
- A reader in another repository that names Core as the nightly's repository sees no
  private target.

Tests: `tests/workflows/test_private_nightly_host.py`,
`tests/bindings/test_standard_release.py`, `tests/tools/test_target_visibility.py`,
`tests/tools/test_receipt_reuse.py`, `tests/release_engine/test_release_test_receipt.py`.

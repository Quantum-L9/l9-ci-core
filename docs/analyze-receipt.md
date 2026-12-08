# The Analyze receipt (CORE-RECEIPT, #447)

Every job of the required check (`.l9/org-runtime-contract.yaml`
`entrypoint.required_check`, org-ci.yml's `analyze` job) uploads one machine-readable receipt. It
binds the run to the revision, suite and per-phase test counts it judged, so a consumer
(Foundation's D7 admission closure, Quantum-L9/.github#333) does not have to
read the job log. Logs expire, and they echo `REVISION` and `CORE_SHA` once per
env block, so a log is not a single unambiguous record.

## What runs

1. **`run-repository-verification`** writes the structured report to
   `RUNNER_TEMP/l9-analyze-report/`:
   - **`phases.json`**: every phase the contract plans (`setup`, `validate`,
     `check`, `test` or `test-fast`), each with its status (`pass`, `fail`,
     `not_run`) and report state. A phase after a failing one stays `not_run`.
   - **`pytest-sessions-<phase>.jsonl`**: one line per pytest session of that
     phase (`l9.analyze-pytest-session/v1`), from the `l9_analyze_report`
     plugin, which every phase runs with and which reads pytest's own hooks.
     - The plugin is loaded through `PYTEST_PLUGINS` and `PYTHONPATH`, never
       through `PYTEST_ADDOPTS`, which the test scope owns.
     - A pytest a test starts records nothing.
     - Under pytest-xdist each worker records its deselection.
     - A phase whose pytest cannot import the plugin runs again without it.
       That run decides the verdict, and that phase's counts are `unknown`.
   - **`test-scope.json`**: the phase, the scope mode, the action (`full`,
     `scoped` or `none`), the file counts and the phase status.
2. **`org-ci.yml` `Write the Analyze receipt`** runs with `if: always()`. It
   fetches Core at `github.workflow_sha` and runs
   `tools/analyze_receipt.py write`. The writer always writes a receipt; the
   step fails only when Core at that revision cannot be fetched.
3. **`Upload the Analyze receipt`** runs with `if: always()` and uses the
   pinned `actions/upload-artifact`.

Both receipt steps fail closed, like every Core step. A job whose receipt
cannot be written or uploaded is red.

## The artifact

- **Name:** `l9-core-analyze-receipt-<run_id>-<run_attempt>-<matrix_id>`. The
  `matrix_id` is `org-semgrep` on an ordinary run. Promotion-canary legs use
  `canary-<side>-<slug>`, because they share one run.
- **Files:**
  - `l9-core-analyze-receipt.json`: the receipt;
  - `phases.json`, `test-scope.json` and each `pytest-sessions-<phase>.jsonl`,
    when they exist: the raw report, also named in the receipt with their
    sha256.
- **Schema:** `l9.core-analyze-receipt/v2`
  (`.l9/core-analyze-receipt.schema.json`). To validate a receipt:
  `python3 tools/analyze_receipt.py validate <file>`.
- **Retention:** 90 days, the longest GitHub keeps an artifact. A repository
  or organization setting below 90 days shortens it. If D7 needs a run
  resolvable after 90 days, that is an operator item: copy the receipt to
  durable storage. It is not a code change.

## Fields

| Field | Source |
|---|---|
| `repository`, `run_id`, `run_attempt`, `job`, `matrix_id`, `event` | The GitHub context |
| `tested_revision` | `git rev-parse HEAD` of the checked-out workspace |
| `requested_revision` | `${{ github.sha }}` (retargeted in a canary leg) |
| `base` | The event payload (`pull_request.base.sha`, `merge_group.base_sha`, `push.before`). It is set only when the event describes the tested revision; otherwise `null` with a reason, as in a canary or nightly leg. |
| `core_sha` | `${{ github.workflow_sha }}` |
| `workflow_path`, `workflow_blob` | `GITHUB_WORKFLOW_REF`, and that file's blob in Core at `core_sha` |
| `class`, `mode` | The CI-CLASS step's outputs (no new decision) |
| `selected_suite` | `test-scope.json`. The action is `not_run` when verification was skipped, and `unknown` without a record. |
| `phases` | One entry per planned phase, in order: `phase`, `status`, `report`, `raw_report`, and `counts` summed over that phase's session lines (`collected`, `executed`, `passed`, `failed`, `errored` with collection errors included, `skipped`, `deselected`, `sessions`, `partial`) |
| `phases_reason` | Why `phases` is empty (no phase record: an action pinned before v2, a V1 contract, or skipped verification); `null` otherwise |
| `verdict` | `${{ job.status }}` at the receipt step (`pass`, `fail`, `cancelled` or `unknown`), with the verification step's typed outputs |
| `raw_report` | The attached report files and their sha256 |
| `errors` | Anything the writer could not resolve |

A phase is never left out. A phase that ran no pytest the plugin saw (it ran
no tests, or ran them with unittest, node or a container) is listed with
`counts.status: unknown` and that reason; so is a phase that did not run.
There is no total across phases: one phase's counts never stand for another's.

A phase's `counts.partial` is `true` in any of these cases:

- the suite was scoped or skipped;
- tests were deselected;
- fewer tests executed and skipped than were collected, for example a `-x`
  stop.

A session file that is unreadable gives that phase `counts.status: unknown`,
with every count `null` and a reason. Counts are never read from log text, and an
unknown is never a pass.

## Activation

- **The receipt steps:** live wherever `org-ci.yml` runs at this revision.
- **The structured report:** written by `run-repository-verification`, which
  `org-ci.yml` pins at a Core SHA (`CORE_ACTIONS_PIN`, §16). Until the pin
  advance that follows this change, the receipts record no phases, with
  `phases_reason` saying there is no phase record.

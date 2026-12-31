# Pull-request failure harvest

Record only. Nothing is forwarded to the Intelligence ingress, and no check,
ruleset, merge gate or nightly verdict reads what this writes.

Tool: `tools/pr_failure_harvest.py`. Workflow:
`.github/workflows/pr-failure-harvest.yml`. Switch:
`.l9/pr-failure-harvest.json`. Law: AGENTS.md §103.

Operator decision, 2026-12-29, verbatim: "one week of harvested events compared
against the failures I classified by hand here, before anything is forwarded.
go-ahead -> touch the intelligence repository's own campaign enabling and
improving the intelligence loop".

## Why

Only failures of Core's two nightly workflows reach the Intelligence corpus:
`core-nightly-feedback.yml` listens for them and calls the Resolver's
`resolver-feedback.yml`. A pull-request or merge-queue run of Core's check
executes in the consumer repository, so a `workflow_run` listener in Core never
sees it, and Core's organization token is not widened into `org-ci.yml`. In
Quantum-L9/Cursor-Governance alone, 98 pull-request-event runs failed from
2026-12-15 to 2026-12-29 and none became a corpus event (count given with the
decision; the gap is ledger row R-45 of `ci-operational-consumption-01`).

## What runs

Once a day at 13:23 UTC, and by dispatch (`repository`, `hours`):

| Job | What it does |
|---|---|
| `plan` | For each repository of the nightly set (`.l9/promotion-canary.json`, read through `nightly_sink.nightly_entries`) that is proven public (`target_visibility.select`, AGENTS.md §111), lists the runs of event `pull_request` or `merge_group` created in the last 24 hours that completed with `failure`. Writes the matrix and a plan record. |
| `public_targets` | Refuses the matrix unless every repository in it is proven public. The legs call a reusable workflow, so they hold no step of their own to refuse with. |
| `harvest` | One leg per run. Calls `Quantum-L9/l9-ci-debt-resolver` `resolver-feedback.yml` with `publish: false`: the Resolver acquires the run, builds its events and uploads a reduced record. It drains nothing, publishes nothing and keeps no outbox. |
| `record` | Joins the plan record, each leg's conclusion and the reduced records into one nightly record, kept 30 days as the artifact `pr-failure-harvest-record-<run id>-<attempt>`, and writes a summary table. |

- **Latest attempt only.** The runs API reports a run at its latest attempt. A
  run whose latest attempt passed is not a failure and is not listed.
- **Caps.** At most 25 runs per repository, newest first, and 100 in all; the
  total cap takes every repository's newest runs before any repository's older
  ones. Each dropped run is named with the cap that dropped it.
- **Never a zero.** A repository that cannot be listed (`http_403`, `http_404`,
  `network`, `no_token`, `unexpected_response`, `too_many_runs_to_list`) is
  `not_harvested` with that reason and carries no counts. The record's
  `complete` is then false.
- **Empty night.** With nothing to hand on, the plan writes an empty string, the
  `harvest` job is skipped by its `if:`, and `record` still writes the record.
- **Switch.** `.l9/pr-failure-harvest.json` holds `mode` (`off` or `record`) and
  `kill_switch`. `off` or a set kill switch plans nothing and reads nothing.
  `forward` is refused by the loader: forwarding is not built.

## Outside every verdict

- Triggers are `schedule` and `workflow_dispatch` only. No workflow listens for
  it, `nightly-remediation-items.yml` does not name it, and it is not a required
  check.
- A leg fails when the Resolver cannot acquire the run (incomplete or expired
  logs, an unreadable repository). A job that calls a reusable workflow takes
  neither `continue-on-error` nor `timeout-minutes`, and Core's workflow
  integrity check forbids `continue-on-error` anyway. So a failed leg makes the
  harvest run red. The other legs still run (`fail-fast: false`), `record` still
  runs, and the record names the leg and the reason. A red harvest run opens no
  remediation item: a leg that could not build is evidence the record already
  holds, not a defect of a nightly. The same holds in a repository's own night
  ([self-nightly.md](self-nightly.md)).

## Why a leg built nothing

| Reason | Meaning |
|---|---|
| `acquisition_insufficient_log_evidence` | The run's logs were incomplete or expired. |
| `acquisition_remote_operation_failed` | The Resolver could not read the run (token, network, a deleted run). |
| `acquisition_clean` | The Resolver reported the attempt clean. |
| `acquisition_without_report` | Acquisition ended without a report. |
| `evidence_ready_but_no_event_built` | Evidence was acquired and the build step produced no event. |
| `leg_<conclusion>_without_record` | The leg ended before the Resolver wrote its record; `<conclusion>` is the leg's (`failure`, `cancelled`, `not_run`, `unknown`). |

## Privacy

Core is a public repository, so its run logs, job names and artifacts are
public. Only repositories proven public are harvested (AGENTS.md §111, 2026-12-30). The plan
record counts the others in `targets_omitted`, never names them, and a record with one is not
`complete`.

- The Resolver's reduced record holds, per event, the event id, the failure
  fingerprint, five closed-vocabulary names and five counts; per run, the
  target, the acquisition state and the SDK lookup status. It holds no log
  text, path, branch name, pseudonym or free-text string
  (l9-ci-debt-resolver `docs/specs/RES-BUILD-ONLY.md`).
- `record` checks every value against its contract shape before copying it and
  refuses the whole reduced record otherwise. Only the fields above reach the
  nightly record.
- A repository is named as `owner/name`. The plan reads a run's branch and
  workflow file name from the API and writes neither to its record.
- Run ids and head commits of harvested runs appear in the leg names and in the
  called job's log.

## Known double count

One failure seen on a pull request and again at night is two corpus records
today:

- the Resolver's event id includes the evidence hashes and the attempt number,
  so each observation of a failure is its own event;
- the Intelligence record id includes the payload hash, so two events for one
  failure are two records.

`failure.fingerprint` is shared by both. The count stops being double when the
Resolver's event identity no longer depends on the observation, and the
Intelligence record identity no longer depends on the payload hash. Neither is
changed here. `compare` lists every fingerprint that carries more than one
event id across the records it is given, so the week measures how often it
happens.

## Comparing with a hand classification

```bash
python3 tools/pr_failure_harvest.py compare \
  --classification hand.tsv --records records/ --output report.json
```

`hand.tsv` is tab-separated with at least the columns `run_id` and `class`.
`records/` holds the downloaded nightly records. Per run the report says
whether it was harvested (and why not), the built categories and the agreement:

| Hand class | Agrees with | Undecidable |
|---|---|---|
| real defect | `test_failure`, `lint_failure`, `type_failure`, `compilation`, `dependency`, `configuration`, `generated_file_drift`, `security_failure` | `unsupported` |
| flake | `infrastructure` | `test_failure`, `unsupported` |
| infrastructure | `infrastructure` | `unsupported` |
| policy gate | `code_scanning_ratchet`, `security_failure` | `unsupported` |

A run agrees when any of its events' categories agrees. `flake` with
`test_failure` is undecidable: the Resolver reads one run and cannot tell a
flake from a real test failure. Any other pairing is a disagreement and is
listed. A class outside the table is `unknown_class`, never guessed.

## Switch-on evidence

Forwarding is a separate, later change. Before it is proposed:

1. seven nightly records exist;
2. every failed run in them either has a built event or a stated reason;
3. the hand classes and the event categories agree, and each disagreement is
   explained;
4. infrastructure and policy categories are filtered from what would be
   forwarded;
5. the duplicate fingerprints are resolved;
6. the operator decides.

## Where a failure was seen (2026-12-29)

The Resolver's event may carry `observed_stage` (`pull_request`,
`merge_group`, `push`, `schedule`, `manual`), derived from the failed run
itself (l9-ci-debt-resolver #142). The corpus counts by it: every figure it
already reported is default-branch only, and pre-merge occurrences are
reported beside it (l9-ci-debt-intelligence #231, ADR-INTEL-037; the corpus
host runs that commit since 2026-12-29).

`core-nightly-feedback.yml` sets `include-observed-stage: true`, so nightly
failures arrive marked `schedule` or `manual`. The harvest does not set it:
its built events are not kept or sent, and the Resolver's build-only record
names the stage of every run either way. When forwarding is decided, the
harvest caller must set it in the same change, or harvested events would count
as default-branch occurrences.

## Unknown until a private host runs it

Whether `L9_GITHUB_READ_TOKEN` can read Actions runs and logs of the private
repositories. On a private host the plan reads them with it and the legs pass
it as `L9_ACQUIRE_TOKEN`. If it cannot list runs, they are
`not_harvested: http_403` or `http_404` in the record. If it can list
runs and cannot read logs, their legs are
`acquisition_remote_operation_failed` or `leg_failure_without_record`.

## Tests

`tests/tools/test_pr_failure_harvest.py`,
`tests/bindings/test_workflow_ref_resolver.py` (`HarvestCallerTests`),
`tests/bindings/test_workflow_ref_mesh.py`,
`tests/bindings/test_core_nightly_bindings.py`,
`tests/workflows/test_phase_scope.py`.

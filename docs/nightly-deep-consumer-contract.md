# Nightly deep consumer contract

Status: contract for consumers. Nothing in a consumer repository changes
because of this document. Core admits each entry point in
[`.github/nightly/deep-entrypoints.json`](../.github/nightly/deep-entrypoints.json).

## Operator requirement (2026-11-20)

Expensive, long-running checks run once a day, at night. They run only for
repositories that changed since their last successful nightly. They do not
run on every pull request, and they do not run for every repository every
night.

## How a night runs

| Step | Owner | What happens |
|---|---|---|
| 07:17 UTC plan | Core [`org-nightly-dispatch.yml`](../.github/workflows/org-nightly-dispatch.yml) | Reads Core's registry projection and the admitted entry points, writes a plan. It reads only each repository's visibility, with the job's own token. |
| Apply | Core [`tools/nightly_apply.py`](../tools/nightly_apply.py) | **Open since 2026-11-20** (see "Opening apply" below). It dispatches each ELIGIBLE entry point through `workflow_dispatch`. The tool itself stays closed unless `L9_NIGHTLY_APPLY=open`. |
| Deep run | Consumer entry point | Admits the dispatch, then runs the heavy suite once. |
| Core itself | Core [`nightly-deep.yml`](../.github/workflows/nightly-deep.yml) | Self-scheduled at 07:17. Skips, and records why, when main's HEAD already has a successful scheduled run. |

A repository is ELIGIBLE only when all of these hold:

- it is a current registry member in Core's projection;
- it has an admitted entry point;
- its default-branch head differs from its last successful `apply` run under
  the admitted contract;
- its permission and run history read cleanly;
- the dispatch key has not been seen in the entry point's history.

An unchanged repository is SKIPPED_ALREADY_TESTED or SKIPPED_INACTIVE. A
repeat run on the same day is SKIPPED_DUPLICATE. A permission or history read
that fails is UNKNOWN_*, dispatches nothing and fails the apply run.

## Private repositories (2026-12-30)

Core is public, so its admission file, logs, step summaries and artifacts are
public. A private repository keeps its nightly and is named on none of them
(AGENTS.md §114).

- **Admission.** An entry of `private_entrypoints` holds `repository_id` (GitHub's
  numeric id) and `workflow`, and nothing else. GitHub answers 404 for that id to
  anyone who cannot read the repository. Someone who can resolves it with
  `gh api repositories/<id>`. The loader refuses a name or a contract there.
- **Contract.** Apply reads it from the entry point on the default branch, so the
  file must state exactly one `<name>-deep/v<number>`, comments included. None, or
  two different ones, dispatches nothing and fails the apply run.
- **Dispatch.** The same evidence, change gate, dispatch key and request as a
  named entry. The token is minted by `tools/nightly_apply.py` for that one
  repository id, with `actions: write` and `contents: read`, and revoked after
  use. The workflow's token action is not used, because it logs repository names.
- **Report.** The apply result has a `private_rows` entry with the repository id,
  verdict and reason. It carries no commit, key or contract.
- **A named entry whose repository is not proven public** is still dispatched the
  same way, unnamed, and its row says `by_name_not_proven_public`. A lasting read
  failure looks the same.
- **Plan.** Rows for members proven public; the rest are `withheld_count`. The
  plan cannot tell which member a private entry is, so it gives only
  `private_entrypoint_count`.
- **To admit one:** merge the entry point there first, then add its id here. An
  id that is not a member of Core's registry projection fails the apply run.

## What each consumer must expose

One workflow file, named in Core's admission entry. The recommended name is
`.github/workflows/deep-plan.yml`, which is the shape Cognitive.Engine.Graphs
already has.

| Requirement | Value |
|---|---|
| Trigger | `workflow_dispatch` only. No `schedule`, `push` or `pull_request`. |
| Inputs, all `type: string`, in this order | `expected_sha`, `utc_slot`, `deep_contract`, `dispatch_key`, `mode` |
| `run-name` (required) | `deep ${{ inputs.mode }} ${{ inputs.utc_slot }} ${{ inputs.deep_contract }} ${{ inputs.dispatch_key }}` |
| Admission before any heavy step | Refuse unless the event is `workflow_dispatch`, the ref is the default branch, `expected_sha` is 40 lowercase hex and equals `github.sha`, `utc_slot` is a calendar date, `deep_contract` is the admitted contract, and `dispatch_key` matches `^[A-Za-z0-9._:-]{8,200}$`. |
| `mode` | `plan` runs no heavy job; `apply` runs the deep suite once. |
| Concurrency | One group per slot and contract, with `cancel-in-progress: false`. |
| Permissions | `contents: read`, plus only what the suite needs. |
| Receipt | A run that concludes `success` with `mode=apply` is the successful nightly for its `head_sha`. |

The `run-name` is load-bearing. Core reads `display_title` to find the last
successful `apply` and the keys already used. Without it, history is unknown
and the repository is never dispatched.

Core sends `dispatch_key` as `nd1-` followed by 40 hex characters. That is a
digest of organization, repository id, slot, entry point and contract. It
fits the bounded-token check that Cognitive.Engine.Graphs and
Enrichment.Inference.Engine already enforce.

The deep entry point may also host the scans that consumers schedule today
(CodeQL, SBOM and licence scans, Scorecard). It runs them as extra jobs
behind the same admission, so they too run only on a changed night.

## Per-repository status and the schedules the entry point replaces

Inventory read on 2026-11-20 at each default-branch head:

| Repository | Head |
|---|---|
| Cursor-Governance | `7921359` |
| Cognitive.Engine.Graphs (CEG) | `e1ccd1b` |
| Enrichment.Inference.Engine (EIE) | `4324e0d` |
| `.github` | `e872212` |

"Replaces" means the schedule becomes redundant once the entry point is
admitted, apply is open and a deep run has been observed. **No schedule is
retired before CURSOR_CANARY_PASS.**

### Quantum-L9/l9-ci-core (admitted, `scheduling: self`, `core-deep/v1`)

- Entry point: `nightly-deep.yml`. It is now change-gated by its receipt.
- It replaces nothing else. Core has no other heavy schedule.

### Quantum-L9/Cognitive.Engine.Graphs (admitted, `ceg-deep/v1`)

- Entry point `.github/workflows/deep-plan.yml` already conforms: it is
  dispatch-only, has `run-name`, and checks `ceg-deep/v1` and the bounded key.
- Replaces:
  - `codeql.yml`, weekly Mon 06:00. It has no `workflow_dispatch` today, so
    its analysis must move into the deep entry point or gain dispatch.
  - `supply-chain.yml` schedule, weekly Mon 03:00: Scorecard, licences and
    SBOM. `dependency-review` stays on pull requests.
  - `docs-code-sync.yml` schedule, weekly Mon 00:00. Its PR trigger stays.
- Projected: Core's projection was regenerated from `.github@08b2d07`, so
  CEG is a member, and the plan records it as SKIPPED_APPLY_CLOSED.

### Quantum-L9/Enrichment.Inference.Engine (admitted, `eie-deep/v1`)

- Entry point `.github/workflows/ci.yml` (`deep-admit` → `integration`).
  Observed 2026-12-17 (EIE main `bf904a5`; Core dispatch run 49742600709):
  - it is dispatched and its deep apply runs, the converge e2e included (EIE
    run 49742645652, `Run converge e2e`: success);
  - it had no `run-name`, so `history_from_runs` (`tools/nightly_apply.py`)
    found no successful `apply` and the unchanged head was dispatched every
    night (2026-12-12 to 2026-12-16, reason `code_push`).
    Quantum-L9/Enrichment.Inference.Engine#595 adds the title on
    `workflow_dispatch`;
  - concurrency is keyed on the event and, for a dispatch, the run id, with
    `cancel-in-progress` off for dispatches, so a push no longer cancels a
    deep run;
  - still open: its inputs are optional and `mode` is free text.

  A separate `deep-plan.yml` remains the way to close the last item.
- Replaces:
  - `codeql.yml`, weekly Mon 04:00. It has no `workflow_dispatch` today.
  - `supply-chain.yml` schedule, weekly Mon 03:00: licences, SBOM and the
    GPL/AGPL scan. `dependency-review` stays on pull requests.
- Projected, as CEG.

### Quantum-L9/Cursor-Governance (admitted 2026-11-20, retired 2026-12-08)

- Its entry point was `.github/workflows/sonarcloud.yml`
  (`cursor-governance-deep/v1`). Cursor-Governance retires SonarCloud
  (CG#1655, CL4=A), so Core no longer dispatches it: the entry is gone from
  `deep-entrypoints.json`, and
  `tests/workflows/test_org_nightly_dispatch.py::SonarDispatchRetiredTests`
  fails if any admitted entry point is a Sonar workflow again.
- Cursor-Governance has no admitted deep entry point now. Re-admitting it
  means a `deep-plan.yml` that meets this contract, as for the other
  repositories.

### Quantum-L9/l9-ci-debt-intelligence, l9-ci-debt-lsp, l9-ci-debt-resolver (admitted 2026-11-24, `dispatch`)

- Entry point `.github/workflows/deep-plan.yml` in each repository: dispatch
  only, the five string inputs in contract order, the contract `run-name`, SHA
  and key admission before any heavy step, `mode=plan` running nothing,
  `mode=apply` running `make setup` then `make test` under the v2 facade.
- Contracts: `intelligence-deep/v1`, `lsp-deep/v1`, `resolver-deep/v1`.
- Replaces the former `l9-nightly.yml` call to `nightly.yml@0d3d8d3`. That pin is
  dead: the called workflow was invalid for every caller (its `analyze` job
  granted `checks: write` above its own workflow-level grant) and has since been
  removed from Core main, where `nightly-deep.yml` is Core's own self-test and
  carries no `workflow_call` trigger.
- Semgrep analysis is not part of these entry points. It stays in
  `l9-analysis.yml`, which runs on pull requests and main; mixing SARIF analysis
  into the nightly is what forced `checks: write` and `security-events: write`
  into the nightly caller in the first place.

### Quantum-L9/l9-assurance, l9-harness, l9-observability-core (admitted 2026-11-24, `dispatch`)

- Entry point `.github/workflows/deep-plan.yml` in each repository: dispatch
  only, the five string inputs in contract order, the contract `run-name`, SHA
  and key admission before any heavy step, `mode=plan` running nothing,
  `mode=apply` running the repository's locked uv sync and its pytest suite.
- Contracts: `assurance-deep/v1`, `harness-deep/v1`,
  `observability-deep/v1`.
- Replaces the former `l9-nightly.yml` call to `nightly.yml@0d3d8d3` in all
  three. It is the same dead pin the debt repositories carried: the called
  workflow was invalid for every caller and has been removed from Core main.
- Suites: `uv sync --locked --no-build --extra dev` then `uv run pytest`
  (assurance); `uv sync --locked --group dev` then `uv run pytest` (harness);
  `uv sync --locked --extra dev` then `uv run pytest` (observability-core).
- Analysis is not part of these entry points. `l9-assurance` keeps its
  `l9-analysis.yml` on the Core main pin. `l9-harness` and
  `l9-observability-core` carry no per-repository analysis workflow; whether
  the organization's required-workflow ruleset covers them is an
  organization-admin question, not a repository one, and nothing here asserts
  an answer to it.

### Quantum-L9/Constellation.Gate (admitted 2026-12-01, `dispatch`, `gate-deep/v1`)

- Entry point `.github/workflows/deep-plan.yml`, owned and shipped by the Gate
  CTO in one Gate pull request: dispatch only, the five string inputs in
  contract order, the contract `run-name`, SHA and key admission before any
  heavy step, `mode=plan` running nothing, `mode=apply` running Gate's deep
  suite once. Concurrency is one group per slot and contract with
  `cancel-in-progress: false`; permissions are `contents: read` plus only what
  the suite needs, with no `checks: write` and no `security-events: write`.
- Contract: `gate-deep/v1` (operator decision M2 = A, 2026-12-01).
- Suite: Gate's choice, recorded by its pull request. SARIF analysis stays in
  Gate's pull-request and main analysis, not in the nightly.
- Replaces `.github/workflows/l9-nightly.yml`, the call to the dead
  `nightly.yml@0d3d8d3` pin. Every run since 2026-09-06 ended in a startup
  failure (87 runs), so Gate had no nightly at all. The same Gate pull request
  deletes it and carries no `uses: Quantum-L9/l9-ci-core/...` reference.
- Merge order: Gate's pull request first, then this admission.
  [`tools/nightly_apply.py`](../tools/nightly_apply.py) `_read_permission`
  reads a missing entry point (404) as `permission=denied`, which is
  UNKNOWN_PERMISSION: it dispatches nothing and fails the apply run for every
  consumer. `L7GateAdmissionTests` in
  [`tests/workflows/test_org_nightly_dispatch.py`](../tests/workflows/test_org_nightly_dispatch.py)
  pins that behaviour.
- Projected: Gate is a member of Core's registry projection.
- Proof stays NOT_RUN until observed: a scheduled apply that lists Gate as
  DISPATCHED, followed by a Gate `deep apply` run concluding `success`.

### Quantum-L9/l9-pr-repair (admitted 2026-12-05, `dispatch`, `pr-repair-deep/v1`)

- Entry point `.github/workflows/deep-plan.yml`, shipped by l9-pr-repair #104
  (merged, head `58e7563`): dispatch only, the five string inputs in contract
  order, the contract `run-name`, SHA and key admission before any heavy step,
  `mode=plan` running nothing, `mode=apply` running the suite once.
  Concurrency is one group per slot and contract with
  `cancel-in-progress: false`; permissions are `contents: read` only.
- Contract: `pr-repair-deep/v1`.
- Suite: `uv sync --locked --no-build` then `make test`, the repository's
  make-v2 facade whole-suite phase.
- Replaces `.github/workflows/l9-nightly.yml`, the call to the dead
  `nightly.yml@0d3d8d3` pin, which the same l9-pr-repair pull request deleted.
- Merge order: l9-pr-repair #104 first (merged), then this admission, so
  `_read_permission` never sees a missing entry point.
- Projected: l9-pr-repair is a member of Core's registry projection.
- Proof stays NOT_RUN until observed: a scheduled apply or dispatch that lists
  l9-pr-repair as DISPATCHED, followed by an l9-pr-repair `deep apply` run
  concluding `success`.

### Quantum-L9/.github (no entry point, none needed)

Every schedule is an organization-wide, time-based governance check. None
runs tests or a change-gated scan, so none is replaced:

| Workflow | Schedule |
|---|---|
| `audit-pins-org.yml` | monthly, 15th 12:00 |
| `enforce-policies.yml` | weekly, Wed 13:00 |
| `governance-report.yml` | weekly, Mon 13:23 |
| `preflight-scheduled.yml` | monthly, 1st 10:00 |
| `registry-completeness.yml` | daily, 05:41 |
| `secret-drift.yml` | weekly, Tue 06:17 |
| `stale.yml` | weekly, Mon 08:17 |
| `sync-labels-all.yml` | weekly, Mon 09:30 |

### Repositories outside the organization

The planner skips them as `outside_organization`. Their own nightlies are
unaffected.

## Opening apply (operator decision, taken 2026-11-20)

The operator opened apply on 2026-11-20 (relayed by the CTO, App confirmed):

1. The credential is the `l9-nightly-dispatch` GitHub App (installed on the
   organization; actions read/write, contents read, metadata read). Its ID is
   repository variable `L9_NIGHTLY_APP_ID` and its key repository secret
   `L9_NIGHTLY_APP_PRIVATE_KEY` in `Quantum-L9/l9-ci-core`. No PAT is used.
2. `org-nightly-dispatch.yml` job `apply` (on the schedule, or a dispatch with
   `mode: apply`) mints an installation token scoped to the admitted
   `dispatch` repositories proven public alone with `actions: write` and `contents: read`,
   and runs `python3 tools/nightly_apply.py apply` with
   `L9_NIGHTLY_APPLY=open` and the token in `L9_NIGHTLY_DISPATCH_TOKEN`.
   `tests/workflows/test_nightly_apply.py` fails if any other workflow does
   either, or if the token is not App-minted. Since 2026-12-30 the same step
   also holds the App key, for "Private repositories" above.
3. Keep Core's registry projection current
   (`tools/project_required_repositories.py --ref main --check`), so every
   admitted consumer is a member.

The test changes this decision required, and no more:
`tests/workflows/test_nightly_apply.py` moved from "no workflow opens apply"
to "exactly `org-nightly-dispatch.yml` opens apply, with an App-minted token,
and its only secret is the App key"; `tests/workflows/test_org_nightly_dispatch.py`
expects the `apply` mode and keeps the plan job credential-free.

Apply only dispatches. It never merges, never checks out a consumer and
never runs a suite itself.

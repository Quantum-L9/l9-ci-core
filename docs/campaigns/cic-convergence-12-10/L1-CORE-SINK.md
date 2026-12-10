# L1-CORE-SINK — Core nightly findings sink (campaign cic-convergence-12-10)

Brief-SHA256: af116043a923cb667fcdde5cce82409b13c726c6820c8ef52676cd1850a54c22
(sha256 of the brief's text from `Brief-Kind: builder` through its NON-GOALS
section, as dispatched to this lane.)

Lane repository: `Quantum-L9/l9-ci-core`, base `main` @ `7a5f8e8`.
Authority: `l9.projection/coding-agent-execution@1`, bundle `acbd296b0714`,
`Quantum-L9/.github` @ `55eb7aad` (ADMITTED_AND_CURRENT).

## Write paths (named before editing)

- `tools/nightly_sink.py`: the `publish` step `nightly-sink.yml` runs
  (`python3 -I tools/nightly_sink.py publish …`). It owns the SARIF upload and
  the ratchet.
- `tests/tools/test_nightly_sink.py`: that module's tests.
- This file.

`nightly-sink.yml` is generated (`tools/nightly_sink.py render`) and is not
changed: the defect is not in the rendered steps.

## Root cause of run 48508904847 (schedule, head `8380b29e40`)

Five jobs ran. Four failed, in two independent classes.

### A. SARIF rejected: `l9-ci-core`, `l9-ci-sdk`

Job 149021852125 (`Nightly Quantum-L9/l9-ci-core`), step "Upload SARIF to code
scanning":

```
2026-12-10T08:56:21.8362410Z ##[error]nightly sink: code scanning rejected upload 91ee7e60-f477-11f1-90f7-80856da72852: ['CodeQL analyses from advanced configurations cannot be processed when the default setup is enabled']
```

Job 149021851969 (`l9-ci-sdk`) fails identically (upload
`848b7142-f477-11f1-8eff-f472681d5820`).

Classification (rule 95):

1. **Environment defect (the gate).** CodeQL default setup is `configured` on
   `Quantum-L9/l9-ci-core` (`GET code-scanning/default-setup`: `configured`,
   languages `actions,python`). `docs/codeql-check.md` (operator decision
   2026-11-21) makes the org-wide `CodeQL` check the single CodeQL owner, and
   names migration step **(c)**, "default setup off", as an operator action.
   Until (c) is done on a repository, its night is red by design. The
   `l9-ci-sdk` default-setup state is not readable from this session (HTTP
   403); the identical rejection is evidence that it is enabled. UNKNOWN until
   read.
2. **Product defect (Core, fixed here).** Default setup does not refuse at the
   POST. GitHub accepts the upload (HTTP 202) and fails it during processing.
   `publish()` tolerated a refused `codeql-*` upload only at the POST. A
   processing rejection raised immediately, so every category sorted after
   `codeql-*` (gitleaks, Semgrep instances, sha-pins…) was never published.
   That breaks the documented contract ("the sink then publishes every other
   category first and fails the night naming the refused CodeQL categories").
3. **Why the existing skip did not fire.** `skip_default_setup_codeql` reads
   `GET /repos/{r}/code-scanning/default-setup`. That endpoint needs the GitHub
   App permission **Administration: read** (docs: "Permissions required for
   GitHub Apps", Administration). The sink mints its App token with
   `security-events: write`, `issues: write` and `contents: read` only. The read
   therefore fails, `codeql_default_setup` returns None, and by design nothing is
   skipped (fail closed). No `NOT_RUN codeql-upload` line appears in the job log.
   Granting the App Administration: read is an org/App-admin change and is not
   made here.

### B. Ratchet failed: `Cognitive.Engine.Graphs`, `Cursor-Governance`

Both jobs uploaded every category (`status: complete`) and failed in "Update
the nightly findings issue and apply the ratchet":

```
2026-12-10T08:59:12.1573715Z ##[error]ratchet failed: a tool's open count rose, or the dependency audit is incomplete, and the central finding-waiver ledger does not cover it (issue #642)
2026-12-10T09:06:01.8567732Z ##[error]ratchet failed: a tool's open count rose, or the dependency audit is incomplete, and the central finding-waiver ledger does not cover it (issue #1131)
```

Classification: **not a Core defect**. These are true rises in consumer code,
and the ratchet's verdict is correct. No baseline is reset or raised.

| Repository | Category | Rise | Red finding(s) | Disposition | Owner |
|---|---|---|---|---|---|
| `Cognitive.Engine.Graphs` | `codeql-actions` | 11 → 12 | #1197 `actions/unpinned-tag` (medium), `.github/workflows/nightly.yml` | fix in the consumer: pin the action by SHA | CEG owners |
| `Cursor-Governance` | Semgrep (held together: snapshot predates per-category baselines, `_judge_migration`) | 35 → 74 | 37× `L9-PYTHON-BROAD-EXCEPT`, plus `dangerous-subprocess-use-tainted-env-args` and others, listed under "New" in issue #1131 | fix in the consumer | Cursor-Governance owners |

In the Cursor-Governance verdict, `typescript` and the consumer category carry
`rose: true` with zero open alerts. That is the documented migration behaviour
(`"rose": rose and held`): the held categories are judged together once. It is
not a separate defect.

`l9-ci-core` and `l9-ci-sdk` never reached the ratchet (class A), so whether
they pass it is UNKNOWN.

## Change

`tools/nightly_sink.py`: `_await_processing` raises `UploadRejected` (a
`SinkError`) for `processing_status: failed`. `publish()` treats that rejection
of a `codeql-*` category the same as a POST refusal: the other categories still
publish, then the night fails naming the refused category. Any other category's
rejection still fails at once. This removes acceptance blocker "SARIF upload
accepted" for every non-CodeQL category on repositories with default setup on.

Tests: `test_a_codeql_upload_rejected_in_processing_fails_after_the_others` and
`test_any_other_upload_rejected_in_processing_still_fails_at_once`. Both fail at
base `7a5f8e8` and pass with the change. Module: 122 passed, 1 skipped (no
`bandit` executable on PATH, a pre-existing documented skip).

## What stays red, and the single unblocking step

The night cannot be green from Core alone:

- **Operator (setting):** turn CodeQL default setup off on
  `Quantum-L9/l9-ci-core` and `Quantum-L9/l9-ci-sdk`. Path: Settings → Code
  security → Code scanning → CodeQL analysis → "⋯" → Disable CodeQL. This is
  `docs/codeql-check.md` step (c).
- **Consumers:** fix CEG #1197 and the Cursor-Governance rise above, in those
  repositories.

Acceptance "a `workflow_dispatch` run concludes success" is NOT MET until both
are done.

## Decisions, escalations and Foundation semantics (CTO directive, AUTONOMY-001..003)

Decisions resolved without escalation (evidence-determined):

- **Who owns CodeQL.** The org-wide `CodeQL` check owns it, not default setup.
  `docs/codeql-check.md` (operator decision 2026-11-21) settles this, so no new
  ownership design was proposed.
- **Fix location.** The processing-rejection defect is fixed in Core's
  `publish()`, the existing authoritative owner of the upload contract, with
  the minimum change. No consumer override and no new pipeline.
- **No App permission change and no default-setup probe redesign.** Making the
  skip fire would need GitHub App Administration: read, a permission-ceiling
  change. The documented path, step (c), removes the cause instead.
- **Ratchet verdicts stand.** The CEG and Cursor-Governance rises are real
  consumer findings. No baseline was reset, raised or waived: a blanket waiver
  of 39+ alerts would have no justification.
- **The `rose: true` on empty categories is not a defect.** The
  `_judge_migration` docstring documents it.

Escalations, and why investigation cannot resolve them:

- **CTO-BLOCKER (reserved admin setting):** disable CodeQL default setup on
  `l9-ci-core` and `l9-ci-sdk`. It is a repository setting, outside agent
  authority.
- **CTO-QUESTION (cross-repo dependency):** the fixes for CEG #1197 and the
  Cursor-Governance Semgrep rise live in those repositories, outside this
  lane's write paths.

Foundation semantics that removed ambiguity:

- **L9-UNKNOWN-001:** an unreadable default-setup state stays unknown, and
  nothing is skipped on it. `l9-ci-sdk`'s state is recorded as UNKNOWN, not
  inferred as fact.
- **L9-VALIDATION-001 / L9-CORRECTNESS-001:** the ratchet's criteria are not
  relaxed to obtain green.
- **L9-AUTH-001/002:** the sink's capability to upload does not authorize
  widening its token permissions.

Genuine semantic gaps: none found. The contract in `docs/codeql-check.md` was
already complete; the code did not meet it for processing-time rejections.

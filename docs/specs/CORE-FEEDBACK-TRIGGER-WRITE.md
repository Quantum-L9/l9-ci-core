# CORE-FEEDBACK-TRIGGER-WRITE — lane spec

Campaign `CI-CONSTELLATION-OPERATIONAL-CONVERGENCE` revision 4, amendment A3, CTO-CORE pool.
Brief-SHA256: `089ebc7b8ffd2cce917e0c168092e27983ad74ba9dd4c2bbaab8795673499e99`.
Authority: operator decision FW-D20 (2026-12-09): "3. Proceed with the feedback trigger. Reuse existing
organization secrets if available. If provisioning is necessary, identify the exact missing configuration and
unblocker. Never expose secret values."
Design: Quantum-L9/Cursor-Governance#1744,
`docs/campaigns/12-03-26/ci-constellation-operational-convergence-v4/evidence/CORE-FEEDBACK-TRIGGER-DESIGN-2026-12-09.md`
(option A, finding F1). Residual closed: FW-D7 — no listener invokes resolver feedback when a Core nightly
findings sink run fails.

## Lane paths

- `.github/workflows/core-nightly-feedback.yml` (new)
- `tests/workflows/test_phase_scope.py` (one `EXPECTED_WORKFLOWS` entry, F1; plus the listener's tests)
- `docs/specs/CORE-FEEDBACK-TRIGGER-WRITE.md` (this spec)

## Requirements

1. The workflow triggers only on `workflow_run` of workflow `Nightly findings sink (Core)` (the `name:` of
   `nightly-sink.yml`), `types: [completed]`.
2. The calling job is gated on `github.event.workflow_run.conclusion == 'failure'`, in conjunction with
   `github.event.workflow_run.event` being `schedule` or `workflow_dispatch` (master ruling FW-M6 on auditor finding A-1, #477; a failed nightly run started by any other event must not fire feedback:
   `workflow_run` matches by workflow name only and the triggered run holds Core's secrets, so a fork pull
   request adding a workflow with the sink's name must not reach the Resolver call; the real sink runs only on
   those two events).
3. Workflow permissions are exactly `contents: read` and `actions: read`; the job adds none.
4. The job is `uses: Quantum-L9/l9-ci-debt-resolver/.github/workflows/resolver-feedback.yml@af24165e6c89b822f80763751109040fe893bc20`
   (full SHA), with `run-id: ${{ github.event.workflow_run.id }}` and
   `attempt-number: ${{ github.event.workflow_run.run_attempt }}`.
5. Secrets `L9_FEEDBACK_TOKEN` and `L9_FEEDBACK_PSEUDONYM_KEY` are passed explicitly by name (no
   `secrets: inherit`, no values anywhere).
6. `tests/workflows/test_phase_scope.py` `EXPECTED_WORKFLOWS` gains exactly one entry,
   `core-nightly-feedback.yml`. Every existing Core workflow test (phase scope, external action pins, workflow
   permissions, inventory) passes.
7. `CoreNightlyFeedbackTests` (and the auditor's `CoreNightlyFeedbackAuditTests`) in `tests/workflows/test_phase_scope.py` asserts 1–5, that the trigger string
   equals `nightly-sink.yml`'s `name:` (the generated name is coupled), and that the workflow has no
   `workflow_call` or `workflow_dispatch` trigger. They fail without the file and pass with it.
   `is_sink_event_gate` checks requirement 2: known-good tests pass for the exact gate (either event order,
   any whitespace); known-bad tests require it to refuse a missing event gate, a single event, another event
   (`pull_request`, `push`), a top-level `||` that bypasses the conjunction, a dropped failure gate, and a
   `!=` exclusion in place of the allow-list.

## Prohibited

Edits to `.github/workflows/nightly-sink.yml`, `org-nightly-dispatch.yml`, `central-semgrep.yml` or any path
outside the lane paths; touching Core PRs #451/#454/#465/#470 (FW-D10); printing, requesting or committing any
secret value; workflow dispatch.

## D19 statement

> "if any changes to l9-ci-core will make downstream consumers fail ci or need a version bump or repin DO NOT DO IT"

The diff adds one Core-only workflow with a `workflow_run` trigger and no `workflow_call`, so no consumer can call
or pin it, and nothing references its path. `org-ci.yml`, the reusable workflows, the composite actions, the
`install-consumer-ci@v2` facade, the schemas, tags and pins are untouched. No required check, input, output,
facade, tag or pin changes, so no consumer CI fails and no consumer needs a version bump or repin. The
`EXPECTED_WORKFLOWS` entry is a Core-internal test. D19 holds.

## Called-workflow secret contract (Resolver `af24165e`, `RESOLVER_REF f0992088`)

Repinned from `989def38` / `858d42f5` by lane INT-CORE-RESOLVER
(`docs/campaigns/ci-fr01/lanes/INT-CORE-RESOLVER.md`); the called workflow's inputs and secrets are unchanged.

- `resolver-feedback.yml:35-39`: both `L9_FEEDBACK_TOKEN` and `L9_FEEDBACK_PSEUDONYM_KEY` are
  `required: true`; header L14-16 says "repository or organization secrets".
- An empty `L9_FEEDBACK_PSEUDONYM_KEY` fails the "Build feedback event" step: `cli.py:757` exits non-zero
  when the key is under 32 bytes. An empty `L9_FEEDBACK_TOKEN` fails "Publish feedback": `cli.py:676`
  raises `feedback token environment variable L9_FEEDBACK_TOKEN is missing`. Neither path sends an event; the
  listener run goes red in Core only (not a required check, no consumer effect).
- Both steps run only when acquisition found usable evidence (`steps.acquire.outputs.usable == 'true'`).
- The pseudonym key must equal the value Intelligence's listener uses, or Core events carry a different
  repository pseudonym scheme.

## Secret availability to Core

UNKNOWN. REST reads of `repos/Quantum-L9/l9-ci-core/actions/secrets`,
`…/actions/organization-secrets` and `orgs/Quantum-L9/actions/secrets` were refused by this session's proxy
(HTTP 403). Intelligence's listener passes them with `secrets: inherit`
(`l9-ci-debt-intelligence@31a8da77` `.github/workflows/resolver-feedback-listener.yml:39`), which does not
reveal whether they are organization or repository secrets. If they are not available to Core, the missing
configuration is: secrets `L9_FEEDBACK_TOKEN` and `L9_FEEDBACK_PSEUDONYM_KEY`, either as organization secrets
whose visibility includes `l9-ci-core` or as Core repository secrets, with the values Resolver/Intelligence use
(pseudonym key equal to Intelligence's). Unblocker: an organization admin.

# SDK-PIN-RECONCILE-2 — analyze-semgrep output reconciled to the single SDK default

Campaign `ci-core-pec-2026-12`, task `TASK-002`. Change commit `55e7e70`
("pec: analyze-semgrep output") on branch `pec/w0/task-002`.

## What changed and why

### Why

Operator decision M13 PIN-1 (`d10967b`, "feat(sdk-pins): one hand-written SDK
revision, rendered mirrors with --check") made
`.l9/sdk-compatibility.yaml` `default.revision` the only hand-written copy of
the default `l9-ci-sdk` revision, and added `tools/render_sdk_pins.py`, whose
render rewrites every mirror from that manifest and whose `--check` fails
self-CI on a drifted literal.

That first pass registered twelve single-line mirrors (provision-sdk
`action.yml`, `provision.py`, `lock_runtime.py`, `.l9/artifact-protocol.yaml`,
`.l9/architecture.yaml`, `sdk-contract-check.yml` ×2, the `central-semgrep.yml`
scan fallback, and four test constants) plus the two generated workflows
(`nightly-sink.yml`, the promotion canary's head side). Three SDK-revision
literals were left out of the mirror set:

- `.github/workflows/analyze-semgrep.yml` — the
  `sdk-revision: ${{ inputs.sdk-revision || '…' }}` fallback;
- `.github/workflows/publish-analysis.yml` — the `sdk-revision` input
  `default:`;
- `.github/workflows/publish-sarif.yml` — the `sdk-revision` input `default:`.

All three still carried the superseded revision
`bc678190582694f6efee08b6b7ea39be7e09bd5c`, while the manifest default (and
the central scan) had advanced to
`7de738e9d33193f2ca72bbd6f8de4d1b92f5011c` (ci-core-analyze-01 L9b). A literal
outside the mirror set does not follow a future advance, so these three would
silently diverge again. This task closes that drift.

### What changed

- `.github/workflows/analyze-semgrep.yml` — the `sdk-revision` fallback now
  names `7de738e9d33193f2ca72bbd6f8de4d1b92f5011c`.
- `.github/workflows/publish-analysis.yml` — the `sdk-revision` input
  `default:` now names `7de738e9d33193f2ca72bbd6f8de4d1b92f5011c`.
- `.github/workflows/publish-sarif.yml` — the `sdk-revision` input `default:`
  now names `7de738e9d33193f2ca72bbd6f8de4d1b92f5011c`.
- `tools/render_sdk_pins.py` — three new `Mirror` entries anchor those three
  literals, so `render_sdk_pins.py` rewrites them and `--check` guards them.
- `tests/tools/test_render_sdk_pins.py` —
  `test_check_names_each_new_sdk_default_when_it_drifts` proves `--check`
  names each of the three when it drifts.

The manifest, the SDK revision itself, and the runtime lock are unchanged;
`requirements.txt` is byte-identical, so `requirements_sha256` is unchanged.

## Tool commands run

- `python3 tools/render_sdk_pins.py` — the render that rewrote the three
  workflow mirrors from the manifest default (one manifest edit plus one
  render). Render mode writes, so it was run by the change author; this task
  re-verifies the result read-only below.
- `python3 tools/render_sdk_pins.py --check` — verifies every mirror renders
  the manifest default, never writes; `self-ci.yml` runs it in the lint job.
  It exits 0 ("every SDK revision mirror renders .l9/sdk-compatibility.yaml
  default 7de738e9d33193f2ca72bbd6f8de4d1b92f5011c") when the three literals
  name the manifest default, and 1 naming each drifted `path:line` otherwise.
- `grep -q "Hosted receipt" docs/campaigns/ci-core-pec-2026-12/SDK-PIN-RECONCILE-2/REPORT.md`
  — the acceptance validation for this report.

## Hosted receipt

CI on the PR head is UNKNOWN until it runs. No pull request has been created
and no hosted (GitHub Actions) run has executed for branch `pec/w0/task-002`
head `55e7e70`; remote mutation is denied for this task, so nothing has been
pushed or opened. The hosted check status therefore does not exist yet and is
UNKNOWN, not pass or fail.

# L4 — nightly sink: log the refusal, bound the rolling-issue body (F5)

**State: released by the master (2026-12-01T12:1xZ).** Tests first, written by
the auditor; the builder implements; the auditor audits the exact head.

## Problem (EVIDENCE F5)

Nightly sink run 46611383828, job 142517315924 (Cognitive.Engine.Graphs):
`nightly sink: cannot open the rolling issue (HTTP 422)` from
`_upsert_issue` (`tools/nightly_sink.py:771-791`). The sink discards GitHub's
response body, so the cause is not provable from the log. Hypothesis, **not
asserted**: the rendered body exceeds GitHub's 65,536-character issue-body
limit. This lane's first deliverable is the logged response body, which proves
or refutes that.

## Objective

1. Every non-success response from the issue endpoints (`POST …/issues`,
   `PATCH …/issues/{n}`, `POST …/issues/{n}/comments`) is reported with GitHub's
   response body (its `message` and `errors`, bounded, never a token) in the
   `SinkError` text.
2. The body `render` produces for the rolling issue is at most 65,536
   characters. When the full body would exceed it, the human-readable listing
   is truncated with an explicit marker naming how many entries were omitted
   and where the full set is (the run URL / code-scanning).
3. The machine snapshot (`<!-- l9-nightly-snapshot {...} -->`, read back by
   `snapshot_of`, `SNAPSHOT` at `:63`) and `ISSUE_MARKER` are never truncated
   or altered; the next night's ratchet reads exactly what it reads today.
4. If the snapshot plus the markers alone would exceed the limit, the sink
   fails closed with a named `SinkError` (no partial snapshot is written).
5. Fail-closed stays: a sink that cannot open or update its issue still fails
   the job.

## Exclusive write paths

- `tools/nightly_sink.py` (the issue upsert, comment and `render` paths only)
- `tests/tools/test_nightly_sink.py` (and new test files under `tests/tools/`)

`.github/workflows/nightly-sink.yml` is a render of the tool; if a repository
gate requires re-rendering it, name the regenerated file in the PR body.

## Acceptance criteria (failing tests first, by the auditor)

1. POST /issues → 422 with body `{"message": "Validation Failed", "errors": [...]}`
   → `SinkError` text contains `HTTP 422`, `Validation Failed` and the error
   entries; same for PATCH and the comment POST.
2. A response body containing a token-like string is not echoed verbatim
   beyond the bounded excerpt rule the builder states (no secret material).
3. An alert set whose full render exceeds 65,536 characters → body ≤ 65,536,
   contains the truncation marker with the omitted count, and `snapshot_of(body)`
   equals the snapshot of the untruncated render.
4. A render under the limit is byte-identical to today's (`render` unchanged
   for small sets).
5. Snapshot alone over the limit → named `SinkError`, nothing posted.
6. Existing `tests/tools/test_nightly_sink.py` stays green unweakened.

## Proof the CTO runs after merge

The next scheduled `nightly-sink` run on Core `main` (or none, if not
dispatched — dispatch is not authorized): the Cognitive.Engine.Graphs job
either opens its issue, or fails with the logged GitHub reason. Either outcome
settles the hypothesis.

## Non-goals

No change to the ratchet, the waiver ledger, the SARIF/CodeQL path, the
attestation workflow or any consumer; no dispatch of the sink.

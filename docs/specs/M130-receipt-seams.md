# M130 receipt seams — lane spec

Campaign `CI-CONVERGENCE-2026-12-13`. Spec only: this document carries no code.
Authority: CTO directive MC-A309 item 2, recording the approval in MC-A225 item 5.
Evidence base: W1 (Quantum-L9/Cursor-Governance#2139 @afaacd8d).

## Status

Approved (MC-A225 item 5). Executes after WP2 item 5.

## Intent (verbatim, MC-A309)

> M130 receipt seams. Status: approved (MC-A225 item 5); executes after WP2 item 5. Seam 1, producer sidecar
> attribution: the Analyze receipt v4 schema stays CLOSED. Attribution fields (core_sha, consumer head_sha,
> tested merge revision, selection authority, completeness status, omission ids) are written to a SIDECAR file
> beside the receipt artifact, with a schema of its own. The receipt is unchanged and its digest is referenced
> from the sidecar. Seam 2, same-repo listener: a SEPARATE same-repo workflow, triggered on completion of
> PR-path Analyze runs, runs the Resolver acquisition and shadow evaluation (Assurance) on the PR-path receipt
> plus sidecar. It is non-blocking and changes no enforcement. The existing nightly listener keeps its A-1
> tests (no pull_request trigger). Acceptance: the sidecar validates against its schema and binds the receipt
> digest; the listener runs on a real PR-path Analyze completion with a recorded run id; replay writes nothing
> new; there is no duplicate execution of tests. Evidence base: W1 (Cursor-Governance#2139 @afaacd8d).

## Seam 1 — producer sidecar attribution

- The Analyze receipt v4 schema stays closed. No field is added to the receipt.
- A sidecar file is written beside the receipt artifact and validates against its own schema.
- Sidecar fields: `core_sha`, consumer `head_sha`, tested merge revision, selection authority, completeness
  status, omission ids.
- The receipt bytes are unchanged; the sidecar references the receipt by digest.

## Seam 2 — same-repo listener

- A separate same-repo workflow, triggered on completion of PR-path Analyze runs.
- It runs Resolver acquisition and the shadow evaluation (Assurance) on the PR-path receipt plus sidecar.
- Non-blocking; it changes no enforcement.
- The existing nightly listener is untouched and keeps its A-1 tests (no `pull_request` trigger).

## Acceptance

1. The sidecar validates against its schema and binds the receipt digest.
2. The listener runs on a real PR-path Analyze completion, with the run id recorded.
3. Replay writes nothing new.
4. No test is executed twice.

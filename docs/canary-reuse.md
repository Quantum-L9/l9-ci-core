# The promotion canary's reuse shadow (2026-12-22)

CI-SELECTIVE-REUSE-01 P2 L-E. Gate A confirmed by the founder 2026-12-22. The reuse
law is docs/receipt-reuse.md. This is a **shadow**: every leg runs, and AGENTS.md §76
("a leg always verifies") still holds.

After the verdict, the job `Canary reuse (shadow, no verdict)` runs
`tools/canary_reuse.py record`. The verdict neither waits for it nor reads it.

## What it compares

An earlier leg is a source only when all of this holds:

- it ran for the **same pull request**, on the same branch of this repository. A
  pull request runs its own copy of the canary, so another pull request's leg is never
  trusted. Its own earlier leg gives it no power it lacks over this one;
- its run is at most 7 days old, and its record says `pass` and `success`;
- its key is equal, and no coordinate is unknown:

| Coordinate | Meaning |
|---|---|
| `repository`, `revision` | the consumer and the exact revision checked out |
| `steps` | the digest of the org-ci and scan steps the leg ran |
| `core_inputs` | Core's executed inputs at the pull request's merge commit |
| `runner_image` | recorded by the leg itself |
| `registry` | the consumer's lifecycle in the repository registry |

`core_inputs` is `receipt_reuse.core_inputs_digest`, the one definition, plus what
only a canary leg reads: the canary workflow, every Core file its text names and every
top-level tool.

Each leg that would have been reused is reported as `agrees` or `MISMATCH`: the same
status, job result, checks and blocking findings, or not. A merge group, a dispatch and
a fork are never compared.

Tests: `tests/workflows/test_promotion_canary.py` (`CanaryReuseShadowTests`).

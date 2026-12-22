# P2 L-E — canary legs a pull request has already passed

Contract: CI-SELECTIVE-REUSE-01/P2-REUSE-ACTIVATION (reissue 2). Gate A confirmed by
the founder 2026-12-22: reuse only on an equal consumer revision and an equal digest of
the executed Core steps, from a passing receipt of at most 7 days, in shadow first, and
never for a merge group. State: **shadow**.

## Replay

The 71 canary runs from 2026-12-17 to 2026-12-22 that ran their legs, read from job
results and plan logs: 2,543 legs, 8,143 job-min.

| Rule | Legs | Job-min |
|---|---|---|
| same pull request, consumer revision and leg | 999 | 2,644 |
| and an equal canary workflow | 729 | 1,855 |
| and equal Core inputs (the key) | 333 | 819 (10%) |

All 333 legs ended as the passing leg they repeated. By kind: analyze 467 job-min,
CodeQL 172, nightly scan 138, scanners 42.

Limits of the replay: it reads the pull request's head, not its merge commit; it does
not know the runner image or the registry entry, which the key adds; and it compares job
results, not findings. The shadow closes all three.

## Why not across pull requests

It would match more, and it is not allowed. A pull request can edit the canary it runs,
so its leg records are its own claim (docs/receipt-reuse.md, founder decision
2026-12-18).

## Before a leg may be reused

1. Every `MISMATCH` explained, over at least 10 pull requests that repeat a leg.
2. An append-only AGENTS.md amendment to §76, which today says a leg always verifies.
   Not written here: pull request 732 already appends to that file.
3. A decision on the scanner and CodeQL legs. org-ci's own re-run rule skips only
   repository verification, so the first step should cover the analyze legs alone.
4. A kill switch.

## Verification

- `CanaryReuseShadowTests`: an equal key would reuse; each coordinate alone, an unknown
  coordinate, a leg that did not pass, an old run, another branch, a fork, another pull
  request and a merge group do not; a different ending is a `MISMATCH`.
- `promotion-canary.yml` is the output of `tools/promotion_canary.py`'s `render()`, and
  `render --check` passes. It keeps main's embedded base legs, because the open pin
  advance (pull request 735) re-embeds them and two re-embeds conflict. Until the next
  render the base legs record no runner image, so the shadow never matches them.
- Full suite NOT RUN (gate): it is CI's.

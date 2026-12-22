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
not know the runner image, the registry entry or the commits of Core's `v2` and `main`,
which the key adds; it counts pull requests based on another branch, which the shadow
never compares; and it compares job results, not findings. The shadow closes these, so
10% is a ceiling.

## Why not across pull requests

It would match more, and it is not allowed. A pull request can edit the canary it runs,
so its leg records are its own claim (docs/receipt-reuse.md, founder decision
2026-12-18). The same is true of its own earlier runs: one commit can forge a pass that
the next commit's diff no longer shows. The shadow therefore proves the revision an
earlier run tested and recomputes its Core inputs (docs/canary-reuse.md, "What it
trusts").

## Before a leg may be reused

1. Every `MISMATCH` explained, over at least 10 pull requests that repeat a leg.
2. An append-only AGENTS.md amendment to §76, which today says a leg always verifies.
   Not written here: pull request 732 already appends to that file.
3. A decision on the scanner and CodeQL legs. org-ci's own re-run rule skips only
   repository verification, so the first step should cover the analyze legs alone.
4. A kill switch.
5. The source proof of docs/canary-reuse.md, "What it trusts", in the step that decides:
   GitHub's own merge of the run's recorded head into the default branch, and Core's
   inputs recomputed from it. The canary itself runs the pull request's code, so the
   decision cannot be taken by a step a pull request can edit without changing them.
6. `core_v2` and `core_main` resolved by the leg before it reads them. The shadow
   resolves them just after the run, so it misses a move during one.

## Verification

- `CanaryReuseShadowTests`: an equal key would reuse; each coordinate alone, an unknown
  coordinate, a leg that did not pass, an old run, another branch, a fork, another pull
  request and a merge group do not; a different ending is a `MISMATCH`. A forged key, a
  revision that is not GitHub's merge of the head, a key document from anywhere but the
  shadow's own workflow, and 14 corrupt or wrongly typed documents are each refused, and
  the next source is still read.
- `CanaryReuseWorkflowTests`: the canary run ends at its verdict, and `_proof_green` stays
  true when the shadow failed or is still running.
- Read against GitHub on 2026-12-22: the merge commits of pull request 742, the current
  one and one it had replaced, both resolve, and 12 leg records of run 51125162379 are
  read.
- `promotion-canary.yml` is the output of `tools/promotion_canary.py render --base
  origin/agent/claude-code/p2-lf-nightly-key` (this pull request's base, whose org-ci is
  main's), and `render --check` passes. The base legs are embedded again, so they record
  the two new fields too.
- Full suite NOT RUN (gate): it is CI's.

## Order with a pin advance

The leg template gains two fields, so a canary rendered before this change no longer
matches a fresh render, and an open pin advance embedded before it would go red.
Pull request 735, the advance that was open when this was written, was closed unmerged on
2026-12-22. Advances come from the binding engine's `core-self` binding, which needs no
order: a merge that changes `tools/` makes a new candidate (`core_ref._runtime`), the
engine closes the superseded proposal (`_close_superseded`), and it renders the canary
again from the new main and checks it before it proposes (`core_ref.SELF_RENDERERS`, then
`render --check`). A pin advance made by hand renders again after this merges.

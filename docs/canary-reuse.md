# The promotion canary's reuse shadow (2026-12-22)

CI-SELECTIVE-REUSE-01 P2 L-E. Gate A confirmed by the founder 2026-12-22. The reuse
law is docs/receipt-reuse.md. This is a **shadow**: every leg runs, and AGENTS.md §76
("a leg always verifies") still holds.

## Where it runs

`.github/workflows/canary-reuse-shadow.yml` starts when a promotion canary run has
completed, and runs `tools/canary_reuse.py record`. It is a workflow of its own because
the binding engine takes the whole canary run as a pin advance's proof
(`tools/l9_bindings/converge.py` `_proof_green`: completed, with success). A job inside
that run, even one after the verdict, could turn the proof red or keep it pending. This
workflow's runs belong to the default branch's commit, so a failed or slow shadow
changes nothing a pull request or the engine reads.

It always runs the default branch's code, with `contents: read` and `actions: read` and
no secret. It reads the canary run's artifacts in memory as data. It checks out no
pull-request code. It reads at most five earlier runs, readable or not.

## What it trusts

A pull request runs its own copy of the canary, so its leg records are its own claim.
One commit can edit the canary to report a pass and the next commit can remove the
edit, and the final diff shows nothing. So an earlier leg is **not** as good as a leg of
this head, and the shadow proves what the earlier run executed:

- **The revision it tested.** The leg records name the merge commit. It must be a merge
  GitHub made and signed, of exactly the head GitHub recorded for that run, into a
  commit the default branch holds. A pull request based on another branch (a stacked
  one) is never compared.
- **Its Core inputs.** They are computed from GitHub's record of that merge commit, for
  this run and again for each source. A source whose key says otherwise is refused. A
  run that edited its canary, or a tool a leg runs, has other inputs than a clean one,
  so its legs never match a clean leg.
- **Its key document.** Only one this workflow wrote on the default branch counts.

With equal inputs, both runs used the same canary workflow and the same tools, so the
earlier run's leg records were written by the steps this run used too.

## What it compares

An earlier leg is a source only when all of this holds:

- it ran for the **same pull request**, on the same branch of this repository;
- its run is at most 7 days old, and its record says `pass` and `success`;
- its key is equal, and no coordinate is unknown:

| Coordinate | Meaning |
|---|---|
| `repository`, `revision` | the consumer and the exact revision checked out |
| `steps` | the digest of the org-ci and scan steps the leg ran |
| `core_inputs` | Core's executed inputs at the pull request's merge commit |
| `core_v2`, `core_main` | what Core's `v2` tag and `main` named: a consumer's `make setup` can read Core there (Cognitive.Engine.Graphs does) |
| `runner_image` | recorded by the leg itself |
| `registry` | the consumer's lifecycle in the repository registry |

`core_inputs` is the digest `receipt_reuse.core_inputs_digest` defines, plus what only a
canary leg reads: the canary workflow, every Core file its text names and every
top-level tool.

`core_v2` and `core_main` are read when the shadow runs, just after the canary. A
reference that moves while a canary runs is therefore recorded at its new value, although
a leg may have read the old one.

Each leg that would have been reused is reported as `agrees` or `MISMATCH`: the same
status, job result, checks and blocking findings, or not. A merge group, a dispatch and
a fork are never compared. An earlier run that is refused is listed with its reason, and
the next one is still read.

Tests: `tests/workflows/test_promotion_canary.py` (`CanaryReuseShadowTests`,
`CanaryReuseWorkflowTests`).

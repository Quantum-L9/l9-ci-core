# P2 L-G — the findings sink: reuse on an unchanged revision, and the ratchet

Contract: CI-SELECTIVE-REUSE-01/P2-REUSE-ACTIVATION (reissue 2). Gate B confirmed by
the founder 2026-12-22. State: **shadow**. Nothing is skipped.

## The ratchet step is not broken

The contract asked for a repair of the ratchet-step failure. There is none to make:
the step ran, and failed because counts rose. Run 51014977326 (2026-12-22), read from
each repository's nightly findings issue:

| Repository | What rose |
|---|---|
| Cognitive.Engine.Graphs | CodeQL 2 → 4 (`actions/untrusted-checkout/medium` in `accept-eie-ceg.yml` and `accept-gate-seam.yml`), actionlint 0 → 2 in the same files |
| Enrichment.Inference.Engine | CodeQL 8 → 14: six `actions/untrusted-checkout/medium` in the same two workflows |
| l9-ci-core | CodeQL 24 → 25: two `actions/untrusted-checkout/medium` in `binding-converge.yml`, one other fixed |
| Gate_SDK | pip-audit 0 → 2 known vulnerabilities |
| l9-deploy, l9-ci-debt-resolver | the ratchet failed; their issues were not readable from this session |

Making the step pass would mean hiding these. Each needs a fix or a waiver from the
repository's owner.

## What reuse would save

Read from the job logs and step times of five nights. A leg counts when an earlier
night in the window scanned the same revision on the same runner image.

| Night | Legs on a revision already scanned | CodeQL + bandit, job-min | Would be saved |
|---|---|---|---|
| 12-19 | 14 of 29 | 47.3 | 16.3 |
| 12-20 | 14 of 29 | 43.3 | 14.8 |
| 12-21 | 15 of 29 | 45.8 | 17.6 |
| 12-22 | 9 of 29 | 42.6 | 9.5 |

The digests of CodeQL's and bandit's steps are equal at the Core revisions of the
last three of these nights. The whole sink run of 12-22 used 112.3 job-min.

A larger cost is not reuse: 25.8 job-min of that run is `Upload SARIF to code
scanning`. `nightly_sink._await_processing` checks one upload at a time and sleeps 10
seconds between checks. Recorded for a decision; not changed here.

## Before a scan may be skipped

1. At least three nights of `agrees` for the scanner, and every `MISMATCH` explained.
2. bandit installs its own dependencies unpinned (`bandit[sarif]==1.8.6`, no hashes),
   after pip-audit's into the same Python 3.12, whose patch release also floats. The
   key holds the text of those steps, not what they resolved to, so bandit needs a
   lock first.
3. An AGENTS.md amendment: §81 says a CodeQL or scanner leg never skips.
4. A kill switch, and the hold on the nightly feedback path released.

## Verification

- `tests/tools/test_nightly_sink.py`: an equal key would reuse; another revision,
  repository, runner image, scanner version, older run, other branch or other workflow
  does not; different findings or a vanished language is a `MISMATCH`; the shadow
  cannot change the night. Every step that decides a finding moves its scanner's key,
  a step nobody placed is an error, and the line and the key claim only what was read.
- `nightly-sink.yml` was regenerated with `tools/nightly_sink.py render`. The sink job
  gains `actions: read`, to read earlier runs' keys.
- Full suite NOT RUN (gate): it is CI's.

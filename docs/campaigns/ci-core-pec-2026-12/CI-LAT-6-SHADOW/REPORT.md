# CI-LAT-6-SHADOW — compact the shadow-mismatch snapshot and checkpoint the scan point

Campaign `ci-core-pec-2026-12`, lane CI-LAT-6-SHADOW, repository
`Quantum-L9/l9-ci-core`. This is the report for the SHADOW-SNAPSHOT-FIT change
to `tools/shadow_mismatch.py`: the CI-CLASS shadow mismatch counter's rolling
issue no longer overflows GitHub's issue-body limit at the live run volume. The
code change is in `7dd42dc` (`pec: test_shadow_mismatch output`) on branch
`pec/w0/task-002`; it is not yet merged to `main`.

## Root cause (as found in code)

The counter publishes its state in one rolling issue, whose body GitHub caps at
`ISSUE_BODY_LIMIT = 65_536` characters (`tools/shadow_mismatch.py:103`). The
durable state is an HTML-comment snapshot at the end of that body. Before this
change, `render` serialised the snapshot as `"runs": [dict(r) for r in
sorted(records, ...)]` — a full per-run record for every run, eleven keys each,
including the derivable `url` (~72 characters), the full `repository` name
repeated on every run, a 40-character `head`, and the display-only `reasons`
list.

`bounded` already folded runs older than `OVERLAP` into a per-repository
aggregate when the body would not fit, and `render` dropped the human-readable
`### Runs` table when the full body exceeded the limit. But the snapshot itself
dominated the body. At the observed live rate (~143 runs a day; the module
docstring and `AuditLiveRateFitsTests`) the retained `RETAIN_DAYS = 3` window
alone outgrew one body, so `bounded` kept folding and, with nothing older than
`OVERLAP` left, raised `SnapshotOverflow` ("nothing posted"): the counter failed
closed rather than report a count. The pre-change `RenderBoundTests` therefore
used 170 runs — the most a full-record snapshot could carry — and a larger
window overran the body.

## The change

1. **Compact per-run encoding (snapshot v3).** `_encode_run` stores single-letter
   keys (`r` run id, `s` repository index, `v` verdict, `t` created, `c` class,
   `e` event, `h` head, `p` pr, `m` mode, `f` fallback), drops the derivable
   `url` and every field equal to its default, names each repository once in a
   `repositories` list (a run stores its index), and omits `head` when the run's
   pull request already names it and `reasons` (display detail the tally never
   reads). `_decode_run` / `_decode_runs` restore the full in-memory record on
   read, so a legacy v2 snapshot still loads and converts losslessly.
2. **Durable scan point (checkpoint).** `publish` writes the snapshot-only body
   first (a `checkpoint` PATCH) before the full body, so a failure of the
   full-body write that follows still leaves the snapshot posted and the next
   run resumes from it instead of re-reading the window. A new issue has no
   earlier snapshot to lose, so no checkpoint is written there.

## Where per-run evidence now lives

Per-run evidence lives in the rolling issue's snapshot comment
(`<!-- l9-shadow-snapshot … -->`), now schema `l9.shadow-mismatch-snapshot/v3`:
a `repositories` array plus a `runs` array of compact records, decoded back to
full records by `snapshot_of`. The human-readable `### Runs` table is still
rendered but truncated when the body would overflow; every run remains in the
snapshot, and the per-repository counts also appear in the workflow's job
summary. The in-memory record is unchanged — only the durable form shrank.

## Measured body size at the test volume

The test volume is 400 runs
(`RenderBoundTests.test_a_long_run_list_is_cut_and_the_snapshot_kept`, raised
from 170 by this change). At that volume the rendered issue body stays under
`ISSUE_BODY_LIMIT` (65,536 characters): the `### Runs` table is truncated and
all 400 runs are preserved in the snapshot
(`assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)` and
`assertEqual(400, len(counter.snapshot_of(body)["runs"]))`). The old full-record
encoding serialises to about 345 characters a run, so 400 runs of it alone would
have overrun the body; the compact encoding is roughly 72–76 characters a run
for this shape. `CompactSnapshotTests` additionally posts a day of
`3 * overflow_count() + 1` runs — where `overflow_count()` is
`ISSUE_BODY_LIMIT // len(json.dumps(old_record(), sort_keys=True))`, the count
at which the old encoding alone overran the body — with exact tallies under the
limit. `FitFoldTests` keeps 1,200 runs over 2.5 days fitting by folding, and
fails closed on 800 runs inside the overlap; `AuditLiveRateFitsTests` posts a
week at the live rate.

## Hosted receipt

The first green scheduled run and the updated count issue are UNKNOWN until the
merged sha runs on schedule. The workflow
(`.github/workflows/shadow-mismatch.yml`) runs every 6 hours on `main` (cron
`41 */6 * * *`, plus `workflow_dispatch`), so the compact snapshot and the
checkpoint take effect only after `7dd42dc` (or its merge commit) lands on
`main` and the next scheduled run executes it. Until then the hosted count issue
still holds the prior revision's snapshot, and neither the first green scheduled
run at the new revision nor the updated count issue has been observed.

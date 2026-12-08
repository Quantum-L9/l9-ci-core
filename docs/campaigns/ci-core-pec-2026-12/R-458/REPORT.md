# Report — finding #458: the shadow-mismatch count issue overflows GitHub's issue-body limit

Campaign `ci-core-pec-2026-12`, round R-458. Repository
`Quantum-L9/l9-ci-core`. The finding and its fix concern
`tools/shadow_mismatch.py` (the CI-CLASS shadow mismatch counter) and its owning
tests `tests/tools/test_shadow_mismatch.py`.

## Root cause (as found in code)

The counter publishes its per-repository count to one rolling issue in
l9-ci-core — `ISSUE_TITLE = "CI-CLASS shadow mismatch count"` (the count issue,
`l9-ci-core#421`) — whose body is a single markdown document: the summary table,
a full per-run "Runs" table, and the machine snapshot
(`<!-- l9-shadow-snapshot {...} -->`). GitHub caps an issue body at
`ISSUE_BODY_LIMIT = 65_536` characters (`tools/shadow_mismatch.py`).

Four things in the pre-fix code made that limit unsafe:

- `render()` built the body as the summary lines plus one table row per run
  (url, PR, head, class, verdict, reasons) plus the full JSON snapshot of every
  run under its full field names. At the live rate — ~143 runs a day; the count
  issue's v1 snapshot held 155 runs in ~26 h — the retained window alone
  outgrew one issue body.
- When the body exceeded the limit, `render()` dropped the entire "Runs" table
  and replaced it with a note pointing at "the job summary" — but `main()`
  wrote nothing to the job summary, so each run's url and its reasons (the only
  record of why a run is a mismatch or unknown) were lost.
- When the snapshot alone exceeded the limit, `render()` raised
  `SnapshotOverflow` ("nothing posted"), and `bounded()` folded only runs
  created before `now - OVERLAP`. A burst entirely inside `OVERLAP` (one day)
  could not be folded, so the counter failed the scheduled run and the count
  issue stopped updating.
- `_fold` advanced each repository's `through` run-id watermark to
  `max(through, run_id)` for every folded run. A `through` watermark is only
  correct for a contiguous prefix of folded ids; folding a run still inside the
  next scan's `OVERLAP` listing window (which making the body fit requires)
  would make `through` falsely cover a lower-id run the next scan still lists,
  and `collect()` skips `run_id <= folded_through`.

## The change

`tools/shadow_mismatch.py` (commit `1d2cd91`):

1. **Compact snapshot encoding.** Run records in the snapshot's `runs` list are
   written under single-letter keys (`_COMPACT_KEYS`, `_encode_run` /
   `_decode_run`), so more runs fit one issue body. `snapshot_of` decodes both
   the compact and the full form, so a snapshot written before the compaction
   still loads.
2. **Exact-id `recent` watermark.** A folded run created at or after the scan's
   `OVERLAP` floor is recorded by exact id (`recent`, `[run_id, created]`) in
   the aggregate instead of advancing the contiguous `through` watermark;
   `_graduate` collapses a `recent` id into `through` once the listing floor
   has moved past it. `collect()` also skips the exact `recent` ids, so the
   watermark can never hide a run the next scan still has to read.
3. **Durable run detail.** `_run_table()` renders the full per-run table, and
   `bounded()` now returns `(body, detail, aggregate, window)`. When the body
   would overflow, the run list is truncated with a note naming the durable
   place, and `detail` (every run's url and reasons) is carried back to
   `main()`, which appends it to the job summary (`$GITHUB_STEP_SUMMARY`).
4. **Fail closed.** When even the snapshot plus markers no longer fits an issue
   body, `render()` still raises `SnapshotOverflow` and nothing is posted.

## Where per-run evidence now lives

Per-run evidence lives in two named places:

- The **machine snapshot** inside the count-issue body
  (`<!-- l9-shadow-snapshot {...} -->`): every run's url (`u`) and reasons (`s`)
  survive under the compact keys, so the tally and the re-read skip stay exact
  and no count is lost.
- The **job summary**: `main()` appends `result["detail"]` — the full run table
  with every run's url, repository, PR, head, class, verdict and reasons — to
  `GITHUB_STEP_SUMMARY` (`tools/shadow_mismatch.py`, `main()`). When the body's
  run list is truncated, the body names this as the durable place.

## Measured body size at the test volume

The bound is `ISSUE_BODY_LIMIT = 65_536` characters. The tests derive the
overflow threshold from the per-run snapshot record size and assert the bound
at the audit's overflow volume:

- One pre-compaction run record encodes to ≈372 bytes of sorted JSON; the
  compact single-letter encoding is ≈326 bytes, ≈46 bytes saved per run.
- `overflow_count = ISSUE_BODY_LIMIT // per_run_encoding_size + 1 ≈ 177` runs.
- At the test volume — one day of runs at three times the overflow count
  (`3 × overflow_count ≈ 531` runs, `OverflowAndResumeTests`) — `bounded()`
  renders a rolling-issue body measured at ≤ 65,536 characters
  (`assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)`), with the full
  per-run table carried in `detail`. Before the fix, the same volume raised
  `SnapshotOverflow` ("nothing posted") because every run sat inside `OVERLAP`.

## Hosted receipt

The fix is in this revision, but the counter runs on a schedule
(`.github/workflows/shadow-mismatch.yml`, cron `41 */6 * * *`). The first green
scheduled run after the merged sha is deployed, and the count issue as updated
by that run, are **UNKNOWN** until the merged sha runs on schedule.

## Audit finding

**Finding #458** — the CI-CLASS shadow mismatch count issue
(`l9-ci-core#421`) overflows GitHub's 65,536-character issue-body limit: at the
live rate the pre-fix counter either dropped the per-run evidence when it
truncated the run list, or failed the scheduled run with `SnapshotOverflow`
("nothing posted") when a burst inside `OVERLAP` could not be folded, and its
`through` run-id watermark could hide a not-yet-recorded run.

**The fix** — compact single-letter snapshot encoding, an exact-id `recent`
watermark for in-overlap folds, a durable full run table written to the job
summary, and fail-closed `SnapshotOverflow` when even the snapshot no longer
fits. See "The change" above.

**Failing-first tests that pin it** (`tests/tools/test_shadow_mismatch.py`):

- `FitFoldTests.test_a_run_inside_the_overlap_folds_by_exact_id_never_the_watermark`
- `FitFoldTests.test_a_day_inside_the_overlap_folds_by_exact_id_and_never_drops`
  (400 runs in 13.3 h, all inside `OVERLAP`; the pre-fix code raised
  `SnapshotOverflow`)
- `OverflowAndResumeTests.test_a_day_of_runs_at_three_times_the_overflow_count_posts_exactly`
- `OverflowAndResumeTests.test_a_run_at_overflow_volume_posts_and_the_next_run_does_not_reread`
- `OverflowAndResumeTests.test_a_v2_and_a_v3_snapshot_still_load`
- `OverflowAndResumeTests.test_overflow_keeps_each_verdicts_reasons_in_the_named_durable_place`

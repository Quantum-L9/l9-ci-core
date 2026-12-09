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

## B11 remediation

Brief-SHA256: 7e51ea914717da4d3a7642a19b3928d2ade435328f4413d18f1b29aca549c190
Brief: B11-SHADOW-466 (CI-FR01, CTO ASSIGN M-CI-028). The digest is the sha256 of the
brief text as dispatched, from `Brief-Kind: builder` through its last PUBLISH bullet,
UTF-8, LF line endings, one trailing newline, with the relay's `&lt;`/`&gt;` read as
`<`/`>` (the convention of `docs/campaigns/ci-fr01/REAUDIT-466.md`).
Lane spec: `docs/campaigns/ci-fr01/REAUDIT-466.md` (core#478).

**Finding F1** (auditor `session_0144YsS13aLwZPDPVUf2n7eq`, AUDIT FAIL at `df0c535`): a
run first read on a recovery scan loses its url and reasons. When the last posted scan
is older than `RETAIN_DAYS`, `run()` re-reads from `scanned - OVERLAP`, then
`fold(folded, kept, now)` moves every newly read run older than `RETAIN_DAYS` into the
count-only aggregate before `bounded()` built `detail` from the window that was left.
Those runs were written to neither the issue body, the snapshot `runs` nor the job
summary, while the overflow note claimed the job summary lists every run this scan read.

**True cause:** `detail` was computed from the post-fold window, not from the runs the
scan read.

**The fix** (`tools/shadow_mismatch.py`):

- `run()` keeps `held`, every run this scan holds a per-run record for, taken before the
  `RETAIN_DAYS` fold, and passes it to `bounded(..., read=held)`. (The first push named
  the local `read`, which shadowed `run()`'s `read` transport parameter; mypy rejected it
  at `73be359` and it was renamed.)
- `bounded()` builds `detail`, the job-summary run table (the durable, named place),
  from `read` and the window together, keyed by repository and run id. Every run read in
  this scan keeps its url and reasons there, folded or not.
- `render(..., summary=True)` now names that place when runs are folded ("Every run this
  scan read, folded or not, is listed with its url and reasons in this scan's job
  summary."). The overflow note's claim, unchanged, is now true. Without `summary` (no
  job-summary detail), render() claims nothing about the job summary.
- `ISSUE_BODY_LIMIT`, `OVERLAP` and `RETAIN_DAYS` are unchanged; no workflow is edited.
  The issue body and snapshot are unchanged: the fix adds runs only to the job-summary
  detail, which `main()` already writes to `GITHUB_STEP_SUMMARY`.

**Acceptance (verbatim from the campaign source):**

- AC-TASK-001:

  > Run cost bounded by new runs; progress survives a failed post; body fits at 3x the overflowing volume with exact tallies; v2/v3 snapshots load; no evidence dropped; no limits raised; no workflow edit.

- AC-TASK-001-AUDIT:

  > AUDIT FINDING TO FIX (auditor, #458@0862eb7): when the snapshot overflows, no run's evidence may be dropped. The compact run encoding must keep each run's reasons (the only record of why a run is a mismatch, unknown or fallback) and its url; if they cannot fit the issue body, they must be written to a durable, named place that the rendered body names (the job summary output this tool already writes is acceptable if every run's reasons appear there), and render() must not claim 'every run is in the snapshot and the job summary' unless that is true. Add failing-first tests at overflow volume (more than 400 runs) proving that a mismatch run, an unknown run and a fallback run each keep their reasons in the named durable place.

**Evidence:**

- The auditor's test file is unmodified: `tests/tools/test_shadow_mismatch.py` sha256
  `d231a5d75ce245e072a5d39a0a81a3f416d4a6d5735128698946579db16a3949` (the verdict's).
- Before the fix (tree `df0c535`): `python3 -m unittest tests.tools.test_shadow_mismatch`
  ran 69 tests, `FAILED (failures=4)`: exactly the four
  `CiFr01AuditRecoveryEvidenceTests` subtests (mismatch and unknown, in
  `test_a_run_first_read_on_recovery_keeps_url_and_reasons` and
  `test_overflow_on_recovery_lists_every_run_read_in_the_job_summary`).
- After the fix, same command: 69 tests, `OK`. All four subtests pass, and the 67
  existing tests stay green.
- `ruff check tools/shadow_mismatch.py` and `ruff format --check` (ruff 0.16.9): clean.
- `python -m mypy --show-error-codes --pretty` (mypy 2.3.0, the repository pin, with
  `requirements-repo-runtime.txt` and `requirements-ci.txt`): "Success: no issues found
  in 97 source files".
- The required check (`.l9/org-runtime-contract.yaml`
  `entrypoint.required_check.name`) and `Repository contract` at `df0c535` failed
  only on those four subtests (`Ran 1424 tests ... FAILED (failures=4,
  skipped=10)`): in-lane, the same product defect, cleared by this fix.

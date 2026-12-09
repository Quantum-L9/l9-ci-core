# Re-audit lane spec: l9-ci-core#466

Brief-SHA256: e47262f82b0cfbd02455581c20174182a05ecf90dc9b7b2d9b4edbe2054e2994
Brief: B10-REAUDIT-SPECS (CI-FR01, FACTORY-RELIABILITY-01 / W7 CI Convergence). The digest is the sha256 of the brief text as dispatched to the builder, from `Brief-Kind: docs` through its last PUBLISH bullet, UTF-8, LF line endings, one trailing newline.
Written: 2026-12-09, at the head named below. Facts are those observed at that head; anything not observed is UNKNOWN.

- PR: Quantum-L9/l9-ci-core#466, "Shadow mismatch counter: finish inside its budget and publish every night, keeping its evidence [R-458: supersedes #458, fixes its audit finding]" (campaign `ci-core-pec-2026-12-r-458`)
- Head at writing: `c4cda44a7d596397c89d0fb15881bb1fb78d8e14`
- Base: `main`
- Campaign source: Quantum-L9/Cursor-Governance `docs/campaigns/ci-core-pec-2026-12/R-458/CAMPAIGN_SOURCE.yaml` at `6feda55c334cbcba1d097563ee614b5523f9d0d9` (sha256 `fb05d23f4176bdeb9f5b917fc59f481051104179a9c54ade064dd4f356782fff`), target expected_revision `94f715e3cc2e1860ca1a96b22f993b0c792a45c2`.

## Intended change

At l9-ci-core f750d4b, shadow-mismatch.yml (cron every 6 h, timeout-minutes 30) has had no successful run since 2026-12-03T12:55Z (runs 47110460863, 47054868546 were the last green). Since then it fails with tools/shadow_mismatch.py SnapshotOverflow 'the snapshot no longer fits an issue body even with every run older than 1 day folded; nothing posted' (run 47725580618, about 16 min) or is cancelled at the 30-min timeout (run 47957609633, 2026-12-08). Count issue #421 was last updated 2026-12-03 at 61,478 characters (ISSUE_BODY_LIMIT 65,536). Because a failed run posts nothing, the snapshot's `scanned` stamp does not advance, so every later run re-reads every org-ci run and job log since the last posted scan: the re-read grows each run, which drives the timeout. bounded() can only fold runs older than OVERLAP (1 day), and the last day's per-run records alone no longer fit the body. The PR implements campaign R-458, which supersedes core#458 and fixes that PR's audit finding. Its diff is limited to the campaign's declared scope (`tools/shadow_mismatch.py`, `tests/tools/test_shadow_mismatch.py`, `docs/campaigns/ci-core-pec-2026-12/R-458/REPORT.md`). As read from the diff: `tools/shadow_mismatch.py` gains a compact run encoding (`_encode_run` / `_decode_run`), folds older runs into an aggregate until the issue body fits (`_freeze`, `_graduate`), separates a scan-point checkpoint (`snapshot_checkpoint`) from the report, and writes every run's url and reasons to a run table (`_run_table`) as the durable detail.

## Facts observed at the head

- Diff: 3 files: `docs/campaigns/ci-core-pec-2026-12/R-458/REPORT.md` (added, +122 -0); `tests/tools/test_shadow_mismatch.py` (modified, +292 -13); `tools/shadow_mismatch.py` (modified, +232 -69). Every path is in the campaign's `scope.include`.
- `python3 -m unittest tests.tools.test_shadow_mismatch`: 67 tests, OK.
- `ruff check tools/shadow_mismatch.py tests/tools/test_shadow_mismatch.py` (ruff 0.16.9): All checks passed.
- `grep -q "Hosted receipt" docs/campaigns/ci-core-pec-2026-12/R-458/REPORT.md`: match (1 line).
- Check runs at the head: 28 success, 47 skipped, 0 failure, 0 pending. mergeable_state: clean.

## Acceptance criteria (verbatim from the campaign source)

- TASK-001 / AC-TASK-001 (required evidence: test_result, inspection):

  > Run cost bounded by new runs; progress survives a failed post; body fits at 3x the overflowing volume with exact tallies; v2/v3 snapshots load; no evidence dropped; no limits raised; no workflow edit.

- TASK-001 / AC-TASK-001-AUDIT (required evidence: test_result, inspection):

  > AUDIT FINDING TO FIX (auditor, #458@0862eb7): when the snapshot overflows, no run's evidence may be dropped. The compact run encoding must keep each run's reasons (the only record of why a run is a mismatch, unknown or fallback) and its url; if they cannot fit the issue body, they must be written to a durable, named place that the rendered body names (the job summary output this tool already writes is acceptable if every run's reasons appear there), and render() must not claim 'every run is in the snapshot and the job summary' unless that is true. Add failing-first tests at overflow volume (more than 400 runs) proving that a mismatch run, an unknown run and a fallback run each keep their reasons in the named durable place.

- TASK-001 / VAL-TASK-001: `python -m unittest tests.tools.test_shadow_mismatch`, expected `PASS`.
- TASK-001 / VAL-TASK-001B: `ruff check tools/shadow_mismatch.py tests/tools/test_shadow_mismatch.py`, expected `PASS`.

- TASK-002 / AC-TASK-002 (required evidence: inspection):

  > Report states root cause, evidence location, measured size, and the Hosted receipt section.

- TASK-002 / VAL-TASK-002: `grep -q "Hosted receipt" docs/campaigns/ci-core-pec-2026-12/R-458/REPORT.md`, expected `PASS`.

## Re-audit additions

- Every check run at the head is green (success, skipped or neutral).
- The PR changes nothing outside the campaign's `scope.include`.

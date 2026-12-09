# Re-audit lane spec: l9-ci-core#465

Brief-SHA256: e47262f82b0cfbd02455581c20174182a05ecf90dc9b7b2d9b4edbe2054e2994
Brief: B10-REAUDIT-SPECS (CI-FR01, FACTORY-RELIABILITY-01 / W7 CI Convergence). The digest is the sha256 of the brief text as dispatched to the builder, from `Brief-Kind: docs` through its last PUBLISH bullet, UTF-8, LF line endings, one trailing newline.
Written: 2026-12-09, at the head named below. Facts are those observed at that head; anything not observed is UNKNOWN.

- PR: Quantum-L9/l9-ci-core#465, "Nightly sink: retire a scanner category only on authoritative lifecycle evidence [R-457: supersedes #457, fixes its audit finding]" (campaign `ci-core-pec-2026-12-r-457`)
- Head at writing: `03c2c0d92f17d2d84da35784b7e8c1940a25c108`
- Base: `main`
- Campaign source: Quantum-L9/Cursor-Governance `docs/campaigns/ci-core-pec-2026-12/R-457/CAMPAIGN_SOURCE.yaml` at `6feda55c334cbcba1d097563ee614b5523f9d0d9` (sha256 `4d0ca3c8e86622e5f1200c0941d76e4b0d2ab11f3dfc2d51e7f58e5b3a23abe0`), target expected_revision `94f715e3cc2e1860ca1a96b22f993b0c792a45c2`.

## Intended change

retired() (tools/nightly_sink.py ~L387-428, called from _cmd_publish ~L2376) treats every l9-central category with open alerts and no SARIF file tonight as retired and uploads an empty run for it, so code scanning closes those alerts as Fixed. A scanner that failed, timed out, was skipped or was unavailable tonight produces no file either, so real findings are silently closed. Only the codeql-* categories are protected today. The PR implements campaign R-457, which supersedes core#457 and fixes that PR's audit finding. Its diff is limited to the campaign's declared scope (`tools/nightly_sink.py`, `tests/tools/test_nightly_sink.py`, `docs/campaigns/ci-core-pec-2026-12/R-457/REPORT.md`). As read from the diff: `retired()` gains an `intended` inventory parameter and retires a category only when that non-empty inventory omits it; `intended=None` and `intended=set()` both retire nothing, a category the inventory names but that produced no SARIF is preserved, each preserved category yields a `NOT_RETIRED` line, and the codeql-* protection and single-driver rule are kept; the open-category scan moves into `_open_categories()`.

## Facts observed at the head

- Diff: 3 files: `docs/campaigns/ci-core-pec-2026-12/R-457/REPORT.md` (added, +116 -0); `tests/tools/test_nightly_sink.py` (modified, +134 -8); `tools/nightly_sink.py` (modified, +56 -22). Every path is in the campaign's `scope.include`.
- `python3 -m unittest tests.tools.test_nightly_sink`: OK, with 1 skip. The skip is `test_the_bandit_step_writes_json_and_sarif_and_skips_nested_tests` ("no bandit executable on PATH"), an environment-conditional skip that is already present on `main`, not one this PR adds.
- `ruff check tools/nightly_sink.py tests/tools/test_nightly_sink.py` (ruff 0.16.9): All checks passed.
- `grep -q "False-closure census" docs/campaigns/ci-core-pec-2026-12/R-457/REPORT.md`: match (1 line).
- Check runs at the head: 27 success, 25 skipped, 0 failure, 0 pending. mergeable_state: clean.

## Acceptance criteria (verbatim from the campaign source)

- TASK-001 / AC-TASK-001 (required evidence: test_result, inspection):

  > retired() retires a category only on positive authoritative lifecycle evidence; semgrep, bandit, actionlint and biome negative witnesses pass; failed/skipped/unavailable/unknown runs preserve findings; NOT_RETIRED lines are emitted; no existing test is skipped or weakened; the rendered nightly-sink.yml is unchanged.

- TASK-001 / AC-TASK-001-AUDIT (required evidence: test_result, inspection):

  > AUDIT FINDING TO FIX (auditor, #457@55f7d1b): retired(alerts, files, intended=set()) must NOT retire anything. An empty inventory names no removal, so it is unknown evidence and must be handled exactly like intended=None (preserve every category; L9-UNKNOWN-001). Any existing test that passes intended=set() to prove a retirement (for example test_a_removed_instance_keeps_the_tool_that_raised_its_alerts and test_a_category_whose_tool_cannot_be_told_is_left_open) is changed to pass a NON-EMPTY inventory that still exercises its original assertion, and REPORT.md must not describe retire-all-on-empty as intended. Add failing-first tests: intended=set() with categories lacking SARIF tonight retires nothing; the same with a non-empty inventory naming a removed instance retires only that one.

- TASK-001 / VAL-TASK-001: `python -m unittest tests.tools.test_nightly_sink`, expected `PASS`.
- TASK-001 / VAL-TASK-001B: `ruff check tools/nightly_sink.py tests/tools/test_nightly_sink.py`, expected `PASS`.

- TASK-002 / AC-TASK-002 (required evidence: inspection):

  > The report names the trusted lifecycle source or its absence, lists every changed existing test, and carries the False-closure census section.

- TASK-002 / VAL-TASK-002: `grep -q "False-closure census" docs/campaigns/ci-core-pec-2026-12/R-457/REPORT.md`, expected `PASS`.

## Re-audit additions

- Every check run at the head is green (success, skipped or neutral).
- The PR changes nothing outside the campaign's `scope.include`.

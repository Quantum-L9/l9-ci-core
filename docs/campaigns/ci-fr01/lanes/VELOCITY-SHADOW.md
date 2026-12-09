# VELOCITY-SHADOW — shadow qualification of CI execution velocity (CI ACTIVATION SPRINT II, lane C)

Lane: CI execution velocity. Repository: Quantum-L9/l9-ci-core (this PR). Read-only:
Quantum-L9/Cursor-Governance (evidence; the operator owns changes there).

## Acceptance (from the CTO brief)

1. Root-cause classification of the 53 unknown and 2 mismatched docs-classified Cursor-Governance
   runs, with run ids and counts per cause.
2. Each Core-side cause fixed with a test that fails without the fix. Each consumer-side cause is
   named as a CTO-BLOCKER with the exact change.
3. Fresh qualification output against the existing promotion criteria (recorded), with enforcement
   still off. Criteria and thresholds unchanged.
4. Required checks green before merge.

## Machinery

| Part | Where |
|---|---|
| Counter and verdicts | `tools/shadow_mismatch.py` (module docstring; `judge_run`; `CODEQL_LINE`) |
| Promotion criteria | `tools/pr_class_promotion.py` (`CRITERIA`; docstring lists each) |
| Evidence | issue #421, snapshot `l9.shadow-mismatch-snapshot/v3`, scanned 2026-12-09T18:45:53Z by run 48377748300 |
| Mode | `.l9/pr-classes.json`: Cursor-Governance `mode: shadow`, `docs_allowlist: ["docs/**"]` |

## Classification

The snapshot keeps reasons for its 86 listed Cursor-Governance runs only. The other 225 are folded
into an aggregate that keeps counts and no reasons. So every org-ci run of Cursor-Governance
since 2026-12-02 was re-judged from its job logs with the counter's own `org_ci_runs` and
`read_run` (read-only REST, 2026-12-09 ~20:30Z): 294 runs listed, 50 docs-classed.

| Cause | Side | Snapshot count | Re-judged | Fix |
|---|---|---|---|---|
| U1 counter cannot read the post-#422 CodeQL verdict line | Core | 53 unknown (31 listed, 22 folded) | 44 of the snapshot's runs plus 4 newer = 48 unknown, every one `unknown: CodeQL reports no verdict line` | this PR |
| U2 folded count with no listed run behind it | Core (aggregate) | 9 unknown (and 49 not_docs, 2 superseded) | none: today's listing has 165 runs at or below the aggregate's watermark or `recent`, the aggregate counts 225 | UNKNOWN; see below |
| M1 Biome judged `docs/**/*.json` that the classifier classes docs | Core scope | 1 mismatch: run 48206228780 (CG#1758) | mismatch | Core #505 (ADR-0021, other lane) |
| M2 CG ruff formats Python blocks inside `docs/**.md` | consumer | 1 mismatch: run 48208925613 (CG#1760) | mismatch | CG `pyproject.toml` (CTO-BLOCKER) |

### U1 — CodeQL verdict line (Core, fixed here)

#422 (`21e3b6b`, merged 2026-12-03T17:45Z, before the first docs-classed run at
2026-12-05T05:03Z) rewrote org-ci's "Judge CodeQL results" step. Its verdict lines became
`pass: N result(s) on the changed lines…`, `findings: N result(s) at error / high…` and
`pass: the change touches no file of an analysed language`. `CODEQL_LINE` still required
`N new result(s)`, so only `no base` parsed. Every docs-classed run since read unknown, and a run with
real CodeQL findings would have read unknown too, not mismatch.

Unknown run ids (re-judged): 47849500134 47850987613 47850991817 47851543275 47853302963
47853307988 47853313994 48159724203 48191955975 48199161495 48200547010 48200550235 48200622547
48201278860 48203390157 48204995952 48205646065 48208919576 48209066222 48210596972 48211915572
48213874411 48214811296 48215402609 48216588009 48218482607 48219371531 48222405370 48222837562
48223030683 48223061580 48223095565 48223105644 48223400938 48223814068 48363421001 48364865863
48364923068 48364988126 48365445866 48365697244 48366241936 48373637005 48376572623 48382123404
48383369803 48383782346 48388577735 (the last 4 were created after the 18:45Z scan).

Fix: `CODEQL_LINE` reads every shape, old and new, with the same mapping (results on the changed
lines are new results; findings count at least one; no base / no analysed language is 0). An
unrecognised line still reads unknown. `CodeqlVerdictLineTests` renders the lines from the
`head_line` templates of `org-ci.yml` and `promotion-canary.yml`. Without the fix 8 checks fail;
with it the counter, budget and promotion suites pass (123 tests).

Re-judged with the fix, the 50 docs-classed runs read 48 clean, 2 mismatch, 0 unknown.

### U2 — folded counts with no listed run (resolved: listing cap; see v4 below)

The aggregate counts 311 Cursor-Governance runs; the counter's listing returns 294 today, and
every listed snapshot run is among them. The excess sits entirely in the folded part. The
listing's cause (a run no longer listed) and the counter's (a run folded twice) are not told apart
by the evidence: the aggregate keeps no ids below its watermark. Not fixed here; a re-read of the
snapshot from logs (below) would recount it either way.

### M1 — Biome on docs JSON (Core scope, Core #505)

CG#1758 changed only `docs/**`, including `docs/.../compiler-queue.json`. Biome failed (2 format
errors) in the full run; `on` would have run lean and skipped Biome. A genuine lean-versus-full
mismatch. Core #505 removes `docs/**` from Biome's scope in org-ci (ADR-0021).

### M2 — ruff on Markdown under docs (consumer)

CG#1760 changed only `docs/.../ADV-DIGEST-RECEIPT-2026-12-09.md`. `make check` →
`ruff format --check .` flagged a Python block in that file (line 128). Lean skips repository
verification. A genuine mismatch. Change (operator, Cursor-Governance): in `pyproject.toml`
`[tool.ruff]`, add `"docs/**"` to `exclude` (`force-exclude = true` is already set), matching #505's
preset change.

## Qualification (recorded)

`python3 tools/pr_class_promotion.py evaluate --repository Quantum-L9/Cursor-Governance --evidence
<issue #421 body, sha256 77cf9019…d96> --now 2026-12-09T20:40:00Z`:

```text
  [ok] shadow_mode: mode=shadow
  [ok] evidence_present: snapshot l9.shadow-mismatch-snapshot/v3
  [ok] evidence_fresh: scanned 2026-12-09T18:45:53Z, 1.9 h before evaluation (limit 24 h)
  [ok] shadow_window: 109.6 h from 2026-12-05T05:03:32Z to 2026-12-09T18:39:57Z (need 48 h)
  [FAIL] clean_docs_prs: 0 distinct clean docs PRs (need 10)
  [FAIL] zero_mismatches: 2 mismatches
  [FAIL] zero_unknowns: 53 unknowns
  [ok] kill_switch: present and off; ...
  [ok] rollback_documented: spec 8a: kill switch for every repository, mode off for one
  [ok] fail_closed_fallback: malformed config, mode on: class=code lean=false codeql=full ...
VERDICT: HOLD
```

Enforcement stays off: no mode changes, and no receipt is recorded.

## Part 2 (v4): complete recount (CTO ANSWER, lane C)

The CTO ruled the following:
- Evidence window: no restart. HOLD stands on the real mismatches.
- Snapshot v4: yes, so that stored runs are read again from their logs.
- Option (a): no change to the verdict rules.
- CTO NOTE: keep the pre-shadow baseline apart from shadow observations, in the counter itself.

### Core changes (this PR)

| Change | Defect | Test that fails without it |
|---|---|---|
| `SNAPSHOT_SCHEMA` v4; v1, v2 and v3 in `OLD_SNAPSHOT_SCHEMAS` | v2 and v3 snapshots hold runs judged before #507 could read the post-#422 CodeQL line. A v3 aggregate keeps no reasons to repair. | `SnapshotV4RereadTests` |
| `org_ci_runs` splits a capped listing | GitHub returns at most 1000 runs per listing query, whatever `total_count` says. Cursor-Governance has 2500 `pull_request` runs since 2026-12-02 across all workflows, so a back-read saw only the newest 1000 and silently dropped earlier days. This is the cause of U2. | `ListingCapTests` |
| `baseline` verdict | A run whose job logs are all readable and none logs a CI-CLASS line predates the opt-in. It was counted as an unclassifiable shadow run: unknown, or mismatch where a job failed. | `PreShadowBaselineTests` |

The shadow verdict rules are unchanged. A run with an unreadable log stays unknown.

Some existing tests encoded the superseded v2 contract:
- Tests that seeded a v2 snapshot as "every run, nothing folded" now seed the same state as v4 with an empty aggregate.
- The two tests that asserted a v2 snapshot loads now assert it is read again.

### Recount method

The recount was read-only and made with this PR's counter: `org_ci_runs`, then `judge_run` over every job log.
- Coverage: 1219 Cursor-Governance org-ci runs created from `BACK_READ_SINCE` (2026-12-02T00:00:00Z) to the 2026-12-09 ~21:30Z read.
- Approximation: for runs whose CodeQL and Analyze class lines agree on a non-docs class, the `not_docs` verdict was taken from those two logs alone.
- Re-reads:
  - Five runs first read as unknown because their logs were unreadable. Every one was the reader's own failure (the shared REST budget was exhausted). Re-read, all five are clean: 47222731474, 47471821811, 47477473165, 47480826770, 47481841743.
  - Two runs whose reads errored. Re-read: 48156908561 is not_docs and 48157109627 is superseded.

### Pre-shadow baseline (not shadow evidence)

Cursor-Governance opted into CI-CLASS shadow at `56af81c`, 2026-12-02T10:35:56Z (#412). The 78 runs below carry no CI-CLASS line in any job. The latest was created at 2026-12-02T09:41:51Z, before the opt-in.

They are no shadow observations. They are not agreements, mismatches or unknowns. Under the old rule they read as 54 unknown and 24 mismatch.

| Day | Runs |
|---|---|
| 2026-12-02 | 78 |

Run ids: 46775496671 46775540849 46775746359 46775980339 46776250221 46777675149 46779965605
46787629172 46788876272 46788876927 46788877474 46788877782 46788878454 46788878980 46796597417
46797259744 46797380033 46797495855 46797575851 46797754851 46797813618 46798213716 46798258428
46798393438 46798862220 46798916786 46799228654 46799673873 46799676450 46799984393 46799986508
46800300406 46800809039 46801048677 46801303669 46801553569 46802095231 46802193998 46802242502
46802322510 46802866257 46803112626 46803218330 46803739295 46804396397 46804844114 46805153326
46805360363 46805360789 46805932749 46806921998 46806959002 46807323650 46807668112 46810450132
46811065955 46813201128 46813227380 46813365598 46813724039 46813814533 46813947198 46814196085
46814957425 46815115270 46815193625 46816473207 46817352441 46818863411 46819605493 46848923753
46849346528 46849508025 46850452478 46851241520 46852674770 46853111859 46853593664

### Shadow qualification (runs with a CI-CLASS line only)

| Docs-classed | Agree (clean) | Mismatch | Unknown | Clean docs PRs | Window | Not docs | Superseded | Fallback |
|---|---|---|---|---|---|---|---|---|
| 104 | 100 | 4 | 0 | 71 | 173.2 h (2026-12-02T14:28:08Z → 2026-12-09T19:40:00Z) | 831 | 183 | 20 (base-unavailable) |

Mismatches, every one real; lean would have skipped the failing check:

| Run | Event | Cause | Side |
|---|---|---|---|
| 47156605166 | merge_group (head edb0ffb3) | `make test-fast`: 2 failures in the Cursor-Governance dirty-tree refusal tests (`test_refusal_commands_runnable`) in the full run of a docs-only change | consumer (CG test suite); root cause UNKNOWN |
| 47787711500 | pull_request (head bd1054d1) | `ruff format --check .` on a Python block in `docs/campaigns/scu-2026-12/cto-briefs/compiler-cto/brief-F2.md` | consumer: M2 |
| 48206228780 | pull_request (CG#1758) | Biome on `docs/**/*.json` | Core scope: M1 (#505) |
| 48208925613 | pull_request (CG#1760) | `ruff format --check .` on a Python block in `docs/.../ADV-DIGEST-RECEIPT-2026-12-09.md` | consumer: M2 |

Unknown run ids: none.

### Qualification (recorded, v4)

The command was `python3 tools/pr_class_promotion.py evaluate --repository Quantum-L9/Cursor-Governance --evidence <recount snapshot, sha256 fabafcd6…de55> --now 2026-12-09T22:25:00Z`. The snapshot is this PR's `fold` + `bounded` over the recount above. It is a local read-only recount, not the counter issue. The issue rewrites itself as v4 on its first scheduled scan after merge.

```text
  [ok] shadow_mode: mode=shadow
  [ok] evidence_present: snapshot l9.shadow-mismatch-snapshot/v4
  [ok] evidence_fresh: scanned 2026-12-09T22:20:00Z, 0.1 h before evaluation (limit 24 h)
  [ok] shadow_window: 173.2 h from 2026-12-02T14:28:08Z to 2026-12-09T19:40:00Z (need 48 h)
  [ok] clean_docs_prs: 71 distinct clean docs PRs (need 10)
  [FAIL] zero_mismatches: 4 mismatches
  [ok] zero_unknowns: 0 unknowns
  [ok] kill_switch: present and off; ...
  [ok] rollback_documented: spec 8a: kill switch for every repository, mode off for one
  [ok] fail_closed_fallback: malformed config, mode on: class=code lean=false codeql=full ...
VERDICT: HOLD
```

Enforcement stays off: no mode changes and no receipt are recorded.

## Open

- **Criteria owner (operator):** should runs before a consumer's CI-CLASS opt-in count toward docs-class promotion evidence? The opt-in is the first commit of `.l9/pr-classes.json` for that consumer; for Cursor-Governance, `56af81c` (#412). The counter now lists such runs as `baseline` and keeps them out of every shadow count.
- **Operator (Cursor-Governance):** in `pyproject.toml` `[tool.ruff]`, add `"docs/**"` to `exclude`. This is M2, 2 runs.
- **Operator (Cursor-Governance):** the dirty-tree refusal tests (`test_refusal_commands_runnable`) failed twice in merge group edb0ffb3 on a docs-only change (run 47156605166). Root cause UNKNOWN.

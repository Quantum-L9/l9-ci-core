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

### U2 — folded counts with no listed run (UNKNOWN)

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

## Open (CTO)

- `zero_mismatches` and `zero_unknowns` hold over every run ever counted. M1 and M2 are genuine,
  so Cursor-Governance cannot reach PROMOTE on this evidence even after U1, #505 and the CG ruff
  change. A fresh evidence start touches the criteria's windowing, so it needs a CTO ruling.
- The 53 recorded unknowns are re-read only if the snapshot is read again from logs. The precedent
  is a v1 snapshot in `OLD_SNAPSHOT_SCHEMAS`; here that would be v3 → v4. Not done in this PR
  pending that ruling.

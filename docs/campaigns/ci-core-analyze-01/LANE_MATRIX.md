# Lane matrix — ci-core-analyze-01

| Lane | Kind | Exclusive write paths | Base | Depends on | Merge method | State |
|---|---|---|---|---|---|---|
| P0 | campaign pack | `docs/campaigns/ci-core-analyze-01/**` | `main` | — | squash | merged #379 (`70200aa`) |
| L1 | builder: budgeted full suite | see [L1 spec](lanes/L1-budgeted-full-suite.md) | `main` | D2 | merge tool's choice | merged #381 → `626a744` |
| L2 | builder: §16 pin advance | `.github/workflows/org-ci.yml` (pin lines only), files `tools/advance_core_action_pins.py` rewrites, AGENTS.md (append one dated section) | `main` after L1 merges | L1 merged | merge commit | build for evidence (D4); merge only on operator decision |
| L3 | builder: name the missing external token | `.github/actions/checkout-external/checkout.py`, `tests/` | `main` | operator declines F4 fix (A) | merge tool's choice | HELD (D6) |
| L4 | auditor tests first, then builder: sink logs the 422 body and bounds the issue body (F5) | `tools/nightly_sink.py`, `tests/tools/` | `main` | — | merge tool's choice | released (master 12:1xZ) |
| L5 | auditor tests first, then builder: sink judges tracked files only (F7, F8) | [L5 spec](lanes/L5-sink-scan-scope.md): `tools/nightly_sink.py`, `.github/workflows/nightly-sink.yml` (re-render), `tests/tools/` | `main` after L4 merges | L4 merged (same file) | merge tool's choice | part (a) released (master 12:5xZ); part (b) HELD (operator) |
| X1 | `.github` declaration + shape V2 (D3) | none in Core — `Quantum-L9/.github` `.l9/repo-workflow.json`, `Repo.mk`, `ops/validate-starters.sh`, owned by the `.github` CTO | — | L2 merged | n/a | cross-CTO, via master |

Pool: one builder (runs L1, then L2, then L4, then L5) and one auditor. Lanes are serial: L2's
input is L1's merge commit, so nothing runs concurrently and no paths overlap.

## Audit loop (L1 and L2)

1. Builder publishes through the sanctioned path (`make pr`).
2. Auditor runs `l9-pr-audit` at the exact head against the lane spec and
   AGENTS.md invariants; each finding is a failing test under `tests/`.
3. Builder fixes code until those tests pass; never edits auditor tests.
4. Auditor re-audits at the new head; PASS@<head> is required for
   `ready-to-merge`.

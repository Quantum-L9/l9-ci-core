# Lane matrix — ci-core-analyze-01

| Lane | Kind | Exclusive write paths | Base | Depends on | Merge method | State |
|---|---|---|---|---|---|---|
| P0 | campaign pack | `docs/campaigns/ci-core-analyze-01/**` | `main` | — | squash | merged #379 (`70200aa`) |
| L1 | builder: budgeted full suite | see [L1 spec](lanes/L1-budgeted-full-suite.md) | `main` | D2 | merge tool's choice | merged #381 → `626a744` |
| L2 | builder: §16 pin advance | `.github/workflows/org-ci.yml` (pin lines only), files `tools/advance_core_action_pins.py` rewrites, AGENTS.md (append one dated section) | `main` after L1 merges | L1 merged | merge commit | build for evidence (D4); merge only on operator decision |
| L3 | builder: name the missing external token | `.github/actions/checkout-external/checkout.py`, `tests/` | `main` | operator declines F4 fix (A) | merge tool's choice | HELD (D6) |
| L4 | auditor tests first, then builder: sink logs the 422 body and bounds the issue body (F5) | `tools/nightly_sink.py`, `tests/tools/` | `main` | — | squash | PR #390, audit PASS@`5ff6082`, ready line sent 2026-12-01T16:4xZ |
| L5 | auditor tests first, then builder: sink judges tracked files only (F7, F8) | [L5 spec](lanes/L5-sink-scan-scope.md): `tools/nightly_sink.py`, `.github/workflows/nightly-sink.yml` (re-render), `tests/tools/` | `main` after L4 merges | L4 merged (same file) | merge tool's choice | part (a) = PR #393, audit PASS (code) @`8e931c3`; part (b) HELD (operator) |
| L6 | builder: Core central waivers for CEG's remaining test findings | [L6 spec](lanes/L6-core-central-waivers.md): `.github/actions/resolve-governance/finding-waivers.yaml`, `tests/` | `main` | L8 merged + SDK pin advance + real counts | — | HELD (operator) |
| L7 | auditor tests first, then builder: admit Constellation.Gate as a deep entry point (M2) | [L7 spec](lanes/L7-gate-deep-entrypoint.md): `.github/nightly/deep-entrypoints.json`, `docs/nightly-deep-consumer-contract.md`, `tests/workflows/` | `main` | Gate PR (retire `l9-nightly.yml`, add `deep-plan.yml`) merged **first** | squash | PR #392, audit PASS@`9c7160c`; ready line held for Gate #86 |
| L8 | auditor tests first, then builder, **in l9-ci-sdk**: narrow 4 routing/transport rules (M3) | [L8 spec](lanes/L8-sdk-routing-rule-narrowing.md) | l9-ci-sdk `main` | — | squash | L8a = l9-ci-sdk#149 (two-phase, M5); no SDK tag/release without GATE |
| L9 | builder: Core SDK default → L8a (L9a), then §16 pin advance (L9b); build for evidence (M5) | [L9 spec](lanes/L9-core-sdk-pin-advance.md) | `main` | L8a merged | — | specified; no ready line |
| L8b | auditor: restore the three deferred raw-dict `ok:` cases (l9-ci-sdk) | the two fixture files only | l9-ci-sdk `main` | opened with L9a; merges after L9b | squash | specified; expected red until L9b |
| L10 | judge resolves a squash/rebase merge_group | [L10 spec](lanes/L10-merge-group-scope.md) | `main` | operator release | — | HELD (design only) |
| L11 | auditor tests first, then builder: render-publication accepts gate-result 1.0.0 and 1.1.0 (F11) | [L11 spec](lanes/L11-render-gate-schema.md) | `main` | — | squash | released (master 19:32Z) |
| X1 | `.github` declaration + shape V2 (D3) | none in Core — `Quantum-L9/.github` `.l9/repo-workflow.json`, `Repo.mk`, `ops/validate-starters.sh`, owned by the `.github` CTO | — | L2 merged | n/a | cross-CTO, via master |

Pool (CTO session_013kCcgMJhgAbGdAQ3qtoDwH, from 2026-12-01T16:24Z): one auditor
(session_013kCcgLURJKLqwVqvA9hxom) and up to three builders, cap four plus one auditor
(operator 2026-12-01). Builder A: #384 upkeep, then L5(a) after L4 merges (same file as L4,
serial). Builder B: L7 (disjoint paths). Builder C: L8 (l9-ci-sdk). Builders: A session_013kCcgL3yNz1knTXgAVd41d (L2 upkeep → L5a),
B session_013kCcgPDWh1bYNL6Nw6qTkR (L7), C session_013kCcgKZEVHrFQB29xBzmre (L8, l9-ci-sdk).

## Audit loop (L1 and L2)

1. Builder publishes through the sanctioned path (`make pr`).
2. Auditor runs `l9-pr-audit` at the exact head against the lane spec and
   AGENTS.md invariants; each finding is a failing test under `tests/`.
3. Builder fixes code until those tests pass; never edits auditor tests.
4. Auditor re-audits at the new head; PASS@<head> is required for
   `ready-to-merge`.

## Final state at the 2026-12-01 halt (operator 23:37Z / 23:59Z)

This section supersedes the State column above. Merge shas are on `main`; the
full detail is in [handoff/END_SESSION_BRIEF.md](handoff/END_SESSION_BRIEF.md).

| Lane | Final state |
|---|---|
| L1 | merged #381 → `626a7440` |
| L2 | merged #384 → `f1962f4b` |
| L3 | HELD (D6), not started |
| L4 | merged #390 → `d4018c3a`; runtime proof NOT_RUN (sink ~08:47Z 2026-12-02) |
| L5a | merged #393 → `4a3f26d1`; runtime proof NOT_RUN (same sink run); L5b HELD |
| L6 | HELD (D9); 2 CEG hits remain (`odoo_driver.py:551`, `test_shell_scripts_parse.py:112`) |
| L7 | merged #392 → `caa75831`; runtime proof NOT_RUN (nightly 07:17Z 2026-12-02) |
| L8a / L8b | l9-ci-sdk #149 → `7de738e9`, #150 → `79963fb4` |
| L9a / L9b | merged #395 → `cf7b7eba`, #398 → `01a053cf` |
| L10 | HELD (moot: no merge queue live) |
| L11 | merged #397 → `1640a609` |
| PIN-INV | done (report in builder C transcript; summarized in the brief) |
| PIN-1 | merged #400 → `d10967bc` |
| PIN-2a | merged #403 → `af950848` |
| PIN-2b | NOT STARTED (wind-down); first build ref `ee337f84`; auditor tests lost at archive |
| PIN-3, PIN-4 | NOT STARTED |
| SDK-ADVANCE-1 | step 1 merged #404 → `75d1c8d8`; step 2 rides in PIN-2b; next target SDK `e9407b71` |
| SDK rule case 1 | l9-ci-sdk #152 → `e460ae52` |
| SDK ROUTING-2 | l9-ci-sdk #153 → `e9407b71`; EIE re-scan 24 → 11 |
| CI-CLASS | spec merged #401/#402/#405; build NOT STARTED (operator must see summary) |
| PIN-2 spike | #399 closed |

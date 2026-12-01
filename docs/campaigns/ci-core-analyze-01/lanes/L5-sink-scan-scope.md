# L5 — nightly sink: judge tracked files only (F7, F8)

**State: part (a) released by the master (2026-12-01T12:5xZ), to run after L4
merges, by the same builder, serially (both edit `tools/nightly_sink.py`).
Part (b) is HELD: it is the operator's decision.** Tests first, written by the
auditor, per tool; the builder implements; the auditor audits the exact head.

## Problem (EVIDENCE F7, F8)

- **Scope (F7).** The sink checks the consumer out at the workspace root
  (`.github/workflows/nightly-sink.yml:165`), installs the SDK inside it at
  `.l9/runtime/sdk` (`:219`; `.github/actions/provision-sdk/action.yml:31-34`),
  and scans `.` (`L9_SCAN_ROOT: .`, `:363`; `bandit -r .`, `:2033`, whose
  exclude at `:2026` omits `.l9/runtime`). The installed, untracked SDK source
  is therefore judged as the consumer's code. Enrichment.Inference.Engine: 469
  of 541 open alerts are under `.l9/runtime/sdk/source/**` (master's read).
- **Ratchet (F8).** `judge` (`tools/nightly_sink.py:526-556`) compares one
  global alert set with the previous night. Cursor-Governance went 35 → 1661
  when nine categories started on 2026-11-22 (run 45045102416 vs 44931898648):
  every first-night finding counts as a rise.

## Part (a) — RELEASED: tracked files only

1. Before counting and before upload, the sink drops every SARIF result whose
   location is not a path in `git ls-files` of the scanned consumer revision.
   One place, tool-agnostic: semgrep, CodeQL, actionlint, gitleaks,
   no-bytecode, sha-pins and bandit alike.
2. The rolling issue reports the dropped count per category.
3. `./.l9/runtime` is added to bandit's exclude (`nightly-sink.yml:2026`, by
   re-rendering from the tool).
4. A result with no location, or a location that cannot be resolved against
   the tracked list, is not silently dropped: the behaviour for it is decided
   by the auditor's tests and stated in the PR (fail-closed or counted; never
   vanished).
5. Not chosen: moving the SDK install path (provision-sdk fixes it at
   `.l9/runtime/sdk` as a compatibility input).

Consequence to state in the PR: open counts fall on every sink consumer. That
is a verdict change by design (fewer findings counted, none added); the real
per-category counts after (a) are the evidence part (b) needs.

## Part (b) — HELD (operator)

Proposal: per-category baselines, so a category's first night starts its own
baseline instead of tripping the ratchet.

**Why it is held (master, 12:5xZ).** Starting a baseline per new category
accepts every finding open that night as "accepted" and turns the ratchet green
with them open — a waiver by another name (EIE alone has 72 on its own files,
including path injection in `app/`).

Once (a) has run one night, the CTO publishes here, per consumer, the exact
findings (b) would accept. The operator then chooses one of:

| Option | Effect |
|---|---|
| baseline-per-category | each new category's first night becomes its bar; open findings stay open and green |
| fix-to-zero-first | no new baseline; the ratchet stays red until the consumer's own findings are fixed |
| per-class waivers in the central ledger | named, reviewable waivers for specific rule classes; everything else counts |

## Exclusive write paths (part (a))

- `tools/nightly_sink.py`
- `.github/workflows/nightly-sink.yml` (re-render only)
- `tests/tools/`

## Tests first (auditor, per tool)

- an untracked `.l9/runtime/sdk/source/x.py` result is dropped and counted as
  dropped, for each tool's SARIF shape;
- a tracked result is kept;
- dropped counts per category appear in the rendered issue, and the snapshot
  round-trips unchanged in format;
- the bandit exclude in the rendered workflow contains `./.l9/runtime`;
- the rendered workflow matches the tool's render (existing render test).

## Delivery

Core main runs the sink centrally; the rendered workflow takes effect on the
next scheduled night after merge. No pin advance is needed for the sink itself.

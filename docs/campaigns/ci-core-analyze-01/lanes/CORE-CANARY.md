# CORE-CANARY — shrink the promotion-canary render, then advance CORE_ACTIONS_PIN to f750d4b

Campaign `ci-core-analyze-01`, decision CL2=A. Builder lane, one PR in
Quantum-L9/l9-ci-core with two commits. CTO session
`session_01X2K62HQm161oxvQHXctmSb`. This file restates the lane brief; the
brief is the authority.

## Task

1. **The canary.** On main, `tools/promotion_canary.py render` writes
   `.github/workflows/promotion-canary.yml` at 511,770 bytes. Re-rendering
   against main, after #439's 272-byte `MERGE_GROUP_BASE` block, gives 512,042
   bytes. That is over GitHub's 512,000 limit, so
   `test_the_committed_canary_fits_githubs_workflow_file_limit` fails. Shrink
   the render structurally (for example by factoring steps the head and base
   legs repeat) and restore at least 10% headroom. The canary's behaviour and
   verdict stay the same; no check is weakened.
2. **The pin advance.** Advance every `CORE_ACTIONS_PIN` use from
   `6209f251d49b607f11ed08983f1ea17503274772` to
   `f750d4bbc740b88637035c01f395c58e9efd3ddd`, using the repository's own
   tools:
   - `tools/advance_core_action_pins.py` on `org-ci.yml` (5 pins) and
     `central-semgrep.yml` (14 pins);
   - `tools/nightly_sink.py render` and `tools/promotion_canary.py render`;
   - the pin at `analyze-semgrep.yml:295`.

   Update the tests that pin the SHA
   (`tests/workflows/test_org_repository_verification.py:20`,
   `tests/workflows/test_workflow_toolchain_pins.py:36`). Follow AGENTS.md
   §56/§57/§61 and add the dated section they require.

This changes the required check for every org repository. The PR body
therefore carries the canary plan: Cursor-Governance, then Semantic Compiler,
then Website-Bot. Baseline Analyze times on CG#1600, #1555 and #1557 are
14m24s, 11m54s and 10m17s. Rollback is a revert.

## Acceptance criteria

- The rendered canary is at most 460,800 bytes, and the size test passes.
- `promotion_canary.py render --check` and the canary verdict pass on the PR.
- `advance_core_action_pins.py --check` passes for every pinned workflow at
  `f750d4b`.
- `pytest tests/workflows` passes.

## Design (builder's decision, recorded)

Compact the committed file with YAML anchors and aliases (AGENTS.md §62):

- `render` still builds the full workflow.
- `compact` writes each repeated step once, anchored by its content digest,
  and aliases every later copy.
- `expand` restores the full text exactly, and every comparison (render
  check, `head-current`, `base-current`, `render_sdk_pins`) reads expanded
  text.

Why YAML anchors and aliases:

- An alias is the same YAML node, so nothing a runner executes changes. That
  holds even in a pin-advance pull request, where head and base differ.
- Both GitHub Actions and actionlint 1.7.10 or newer support them (Core locks
  1.7.12).

Alternatives rejected:

- **Stubbing the canary's CI-CLASS step.** The canary always classes `code`, so
  a stub would give the same output, but it would stop exercising that step.
- **Moving the leg record script to a fetched tool.** That adds a checkout per
  leg and saves only about 16 KB.

Result: 512,042 bytes expanded, 295,727 bytes compact.

# CIR-L3 — advance Core action pins so consumers run #564

Campaign `cir-2026-12-12` (CTO-CI-RELIABILITY), CIR-006: a fix is complete only
when consumers consume it. Brief sha256
`773cf6be8c34b18cd155938b60bdc31b6a8b261bccb9db93bf4fe772cc3e3e37` (CTO ASSIGN
CIR-L3, msg CIR-A8). Procedure: AGENTS.md §16 "Activation is a pin advance".

Governing projection: `l9.projection/coding-agent-execution@1`, bundle
`@acbd296b0714`.

## R

**R = `7662a65c101f2ce43834e53ddc83e16c1f4bb658`.** That is the origin/main tip
when the lane ran (2026-12-12), and it is the merge of #564 (the report-plugin
`.pth` fix in `run-repository-verification`).

- **7662a65 is an ancestor of R:** they are the same commit.
- **R is an ancestor of origin/main:** R is the tip.
- **Every replaced pin is an ancestor of R**, checked with
  `git merge-base --is-ancestor` and the compare API:
  - `ca586f31`, `6d5e866`, `44d85a6`, `c6f256a`, `75c74f1`: ancestors of R.
  - `def55c54` (`profile-normalize-semgrep.yml`, `resolve-governance`): **not an
    ancestor of main**. Compare `def55c54...7662a65` reports `diverged`, ahead 497
    and behind 2. That pin already broke §16 ("never advance to a revision that
    is not an ancestor of main"), and this advance replaces it.

## Base: stacked on #560 (and why)

1. **Overlap.** The advance was first made on a branch from `origin/main`.
   `git merge-tree --write-tree origin/pr-560 HEAD` then reported textual
   conflicts with open #560 in five files: `analyze-semgrep.yml`,
   `central-semgrep.yml`, `nightly-sink.yml`, `org-ci.yml` and
   `promotion-canary.yml`. Both PRs rewrite the same pin lines.
2. **Stacking.** Per the brief, this lane is stacked on #560, merging bottom-up
   with #560 first. #560 is not edited.
3. **Base used.** `PR_STACK=auto` could not resolve a single stack tip, because
   sibling open-PR chains target main (#556, #560, #566, #567, #568). The lane
   worktree was therefore created with an explicit base: #560's head branch
   `agent/claude-code/CIA-CORE-SDK-PIN-2.1.1-step2` @ `0cce9ea2`, which already
   contains `7662a65`. The authorization reason is recorded in the worktree
   receipt.
4. **The main-based attempt** (local commit `8217ae2`) is superseded by this
   stacked branch and is not published.

## What changed

| File | How | Lines |
|---|---|---|
| `org-ci.yml`, `nightly-sink.yml`, `central-semgrep.yml`, `analyze-semgrep.yml`, `normalize-semgrep-report.yml`, `publish-analysis.yml`, `publish-sarif.yml`, `profile-normalize-semgrep.yml` | `tools/advance_core_action_pins.py R --workflow <file>` | 64 `uses: …/actions/<name>@<sha>` lines only |
| `promotion-canary.yml` | `tools/promotion_canary.py render` (a GENERATED file: "Do not edit … run render") | its Core action pins, plus the generator's derived step digests and content-keyed YAML anchors |
| `nightly-sink.yml` line 26 | `tools/render_sdk_pins.py` | the derived "Analyze steps digest" comment only |

- **No mode flips and no other workflow edit.** Outside the generated
  `promotion-canary.yml`, the only non-pin line changed is the regenerated digest.
- **Why `promotion-canary.yml` is regenerated, not rewritten by the pin tool.**
  The file embeds a base leg rendered from origin/main's `org-ci.yml`, which must
  keep main's pins. Rewriting it with the pin tool would also change that base
  leg, and `render --check` would fail.

## Checks (stacked tree)

```text
advance_core_action_pins.py R --check --workflow <each of the 9 files>  -> all Core action pins at R (9/9)
promotion_canary.py render --check                                      -> matches org-ci.yml
render_sdk_pins.py --check                                              -> every SDK revision mirror renders the default
make validate                                                           -> validate: PASS, core-validate: PASS
make change-policy                                                      -> rc=0
```

### Tests: pin constants track the advance (CTO ANSWER CIR-A9)

**R choice (CTO ANSWER CIR-A9):** R = `7662a65` is accepted. It contains #564 and
is an ancestor of main, so it satisfies "7662a65 ⊆ R ⊆ main". It is also still
the origin/main tip when this lane was published (re-fetched 2026-12-12).

**Constants changed.** Each one asserts the pinned revision and moves only to R.
No test logic, assertion shape or selection changed.

| File:line | Old | New |
|---|---|---|
| `tests/workflows/test_analyze_semgrep_event_class.py:12` `GOVERNANCE_RESOLVER_PIN` | `6d5e866f089486830fe02807b999adb3737e8a03` | `7662a65c101f2ce43834e53ddc83e16c1f4bb658` |
| `tests/workflows/test_org_repository_verification.py:20` `PIN` | `6d5e866f089486830fe02807b999adb3737e8a03` | `7662a65c101f2ce43834e53ddc83e16c1f4bb658` |
| `tests/workflows/test_workflow_toolchain_pins.py:36` `LOCKED_SEMGREP_ACTION` | `6d5e866f089486830fe02807b999adb3737e8a03` | `7662a65c101f2ce43834e53ddc83e16c1f4bb658` |
| `tests/workflows/test_phase_3_workflows.py:29` (`resolve-governance@` literal) | `def55c54ff4ba654c2ebea088dde71db0b5f7135` | `7662a65c101f2ce43834e53ddc83e16c1f4bb658` |
| `tests/workflows/test_phase_4_workflows.py:108` (`retrieve-artifacts@` literal) | `c6f256a1c06dcb837b377d58b0247e2892a3ef0f` | `7662a65c101f2ce43834e53ddc83e16c1f4bb658` |

**Two constants beyond the original three.**

- **How they were found.** The first three were found by the targeted pin
  tests. The last two surfaced only when the nearest test groups
  (`tests/workflows`, `tests/tools`) ran.
- **What they assert.** Each is a `uses: …/actions/<name>@<sha>` literal for a pin
  this lane advanced. That is the same class CIR-A9 granted: "constants whose job
  is to assert the pinned revision".
- **Why they are in this PR.** They fail for no reason other than the pin
  constant, so CIR-A9's blocker clause does not apply. They are flagged here for
  the CTO's review.
- **A pin off main.** The phase-3 literal asserted `def55c54`, which is not an
  ancestor of main (see R above).

**Before the constants changed** (stacked tree, pins advanced): 6 targeted
failures (192 passed), then 3 more in the groups (1833 passed). On #560's head
the same tests all pass: 194 targeted, and 11 for phase 3/4.

```text
FAILED tests/workflows/test_analyze_semgrep_event_class.py::...::test_governance_resolver_pin_exports_the_identity_map_output
FAILED tests/workflows/test_org_repository_verification.py::...::test_org_workflow_uses_immutable_core_action_pin
SUBFAILED(workflow=analyze-semgrep.yml|central-semgrep.yml|nightly-sink.yml|promotion-canary.yml) tests/workflows/test_workflow_toolchain_pins.py::SemgrepInstallPathTests::test_every_semgrep_installing_workflow_uses_the_locked_action
```

**After the constants changed:**

```text
targeted pin tests (5 files)            -> 194 passed, 259 subtests passed
tests/workflows tests/tools (-n 4)      -> 1834 passed, 3 skipped, 1968 subtests passed
advance_core_action_pins.py R --check   -> all Core action pins at R (each of the 9 workflows)
promotion_canary.py render --check      -> matches org-ci.yml
render_sdk_pins.py --check              -> every SDK revision mirror renders the default
make validate                           -> PASS
make change-policy                      -> rc=0
full suite                              -> NOT RUN (gate)
```

Original finding (kept as history):

- **Classification: test constants that encode the pin.** Each test hardcodes
  the revision it expects the workflows to pin:
  - `tests/workflows/test_analyze_semgrep_event_class.py:12` `GOVERNANCE_RESOLVER_PIN`
  - `tests/workflows/test_org_repository_verification.py:20` `PIN`
  - `tests/workflows/test_workflow_toolchain_pins.py:36` `LOCKED_SEMGREP_ACTION`

  All three hold `6d5e866`.
- **Precedent.** Every earlier advance updated these constants in the same PR:
  #509 (`b892d2a` → `ca586f3`) and #560's `17d3bca` (→ `6d5e866`).
- **Outside this lane's write paths.** The brief's write paths are the workflow
  pin lines and this spec, so the constants are not changed here. That is raised
  as a CTO-QUESTION.
- **Hold.** The PR is not reported ready-to-merge while these tests are red.

### An earlier miss, found by the tests

The first run of the pin tests also failed
`test_advance_core_action_pins.py::Pin1SingleSourceSdkRevisionTests::test_pin1_check_passes_on_this_tree`:

```text
::error file=.github/workflows/nightly-sink.yml,line=26::... does not render .l9/sdk-compatibility.yaml default 0ce94d7d...; run python3 tools/render_sdk_pins.py
```

The "Analyze steps digest" in `nightly-sink.yml` is derived from the analyze
steps, which hold the advanced pins. Running `tools/render_sdk_pins.py`
regenerated it, and that test now passes.

### CI repair: canary base leg (Promotion canary, run 48944823792)

The first push failed `Promotion canary (Core)`:

```text
FAIL the pull request changes the analyze steps, but its embedded base leg is not the base tip's:
... run `python3 tools/promotion_canary.py render --base origin/<base>`
```

- **Cause.** The canary embeds a base leg rendered from the pull request's
  base. This PR's base is #560's branch, not main. It had been rendered from
  `origin/main`.
- **Fix.** Re-rendered with
  `render --base origin/agent/claude-code/CIA-CORE-SDK-PIN-2.1.1-step2`
  (`0cce9ea2`). The head legs pin R (17 pins) and the base legs pin #560's
  `6d5e866` (17 pins). `render --check` passes against that base.
- **After the fix.** `tests/workflows` and `tests/tools`: 1834 passed.
  `make validate`: PASS.
- **When #560 merges, re-render.** Once #560 merges and this PR's base becomes
  main, the base leg must be re-rendered from `origin/main`.

## Lessons (recorded here, not in memory, per operator directive 2026-12-12)

- A "pin lines only" advance still has generated consequences:
  `promotion-canary.yml` (render) and the nightly-sink analyze-steps digest
  (`render_sdk_pins.py`). Run both generators and their `--check` after the pin
  tool.
- Three workflow tests pin the Core action revision as constants, so an advance
  is never workflow-only.
- `PR_STACK=auto` does not resolve when several sibling PR chains target main.
  An explicit `--base` on the overlapping PR's head is the working route.

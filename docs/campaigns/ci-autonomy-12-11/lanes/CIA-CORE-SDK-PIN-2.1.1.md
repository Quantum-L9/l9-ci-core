# CIA-CORE-SDK-PIN-2.1.1: spec

Campaign `ci-autonomy-12-11`, lane `CIA-CORE-SDK-PIN-2.1.1` (priority (a): unblocks Gate v1.2.1). Modelled on #549 (CORE-SDK-PIN-2.1.0 step one).

## SPEC

- Admit and list the v2.1.1 release SHA in .l9/sdk-compatibility.yaml.
- Move the pinned SDK SHA (and any workflow `uses:`/sdk-ref, pyproject or uv.lock pin #549 moved) from 2b5e8bd8 to 94a9eec6.
- Add the admit test for 94a9eec, with RELEASE_CANDIDATE_SHA = EXPECTED_SHA, not a literal default (the PIN-1 lesson from #549).
- Verify the AST-ROUTING-004 rule in the pinned SDK no longer matches a route decorator: run Core's semgrep fixture or rule test if Core has one, and otherwise note that the SDK's own fixtures cover it.
- Change nothing else.

## Resolution

- **The release SHA is the tag commit `0ce94d7dff969cc0dc2c5474875ed33774ef796a`, not `94a9eec6`.** `refs/tags/v2.1.1` is an annotated tag: its object is `94a9eec6325dad24ef316fecf8dc495fbd72e30d` (type `tag`), which peels to commit `0ce94d7d`. #549 admitted v2.1.0's tag commit (`2b5e8bd8`, the peel of tag object `8838adde`), and provision-sdk checks out a commit, so the admitted revision and the test file are `0ce94d7d` / `test_sdk_admit_0ce94d7.py`.
- **No pin moves.** #549 moved no default, workflow `uses:`/sdk-ref, pyproject or uv.lock pin: it listed the release and kept the default (step one), leaving the default advance to step two. `2b5e8bd8` was never the default (the default is `342f80b5`), so there is nothing at `2b5e8bd8` to move. This PR reproduces #549 exactly: entry listed after `2b5e8bd8` (rollback stays second), admit test with `RELEASE_CANDIDATE_SHA = EXPECTED_SHA`, `Repo.mk` and `test_core_self_hosting.py` registration.
- **Entry fields verified at `0ce94d7d`:** `requirements.txt` sha256 `96cad347…` (byte-identical to `2b5e8bd8`); all 17 `required_cli_paths` answer `--help` (installed from the released commit); the integration contract stays `l9.integration-contract/v1` (metadata 2.1.1). The 2b5e8bd8..0ce94d7d range is #183, #185, #186 with no CLI, ruleset or dependency change.
- **AST-ROUTING-004:** Core has no Semgrep rule test for it (no Core test names the rule). The SDK's own fixtures cover it: at `0ce94d7d`, `semgrep --test` on `tests/fixtures/semgrep/rules/python/l9-routing.py` passes with Semgrep 1.171.0 and 1.186.0, and the packaged rule reports 0 `gateclient-bypass-execute` findings over Constellation.Gate `1f96144` `constellation-gate/src` (the release that failed on `bc678190`).
- **What unblocks Gate is step two, not this PR:** Core's executed SDK pin is still the provision-sdk / workflow fallback `bc678190` (`.github/workflows/analyze-semgrep.yml:244`, `publish-analysis.yml:35`, `publish-sarif.yml:32`, and the pinned `provision-sdk` action). Step two advances those and the default to an admitted revision.

## Step two (CTO decision (A); master M-ASN-CI-211 lane P1-D SDK-RUNTIME, advisory mode)

SPEC: advance the Core compatibility default `342f80b5` → v2.1.1 `0ce94d7d`, including the executed workflow and action refs: the default, the §16 action pin to `6d5e866`, and the `analyze-semgrep.yml` fallback, through the existing qualification, with a rollback path stated in the PR. Then the Gate `l9-release.yml` re-pin.

Done in this PR (AGENTS.md §72):

- `default.revision` → `0ce94d7d`; `0ce94d7d` first, `342f80b5` second (tested rollback).
- Every `ca586f3` Core action pin → `6d5e866f` by `tools/advance_core_action_pins.py` (`org-ci.yml` 5, `central-semgrep.yml` 14; `nightly-sink.yml` 15 `--check`), plus `analyze-semgrep.yml`'s `install-semgrep` and `provision-sdk` pins (the release path provisions through the latter; `44d85a6` does not list `0ce94d7d`).
- `analyze-semgrep.yml`'s `sdk-revision` fallback `bc678190` → `0ce94d7d`, made a rendered mirror of the default in `tools/render_sdk_pins.py` (PIN-1 forbids an unrendered copy of the default; `test_pin1_no_other_copy_of_the_default_revision_exists` caught the first, hand-written version).
- Qualification: `render_sdk_pins.py --check` passes; `make validate` and `make check` pass; `tests/workflows`, `tests/tools` and `tests/provisioning` pass in full (1256 + 570 + 102).
- Rollback: AGENTS.md §72 (revert the default, render, pins back to `ca586f3`, including `analyze-semgrep.yml`'s two advanced pins).

The Gate re-pin (`Quantum-L9/Constellation.Gate` `.github/workflows/l9-release.yml` lines 64 and 95, `@89c9bc4e…` → this PR's merge) is a separate pull request in that repository.

# Lint and Gate SDK evidence from the nightly (2026-12-22)

Founder decisions of 2026-12-22: lint evidence comes from the nightly's own run, apart from
type checks. A repository that depends on the Gate SDK proves its packet tests and its SDK
version. A repository that does not depend on it is not judged on either.

Each full-suite leg writes one `l9.core-leg-evidence/v1` file
(`.l9/core-leg-evidence.schema.json`) with `tools/leg_evidence.py record`, after the leg's
verdict. The shadow job asks the pinned `l9-ci` to project it
(`observation project-leg`) beside the leg's tests observation, for the
[one decision per revision](revision-decision.md).

| Observation | `passed` | `failed` | `error` (reads as not proven) |
|---|---|---|---|
| `l9.lint` | every lint command of `make check` exits 0 | one reports findings | `check` has no linter, one cannot be isolated, or a tool broke |
| `l9.transport-packet` | the tests that import the Gate SDK ran and passed | one failed | none ran, one was collected and never ran, or the SDK version under test is unknown or not the locked one |
| `l9.gate-sdk-alignment` | the locked SDK is the current release | it is another | no lock and no exact pin, or no release could be read |

## How each fact is measured

- **Lint.** `make -n check` names the phase's commands. Each `ruff`, `biome`, `eslint` or
  `prettier` check among them runs once more on its own, in the folder `make` runs it in.
  Sub-makes, package scripts, `cd` and the usual runners (`uv run`, `uvx`, `npx`,
  `poetry run`, `python -m`, `timeout`, `command`) are followed.
- **What cannot be followed makes the result unknown, with the reason.** That is any other
  command that names a linter, a `make`, a package script or a task runner such as
  `pre-commit`, `tox` or `turbo`, whatever stands before it: a pipe, `||`, `bash -c`, `nice` or
  `docker run`. So are a linter that changes files and a file pattern only the shell expands.
  A command that only installs, finds or asks the version of a linter is not one.
- **Every other command** is listed under `not_lint` and not judged. A linter inside a script
  file is not seen; the script is listed there.
- **A linter that cannot start** has no exit code. Each one is asked for its `--version`
  first, because `python -m ruff` without ruff exits 1, as it does for findings.
- **Findings in a changed workspace** are not a failure: a test may have left the file.
- **Dependency.** Every tracked `pyproject.toml` and `requirements*` file. Copies under
  tests, fixtures, specimens, receipts, examples, templates or docs do not count. An
  unreadable manifest is an error, never "no dependency".
- **Packet tests** are the test files that import `constellation_node_sdk`, read from the
  sessions the leg already recorded. A test that reaches the SDK only through a helper is
  not counted. A test counts as run only when a session reported it: a run that stopped early,
  or only collected, lists the rest as unreported.
- **Current release.** Read from GitHub before any code of the repository runs in the leg, so
  no later step needs a token.
- **Locked version.** `uv.lock`, else an exact version, tag or commit in the requirement. A
  moving tag such as `v1` without a lock is no version.

A leg that reused an earlier result, or has no repository contract, writes no evidence. So
does a leg whose recording broke or took longer than 20 minutes, and it keeps its verdict.
One thing can still turn a green leg red: GitHub refusing the upload of the file, as for the
leg's own receipt.

## Measured 2026-12-22

Ten repositories, their own `make setup`, at `main`. Packet tests come from nightly run
51031810112, so only Gate_SDK is at the exact revision that ran.

| Repository | Lint | Gate SDK | Packet tests |
|---|---|---|---|
| Cognitive.Engine.Graphs | pass | 1.3.4, current | 459 run, 0 failed |
| Enrichment.Inference.Engine | pass | 1.3.4, current | 1,141 run, 0 failed |
| Cursor-Governance | pass | 1.3.4, current | 1 run, 0 failed, 4 skipped |
| Constellation.Gate | pass | `v1` without a lock: not proven | 511 run, 0 failed |
| Gate_SDK | pass | is the SDK | 773 run, 0 failed |
| l9-assurance, l9-harness, l9-ci-sdk, l9-meta-injector | pass | not a dependency | not applicable |
| .github | `check` has no linter: not proven | not a dependency | not applicable |

The lint commands took 0.0 to 0.6 s with ruff and 9.4 s with eslint.

Joined with that night's findings and tests, and judged by the SDK and Assurance branches
that carry this change: l9-ci-sdk is `proven`, 4 of the ten fail and 5 are not proven. What
they lack is no longer lint or packets. Nine lack or fail repository metadata, and five have
an incomplete test receipt. The leg evidence was measured at `main` and only its revision
was set to the nightly's, so this shows the join, not a decision about those revisions.

## Delivery

The projector ships in the next `l9-ci-sdk` release, and "not applicable" in the next
`l9-assurance` release. Until the pinned SDK has the projector the shadow job says so and
projects nothing. The binding engine moves the SDK pin.

Tests: `tests/workflows/test_assurance_shadow_observations.py`, `tests/workflows/test_nightly_full_suite.py`.

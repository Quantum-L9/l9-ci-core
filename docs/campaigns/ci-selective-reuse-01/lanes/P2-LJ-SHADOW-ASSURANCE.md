# P2 L-J — the shadow assurance path

Contract: CI-SELECTIVE-REUSE-01/P2-REUSE-ACTIVATION (reissue 2). Gate B confirmed and
the hold on this lane released by the founder 2026-12-22. Evidence: the 57 published
decisions of sink run 51014977326 (29 subjects) and full-suite run 51031810112 (28).

| Item | State |
|---|---|
| C1 the reader looked for a field no decision has | confirmed, fixed |
| C2 the shadow's SDK is installed by a hand pin | confirmed, bound to the engine; 2.5.0 admitted |
| C3 one revision is judged as two decisions, neither can pass | confirmed; decided: one decision per revision |
| C4 the pull-request shadow has never run | confirmed; waits for L-K |
| C5 repository metadata fails for three repositories | proposal refused as written: it runs consumer code in the sink |
| C6 full-suite failures reach the Resolver without an analysis | confirmed; shape decided, held |

## C1

0 of 399 control results carry `unknownCategory`; Assurance's control result is closed.
All 255 undecided ones name entries of the decision's `unknowns` in `unknownRefs`, and
those hold the category. `nightly_shadow._control` now joins them. A reference to no entry
reads `unknown`, never `missing-evidence`. The test fixtures had the field too, which is
why the tests passed; they now have the published shape.

Replayed over the 57 decisions: 25 were labelled `inconclusive-evidence`; 17 of those are
`missing-evidence` and 8 are not. The 32 others are unchanged.

## C2

`L9_SHADOW_SDK_REVISION` is the one copy, in nightly-full-suite.yml's `shadow` job;
pr-receipt-shadow.yml reads it from there. `.l9/bindings.yaml` `shadow-sdk` lets the engine
move it. The pin is still 2.2.0: the engine moves it, not this change. Run read-only, the
engine reads `drifted`, 02f6c832 to 471942ee (v2.5.0).

`provision-sdk` refuses a revision Core has not admitted, and nothing on a pull request
provisions the shadow's SDK, so an unadmitted release would have merged and failed at
night. `test_the_pinned_sdk_is_admitted_and_projects_tests` stops that proposal. 2.5.0 is
admitted here (default unchanged): requirements.txt is byte-identical to 2.4.0's, and all
18 required CLI paths answered `--help` at 471942ee.

## C3 — one decision per revision (founder decision 2026-12-22)

The sink judges findings and the full suite judges tests, each against all seven
mandatory controls, so each always lacks the other's evidence. 0 of 57 decisions pass and
none can.

Decided: **one decision per revision, over both evidence sets, with all seven controls
mandatory. Evidence about two different revisions is never combined; that revision is
reported as not proven.** This replaces an earlier relayed choice of two profiles.

| Control | Evidence on these runs |
|---|---|
| Evidence revision consistency | passes on all |
| Mandatory findings absent | 24 of 29 pass, 5 fail |
| SDK validation | 29 of 29 pass |
| Tests | 17 of 28 pass, 3 fail, 8 undecided |
| Repository metadata | 1 passes, 8 fail, 20 have no evidence |
| Lint | none on any subject |
| Transport packet | none on any subject |

Two profiles would have passed on 1 of 28 repositories, because of repository metadata,
while dropping lint and transport packet.

Built in `tools/revision_decision.py` (docs/revision-decision.md). Replayed over the same two
runs with the pinned tools: 28 repositories, 12 failed, 16 not proven, 0 proven. The sink's
own per-run evaluation is unchanged; it is a check of that run's evidence, not a decision.

Follow-ups, each separate, neither control dropped:

1. **Lint evidence.** Core receipts carry no typed lint outcome (tool, command, coverage,
   result) and the SDK has no `l9.lint` projector.
2. **Transport-packet evidence.** No producer emits `l9.transport-packet`.

## C4

pr-receipt-shadow.yml: 0 runs on 2026-12-22. Wiring it to pull requests waits for L-K
step 5, as the contract says.

## C5

Reported by the CI-INTELLIGENCE-LOOP-CONVERGENCE-01 session: `L9.CI.REPOSITORY_METADATA`
fails for l9-harness, l9-assurance and l9-pr-repair, because Core renders their manifest
with the SDK's format. Proposed: pass `--declared-generator` when a repository tracks
`.l9/repository-manifest.json`.

The SDK accepts two kinds of declared generator (l9-ci-sdk `repository/manifest.py`):
`l9-ci-sdk`, rendered in memory, and `command`, which runs the repository's own program.
The sink scans a clean checkout in which nothing has run, and later in the same job mints a
token that writes code scanning results and issues. A `command` generator would run consumer
code before that. So the rule Core can take is: use the declared generator only when its kind
is `l9-ci-sdk`; for `command`, emit no observation and say so. A `command` generator needs a
job of its own with no secret. Not built here: the step is in central-semgrep.yml, whose
rendered copies the open pin advance (pull request 735) also changes.

## C6

The Resolver matches jobs named `Nightly <owner/name>` (resolver-feedback.yml); the suite's
are `Full suite <owner/name>`, so a failed suite leg is sent as `no_analysis_run`.

Shape: the suite leg's receipt artifact already names the repository, the revision and the
matrix leg. It gains one file, `l9-core-analysis-run.json`, with the run id and attempt of
the newest sink run whose leg scanned that revision, or none. The Resolver then reads that
run's bundle. Held: nothing the nightly feedback path emits may change until that session's
two nights of fingerprint evidence are in.

## Question answered

No Core consumer depends on Assurance reporting `pass` for an empty mandatory set or an
empty lineage. Core reads `verdict`, each control's status and `unknowns`
(`tools/nightly_shadow.py` `_decide`), never a lineage result, and no profile it evaluates
has an empty mandatory set.

## Verification

- 15 owning test modules pass; mypy, ruff, workflow integrity, `render_sdk_pins --check` and
  `nightly_sink.py render --check` are clean.
- The Resolver at f930ab94 reads finding bundles only, never the shadow's artifact, so
  this change does not alter what the feedback path emits.
- Full suite NOT RUN (gate): it is CI's.

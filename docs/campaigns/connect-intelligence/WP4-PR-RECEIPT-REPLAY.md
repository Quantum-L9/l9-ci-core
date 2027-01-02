# WP4 — a pull request's Analyze receipt, replayed to an independent decision

CONNECT-INTELLIGENCE, 2026-12-19. Evidence for `docs/nightly-full-suite.md`
§ Pull-request receipt.

## What was run

Three genuine receipts of `org-ci.yml` pull_request runs of this repository
were downloaded by artifact id, each archive's sha256 checked against the
digest GitHub reports for it, and given to
`tools/nightly_shadow.py --source pr-receipt` with the real tools:

| Tool | Revision | How it was installed |
|---|---|---|
| l9-ci-sdk (`l9-ci observation project-tests`) | `02f6c832fa99ea652bdf7292f24a3f946a339405` | `uv sync --locked --no-dev` of that checkout, Python 3.12. This is not Core's `provision-sdk` wheel lock; the hosted job uses that. |
| l9-assurance | `58d78b658f348e5d4b0850e499a822efdd87da62` | as `nightly-full-suite.yml`'s shadow job |
| l9-harness | `2849072d14ab772d9cdf7f02a2360d537994f6ed` | as `nightly-full-suite.yml`'s shadow job |

Profile `l9.pull-request`, policy `l9.organization-default`. The configuration
digest is the sha256 of `org-ci.yml` at each receipt's `core_sha`, the same for
all three: `ab74edda775033fd9b4d5b40b067be6a7fa2a1bc45d09c52319628f5e873e34a`. Each receipt was evaluated twice; the two
`shadow.json` files, observations, Harness packages and decisions were
byte-identical for every receipt. The suite was not rerun.

## Result

| Pull request | Run | Job | Receipt verdict | `L9.CI.TESTS` | Category | Routing |
|---|---|---|---|---|---|---|
| #694 | `50400291270` | success | incomplete | `indeterminate` / `CONTROL_EVIDENCE_ERROR` | inconclusive-evidence | investigate qualification coverage: the run does not demonstrate its tests; compare once, at this revision, with the repository's own and deep test evidence |
| #690 | `50399899413` | failure | fail | `fail` / `CONTROL_POSITIVE_FAILURE` | agreement | diagnose the measured test failure of this revision |
| #677 | `50154782022` | success | incomplete | `indeterminate` / `CONTROL_EVIDENCE_ERROR` | inconclusive-evidence | investigate qualification coverage: the run does not demonstrate its tests; compare once, at this revision, with the repository's own and deep test evidence |

Two of the three jobs were green while their receipt was `incomplete`: Analyze
collected 2,051 of 3,824 (#677) and 2,069 of 3,842 (#694) expected test
identities. The job conclusion alone told a reviewer "passed"; the independent
decision says the run does not demonstrate its tests. That is the decision
difference this work package was asked to show. #690 is the control: a measured
failure stays a failure, in agreement with its receipt.

What this does not show: that the missing tests ran nowhere. Core's `Repo.mk`
runs an explicit pull-request subset in Analyze and the whole catalog in
`test-deep` and `self-ci.yml`, so the routing is "compare with that evidence at
this revision", not "the tests were skipped".

## Bindings and digests

| Pull request | Tested revision (merge commit) | Run head (branch) | Run times | Receipt | Observation | Harness package | Decision |
|---|---|---|---|---|---|---|---|
| #694 | `e5157104031623a42cab1053212eb6e82aa0cdb1` | `aa960c4403ca5917506f36fecdbfb894d36ab28a` | `2026-12-18T22:18:54Z` → `2026-12-18T22:23:01Z` | `sha256:20168de490622607257c55076ace913d1ea6c0524c38b78e9a57baf2d0faa315` | `sha256:034f21d924b46c710f060e546fe84efeac0128194310f635dcc8d0a4c5783e92` | `sha256:382a52981b7373cd2d8dbca60111357d99b79901df6e7ceb73d877543c1d8a70` | `sha256:2703fce48e2dbc623675fc720825d74f4a7e8bf24b98a97a63868736469ee32e` |
| #690 | `5b330980161b34cba5175bf1f5409c0ead39e654` | `27bea12404dfe01e0f2a15f86597dffde380510e` | `2026-12-18T22:16:25Z` → `2026-12-18T22:20:28Z` | `sha256:599b8313728831face70f04bd41f4a5636683101c86de734b73d2e695305c3c8` | `sha256:190570de4db81e28c2cf92d351a042e0297dbf9a51d7e227a68aafcd55829e58` | `sha256:1b75f2a60976565cd75e643bec45bcd56c817e84e6c9ddd4d7c59112260d3876` | `sha256:34288dcc3cdd05c5001f2dfa2dd633ac00f85ec969aa6883f53c71143f50e7b6` |
| #677 | `018dd1da2af90ff271236a213e7826e18ab27be3` | `8818298043ec5604d0b4540586d18dc4e7c3a675` | `2026-12-17T20:51:31Z` → `2026-12-17T20:55:01Z` | `sha256:f1318b7bce05d99550aa17f2e3fb72b05fdfa0875da296a928bafd2377e846a0` | `sha256:6641c80a3b19dc71d81ed87b599a4905405788c316157b2e0e5142373c747a58` | `sha256:a8a556754a528c9b978cd981541a789367930c639b2504eb8a6defd15e191844` | `sha256:34a6d6231e527db611ad3b2fe69a44653b2b2f7f798eab8ab2951dbea70d54c2` |

In every case the tested revision differs from the run's head: the receipt
binds the merge commit, and naming the branch head instead yields revision
drift, not a decision.

## Hosted proof, 2027-01-02 (intelligence loop, first iteration)

The workflow exists on the default branch, so `workflow_dispatch` can run it.
Two dispatches against run `53188206777` failed at the bind step and exposed
a real assumption gap: that run's `head_sha` is a single-parent commit, not
the merge commit its receipt binds — the dispatcher must name the tested
merge commit, and `bind_run` now also accepts the identity form (revision ==
`head_sha` is itself a merge commit) that GitHub serves for some
pull-request runs. Both refusals were correct behaviour, loudly reported;
the fix is in `tools/nightly_shadow.py` with tests.

The third dispatch, against this document's own subject (run `50400291270`,
revision `e5157104031623a42cab1053212eb6e82aa0cdb1`), completed **success**
(run `53235918627`, 2027-01-02T02:28Z) and reproduced the local result
exactly: category `inconclusive-evidence`, `L9.CI.TESTS`
`CONTROL_EVIDENCE_ERROR`, decision `INDETERMINATE` — the green job whose
receipt collected 2,069 of 3,842 expected test identities does not
demonstrate its tests. The full pipeline (bind, receipt download, SDK
projection, Harness replay, Assurance decision) now runs hosted
end-to-end; the artifact `l9-pr-receipt-shadow-50400291270-53235918627-1`
carries the decision package.

## Not done

- Reviewer action on a routing, recorded 2027-01-02: the hosted run's
  routing for run `50400291270` was "investigate qualification coverage: the
  run does not demonstrate its tests". The investigation and the engineering
  action already exist in production and are the answer to exactly this
  routing class: the consumption ledger's R-14 found pull-request receipts
  green at 120 s having run a median 4 % of their selection, and Core PR
  #878 (merged 2027-01-01) made a pull request's own changed tests run
  first, a cut one red and named, and a stopped run never reusable. The
  routing therefore changed an engineering action — it is the evidence
  trail behind R-14's "a green check means the selection ran" obligation —
  and the workflow stays.

Reviewer action at review time, recorded 2027-01-02 (iteration 3): a second
hosted dispatch against PR #677's subject (run `50154782022`, revision
`018dd1da2af90ff271236a213e7826e18ab27be3`) completed success (run
`53298955416`) with the same routing: `inconclusive-evidence`,
`L9.CI.TESTS` `CONTROL_EVIDENCE_ERROR`. Acted on as reviewer: the routing's
"investigate qualification coverage" was discharged against current
production receipts — Cursor-Governance runs `53297889058` and `53295142089`
(2027-01-02) now carry `completeness` and a `test-scope` block whose
`base_proof` names exactly why the tests defer to the nightly ("no
merge_group run of this workflow proves <base>"), instead of a green job
silently standing for an unrun selection. That is the R-14/#878 behaviour
in the receipt itself. Disposition: routing acted on, workflow earns its
keep, no deletion. The proof is now: dispatch → routing → named reviewer
disposition against live receipts, recorded here.
- The first replay used the tool's wall clock for the observation's times and
  was therefore not byte-identical across runs; the source now carries the
  run's own times. The fixtures in `tests/fixtures/nightly-shadow/pr-receipt-*`
  are these three receipts.

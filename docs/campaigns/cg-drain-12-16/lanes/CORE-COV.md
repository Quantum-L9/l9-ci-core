# CORE-COV — Analyze exports its `make test` coverage for consumer Sonar

Campaign `cg-drain-12-16`, lane `CORE-COV`. Decisions DR13 (finish what was started; a defect correction, not a feature) and DR16 (agents merge Core PRs on green).

## Defect

Every consumer PR fails SonarCloud's "coverage on new code" condition at 0%, so `stack_safe_merge` refuses the PR (CEG #773 and #774 today). Core's model is that Sonar reuses the Cobertura report from Core's own test run and never runs a second one:

- `.github/actions/run-sonar` and the Core #289 pattern implement that model;
- `tools/pr_expense_guard.py` `_retag` enforces it, tagging any pytest inside a Sonar job `SONAR_PYTEST`.

The Analyze job (`org-ci.yml` `analyze`) runs `make test` but exported no coverage, so a consumer had nothing to import. CEG's repo-local attempt, #775, was refused by the guard, correctly.

## Spec

- Analyze's existing `make test` run produces Cobertura XML and publishes it in the shape run-sonar consumes. There is no second test run and no expense-guard rule change.
- Consumers whose Sonar gates on new-code coverage pick it up without editing their own repository. CTO ANSWER addendum: the consumer wiring is the consumer's own lane, kept minimal.
- Core's tests for org-ci, run-sonar and the guard cover the export, and the guard still rejects a second pytest in a Sonar job.

## Mechanism (reuses what exists)

| Piece | What it does |
|---|---|
| `run-repository-verification/pytest_report/l9_analyze_report.py` | The observational pytest plugin Analyze already loads into every phase (CORE-RECEIPT). When `L9_ANALYZE_COVERAGE` names a directory, the phase's own pytest session writes one `coverage-<pid>-<n>.xml` there. If pytest-cov measures the session (`--cov`), the report is written from pytest-cov's combined data after pytest-cov's own reporting. Otherwise the plugin starts coverage.py with the repository's own configuration (`source`, `omit`) and no data file. It never calls `report()`, so a configured `fail_under` cannot fail a run that did not ask for coverage. It respects `--no-cov` (PR-TEST-SCOPE). It writes nothing from an xdist worker, a nested pytest, or an xdist session without pytest-cov. Every error is swallowed. |
| `run-repository-verification/run.py` | Sets `L9_ANALYZE_COVERAGE=$RUNNER_TEMP/l9-analyze-coverage` for the final test phase only, and only for a repository that uses pytest-cov. That is read statically by the PR-TEST-SCOPE reader `tools/pr_test_scope.py` `uses_pytest_cov`, so the repository already ships coverage.py. Core owns the variable: run_v2 drops a caller's value. Each verification clears stale reports. |
| `org-ci.yml` `analyze` step `coverage_upload` | Uploads that directory as `l9-core-coverage-${run_id}-${run_attempt}-${matrix_id}`, beside the phase durations. It is telemetry: `always()`, `if-no-files-found: ignore`. |
| `run-sonar` inputs `coverage-artifact`, `coverage-run-id`, `github-token` | Downloads the artifact (pinned `actions/download-artifact` v4.3.0, the same pin as `self-sonar.yml`) into `<project-base-dir>/.l9-core-coverage`, then admits every `*.xml` in it through `check_coverage.py --report-dir`. An artifact with no report fails closed. A token is used only for a cross-run download. |

## For a consumer (the CEG lane)

- **Artifact:** `l9-core-coverage-<run_id>-<run_attempt>-<matrix_id>`. The default matrix id is `org-semgrep`.
- **Inside it:** one or more `coverage-<pid>-<n>.xml` at the artifact root, all Cobertura.
- **run-sonar inputs:**
  - `coverage-artifact`: the name above.
  - `coverage-run-id`: the Analyze run's id, when Sonar runs in another workflow run.
  - `github-token`: a token with `actions: read`. The default is `github.token`.
- run-sonar fetches the artifact itself, so a consumer only switches its Sonar job to run-sonar with these inputs. The Sonar job must run after Analyze finishes; ordering it there is the consumer's wiring, for example `workflow_run`.

## Activation

The `coverage_upload` step and run-sonar act at the Core revision a caller uses. The export itself is in `run-repository-verification`, which `org-ci.yml` pins (`CORE_ACTIONS_PIN`, §16). It produces reports once that pin advances past this change. Until then the upload finds no file and does nothing.

## Out of scope

No change to expense-guard policy, Sonar quality-gate settings, a consumer repository, bindings or receipts. PR-TEST-SCOPE's `--no-cov` on a scoped pull request (Cursor-Governance) stands.

## Amendment 2026-12-29: a pull request Core did not measure is scanned without coverage

**Defect.** Since TEST-NIGHTLY (2026-12-21, `docs/test-phase-nightly.md`) a pull request of a repository without `test_phase: pull_request` runs no test phase, so Analyze uploads no coverage artifact. `run-sonar` then failed in `actions/download-artifact` ("Artifact not found for name: l9-core-coverage-…") before any scan: a red Sonar job for a reason outside the diff (Cognitive.Engine.Graphs#893, job 162814519967).

**Rule.** `run-sonar`'s first step, `coverage_handoff.py`, decides what an absent artifact means. It acts only on a `pull_request` that names another run (`coverage-run-id`).

| Artifact | Evidence | Outcome |
|---|---|---|
| present | | imported, as before |
| absent | the same Analyze job's receipt records `selected_suite.action` `nightly`, `scoped` or `none` | scanned without coverage; the job summary and a notice say coverage was not measured |
| absent | that receipt records `not_run` because the job reused an earlier run | decided by the reused run's receipt, found by the digest the reuse key names |
| absent | anything else: no receipt, another job's receipt, a `full` test phase, an unknown scope | fails; no scan |
| absent | any other event (push, schedule, `workflow_run`) | fails in the download, as before |

**Why coverage is excluded, not just missing.** SonarQube Cloud reads a scan with no report as 0% on new code, not as "absent". Cognitive.Engine.Graphs#830 was scanned that way on 2026-12-21: `new_coverage` 0.0 on 3,866 lines, and the "Sonar way" gate (at least 80%) failed. With `sonar.coverage.exclusions=**/*`, the documented property for leaving files out of coverage, a file carries no coverage measure, and a gate with no `new_coverage` value has no such condition to fail (Cognitive.Engine.Graphs#801, which changed no coverable line, passed that way). Every other condition still applies.

**Why not skip the scan.** A skipped check counts as passing in the merge tooling (Cursor-Governance `ops/autonomy/stack_safe_merge.py` `PASSING_CHECK_CONCLUSIONS`), so skipping would read as green with nothing analysed, and a new issue would reach `main` unseen.

**Known limits.**

- A `test_phase: pull_request` repository whose unclear change ran the bounded catalog with coverage off records `full`, so its absent artifact still fails. No such repository imports coverage through `run-sonar` today.
- Coverage on `main` is the consumer's own job (Cognitive.Engine.Graphs `sonar-coverage`, fed by its deep plan). Core's nightly full suite uploads none to Sonar.

**Reach.** A consumer gets this when the binding engine advances its `run-sonar` pin. The caller changes nothing. Tests: `tests/actions/test_run_sonar.py` (`CoverageHandoffTests`, `RunSonarActionTests`).

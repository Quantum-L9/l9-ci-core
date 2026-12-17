# CORE-SONAR — Core runs an opted-in consumer's Sonar scan (Fix B)

Campaign `cg-drain-12-16`, lane `CORE-SONAR`. Founder ruling (2026-12-17, 1:55 PM EST): "Fix B in Core as the permanent compute-once design. When it lands, CEG switches over and the duplicate test run goes away." Decisions DR13, DR16.

## Defect

A consumer that wants Sonar coverage today runs a `workflow_run` job that checks out pull-request code while holding `SONAR_TOKEN` (CEG `.github/workflows/sonar.yml`, the pwn-request pattern, CEG alert 1323). A `workflow_run` job runs with secrets even for a fork's pull request.

## Design

Core's Analyze run already checks the consumer out, runs its tests and exports their Cobertura coverage (CORE-COV). Core also runs the scan, from the same run's coverage, so no consumer carries a secret-holding `workflow_run` job and no test runs twice.

| Rule | How |
|---|---|
| Opt-in per repository | `.l9/core-sonar.json`, schema `l9.core-sonar/v1`: `organization`, `project_key`, optional `host_url` (https origin, default `https://sonarcloud.io`) and `quality_gate` (`advisory` default, or `blocking`). Unknown keys are refused. No file means no scan; a malformed file means no scan and a reported reason, never a failure. |
| Default-branch config only | The opt-in, host, organization, key and gate, and the base `sonar-project.properties`, are read at the default branch's tip, never at the revision under analysis. Core strips every property that could redirect the scanner or name a credential (`sonar.host.url`, `sonar.projectKey`, `sonar.organization`, `sonar.token`, `sonar.login`, `sonar.password`, `sonar.scanner.*`, `sonar.ws.*`, `sonar.region`, `http(s).*`, `proxy*`) and passes the result as the scanner's settings file. |
| No token for untrusted code | Eligibility comes from the event payload, never from an empty token: a pull request whose head repository is not this repository (a fork, or a deleted fork), and any run Dependabot triggered (actor, sender or pull-request author), are not scanned. Only `pull_request`, `merge_group` and `push` are scanned. |
| Coverage handoff | The scan imports the artifact Analyze's `coverage_upload` step names, `l9-core-coverage-<run_id>-<run_attempt>-<matrix_id>`, through `run-sonar`'s `coverage-artifact` input. |
| Docs are never scanned | `Quantum-L9/.github` ADR-0021 (Founder order 2026-12-17: "Ci should omit docs folder org wide… Fix it upstream"). The settings Core writes always set `sonar.exclusions` and `sonar.coverage.exclusions` to the root-anchored `docs/**` first, then the repository's own patterns from its default branch. A repository may add exclusions, never remove `docs/**`; a docs-only change adds no analyzed or coverable new line, so it cannot fail coverage on new code or the Quality Gate. |
| Analyze is never weakened | The scan is its own job after Analyze (wiring PR). A Sonar outage cannot turn Analyze red. An `advisory` gate never fails a run; `blocking` fails only the Sonar job. |

Secret availability, as verified: `org-ci.yml` is the organization ruleset's required workflow and runs in the consumer repository's context. An organization secret granted to the consumer is visible there: `L9_GITHUB_READ_TOKEN` resolved (masked) in l9-deploy's required Analyze run (job 153914881662), and Core requires it be visible to every governed repository (AGENTS.md §27). Whether a consumer's repository-level secret is visible is not documented by GitHub and could not be probed from the agent's proxy; CEG's adoption run is its first live proof, with an organization `SONAR_TOKEN` granted to the repository as the fallback.

## Delivery

1. **This PR:** `.github/actions/resolve-core-sonar` (`core_sonar.py`, `action.yml`) and `tests/actions/test_core_sonar.py`. Dormant: no workflow references it.
2. **Wiring PR:** the `sonar` job in `org-ci.yml` (`needs: analyze`, `contents: read`, `actions: read`; checkout of the analyzed revision plus the default branch; this action; `run-sonar` with `coverage-artifact`, the token only in the scan step) and its workflow tests, at the Core pin (§16).
3. **Consumer follow-up (CEG lane):** add `.l9/core-sonar.json` to Cognitive.Engine.Graphs (`organization` `quantum-l9`, `project_key` `Quantum-L9_Cognitive.Engine.Graphs`) and delete the interim `.github/workflows/sonar.yml`.

## Out of scope

No change to Analyze's gates, the expense guard, Sonar quality-gate settings in SonarCloud, rulesets, or any consumer repository.

# l9-ci-core v3.0.0

The first release since v2.0.0, and the first that records Core as the organization's
centrally selected CI runtime. It covers 930 commits.

Cutting this release changes nothing downstream. Governed repositories run Core `main`
through the GitHub organization ruleset, and `refs/tags/v2` is not moved.

## Why a major version

Interfaces that existed at v2.0.0 are gone:

- **Reusable workflows removed:** `pr-pipeline.yml`, `nightly.yml`, `baseline-ratchet.yml`,
  `pre-commit-ci.yml`, `release-publish.yml`, `sbom.yml`, `scorecard.yml` and
  `trio-governance.yml`.
- **Governance presets removed:** the per-repository governance packs and workflow templates
  under `presets/python/` and `presets/typescript/`. Core resolves governance itself.
- **Inputs removed:** `governance-root` from `resolve-governance`, `validate-governance` and
  `analyze-semgrep.yml`; `registered-profile-path` from `container-release`.
- **Inputs now required:** `build-artifact-manifest` (`artifact-name`, `repository`,
  `repository-revision`, `routing-record`), `publish-check` (`run-id`, `matrix-id`),
  `render-publication` (`gate-result`) and `validate-release` (`tag-object`,
  `release-commit`).

A repository on the organization path needs no change. One that still calls a removed
workflow or input keeps the revision it pins, until it drops the call.

## Highlights

- **One central analysis.** `org-ci.yml` runs on every governed pull request and merge
  group. Consumers carry no Core workflow copy and choose no Core or SDK revision.
- **One repository contract.** `make setup`, `validate`, `check` and `test` mean the same in
  every repository. Core stamps and checks the facade, the formatters and the toolchain
  pins.
- **Receipts.** Every analysis uploads an immutable record that proves its collection was
  complete. An identical tree that already passed is not run again.
- **Tests at night.** Pull requests run lint, types and a bounded test selection. The full
  suites run nightly, and their findings become issues.
- **Binding convergence.** One engine keeps the pins between repositories current, follows
  released and deployed versions, and proves its proposals before they merge.
- **Autonomous releases.** `release-runner.yml` cuts a repository's tag and GitHub Release
  when its version changes. `container-release` builds, scans, attests and publishes one
  image, and asks l9-deploy to deploy it.
- **Settings as code.** Repository settings and rulesets are declared, applied and audited.

## Known issues

- `attest` (Control plane attestation) reports UNKNOWN on `main`: the organization's
  `GH_TOKEN` cannot read the immutable-releases setting. Nothing about the control plane is
  known to be wrong, but nothing proves it either until the token can read it.
- SonarCloud's quality gate fails on the security rating of new code: nine findings in Core's
  own tools, mostly paths taken from command-line arguments.
- `container-release` sends its deployment request with the caller's `GH_TOKEN`, so a
  read-only token publishes an image and then fails to request its deploy.

## Verify

```
python3 -m unittest discover --start-directory tests --pattern 'test_*.py'
```

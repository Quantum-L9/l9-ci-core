# Assurance observation fixtures (CORE-OBS-SHADOW)

Test data for `tests/workflows/test_assurance_shadow_observations.py`. Nothing
here is a contract Core owns; the observation schema belongs to the SDK.

- `finding-bundle.json`: a real `l9.finding-bundle/v1` (schema 1.2.0) produced by
  `l9-ci semgrep run --language python --no-registry-config` at the Core-pinned
  SDK `7de738e9d33193f2ca72bbd6f8de4d1b92f5011c` with Semgrep 1.186.0, on a
  one-file repository whose `eval()` call yields one packaged-rule finding.
- `mandatory-findings.json`, `sdk-validation.json`, `repository-metadata.json`:
  the observations the three shadow projector steps of
  `.github/workflows/central-semgrep.yml` emitted when their `run:` scripts were
  executed with that SDK's `l9-ci` on that bundle. The repository-metadata
  observation is `failed` because the fixture repository has no MANIFEST.md;
  the projector derives that status.
- `observation.schema.json`: a byte copy of
  `l9_ci/schemas/v1/observation.schema.json` at SDK `7de738e9`, sha256
  `219cbd11edb958e09578d0450469acdd85c357d18ca1de9356cd270290c56b6a`. The test
  pins the digest, so the copy cannot drift silently from that revision.

# L29-CORE-PKGDIR: package_dir freeze exception in the release engine

Campaign `cic-convergence-12-10`, founder decision D1. Lane spec from the CTO,
carried beside the code it governs.

Brief-SHA256: 239dd2abfc8352d373c749723b53d45393df2f7580c51e9523f3a02660fc3969

## Decision (verbatim)

> Approve the narrowly scoped package_dir freeze exception in l9-ci-core.
> Support the existing nested package layout generically, preserve a single
> version authority, enforce repository path containment, preserve
> root-layout compatibility and all existing release guarantees. No unrelated
> release-engine development.

## Scope

One PR in `tools/l9_release` (config and schema; build, plan and publish only
where they read the version) and `tests/release_engine`.

Non-goals: any other release-engine change (sbom/attest, the release-runner
workflow, new modes), Gate repository changes, org CI enrollment.

## Design (lane-local decisions)

| Decision | Choice | Why |
|---|---|---|
| Field | The existing `version_authority`, no new field | It is the field the engine already reserves for the version file. One field means one version authority by construction, and `FIELDS` and the closed schema keep the same keys. |
| Nested form | `version_authority` may be a contained repository-relative path whose last component is the adapter's file (`constellation-gate/pyproject.toml`) | The adapter/file consistency assertion is kept: the basename must equal the adapter's file. |
| Derived values | `ReleaseConfig.version_path`, `version_file`, `package_dir` (`"."` for root) | Every consumer derives from the one declared path. |
| Containment | Parse time: refuse absolute paths, `..`, `.`, empty components, backslashes and non-normalised spellings. At the ref: every component must be a tree or blob, with no symlink (`git ls-tree`). On the materialised clone: the package dir resolves inside the clone. | Fail closed with a typed `VersionPathRefused` (a `ReleaseRefused`, exit code 1) with `reason` set to `not_contained`, `symlink`, `absent_at_ref`, `not_a_file` or `ancestor_config`. |
| Single read path | `config.read_release_version(workspace, config, ref)` | Every read site goes through it: build, plan, plan's prior-major read, verify, and verify's prior-major read. No version read remains outside it. |
| Prior-major read | Refuse with `absent_at_ref` when the major tag's commit lacks `version_path` | The forward-only proof is never made from the root file or any other path. |
| uv / npm parent discovery | Nested only. Refuse when a strict ancestor directory inside the repository holds `pyproject.toml`, `uv.toml` or `.python-version` (python-uv), or `package.json` or `.npmrc` (node-npm) | Context7 `/astral-sh/uv`: uv searches "the current directory, or ... the nearest parent directory" for uv.toml or pyproject.toml, skipping a pyproject.toml without `[tool.uv]`. It walks every ancestor for `[tool.uv.workspace]` and reads `.python-version` from parents. Context7 `/npm/cli`: the local prefix walks up to an ancestor whose `workspaces` include the package, and loads that prefix's `.npmrc`. |
| Phases | Unchanged; make-v1 phases run at the repository root | Make is the repository's contract, not the package's. |
| Schema | `version_authority` becomes a pattern. The root `allOf` pairs are kept, now conditioned on a bare file name, and a top-level `anyOf` carries the nested adapter/file pairing. | The existing schema-agreement test stays unchanged and green. A new test proves the schema and the validator admit the same values. |

## Acceptance evidence

- Containment: `VersionPathConfigTests.test_escaping_paths_are_refused_with_a_typed_reason`,
  `NestedPythonUvLayoutTests.test_symlink_on_the_version_path_is_refused` and
  `test_declared_path_absent_at_head_is_refused`.
- Single authority: `test_nested_version_path_is_the_single_authority`,
  `test_nested_release_reads_only_the_declared_version_path` (plan, build,
  publish, verify and provenance all name the nested path).
- Prior-major refusal: `NestedPriorMajorTests.test_prior_major_without_version_path_is_refused`.
- Nested byte identity: `test_isolated_nested_build_is_byte_identical_across_runs`
  (two independent runs, every output file, the sdist holds only package files).
- Ancestor-config leak: `test_ancestor_build_configuration_is_refused`.
- Root layout byte-identical to main:
  `RootLayoutUnchangedTests.test_root_layout_build_is_byte_identical_to_main`.
  Its golden was captured from the engine at main `c0e7cd53`; the main engine
  run twice is stable, and this branch reproduces it byte for byte.
- Every pre-existing release-engine test is unchanged: 54 before, 66 after.
- Real-world: Constellation.Gate@3607fb5 with a nested declaration and real
  `uv 0.11.32` built `constellation_gate-1.2.0` (version from
  `constellation-gate/pyproject.toml`). The engine's two rounds and two
  independent runs were all byte-identical.

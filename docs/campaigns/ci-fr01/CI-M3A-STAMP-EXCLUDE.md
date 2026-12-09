# CI-M3A-STAMP-EXCLUDE — lane spec (CI-FR01, B15)

Brief-SHA256: c70c1119cba179d1b87486616951ffca7300c62140c187bef55b976bd881e2e5

The digest covers the CTO ASSIGN brief M-CI-066 from the line
`Brief-Kind: builder` through the last bullet of its `## PUBLISH` section,
UTF-8, LF line endings, one trailing newline. The relayed `&lt;n&gt;` and
`&lt;head&gt;` placeholders are hashed as `<n>` and `<head>`.

Operator decision CI1=B (master M-CI-017, recorded CI-M3), verbatim: "Proceed
with the central Core correction. Preserve byte-exact archives and eliminate
verified scanner false positives without weakening security coverage."

Issue: l9-ci-core#442. The PR references it and does not close it; the merge
closes it.

## Root cause

Core's stamped `.pre-commit-config.yaml` (`tools/l9_repo/stamp.py`
`render_pre_commit()`) and the `ruff.toml` preset took no repository input.
The formatting hooks of the stamped file (`ruff-check --fix`, `ruff-format`)
therefore had no sanctioned way to leave a byte-exact archive alone.

**Finding (scope).** In l9-state#5, the two hooks named in #442,
`end-of-file-fixer` and `trailing-whitespace`, were **not** Core's.

- Core's stamped file renders exactly three hooks: `ruff-check`,
  `ruff-format` and `mypy`. This was confirmed on l9-state@354a177e, whose
  stamped bytes (sha256 `2a4ecfa7…`) equal this Core's rendering.
- The two whitespace hooks come from Cursor-Governance's own
  `.pre-commit-config.yaml`, which its `make pr` gate runs over a consumer's
  changed files with `pre-commit run --config "$GOV/.pre-commit-config.yaml"`
  (Cursor-Governance `ops/scripts/run_pr_precommit.sh:83,228`).

That half of #442 is a Cursor-Governance change, reported to the CTO as a
CTO-QUESTION and out of this lane. In Core, the formatting hooks that can
honour a declared exclude are `ruff-check` and `ruff-format`.

## Change

| Concern | Where |
|---|---|
| A repository-owned declaration `.l9/format-exclude.json` (`l9.format-exclude/v1`, `{"schema", "exclude": [pattern, ...]}`), read by Core and never written by it | `tools/l9_repo/stamp.py` `FORMAT_EXCLUDE_PATH`, `declared_format_exclude` |
| Validation; a malformed declaration raises `ContractError` naming the problem, for every caller | `validate_format_exclude` |
| The alternation of the patterns as one `exclude:` line on `ruff-check` and `ruff-format` only | `render_pre_commit(exclude)`, `FORMAT_EXCLUDE_HOOKS` |
| Threaded through `stamp`, `validate` (`classify_stamp`) and inherited resolution | `render_profile(..., exclude)`, `render_declared`, `tools/l9_repo/inherited_config.py` `resolve` |
| Documentation | `docs/repository-execution-runtime.md` ("Format exclude"), the `stamp.py` module docstring |

Validation (each rule fails closed):

- exactly `schema` and `exclude`;
- 1 to 32 distinct strings;
- each string at most 200 characters, with no control characters;
- each pattern a valid Python regular expression, and the combined
  alternation compiles too;
- no pattern matches the empty string, which would exclude every path;
- no pattern, and no combination of the patterns, matches every path of a
  fixed set of representative repository paths (`.+`, `^.`), which would
  exclude every path too.

Pattern semantics were checked in the locked pre-commit, 4.4.0
(`toolchain-lock.json`). A hook's `exclude` is a Python regex `re.search`-ed
against repository-relative paths (`pre_commit/commands/run.py`
`filter_by_include_exclude`). Context7 was not reachable from this session
(needs sign-in), so the installed source was read instead.

**Security coverage is unchanged.** The declaration never reaches any of the
following, and nothing here adds a path allowlist to any scanner:
- `mypy`;
- `ruff.toml`, so the central Ruff lint gate still sees every file;
- `.gitleaks.toml`;
- gitleaks, Semgrep and CodeQL.

## Acceptance → tests (`tests/repo_execution/test_format_exclude.py`)

| Brief requirement | Test |
|---|---|
| A declared exclude reaches only the formatting hooks | `test_only_the_formatting_hooks_carry_the_exclude`, `test_nothing_but_the_formatting_hooks_changes`, `test_the_rendered_exclude_matches_as_pre_commit_applies_it` |
| No security hook's configuration changes with or without it | `test_no_other_core_owned_file_changes_with_a_declaration` (every profile, every other Core-owned file including `.gitleaks.toml`, `ruff.toml`, `mypy.ini`) |
| A malformed exclude fails the stamp with a clear error | `test_a_malformed_declaration_fails_the_stamp_and_writes_nothing` (16 malformed shapes, message asserted, workspace byte-unchanged), `test_a_malformed_declaration_fails_validate_and_resolution`, `test_a_symlinked_or_directory_declaration_is_refused` |
| No declaration → byte-identical to the current output | `test_pre_commit_bytes_are_exactly_the_pre_442_rendering` (verbatim pre-#442 text), `test_every_profile_renders_the_same_bytes_with_no_declaration`, `test_a_stamp_without_a_declaration_writes_no_exclude` |
| Round trip and drift | `test_stamp_renders_the_declaration_and_validate_proves_it`, `test_a_declaration_changed_after_the_stamp_is_reported_for_re_stamping`, `test_an_inherited_pre_commit_config_resolves_with_the_declaration` |

Negative controls, each planted in a scratch copy:

| Planted defect | Result |
|---|---|
| The exclude leaks onto `mypy` | `test_only_the_formatting_hooks_carry_the_exclude` red (hook `mypy`) |
| The exclude is dropped from `ruff-format` | two tests error |
| The empty-match guard is removed | three tests red |

Existing coverage is untouched and still passes: `test_stamp`,
`test_inherited_config`, the inventory guards. The new module is listed in
`Repo.mk` and `tests/repo_execution/test_core_self_hosting.py`.

## Decisions

- **The declaration is a separate repository-owned file, not a key in
  `.l9/repo-workflow.json`.** That file's V2 schema is a closed key set
  validated in `tools/l9_repo/contract.py` and in the admission bridge, so a
  new key would be a contract change. The choice is reversible and was raised
  with the CTO.
- **`render_file` is unchanged.** A declaration goes through
  `render_declared`, so with no declaration every call path is exactly what it
  was before.
- **A changed declaration is drift ("behind"), not integrity.** The file
  still holds stamped Core bytes; re-stamping renders the new declaration.

# L30-CORE-SONAR: fix the Sonar "D Security Rating on New Code" on main

Campaign `cic-convergence-12-10`. Lane spec from the CTO, carried beside the
code it governs.

Brief-SHA256: 40d69011f4b5e06a6feeb46174a1756161e57f30751dd9e2d19efe731a77f596

## Objective

FIX-FIRST. `SonarCloud Code Analysis` fails on every Core main push: the
Quality Gate reports "D Security Rating on New Code (required >= A)". The
public API (branch `main`, new-code period, re-queried 2026-12-11 at main
`c11817b`) lists 18 open VULNERABILITY issues:

| Rule | Severity | Location |
|---|---|---|
| pythonsecurity:S2631 | CRITICAL (the D) | `tools/l9_repo/stamp.py:350` |
| pythonsecurity:S8707 | MAJOR | `run-repository-verification/run.py:1666,1667,1715,1719`, `provision-sdk/lock_runtime.py:264`, `install-semgrep/lock_semgrep.py:357` |
| pythonsecurity:S8701 | MAJOR | `run-biome-check/check_biome.py:185` |
| pythonsecurity:S7044 | MAJOR | `publish-check/publish.py:232` |
| githubactions:S8544 | MAJOR | `self-ci.yml:47,48,49,102,103,104`, `control-plane-attestation.yml:100` |
| shell:S6506 | MAJOR | `install-biome/install.sh:85`, `install-consumer-ci/install.sh:12` |

Security Rating A on new code requires every one of them resolved in code.

## Rules of the lane

- Every fix is in code and at its root, with the minimal change that keeps
  behaviour. One PR per rule family, at most four, each with tests proving
  behaviour is unchanged.
- Forbidden: NOSONAR or any other suppression, "won't fix" or "false positive"
  dispositions (those are operator decisions), any Quality Gate or Sonar
  configuration change, and skipping or weakening a test.
- A finding that cannot be resolved without changing behaviour goes to the CTO
  as a question, with rule, location and evidence. It is never suppressed.

## PR plan

| PR | Family | Fix |
|---|---|---|
| #540 (this one) | shell:S6506 | `curl --proto '=https' --tlsv1.2` on both downloads: `-L` follows redirects, and `--proto` restricts every hop to HTTPS. |
| #541 | S8707 / S8701 / S7044 | Command-line paths and the Biome executable are normalised (`os.path.realpath`) and contained in `$RUNNER_TEMP` / the system temporary directory, or in the lock tool's own `locks/`. publish-check quotes the document's `head_sha` as one URL path segment. Every real caller's inputs are still accepted. |
| #542 | githubactions:S8544 (5 of 7) | The pip self-upgrade and the `requirements-ci` installs use `--require-hashes` on hash-locked files: `requirements-ci-locked.txt`, generated with Core's pinned uv from the unchanged declaration, and `requirements-pip-locked.txt`, at Core's pip pin. This fixes `self-ci.yml:47,48,102,103` and `control-plane-attestation.yml:100`. The CTO approved widening the write paths to these lock files. `self-ci.yml:49,104` are **parked** (see below). |
| — | pythonsecurity:S2631 | **Parked** (see below). |

`@v2` consumers of `install-consumer-ci` receive the S6506 fix only once the
stale `v2` tag (`ff4d6c9`) moves. Moving it is parked with the founder
(RCMT-D6) and is not in this lane's scope.

## Parked: pythonsecurity:S2631 (`tools/l9_repo/stamp.py:350`, CRITICAL)

The CTO parked this for the morning decision packet on 2026-12-11.

- **Flow.** `.l9/format-exclude.json` (`stamp.py:372`) is read into
  `validate_format_exclude` (`:317`), the patterns are compiled into `combined`
  (`:347`), and `combined.search(probe)` runs at `:350`.
- **Why no code fix keeps behaviour.** Each entry is "a valid Python regular
  expression" by contract (`l9.format-exclude/v1`, docstring `:300-307`;
  pre-commit consumes it as `exclude`). The validator must execute the pattern
  to enforce "cannot match every path". Sonar's recognised sanitiser,
  `re.escape`, would turn every regex into a literal.
- **Option A: narrow the contract** to a fixed grammar (anchored path
  prefixes and suffixes, compiled via `re.escape`). This resolves the finding
  in code, and an org code search on 2026-12-11 found no consumer declaring the
  file outside Core's own tests. It is still a contract change.
- **Option B: keep regex semantics** and add a structural ReDoS guard (refuse
  nested quantifiers; length is already capped at 200). This protects in
  practice, but the finding stays open and its disposition is the operator's.
- **Constraints.** No NOSONAR, no Quality Gate change, no configuration change.

## Parked: githubactions:S8544 at `self-ci.yml:49,104` (runtime install)

A hash-locked `requirements-repo-runtime` closure is visible to dependency
review. That review rejected it (#542, job 149771627954):

- `mypy@2.3.0` carries `MIT AND Python-2.0 AND Python-2.0.1 AND BSD-2-Clause`.
- `typing-extensions@4.16.0` carries `Python-2.0.1`.

Core's allow-list names `Python-2.0` and `PSF-2.0` but not `Python-2.0.1`. The
two alternatives within the mandate do not work:

- **Drop the packages.** Not possible: the lint job runs `python -m mypy`,
  `tools/check_toolchain_versions.py` asserts the installed mypy, and
  typing-extensions is a mypy runtime dependency.
- **Reuse an existing hash-locked file.** None in Core pins mypy, although three
  already pin `typing-extensions==4.16.0`.

The allow-list decision (add `Python-2.0.1`, or a per-repository exemption
under `run-supply-chain/repositories/`) is parked with the operator, so these
two install lines stay as they are on main. The CTO directive puts it under
the founder's steering that Sonar here is hygiene on pre-existing main debt.

## Expected end state

Once #540, #541 and #542 merge, the S6506, S8707, S8701 and S7044 families
are fixed in code, as are 5 of the 7 S8544 lines. **The main-branch Security
Rating stays D** until S2631 is decided, because a single open CRITICAL
vulnerability sets the rating to D. This lane does not claim Security
Rating A.

## Acceptance

- Sonar PR analysis shows 0 new vulnerabilities for each PR. After the merges,
  the main analysis shows 15 of the 18 findings closed. Three stay open and
  parked: S2631 at `stamp.py:350`, and S8544 at `self-ci.yml:49` and `:104`.
- Behaviour is unchanged, as the tests prove; no test is skipped or weakened.

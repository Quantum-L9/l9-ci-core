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
| 1 (this one) | shell:S6506 | `curl --proto '=https' --tlsv1.2` on both downloads: `-L` follows redirects, and `--proto` restricts every hop to HTTPS. |
| 2 | S8707 / S8701 / S7044 | Contain each CLI- or file-derived path, executable and URL at its sink, with the same accepted inputs. |
| 3 | githubactions:S8544 | Hash-locked installs (`--require-hashes`). Needs new lock files outside the listed paths: CTO-QUESTION. |
| 4 | pythonsecurity:S2631 | The patterns are regexes by contract (`l9.format-exclude/v1`), so no taint-recognised fix keeps behaviour: CTO-QUESTION. |

`@v2` consumers of `install-consumer-ci` receive the S6506 fix only once the
stale `v2` tag (`ff4d6c9`) moves. Moving it is parked with the founder
(RCMT-D6) and is not in this lane's scope.

## Acceptance

- Sonar PR analysis shows 0 new vulnerabilities for each PR. After the merges,
  the main analysis shows 0 open new-code vulnerabilities and Security Rating A.
- Behaviour is unchanged, as the tests prove; no test is skipped or weakened.

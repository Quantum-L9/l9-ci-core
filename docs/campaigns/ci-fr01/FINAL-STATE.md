# CI-FR01 — observed final state (campaign wind-down)

CTO DIRECTIVE M-CI-070 (master M-CI-020, step 2). This file records only
what I observed. It contains no plans and no new items.

**How it was gathered.** Every open-PR, merge and close fact below was read
over the GitHub REST API on 2026-12-09 between 03:36Z and 03:43Z:

- `pulls/{n}`;
- `commits/{head}/check-runs`;
- `issues/{n}/comments`, scanned for `AUDIT <verdict> <repo>#<n>@<sha>` lines.

Core `main` was `02c5c711` at writing. A fact I could not read over REST is
marked **UNKNOWN**. A statement that comes only from the CTO directive, and
that no PR records, is marked *(CTO directive; not verifiable over REST)*.

Check counts are taken at each PR's head. Skipped check runs are omitted,
because canary legs and the alternative publish branches skip by design.
"Audit at head" is the last `AUDIT` verdict whose SHA equals the current
head. Where no verdict matches, the last verdict on an earlier head is given
with its SHA.

## (a) Open pull requests

### Quantum-L9/l9-ci-core (18 open)

| PR | Head | Base | Lane (as stated in the PR) | Audit verdict | Checks at head (non-skipped) | mergeable_state |
|---|---|---|---|---|---|---|
| #492 | `8b6300aa` | `main` | none stated (`CI-M3A-STAMP-EXCLUDE` branch) | none | 24 success, 2 failure (`Repository contract`, the org required check), 1 in progress (Sonar) | blocked |
| #491 | `dfe18ccc` | `main` | M-CI-064; republishes #463 | none | 83 success, 2 in progress (canary legs) | unstable |
| #490 | `fb668887` | `agent/claude-code/ci-fr01-r470` (#489) | B8 / M-CI-064; republishes #471 | none | 81 success, 1 failure (`Core toolchain audit`), 1 in progress | unstable |
| #489 | `738e4c87` | `agent/claude-code/ci-fr01-r454` (#488) | M-CI-064; republishes #470 | none | 82 success, 1 in progress | unstable |
| #488 | `eb442540` | `main` | M-CI-064; republishes #454 | none | 94 success, 2 in progress | unstable |
| #487 | `d5b45ccc` | `main` | B14 (M-CI-057) | [PASS @d5b45ccc](https://github.com/Quantum-L9/l9-ci-core/pull/487#issuecomment-7539491000) | 28 success | clean |
| #484 | `69e39901` | `claude/foundation-admission-pipeline-xm6z8b` (#473) | none stated | [FAIL @69e39901](https://github.com/Quantum-L9/l9-ci-core/pull/484#issuecomment-7539086311) | 22 success, 2 failure (the org required check, `Repository contract`) | unstable |
| #483 | `40c7c9fd` | `main` | B13 (M-CI-053, M-CI-063) | [PASS @40c7c9fd](https://github.com/Quantum-L9/l9-ci-core/pull/483#issuecomment-7539504737) | 27 success | clean |
| #479 | `f9039997` | `main` | B8 | none | 84 success, 1 failure (`Core toolchain audit`), 1 in progress | unstable |
| #476 | `fecc48a3` | `main` | none stated | [PASS @fecc48a3](https://github.com/Quantum-L9/l9-ci-core/pull/476#issuecomment-7539470173) | 27 success | clean |
| #473 | `c7823084` | `main` | none stated | [FAIL @c7823084](https://github.com/Quantum-L9/l9-ci-core/pull/473#issuecomment-7539085909) | 25 success, 2 failure (the org required check, `Repository contract`) | unknown |
| #471 | `3a1f8546` | `agent/claude-code/CORE-427-GITLEAKS-SCOPE` (#470) | CORE-427 | none | 18 success, 6 failure (incl. `Promotion canary (Core)`, `Plan promotion canary`, `gitleaks`) | unstable |
| #470 | `436d68fd` | `claude/core-pin-advance` (#454) | none stated | none | 82 success, 2 failure (`Promotion canary (Core)`, a canary leg) | unstable |
| #467 | `f4c6e76f` | `main` | B2-COST-JUDGE (R-459-F) | [PASS @f4c6e76f](https://github.com/Quantum-L9/l9-ci-core/pull/467#issuecomment-7538670652) | 27 success | clean |
| #466 | `3c71b2f6` | `main` | R-458 | none at head; last [FAIL @df0c5352](https://github.com/Quantum-L9/l9-ci-core/pull/466#issuecomment-7537514314) | 25 success, 2 failure (`Repository contract`, the org required check) | blocked |
| #463 | `55fa7eba` | `main` | SDK-156R | [PASS @55fa7eba](https://github.com/Quantum-L9/l9-ci-core/pull/463#issuecomment-7530811288) | 26 success, 2 failure (`Promotion canary (Core)`, `Plan promotion canary`) | clean |
| #454 | `34e873dd` | `main` | none stated | [PASS @34e873dd](https://github.com/Quantum-L9/l9-ci-core/pull/454#issuecomment-7531659052) | 94 success, 2 failure (two canary legs) | unstable |
| #451 | `06ba3e60` | `main` | Dependabot | none | 19 success, 5 failure (incl. `Promotion canary (Core)`, the org required check, `Unit tests`), 1 neutral | unknown |

"The org required check" is the check named by
`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`.

### Quantum-L9/l9-ci-sdk (3 open)

| PR | Head | Base | Lane | Audit verdict | Checks at head (non-skipped) | mergeable_state |
|---|---|---|---|---|---|---|
| #171 | `31b1dad9` | `main` | SDK-REL-2 (branch) | [PASS @31b1dad9](https://github.com/Quantum-L9/l9-ci-sdk/pull/171#issuecomment-7539167641) | 28 success | clean |
| #169 | `32953e3e` | `main` | R6 (title) | none | 27 success, 4 failure (incl. the org required check, `Reconcile repository derived state`, `Lint, type-check, test, coverage`) | behind |
| #165 | `955e21f4` | `main` | SDK-156 | none | 27 success, 4 failure (same three as #169) | unknown |

The directive's list as of 22:42 EST matches this set exactly: core #492,
#491, #490, #489, #488, #487, #484, #483, #479, #476, #473, #471, #470, #467,
#466, #463, #454, #451; sdk #171, #169, #165.

## (b) Merged and closed this campaign

Each is verified by `pulls/{n}`. For a merged PR the merge commit matches the
one the directive names.

| PR | Outcome | Merge commit | Base | Merged / closed (UTC) |
|---|---|---|---|---|
| core#468 | merged into #462's branch | `536a2cb5` | `agent/claude-code/CORE-CODEQL-DEPENDABOT` | 02:10:28 |
| core#475 | merged | `568b4d6c` | `main` | 02:09:38 |
| core#465 | merged | `864f31d7` | `main` | 02:10:02 |
| core#450 | merged | `81233649` | `main` | 02:10:44 |
| core#474 | merged | `eededd3a` | `main` | 02:29:51 |
| core#478 | merged | `d18cb4c1` | `main` | 02:54:30 |
| core#482 | merged | `c268ec02` | `main` | 03:05:10 |
| core#480 | merged | `106fc92e` | `main` | 03:26:48 |
| core#485 | merged | `02c5c711` | `main` | 03:27:12 |
| sdk#168 | merged | `9cea3436` | `main` | 02:10:19 |
| sdk#170 | merged (supersedes sdk#166) | `0f215f0d` | `main` | 02:54:50 |
| sdk#166 | closed, not merged | — | `main` | 02:52:38 |
| core#462 | closed, not merged | — | `main` | 03:25:52 |
| core#481 | closed, not merged | — | `main` | 03:05:22 |

The directive gives these closures as "superseded (auditor CONCUR)" for
sdk#166 and core#462, and "superseded by #485" for core#481. Each closure is
observed; the reason is *(CTO directive; not verifiable over REST)*.

## (c) Lanes observed from PRs

| Lane | Observed in | State at writing |
|---|---|---|
| B2-COST-JUDGE | core#467 | open, PASS at head, clean |
| B3 | core#480 | merged `106fc92e` |
| B4-PEC-GRANTS | core#475, sdk#168 | both merged |
| B5 | sdk#170 (republished sdk#166) | merged `0f215f0d` |
| B8 | core#479; named as owner in core#490's body | #479 open, `Core toolchain audit` red |
| B10-REAUDIT-SPECS | core#478 | merged `d18cb4c1` |
| B12-AUDITOR-BRIEF | core#481 (closed), core#485 | #485 merged `02c5c711` |
| B13 | core#483 | open, PASS at head, clean |
| B14 | core#487 | open, PASS at head, clean |
| B1, B6, B7, B9, B11, B15, B16 | no PR names them | **UNKNOWN** |

## (d) Blockers and handoffs

Each item gives the directive's statement first, then what REST shows.

- **B9's venv fix is unpublished.** Its overlap waiver CI5 is
  operator-approved, and its fallback is to wait for #488–#490.
  - REST: no open or merged PR names B9.
  - The waiver and the fallback are *(CTO directive; not verifiable over
    REST)*.
- **#463, #454, #470 and #471 are to be superseded by #491, #488, #489 and
  #490; auditor CONCUR is pending.**
  - REST: the bodies of #491, #488, #489 and #490 each say "The CTO closes
    #463 / #454 / #470 / #471 as superseded after audit".
  - All eight are open.
  - None of #488–#491 has an `AUDIT` verdict at its head.
- **#473 and #484 wait on #476.**
  - REST: #484 is stacked on #473 (base `claude/foundation-admission-pipeline-xm6z8b`).
  - #484's body says activation "also needs #454 … and #476 (receipt_path
    rejects .github)".
  - #476 is open, PASS at head, clean.
  - #473 and #484 each carry a FAIL at their heads.
- **#467 waits on #487.**
  - REST: #467 is PASS at head, clean, with base `main`. No body text I read
    names #487.
  - The dependency is *(CTO directive; not verifiable over REST)*.
- **#479's `Core toolchain audit` is red until the activate PR.**
  - REST: `Core toolchain audit` fails at #479's head `f9039997`, and also at
    #490's head.
  - #490's body says that red "(expired GHSA-5h93-6whr-6q8j exception) is
    owned by core#479 (B8)".
  - Which PR is "the activate PR" is **UNKNOWN** over REST.
- **Operator decisions.** CI1=B and CI2=A are recorded as CI-M3 and CI-M4;
  CI3=A and CI4=A are conditional. CI-M3b, CI-M4 and the CI4 removal are not
  started or are unfinished. All of this is *(CTO directive; not verifiable
  over REST)*.
  - REST: core#492 is on branch `agent/claude-code/CI-M3A-STAMP-EXCLUDE`.
  - core#483 is the CI-M2 coverage matrix that CI4=A's condition requires; it
    is PASS at head.
  - No open PR names CI-M3b, CI-M4 or a CI4 removal.

## (e) Unfinished work per session

- **This session (B5, B13):**
  - sdk#170 is merged.
  - core#483 is open, PASS at `40c7c9fd`, all checks green, `clean`, and not
    merged.
  - This notes PR is the last step.
  - No other unpublished work.
- **Other sessions:** **UNKNOWN** over REST beyond the open PRs in (a) and the
  B9 statement in (d).

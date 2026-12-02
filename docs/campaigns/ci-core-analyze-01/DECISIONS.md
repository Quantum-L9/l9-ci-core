# Decisions — ci-core-analyze-01

Machine ledger: the CTO's `.l9/cto-mode/decisions.json` (`l9.cto-decisions/v1`).
This file is its retained, reviewable copy.

| Id | Question | Answer | Source |
|---|---|---|---|
| D1 | How is the `.github` required-check UNKNOWN_SCRIPT resolved? | **CORE** — "Fix it in l9-ci-core (recommended): a policy change so a cheap full test suite passes the check." | Operator, relayed verbatim by master `CTO ASSIGN ci-core-analyze-01` |
| D1a | Is make-v2 the remedy for `.github`? | No — superseded for this case by D1; make-v2 stays available to other repositories. | `.github` PR #285 UPSTREAM_REPORT "Rejected alternative: make-v2" (D10) + D1 |
| D1b | Scope boundaries | Unknown stays fail-closed; no allowlist; no per-repo exemption; no `.github`/facade/consumer edits; no tag cut without GATE | master brief NON-GOALS |
| D2 | Approve the design in [LANE_MATRIX.md](LANE_MATRIX.md) and [lanes/L1](lanes/L1-budgeted-full-suite.md), with ceiling 120 s | **APPROVE** (ceiling 120 s), with conditions below | master `CTO ANSWER` 2026-12-01T02:07Z |

| D2a | Is ADR 0003 part of L1? | No — dropped. `tests/governance/test_ci_runtime_invariants.py:162-183` admits exactly two Proposed ADRs bound to `L9-CI-CORE-001..006`; the record lives in AGENTS.md's dated section, `docs/repository-execution-runtime.md` and this file. | CTO, 2026-12-01T02:46Z (lane-local; no gate change) |
| D2b | What does the budget timer cover? | Only the required test-phase `make <phase>` subprocess, including the make prerequisites it re-runs; never the separate setup/validate/check phases. | CTO, 2026-12-01T02:14Z |
| D2c | Does a budget admit code from outside the revision? | No — a budget bounds time, never provenance. Under a budget a judged-phase recipe or followed script that runs or loads code from **provably** outside the revision keeps failing: a literal `..` escape, an absolute path, a `$HOME`/`$(HOME)`/`${HOME}`/`~` root, `cd`/`-C`/`-f`/`source`/`.`/exec of those, download-then-run, fetch-and-execute pipes. A path rooted at any other variable is undecidable and is accepted as phase content (the budget bounds it). | CTO 2026-12-01T03:50Z, narrowed 04:13Z after the real `.github` tree regressed on `$ORG_ROOT`/`$case_dir` |
| D3 | Under a budget, may the judged test phase fetch code with git? | **STRICT** — `git clone/fetch/pull/submodule` keep failing under a budget. Accepting them would let any budgeted repository fetch and run remote code (EVIDENCE E8). `.github` instead moves its composer fetch into `repo-setup` and drops `repo-test`'s `repo-setup` prerequisite (shape V2), through its own CTO. | Operator via master `CTO ANSWER` 2026-12-01T04:38Z |
| D4 | L2: build the §16 pin-advance PR now so the promotion canary produces per-consumer evidence, merge only on a later directive? | **BUILD-FOR-EVIDENCE** — open the L2 PR for canary evidence only; no merge on a ready line; the canary per consumer (UNKNOWN where a leg did not run) and the rollback order go to the operator | master `CTO ANSWER` 2026-12-01T06:03Z |
| D6 | How is F4 (Dependabot runs lack `L9_EXTERNAL_READ_TOKEN`) fixed? | **(A)** organization-admin act: add the secret to the org Dependabot secrets, scoped to Cognitive.Engine.Graphs (with the operator); lane L3 spec published and **held** — released only if (A) is declined | master 2026-12-01T09:44Z |
| D7 | Nightly sink scope and ratchet (F7, F8): lane L5 | **(a) RELEASED** — judge and upload only results located in tracked files of the scanned revision; per-category dropped counts in the issue; `./.l9/runtime` in bandit's exclude; after L4, same builder. **(b) HELD** — per-category baselines accept open findings as green (a waiver by another name); operator chooses baseline-per-category, fix-to-zero-first, or per-class waivers once (a) gives real counts | master 2026-12-01T12:5xZ |
| D8 | Constellation.Gate nightly (F6) | Superseded by M2. | master 2026-12-01T12:5xZ |
| D9 | CEG's 91 central Semgrep false positives | Core lane L6 (central waivers) **HELD**, operator call; SDK rule narrowing put to the operator as M3 | master `CTO ANSWER` 2026-12-01T16:31Z |
| M1 | Merge rule | **STANDING**: the master merges on each ready line with required checks green and auditor PASS bound to the exact head; docs-only exempt | operator via master 2026-12-01T16:31Z |
| M2 | Admit Constellation.Gate as a deep nightly entry point? | **A**: Core admits it ([L7](lanes/L7-gate-deep-entrypoint.md)); the Gate CTO retires `l9-nightly.yml` in one Gate PR in the same change set; merge order is the CTO's to propose | operator ("Use recommended") via master 2026-12-01T16:37Z |
| M4 | Merge L2 (#384)? | **MERGE**: merged as `f1962f4` (squash; spec declared merge commit, see G02 in EVIDENCE) | operator via master 2026-12-01T17:33Z |
| M5 | Publishing L8 under the Core SDK pin lag | **(1) two-phase rules/95 exception**: L8a without three raw-dict `ok:` cases (removed by the auditor), L9 build-for-evidence pin advance, L8b restores them; no `L9_CI_PARITY` bypass, no waiver, no reshaped fixtures | master `CTO ANSWER` 2026-12-01T17:52Z |
| M6 | X1 | released under its own CTO (session_013kCcgL6oYXWxm6KFJcEUBU) | operator via master 2026-12-01T17:54Z |
| M3 | Who fixes the 59 routing/transport false positives? | **SDK**: l9-ci-sdk joins the set for lane [L8](lanes/L8-sdk-routing-rule-narrowing.md) only; one extra coding agent allowed; L6 stays HELD until L8 merges and real counts exist; no SDK tag/release without GATE | operator ("Use recommended") via master 2026-12-01T16:37Z |

## D2 detail

- Contract: optional `pr_test_budget_seconds` (integer, 1..`PR_TEST_BUDGET_CEILING_SECONDS`) in `l9.repo-execution/v2`.
- Ceiling: 120 s (Core-owned constant). `.github`'s suite is 26 suites in ~7 s locally.
- Judge: under a valid budget, the hits produced by walking the required make
  phase become one passing `BUDGETED_FULL`; every other hit (workflows,
  pre-commit, parse errors, an unreadable contract) keeps its verdict.
- Enforcement: `run-repository-verification` runs the required test phase
  under the declared budget and fails naming the measured duration.
- Delivery: L1 (Core change) → L2 (§16 pin advance) → `.github` declaration.

## D2 conditions (master, verbatim intent)

1. L1 only for now. Tests first, including: no field → verdict byte-identical
   to today for the recorded baselines; field out of range or non-int → fail;
   a suite that exceeds its declared budget → fail; workflow and pre-commit
   hits never become `BUDGETED_FULL`. Record `.github`'s measured `make test`
   wall time on a plain runner so the ceiling is evidence-based (flag it if near
   120 s).
2. L2 (§16 pin advance) is **not approved**: it returns to the master as a
   CTO-QUESTION with canary evidence (verdict before/after for every named
   consumer of the required check). Spec it; do not dispatch it.
3. X1 (`.github` declares the field) goes through the master to the `.github`
   CTO after L2.
4. A1/A2/B-core stay recorded follow-ups.
5. Audit: one non-builder pool agent audits L1's PR at its exact head with
   `l9-pr-audit` against the L1 spec and Core's invariants; findings land as
   failing tests.

## Decisions after M6, to the 2026-12-01 halt

M13 is in `.l9/cto-mode/decisions.json`. The rest are recorded in the ledger at
the halt and in [handoff/END_SESSION_BRIEF.md](handoff/END_SESSION_BRIEF.md),
section 7:

- M14 `$/`;
- PIN-LAW §6.2.18 approved;
- PIN order;
- PIN-2 scope (option 1, conditions a–e);
- PIN-2 split (2a/2b);
- SDK-ADVANCE option A;
- SDK-CRED route A;
- CI-CLASS option (c);
- EIE and CEG false-positive rulings;
- GitGuardian 42529593 (operator);
- WIND-DOWN.

Still pending with the operator: M18 (org ruleset strictness; the master
recommends KEEP-LOOSE), approval of the Core §8/§16 amendment wording for
PIN-2b, and GitGuardian incident 42529593.

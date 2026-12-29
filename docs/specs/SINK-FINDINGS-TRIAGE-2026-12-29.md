# Nightly sink findings and control-plane attestation: triage, 2026-12-29

Lane CONTROL-PLANE, campaign ADOPT-12-27-CI. Mandate item A1
(`Quantum-L9/l9-wip:strategic-plan/CI_Intelligence_Audits_2026-12-29/MANDATE.md`).

A record of what was read, with one owner per open item. It changes no rule, no
ratchet, no waiver, no checker and no ruleset. Findings are named by repository,
rule, path and line. No secret value was printed, and none is written here.

## Result

- **The sink works.** All four red legs of run 52485176721 (2026-12-29T08:50Z)
  failed because a category's open count is above its last accepted night. A
  category that rose keeps its old bar (`tools/nightly_sink.py` `_judge_held`),
  so a leg stays red until the count is back at the bar. It does not fail once
  and move on.
- **One new finding was a Core rule false positive.** It was fixed before this
  triage, by #816, merged 2026-12-29T12:33:20Z, after the 08:50Z run. No other
  false positive among the new findings could be established, so no rule changes.
- **No real secret is confirmed among the new findings.** Three new gitleaks
  alerts in SEO-Bot could not be read, so a real one there is not excluded.
- **Attestation reported the truth, and its cause is now corrected.** Core
  `main` was bound by no required workflow and no required check. Organization
  ruleset 30479387 was changed at 2026-12-29T19:34:05Z and now covers it. Read
  at 19:35Z with the unchanged checker, all four checks pass. A workflow run
  that says so is still to come.

## How it was read

| Source | What it gave |
|---|---|
| Each leg's job log | the verdict object: new, fixed, accepted and open alert numbers per category, per night |
| Each leg's check-run annotations (Core repository) | path and line of at most 10 gitleaks findings per leg |
| Artifact `l9-semgrep-nightly-…` (Core repository) | every Semgrep finding with path and line, per night |
| Findings issues `.github`#399 and l9-graphiti-memory#359 | rule and path per alert |
| gitleaks 8.24.3, run locally on both readable trees | the finding before and after #816 |

Not readable from this session:

- `repos/Quantum-L9/SEO-Bot/issues/218` and
  `repos/Quantum-L9/Website-Bot/issues/461`: HTTP 403, "GitHub access to this
  repository is not enabled for this session."
- `repos/Quantum-L9/.github/code-scanning/alerts/48`: HTTP 403, "Resource not
  accessible by integration".

## New findings, by repository

"New" is what the ratchet counted. "First seen" is the first nightly that had
the alert.

### Quantum-L9/.github (issue 399): 1 new

| Alert | Tool and rule | Where | First seen | Classification |
|---|---|---|---|---|
| 48 | CodeQL `py/overly-large-range` (medium) | `.claude/skills/l9-projection-admission/scripts/check_admission_closure.py`, line 659 (derived) | night 2026-12-28; commit `90cfdae0` (2026-12-27) | real code-scanning alert |

- **Line.** The alert endpoint is refused. Between the last green scan
  (`bd636be`) and the first red one (`ee0d827`), `90cfdae0` added one regular
  expression to that file. Line 659 is its only character class with ranges
  other than `0-9`.
- **Reading.** The class lists control characters, line separators and the
  surrogate block. Its ranges do not overlap in Python. It may be a CodeQL
  parsing artefact. CodeQL was NOT RUN here, so that is an inference.
- **Owner action (`.github`).** Rewrite the class so CodeQL accepts it, or have
  the owner review and dismiss the alert in code scanning. The sink reads
  `state=open` alerts only.
- **Not new, not the cause.** Alert 24, `l9-postgres-url-password`,
  `scripts/validate-semantics.py:13613`, commit `acceb274` (2026-10-14). It is a
  made-up credential in a negative control that proves the validator refuses
  one. The rule is right to match a literal password in a URL.

### Quantum-L9/l9-graphiti-memory (issue 359): 1 new

| Alert | Tool and rule | Where | First seen | Classification |
|---|---|---|---|---|
| 180 | gitleaks `l9-neo4j-password-assignment` | `.l9/deployment.yaml:493` | night 2026-12-25; commit `ad72940` (2026-12-24) | rule false positive, **fixed by #816** |

- **Why false.** The value is only the name of another shell variable.
- **Proof.** gitleaks 8.24.3 with gitleaks' defaults and Core's rules, on the
  scanned commit `ce1c98ed` and on `main` at `3daed72`. With the rules of the
  08:50Z run (`c0c15b01`): 2 findings. With today's preset: 1, and
  `.l9/deployment.yaml:493` is gone.
- **Regression tests exist.** `VariableReferenceTests` in
  `tests/workflows/test_gitleaks_core_rules.py` keeps a literal password and a
  reference that carries a literal flagged.
- **Not new, not the cause.** Alert 100, same rule,
  `.github/workflows/graph-qualification.yml:69`, commit `eba5238`
  (2026-09-27). It is a fixed prefix plus `${{ github.run_id }}`, and it equals
  the password of the job's own disposable Neo4j service. It is not a live
  credential. The rule is not relaxed for it: `docs/gitleaks-core-rules.md`
  keeps concatenations flagged on purpose, because the literal part can be a
  real password. The repository may record it in its own `.gitleaksignore`.

### Quantum-L9/SEO-Bot (issue 218): 4 new

| Alert | Tool | Rule and location | First seen | Commits between scans | Classification |
|---|---|---|---|---|---|
| 437 | CodeQL (javascript) | unreadable | 2026-12-25 | `866edb4`..`5bd8c80` | unreadable |
| 438 | gitleaks | unreadable | 2026-12-25 | `866edb4`..`5bd8c80` | unreadable |
| 439 | gitleaks | unreadable; candidate below | 2026-12-26 | `5bd8c80`..`9b2bd1a` | unreadable |
| 440 | gitleaks | unreadable | 2026-12-27 | `9b2bd1a`..`93308d8` | unreadable |

- **Counts.** gitleaks 230 open against a bar of 227; CodeQL 14 against 13.
- **Candidate for 439 (inference).** One annotated location matches the night
  alert 439 first appeared; a leg annotates only 10 of 230 findings, so this is
  not proof. The location is held by the CI CTO and given to the repository's
  owner, not recorded here: this repository is public and SEO-Bot is not.
- **Not new, not the cause.** The annotations of 2026-12-29 name
  `generic-api-key` and `l9-postgres-url-password` findings that predate the
  rise. The spacing of the first group suggests the rule matches SonarCloud
  issue keys. The lines are unreadable here, so no rule was changed on that
  guess. Paths and lines are held by the CI CTO for the owner.
- **Owner action (SEO-Bot).** Open 438, 439 and 440 first. Rotate and remove any
  live credential. Record a reviewed placeholder in the repository's
  `.gitleaksignore`. Fix 437.

### Quantum-L9/Website-Bot (issue 461): 37 new

**No new gitleaks finding.** Its gitleaks count was 4 against a bar of 4. The
rise is CodeQL (57 against 39) and Semgrep (18 against 0).

| Alerts | Tool and rule | Where | First seen | Classification |
|---|---|---|---|---|
| 430–446 (17) | CodeQL (javascript), rule unreadable | unreadable | 2026-12-25 (`c08a2e2`..`1cf5944`) | unreadable |
| 455, 456 | CodeQL (javascript), rule unreadable | unreadable | 2026-12-26 (`1cf5944`..`b92bbd1`) | unreadable |
| 447–453 (7) | Semgrep `L9-TS-PROTOTYPE-POLLUTION` | 2 source lines, one of them in six committed copies of a generated file | 2026-12-25 | real code-scanning alert |
| 457–467 (11) | Semgrep `L9-TS-PROTOTYPE-POLLUTION` | 11 lines in 2 source files | 2026-12-27 (`b92bbd1`..`0fa9577`) | real code-scanning alert |

- **The Semgrep rule is broad.** It matches every two-argument
  `Object.assign(target, source)`, whatever the source. It is
  `l9_ci/rulesets/semgrep/typescript/l9-baseline-security.yml` in l9-ci-sdk,
  outside this lane. The flagged lines are unreadable here, so whether any is
  harmless is UNKNOWN.
- **Six of the 18 are one line.** Line 80 of the same generated file, in six
  committed copies. The fix belongs in the generator's source.
- **Owner action (Website-Bot).** Fix or review the 18 Semgrep lines and the 19
  CodeQL alerts. Alert 407 is already fixed.
- **Not new, but needs an owner's look.** Four `github-pat` alerts (382 to 385)
  in one committed report file, open since at least 2026-12-16. They may be an
  excerpt of a test fixture that carried the same rule until 2026-12-19. That
  is an inference. Until somebody who can read the file confirms it, treat them
  as possible live tokens. The path and lines are held by the CI CTO for the
  owner.
- Paths and lines of the Semgrep findings are likewise held for the owner;
  Website-Bot is not a public repository.

## Real secrets to route

None is confirmed. To be checked by an owner who can read them, in this order:

| Repository | Rule | Where | First seen |
|---|---|---|---|
| Website-Bot | `github-pat` ×4 | alerts 382 to 385; location given to the owner | open by 2026-12-16; commit unreadable |
| SEO-Bot | gitleaks, rule unreadable ×3 | alerts 438, 439, 440 | 2026-12-25, 2026-12-26, 2026-12-27; commits unreadable |

## What the next nightly should show

The next scheduled run is 2026-12-30, about 08:50Z, on each default branch as it
then is. A finding merged since can add a new cause.

| Leg | Expected | Why |
|---|---|---|
| `.github` | red | line 659 is unchanged on `main` at `9a227fba`: CodeQL python 2 against 1. gitleaks stays 1 against 1 |
| l9-graphiti-memory | green, if nothing else rose | gitleaks 1 against 1 on `main` at `3daed72`; alert 180 closes. The other scanners were NOT RUN on that commit |
| SEO-Bot | red | unless the owner fixes 437 and three gitleaks findings: 230 against 227, and 14 against 13 |
| Website-Bot | red | unless the owner fixes them: CodeQL 57 against 39, Semgrep 18 against 0 |

The sink as a whole is therefore expected red until `.github`, SEO-Bot and
Website-Bot act.

## Control-plane attestation (item l9-ci-core#771)

Evidence: artifact `control-plane-attestation` of run 52588646529 (`db3d72a1`).
Run 52589872626 (`b1ac4f64`) carries an identical document.

| Check | Status | Expected | Actual and reason |
|---|---|---|---|
| organization required-workflow binding | **FAIL** | `Quantum-L9/l9-ci-core` / `main` / `.github/workflows/org-ci.yml` bound by an active organization ruleset | no active required-workflow rule applies to `main` |
| Core main protection | **FAIL** | `pull_request` and `required_status_checks` rules; no code-owner review; 0 approvals; at least 1 bound required status check | active rules: `deletion`, `non_fast_forward`, `pull_request`, `required_status_checks`; reason: 0 required status check(s) bound, expected at least 1 |
| immutable releases | PASS | enabled | enabled |
| required status-check freshness | PASS | strict, or a merge queue | ruleset 21895545 is strict |

**Cause, until 19:34Z.** Organization ruleset 21895545 ("L9 canonical CI required") has an
empty required-check list and no workflows rule since 2026-12-21. Organization
ruleset 30479387 ("L9 Core CI required on the selective-CI repositories")
carried both rules but did not target `l9-ci-core`.

**The one edit, now made.** Organization settings → Rules → Rulesets → ruleset
**30479387** → **Target repositories** → add **`l9-ci-core`**.

- It corrects both failing checks at once. 30479387 holds the `workflows` rule
  (repository id 1285564308, `refs/heads/main`, `.github/workflows/org-ci.yml`)
  and the required check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`).
- Strict mode on 30479387 is off. The freshness check passes because 21895545
  also applies to Core and is strict. If 21895545 stops applying or loses strict
  mode, that check fails until 30479387 is strict.

**Is it live? Yes.** Timeline read on 2026-12-29:

| Time (UTC) | What was read |
|---|---|
| 19:33 | Core `main`: rules of 21895545 and 27801869 only. 30479387 `updated_at` 2026-12-25T05:05:57Z |
| 19:34:05 | 30479387 `updated_at` moves to this time |
| 19:35 | Core `main`: `org-ci.yml` and the required check named by the runtime contract, required through 30479387 |

- **Checker, unchanged, against the live API at 19:35Z:** PASS on all four
  checks. This was a read from a session, not the attestation workflow. The
  latest workflow run (52589872626, 18:50Z) predates the change and failed.
- **Still to come.** The next push to Core `main`, the daily run (04:17Z) or a
  dispatch attests it, and item 771 closes itself when that job passes.
- **Who else is bound.** 30479387 now applies to all 14 repositories readable
  here: l9-ci-core, l9-ci-sdk, l9-semantic-compiler-engine, Cursor-Governance,
  l9-ci-debt-resolver, l9-ci-debt-intelligence, l9-graphiti-memory, l9-state,
  l9-command-center, l9-meta-injector, l9-repo-template,
  Enrichment.Inference.Engine, Cognitive.Engine.Graphs and `.github`, which
  30371789 also binds. The full target list is unreadable from here.
- **Records now out of date.** `AGENTS.md` §97, `docs/ACTIVATION.md` and
  `.l9/org-runtime-interface.yaml` still say that Core `main` is not bound. They
  are outside this lane's write paths.

**To check it again.** An empty list means it is not live:

```bash
gh api repos/Quantum-L9/l9-ci-core/rules/branches/main \
  --jq '[.[].parameters | .workflows[]?.path, .required_status_checks[]?.context]'
```

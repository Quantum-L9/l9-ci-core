# CI-M2 — PR-time scanner coverage-equivalence matrix (l9-ci-core)

Lane B13-CI-M2-MATRIX (CTO ASSIGN M-CI-053), for operator decision CI4=A
(master M-CI-002, recorded as CI-M2). CI4=A is conditional: no duplicate
check may be removed from Core's PR-time CI until this matrix exists and the
CTO's auditor has verified it. This document is evidence only. It edits no
workflow. Any removal is a later lane, and it touches org-ci/render, which is
serialized.

Evidence base: `Quantum-L9/l9-ci-core` `main` at `d18cb4c19e9c`. Every path
is repository-relative, cited as `file:line`. A pinned action SHA is
cited by SHA. Evidence gathering for the Semgrep, Sonar/GitGuardian and canary
sections used read-only helper agents. I re-read every citation used here
against `d18cb4c` myself before writing it down. Where the repository cannot
settle a fact (configuration held by a third-party app), the cell says
**UNKNOWN** and why. Live GitHub state (branch rules, CodeQL default setup)
is cited by REST endpoint and the date I read it, 2026-12-09. SDK facts are
cited at the SDK revision Core pins, `Quantum-L9/l9-ci-sdk@bc678190582694`.

Revision 2 applies audit corrections C1-C5 (CTO REMEDIATE M-CI-063, audit
comment on core#483 at `bf5ef85`). Neither "keep" verdict changes. The
corrections are:

- **C1:** the live required-check state;
- **C2:** pip-audit's two layers;
- **C3:** the Semgrep rules Path 2 actually runs;
- **C4:** two `self-analysis.yml` citations;
- **C5:** CodeQL default setup, which revision 1 left out.

## 0. Which checks are required on Core main

In this document, "the organization's required check" means the check named
by `.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`, which is
the `analyze` job of `org-ci.yml` (`.l9/org-runtime-contract.yaml:27-29`).
Core writes that name only in its two defining files
(`tests/workflows/test_required_check_name.py`).

- **Live, on `main` today (C1).** `GET /repos/Quantum-L9/l9-ci-core/rules/branches/main`,
  read on 2026-12-09, returns:
  - from organization ruleset 21895545 ("L9 canonical CI required"):
    - `required_status_checks`, which is **only** the organization's required
      check;
    - a `workflows` rule requiring `.github/workflows/org-ci.yml@refs/heads/main`.
  - from repository ruleset 27801869 ("main-protection"): `deletion`,
    `non_fast_forward` and `pull_request` (0 required approvals).

  So **live, no Core self-CI check is a required context.** That includes
  `Security scan / security` and `Analyze (semgrep) / Analyze (semgrep -> SDK)`.
- **The whole-workflow rule gates every org-ci job.** The organization
  ruleset's `workflows` rule requires the whole of `org-ci.yml` to pass, not
  only its named required check. Core recorded this after observing it on
  Cognitive.Engine.Graphs #626: "Every job in org CI is therefore effectively
  required, gitleaks included, and a failed job blocks a merge even when the
  named required check passed"
  (`docs/campaigns/ci-core-analyze-01/lanes/CI-CLASS-spec.md:11-16`).
  Whether a job skipped by `if:` satisfies that rule is recorded there as
  **UNKNOWN** (`CI-CLASS-spec.md:18-23`).

  Live, then, org-ci's `gitleaks`, `pip-audit`, `npm-audit` and `CodeQL` jobs
  gate merges through the `workflows` rule. Core's self-CI workflows
  (`self-security.yml`, `self-analysis.yml`) are not covered by that rule.
- **Payload, not applied:** `docs/release/rulesets/core-main-protection.json`
  would require seven Actions contexts:
  - `Lint and Type Check` (:42)
  - `Unit tests` (:46)
  - `Repository contract` (:50)
  - `Governance validate` (:54)
  - `sdk-contract` (:58)
  - `Analyze (semgrep) / Analyze (semgrep -> SDK)` (:62)
  - `Security scan / security` (:66)

  The table at `docs/release/rulesets/README.md:16-24` matches.
- **Organization ruleset:** it requires the organization's required check on
  every default branch, Core's included (`docs/release/rulesets/README.md:87-90`).
- **Why the payload is not live.** Applying it is an organization-admin
  action, and the pull request that changes it does not apply it
  (`docs/release/rulesets/README.md:82-85`). The 2026-10-22 attestation saw
  the same state, with only the organization's required check bound
  (`docs/release/rulesets/README.md:5-9`). The live read above shows that
  state still holds.

**Merge-gate status of the other checks:**

- `gitleaks`, `pip-audit`, `npm-audit` and `CodeQL` are not named required
  contexts, live or in the payload, but they **do gate merges live** as org-ci
  jobs under the `workflows` rule.
- CodeQL default setup's `Analyze (python)` and `Analyze (actions)`,
  `semgrep-cloud-platform/scan`, both Sonar check runs and GitGuardian are
  **not required** by any rule.
`docs/reports/L9-CORE-PR-CHECK-EXPENSE-2026-11-20.md:25,28,30,33` records
"Required: no" for the Semgrep app and the three Sonar rows. None of these
names appears in the ruleset JSON.

## 1. Secret scanning

### gitleaks: org-ci `gitleaks` job vs `self-security.yml` → `security.yml`

| | org-ci `gitleaks` (check `gitleaks`) | `security.yml` (check `Security scan / security`) |
|---|---|---|
| Caller / events | `org-ci.yml:62-66`: `pull_request` types opened, synchronize, reopened, edited, plus `merge_group` and `workflow_dispatch`. A push to the default branch arrives through `org-ci-default-branch-push.yml:10-11,23,27-29`. Job gate: `org-ci.yml:182-185` | `self-security.yml:4-12`: `pull_request` (default types, so no `edited`), `merge_group`, push to `main`, `workflow_dispatch`. It calls `security.yml` at `self-security.yml:19-27` |
| Binary | gitleaks 8.24.3, checksum-pinned (`org-ci.yml:341-345`) | same version and same two checksums (`security.yml:155-159`) |
| Rules | gitleaks defaults (`[extend] useDefault = true`) plus 11 Core rules plus the repository's `[allowlist]` (`org-ci.yml:334-340,356-430,473`) | the same 11 Core rules, byte-identical (a diff of the two `[[rules]]` heredocs shows no difference), the same defaults and the same allowlist merge (`security.yml:148-154,170-240,287`) |
| **Scope** | **`GITLEAKS_SCOPE: event`** (`org-ci.yml:293-294`): `base..head` for a pull request or merge group, `before..after` for a push, `-1 <sha>` for a first push; every other event scans the whole `HEAD` history (`org-ci.yml:290-292,311-327,499-501`) | **`gitleaks-scope` keeps its default `history`** (`security.yml:63-72`). `self-security.yml:24-27` does not set it. With no range the scan is `HEAD`, which is the evaluated revision's **entire history** on every event (`security.yml:301-307`) |
| Fail policy | blocking: exit 1 on a finding, any other non-zero exit is a scanner failure, and `GITLEAKS_FINDINGS_FAIL: "true"` (`org-ci.yml:300,529-531,604-614`). Documented "blocking" at `docs/security-checks.md:26` | blocking: `--exit-code 1` and the step exits with gitleaks' status (`security.yml:334-346`). Requiredness is stated at `security.yml:12` |
| Nightly counterpart | `nightly-sink.yml:1158-1164` scans `dir`, the whole default-branch **tree** (not history). It reports and does not fail (`GITLEAKS_FINDINGS_FAIL: "false"`) | none |

### GitGuardian (`GitGuardian Security Checks`, GitHub App `gitguardian`)

- **Config:** none in the repository. There is no `.gitguardian.yaml` and no
  ggshield config.
- **What it scans and how it fails: UNKNOWN.** Both are app-side settings.
- **Required:** no (§0).
- **Status per the docs:** `docs/security-checks.md:13-15` says "GitGuardian
  is being disabled; no Core workflow, test or document expects a GitGuardian
  check". The check still reported on Core PR #482's head.
- **Not a removal candidate in this lane.** It is listed so the matrix is
  complete.

## 2. Dependency audits

### pip-audit: org-ci `pip-audit` job vs `security.yml` step

| | org-ci `pip-audit` (check `pip-audit`) | `security.yml` `pip_audit` step |
|---|---|---|
| Events | same as org-ci gitleaks (`org-ci.yml:618-621`) | same as `self-security.yml` above |
| Applicability | Python project = `pyproject.toml`, `requirements.txt` or `setup.py` (`org-ci.yml:723-740`); Core has `pyproject.toml` and `uv.lock` | the same detection (`security.yml:96-110`) |
| Scope (row 23) | on a PR, merge group or push it audits only when a dependency manifest or lock changed in the event range. The manifest regex is at `org-ci.yml:815`, with evidence-root exemptions at `org-ci.yml:760,775-830`. Every other event, or an unreadable range, audits | the **same rule, same regex, same evidence roots** (`security.yml:366,369-451`; manifest regex at `security.yml:421`) |
| Audited set | the full `uv.lock` export (all groups, extras and packages). Declared conflicts are audited per selection. Also `requirements.txt`, **and `requirements/*.lock`** (pip-tools), which `security.yml` does not accept (`org-ci.yml` pip-audit body, the `requirements/*.lock` branch) | the full `uv.lock` export or `requirements.txt` (`security.yml:457-510`) |
| Tool pins | pip 26.2.1, pip-audit 2.9.0, uv 0.13.8 | identical (`security.yml:452-453,464`) |
| Fail policy (job) | blocking. The audit writes a JSON report (`PIP_AUDIT_REPORT`, `org-ci.yml:758`) and exits 0 on "vulnerabilities found". Then **"Judge the dependency audit"** fails the check on any known vulnerability, naming each one (`org-ci.yml:969-1014`). Any other non-zero exit fails the step | blocking. Exit 1 on vulnerabilities, other non-zero as an incomplete audit (`security.yml:546-564`) |
| Fail policy (merge gate) (C2) | not a named required context, live or in the payload. It **gates merges live** because it is an org-ci job and the `workflows` rule requires the whole of `org-ci.yml` (§0; `CI-CLASS-spec.md:11-16`) | **live: does not gate**, because `self-security.yml` is under no rule. **Payload:** gates, through the required context `Security scan / security` (`core-main-protection.json:66`) |

Differences, all wording or superset: the "requirements/*.lock" branch is
org-ci-only. The conflict probe is spelled differently with the same result:
`security.yml:476` exits with a status, while org-ci prints `yes`/`no`; on a
probe error both take the "cannot be exported" branch.
`L9_CI_INSTALL_COMMAND` is `""` in org-ci and unset (default `""`) for Core's
call. Error titles differ.

### npm-audit: org-ci `npm-audit` job vs `security.yml` step

| | org-ci `npm-audit` (check `npm-audit`) | `security.yml` `npm_audit` step |
|---|---|---|
| Enabled for Core | **no**: `L9_NPM_AUDIT: "false"`, so the step reports "not applicable" and exits 0 (`org-ci.yml:1124-1140`) | **no**: `self-security.yml:27` passes `run-npm-audit: false`, so the step is skipped (`security.yml:599`) |
| Applicability | Core has no `package.json` (repository root at `d18cb4c`), so neither path would run even if enabled | same |
| Scope if enabled | only when `package.json` or `package-lock.json` changed in the event range (`org-ci.yml:1147-1156`) | every run (`security.yml:597-616`) |
| Fail policy if enabled | `npm audit --audit-level=high`, blocking (`org-ci.yml:1158-1170`) | the same command, blocking (`security.yml:609-616`) |

### bandit (only in the `security.yml` layer at PR time)

- **`security.yml`:** bandit 1.8.6 runs at `-ll` (medium and above) with
  `--exclude ./venv,./.venv,./tests,./build,./dist`. It is **advisory**: it
  never fails the job (`security.yml:565-596`).
- **org-ci:** "bandit is nightly only (nightly-sink.yml)" (`org-ci.yml:177-178`).
  The nightly sink confirms: "bandit runs only here (nightly only, operator
  2026-11-21), … advisory" (`nightly-sink.yml:19-21`).

## 2a. CodeQL: two PR-time layers (C5)

| | org-ci `codeql` job (check `CodeQL`) | CodeQL default setup (checks `Analyze (python)`, `Analyze (actions)`) |
|---|---|---|
| Source | `org-ci.yml:1661-2034`; same events as org-ci gitleaks | GitHub code-scanning default setup. `GET /repos/Quantum-L9/l9-ci-core/code-scanning/default-setup`, read 2026-12-09, returns `state: configured`, `languages: [actions, python]`, `query_suite: extended`, `threat_model: remote`, `schedule: weekly`. On core#483 these checks come from the `dynamic/github-code-scanning/codeql` run (event `dynamic`) |
| Rules | `<language>-security-extended.qls`, build-mode none (`org-ci.yml:1878,1902,1915`); bundle checksum-pinned (`org-ci.yml:1858-1872`) | the `extended` suite for `actions` and `python` (API above). Which CodeQL version and pack versions apply is managed by GitHub: **UNKNOWN** in-repo |
| Scope | the tracked files of each detected language; with a base, a language is analysed only when the change touches one of its files (`org-ci.yml:1792-1797`). In CI-CLASS `short` it reports a pass without analysis (`org-ci.yml:2026-2031`), but Core is in `shadow` mode, so `short` does not apply (`.l9/pr-classes.json` Core entry `"mode": "shadow"`) | the whole repository for both languages, on PRs, pushes and a weekly schedule (API above) |
| Fail policy | blocking at error / high on the **changed lines** only (`L9_CODEQL_MODE: blocking`, `org-ci.yml:1921-1929`). Not a named required context, but it gates merges live as an org-ci job under the `workflows` rule (§0) | uploads alerts to code scanning. The PR check conclusion follows GitHub's code-scanning alert-severity rules: **UNKNOWN** in-repo; not required (§0) |
| Status | the org-wide check meant to replace per-repository CodeQL **and default setup** (`docs/codeql-check.md:6-12`) | still enabled on Core, although migration step (c) says to turn it off (`docs/codeql-check.md:63-71`). While it is on, it blocks the nightly CodeQL upload (`docs/codeql-check.md:56-61`) |

CodeQL partly overlaps bandit and Semgrep for Python, and it overlaps neither
for every rule. It is not a removal candidate in this lane, and its presence
changes neither verdict in §5. Default setup still being enabled on Core is
recorded as a finding in §5.

## 3. Semgrep: the three paths

| | Path 1: the organization's required check (org-ci job `analyze`) | Path 2: `Analyze (semgrep) / Analyze (semgrep -> SDK)` | Path 3: `semgrep-cloud-platform/scan` (Semgrep AppSec Platform app, slug `semgrep-code-quantum-l9`) |
|---|---|---|---|
| Runs Semgrep? | **No.** Semgrep was removed from `analyze` and moved to nightly by operator decision on 2026-11-21 (`docs/semgrep-runs-nightly.md:9-11`). The job summary prints "Semgrep: not run on pull requests; central-semgrep.yml runs it nightly" (`org-ci.yml:3151`). The `analyze` job (`org-ci.yml:2617-3349`) has no install-semgrep, invoke-sdk or `semgrep run` step (none matched). `central-semgrep.yml` is `workflow_call` only and "nothing calls it" (`central-semgrep.yml:16,23`) | yes | yes (external) |
| Events | `org-ci.yml:62-66` and default-branch push, as for gitleaks | `self-analysis.yml`: `pull_request` (default types, so **no `edited`**), `merge_group`, push to `main`, `workflow_dispatch` | **UNKNOWN** (app-side) |
| Rules / config | none (`semgrep-version` input accepted and unused, `docs/semgrep-runs-nightly.md:32-36`) | Rule selection belongs to the SDK: "Core authors no --config list" (`.github/actions/invoke-sdk/action.yml:23-24`). The SDK is pinned at `bc678190582694f6efee08b6b7ea39be7e09bd5c` (`analyze-semgrep.yml:244`). Language `python`, asserted against SDK detection (`self-analysis.yml:40`, `analyze-semgrep.yml:254-271`). Semgrep 1.186.0, hash-locked (`analyze-semgrep.yml:286-297`). Profile `pr_fast` on a PR and `merge` on merge group and push (`self-analysis.yml:34-38`). **Rule sets (C3):** Core's call passes no `semgrep-profile` to invoke-sdk (`analyze-semgrep.yml:298-317`). The pinned invoke action adds `--profile` only when one is given (`invoke-sdk@a0c7178` `action.yml:31-35,98`, `invoke.py` `L9_SEMGREP_PROFILE`). So the SDK's `default_profile: l9-standard` applies, with `include_registry_ruleset: true` and `include_l9_ruleset: true` (SDK `l9_ci/rulesets/semgrep/profiles.yaml:23-31`). Python maps to the community registry ruleset **`p/python`**, fetched from the Semgrep Registry at run time (SDK `l9_ci/commands/semgrep.py:26-29,164-178`). Path 2 therefore runs **`p/python` plus the packaged L9 Python rules** `l9-baseline-security.yml`, `l9-handler-signature.yml`, `l9-logging.yml`, `l9-routing.yml` and `l9-transport.yml` (SDK `l9_ci/rulesets/semgrep/python/`). Governance is `resolve-governance@a0c717893a44` (`analyze-semgrep.yml:217`). At that pin `defaults/execution-profiles.yaml`, `defaults/rule-modes.yaml` and `defaults/provider-requiredness.yaml` are byte-identical to `main`, but **`semgrep-policy.yaml` is version 2**, with 2 advisory rules (SDK broad-except and the tainted-env subprocess audit rule). `main` has version 4, with 4 advisory rules (adds python-logger-credential-disclosure and insecure-file-permissions). The rule ids are those of `p/python` at run time and of the five packaged files at `bc67819`. The packaged rules are resolvable at that SDK revision. `p/python`'s membership is whatever the Registry serves on the day: **UNKNOWN as a fixed list** | **UNKNOWN**: no in-repo config (no `.semgrepignore`, `.semgrep*` or `semgrep.yml` in the tree). Rules, languages and policies are held in the Semgrep cloud org |
| Scope | n/a | the whole tree of `github.sha` (the PR merge commit), `root: .`, with no baseline (`analyze-semgrep.yml:308-310`). The SDK excludes `.l9/runtime`, which holds the provisioned SDK and its venv, with `--exclude` (SDK `l9_ci/commands/semgrep.py:202-209`) (C3) | **UNKNOWN** |
| Fail policy | n/a; nothing Semgrep-related can fail this job | **blocking** on `pr_fast` and `merge` (`defaults/execution-profiles.yaml:4-19` at the pin). "Enforce SDK gate verdict" exits non-zero when the verdict is not `pass` and the mode is `blocking` (`analyze-semgrep.yml:465-477`). Merge gate (C1): **not required live**; required only in the unapplied payload (`core-main-protection.json:62`) | not required (`L9-CORE-PR-CHECK-EXPENSE-2026-11-20.md:25,58`); blocking behaviour **UNKNOWN** |

## 4. Sonar: two check runs

| | `SonarQube Cloud / SonarQube Cloud` (Actions) | `SonarCloud Code Analysis` (GitHub App `sonarqubecloud`) |
|---|---|---|
| Source | the `sonar` job in `self-ci.yml:327-340`, calling `self-sonar.yml` (`SonarSource/sonarqube-scan-action` v8.5.0, `self-sonar.yml:61-68`) | external app |
| Config | `sonar-project.properties:1-12`: organization `quantum-l9`, project `Quantum-L9_l9-ci-core`, `sources=.`, `tests=tests`, exclusions `tests/**,**/.venv/**,**/__pycache__/**,**/build/**,**/dist/**`, and coverage from the two test jobs. Quality profile and gate are server-side, **UNKNOWN** | **UNKNOWN**: no in-repo setting names it |
| Events | `self-ci.yml` `pull_request` (default types), push to `main`, `workflow_dispatch`. **Not on `merge_group`** (`self-ci.yml:333-336`). Fork PRs are skipped (`self-sonar.yml:8-9`) | **UNKNOWN** |
| Fail policy | advisory. There is no `sonar.qualitygate.wait`, so a quality-gate failure does not fail the job (`self-sonar.yml:2-8`, `self-ci.yml:327-329`) | not required (`L9-CORE-PR-CHECK-EXPENSE-2026-11-20.md:33`). It concluded `failure` on 9 of 11 sampled runs, "not acted on" (same file, `:62-64`) |
| One analysis or two? | **UNKNOWN.** No file says whether the app check is the result of the Actions upload or of a separate SonarCloud automatic analysis. The expense report counts them separately (`:28,30,33`) | |

Neither Sonar check is a removal candidate in this lane. Both are listed so
the matrix is complete. The expense report also lists a third name,
`SonarQube Cloud` from `self-sonar.yml` (`:30`).

## 5. Verdicts on the candidate removals

### A. Remove the `security.yml` layer from Core PRs (`self-security.yml` → check `Security scan / security`), with org-ci's `gitleaks`, `pip-audit` and `npm-audit` as the survivors

**NOT-EQUIVALENT: keep.** The survivors would lose:

1. **gitleaks history scope.** On every PR, merge group and push to `main`,
   `security.yml` scans the revision's **whole history** (`HEAD`:
   `security.yml:63-72,301-307`, default scope `history`, not overridden by
   `self-security.yml:24-27`). The org-ci job scans only the event's commits
   (`org-ci.yml:293-294,311-327`). Nothing else scans history:
   - the nightly sink scans the default-branch **tree**, does not fail, and
     does not read history (`nightly-sink.yml:1158-1164`)
   - GitGuardian is unconfigured in the repository and being disabled
     (`docs/security-checks.md:13-15`)

   A secret that was committed and then deleted inside the history of the
   base branch, which an event-range scan never revisits, is caught today only
   by `security.yml`.
2. **bandit at PR time (advisory).** `security.yml:565-596` runs it on every
   PR. Elsewhere bandit is nightly-only (`org-ci.yml:177-178`,
   `nightly-sink.yml:19-21`). Bandit is advisory, so this loses
   visibility, not a blocking control.
3. **A required context in the payload (C1).**
   - **Live**, `Security scan / security` is **not** required. The only named
     required check on `main` is the organization's, and the `workflows` rule
     covers `org-ci.yml` alone (§0).
   - **In the unapplied payload** it is one of seven required contexts
     (`core-main-protection.json:66`). Once the payload is applied, removal
     would also mean removing a required context, which is an org-admin
     action (`docs/release/rulesets/README.md:82-85`).

   The survivor's event-scoped `gitleaks` already gates merges live through
   the `workflows` rule. What only `security.yml` would gate is the
   history-scope finding of item 1, and only once the payload is applied.

These were checked and are **not** lost:

- **pip-audit: rules, paths and events equivalent.** Same trigger rule,
  same audited set, same pins, and both fail their own job on a finding. The
  org-ci survivor is a strict superset, because it adds `requirements/*.lock`.
  **At the merge gate (C2), the job level and the rule level differ:**
  - Live, the survivor is the only pip-audit that gates a merge, through the
    whole-workflow `workflows` rule (§0). `security.yml`'s audit gates
    nothing.
  - Under the payload, both gate.

  Removal therefore loses no merge-gating of pip-audit in either state, as
  long as the `workflows` rule stays in force. If it were ever narrowed to
  named contexts only, `pip-audit` would have to become a required context
  for the removal to stay equivalent.
- **npm-audit:** inert on both paths for Core. It is disabled on both and
  Core has no `package.json`.
- **Events:** the org-ci survivor covers every event `self-security.yml`
  has, and adds `pull_request` `edited`.

To make the removal EQUIVALENT, the survivor would need:

- the history scan (item 1);
- a PR-time bandit run (item 2);
- the `workflows` rule kept in force over `org-ci.yml`, so that `gitleaks` and
  `pip-audit` keep gating merges (items 3 and C2).
That is a decision for the removal lane, not this one.

### B. Remove the Semgrep app (`semgrep-cloud-platform/scan`), with path 2 (`Analyze (semgrep)`) as the survivor

**NOT-EQUIVALENT (equivalence cannot be shown): keep.** Its rules,
languages, scope and policies are held in the Semgrep cloud org and appear
nowhere in the repository (§3, path 3). So no rule, path or event the
survivor would lose can be named, and none can be excluded. The survivor
covers only:

- the community **`p/python`** registry ruleset plus the five packaged L9
  Python rule files at SDK `bc67819` (C3, §3), under the
  `semgrep-policy.yaml` v2 pinned at `a0c7178`;
- one language, `python` (`analyze-semgrep.yml:254-271`);
- the whole tree except `.l9/runtime`;
- no `pull_request` `edited` event.

The following would be lost if the app runs them, and none of it is
verifiable here:

- any non-Python language the app scans (YAML or GitHub Actions workflows,
  shell, JSON, TypeScript);
- any Semgrep rule beyond `p/python` and the L9 files, such as other Registry
  packs, Pro, Secrets or Supply Chain rules;
- any event the app reacts to. Path 1 cannot back the survivor up: it runs no Semgrep
(§3).

Re-verifying this needs an export of the app's Semgrep cloud policy for Core:
its rulesets, languages and PR/diff scope. Then an auditor can diff it against
the SDK's `l9_ci/rulesets/semgrep/python/*` at the pinned revision.

### Recorded findings (not for this lane to fix)

- **Path 2 runs stale governance.** `analyze-semgrep.yml:217` pins
  `resolve-governance@a0c717893a44`, whose `semgrep-policy.yaml` is version 2.
  `main`'s version 4 (2026-11-08) makes python-logger-credential-disclosure
  and insecure-file-permissions advisory, and that does not reach Core's own
  required Semgrep check. This changes the verdict relative to `main` policy
  only for those two rules. It belongs to the CTO for routing.
- **CodeQL default setup is still on (C5).** Core still has default setup
  enabled (`code-scanning/default-setup`: `configured`), although
  `docs/codeql-check.md:63-71` orders it turned off after the org-wide
  `CodeQL` check landed. While it is on, it blocks the nightly CodeQL upload
  (`docs/codeql-check.md:56-61`).
- **Event gap on path 2.** `self-analysis.yml` uses default `pull_request`
  types, so a base retarget (`edited`) does not re-run Core's required
  Semgrep check. `org-ci.yml:46-61` explains why that event matters for a
  required check (Quantum-L9/Cursor-Governance#956).

## 6. Promotion canary: the "(nightly scan)" legs (approved to move to nightly)

The source is `.github/workflows/promotion-canary.yml`. It is generated by
`tools/promotion_canary.py render` from `org-ci.yml` and `central-semgrep.yml`
(file header, lines 1-5), so it is moved by changing the generator, not the
file.

**Workflow triggers.** `pull_request` types opened, synchronize, reopened,
edited (`promotion-canary.yml:29-30`), plus `workflow_dispatch` (`:31`). There
is no schedule and no `paths:` filter in `on:`.

**Plan gating.** None of the three legs tests `github.event_name`. The `plan`
job's outputs decide:

- `applies` is true only when the PR touches a watched path, or the run is
  `workflow_dispatch`, where `FORCE=--force` (`promotion-canary.yml:63`).
- The watched paths are `STATIC_PATHS`: `org-ci.yml`, `central-semgrep.yml`,
  `.l9/sdk-compatibility.yaml`, `.l9/promotion-canary.json`, the canary
  workflow itself and `tools/promotion_canary.py`
  (`tools/promotion_canary.py:155-162`). They also include every
  `.github/actions/<name>/` those two workflows reference
  (`tools/promotion_canary.py:1705-1706`).

**Matrix.** Each leg runs once per entry in `.l9/promotion-canary.json`, with
the `nightly` flag ignored, so `Quantum-L9/.github` (`"nightly": false`,
`:33`) is included. Each runs `central-semgrep.yml`'s steps inline with
`INPUT_EVENT: nightly` (`tools/promotion_canary.py:125-130`), which is the
nightly profile: whole tree, no baseline, advisory.

| Job id | Display name | `if:` | Runs on a core PR when |
|---|---|---|---|
| `scan` | `Canary ${{ matrix.repository }} (nightly scan)` (`promotion-canary.yml:3758-3759`) | `needs.plan.outputs.applies == 'true' && needs.plan.outputs['head-current'] == 'true'` (`:3761`) | a watched path changed and the committed render is current |
| `admitted` | `Canary ${{ matrix.repository }} (admitted SDK, nightly scan)` (`:4746-4747`) | the same, plus `&& needs.plan.outputs.admitted != ''` (`:4749`) | in addition, `.l9/sdk-compatibility.yaml` admits an SDK revision different from the scan's |
| `scanbase` | `Canary ${{ matrix.repository }} (nightly scan, base pins)` (`:5773-5774`) | `needs.plan.outputs.applies == 'true' && needs.plan.outputs.differential == 'true' && needs.plan.outputs['base-current'] == 'true'` (`:5776`) | in addition, the org-ci or scan steps digest differs from the base, and the embedded base block is current |

On a `workflow_dispatch` all three are forced to plan (`--force`), and each
then runs subject to its own `head-current`, `admitted` or `differential`
condition.

The `verdict` job (`promotion-canary.yml:6070`, with `needs` at `:6072`)
judges these legs. Moving them to nightly must also change how the verdict
reads them. That is for the removal lane.

## 7. Summary for the auditor

| Candidate removal | Verdict | What the survivor would lose |
|---|---|---|
| `security.yml` layer (`Security scan / security`) | **NOT-EQUIVALENT: keep** | gitleaks whole-history scope; PR-time bandit (advisory); under the unapplied payload, the required context `Security scan / security`. Live it is not required. org-ci's `gitleaks` and `pip-audit` gate merges through the whole-workflow rule (C1, C2) |
| Semgrep app (`semgrep-cloud-platform/scan`) | **NOT-EQUIVALENT (unprovable): keep** | its cloud-held rules, languages and events, all UNKNOWN in-repo; the survivor is `p/python` plus the packaged L9 Python rules under pinned policy v2 (C3) |

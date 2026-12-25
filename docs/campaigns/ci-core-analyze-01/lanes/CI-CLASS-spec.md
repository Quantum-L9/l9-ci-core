# CI-CLASS — diff-derived pull-request classes for Core's org CI (SPEC)

**State: BUILT, OFF BY DEFAULT (revision 4).** The master ruled CICLASS-DESIGN =
A on 2026-12-02. The build rides in the same pull request as this revision
(SPEC-IN-PR): `tools/pr_class.py`, `.l9/pr-classes.json`, the class steps in
`org-ci.yml`, `tests/workflows/test_pr_class.py` and AGENTS.md §59. As
shipped, no repository is opted in, so every run is class `code` and runs
exactly as before. This is the upstream form of Cursor-Governance lane E6 (the
docs-only fast path), which now defers to it.

**Revision 2 (2026-12-01):** corrects revision 1 (#401, `1ff4d45a`). The org
ruleset also carries a whole-workflow `workflows` rule. Every job in org CI is
therefore effectively required, gitleaks included, and a failed job blocks a
merge even when the named required check passed. That was observed on
Cognitive.Engine.Graphs #626. Sections 0, 3, 4, 6 and 9 change, and the
"report success without running" design is reworked job by job in section 3.

**Revision 3 (2026-12-01):** corrects revision 2 (`1ff4d45a`). The claim that
a job skipped by `if:` does not fail the whole-workflow rule had no org-ci
evidence: the "3-22 skipped jobs" cited were runs of other workflows. In
section 3 that cell becomes UNKNOWN. Section 3 also records the master's
decision of 2026-12-01 (option (c)): job-level `if:` skipping of a required
org-ci job is forbidden in CI-CLASS. Sections 0, 3 and 9 change.

**Revision 4 (2026-12-02):** the build revision. It keeps revision 3 and adds:

- (a) **Item 10, the CodeQL language short-circuit, for every class** (section 3a).
- (b) **The shadow exit criterion** (section 8): at least 48 hours and at least
  10 docs-class pull requests with zero lean-versus-full mismatches.
- (c) **The kill switch** (section 8a).
- (d) **Item 12 stays UNKNOWN** (section 9). The throwaway-repository experiment
  is not run.
- (e) **Citation drift fixed** against main `02f74d2` (sections 0 and 3).
- (f) **`Enforce repository verification` accepts the lean path explicitly**
  (section 3). The section also states how the full-suite fallback refusal,
  the toolchain step and the drift report behave on a lean run.

Built, it also changes two things revision 3 proposed:

- **The opt-in lives in Core, not in the consumer's `.l9/ci.json`** (section 8).
  `.l9/ci.json` accepts only five fields and fails closed on any other
  (`.l9/org-runtime-interface.yaml` `consumer-metadata-bounded`, VALIDATED).
  AGENTS.md §1 says a repository "may not define how Quantum-L9 CI governs
  it". A consumer-owned switch would break both.
- **Only CodeQL and `analyze` get a lean body.** pip-audit, npm-audit, sha-pins
  and actionlint already pass on a docs diff with their own short-circuits.
  Gating them saves nothing measurable, and their steps are inlined verbatim
  into the nightly sink. They print the class and run as before.

**Operator direction (2026-12-01, verbatim):** "i think what CI scans and checks
run on what PR's can be further optimized especially once tags become fully
implemented - docs pr's should get minimal if any scans and never hold up
another code pr's merge - not all pr's are created equal so they should NOT be
treated equal - this would be an upstream CI change".

**Read at:** l9-ci-core `main` `1640a609` (revision 1), `1ff4d45a` (revision 2), `ed279785` (revision 3; #402, the revision 2 commit) and `02f74d2` (revision 4). Between `ed279785` and `02f74d2`, `org-ci.yml` changed only in PIN-2a `af95084` (#403), which edited 7 lines in place, so revision 3's line numbers still held. Line numbers in sections 0-3 are main `02f74d2`, before this build. Here OC is
`.github/workflows/org-ci.yml` and PEG is `tools/pr_expense_guard.py`. Live
GitHub state (rulesets, run timings) was read through the REST API on
2026-12-01 between 21:30Z and 21:45Z. UNKNOWN marks what could not be read.

## 0. What is true today (the baseline this spec changes)

- **Org CI has 9 jobs, all in parallel with no `needs:` edges.**
  - gitleaks: OC:161.
  - pip-audit: OC:506.
  - npm-audit: OC:760.
  - no-bytecode: OC:831.
  - sha-pins: OC:961.
  - CodeQL: OC:1129.
  - actionlint: OC:1355.
  - Biome: OC:1553.
  - `analyze`, the required check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`): OC:1748.
  - Every job shares one `if:` that is false only for a non-default-branch push (OC:162-165, 507-510, 761-764, 832-835, 962-965, 1130-1133, 1356-1359, 1555-1558; `analyze` adds `!cancelled()` at 1755-1759).
  - No job has a path or label condition.
- **The org ruleset `l9-canonical-ci-required` (21895545) carries two rules, and both apply to every consumer** (section 6):
  - **A `workflows` rule** requires the whole `org-ci.yml` run, from Core `refs/heads/main`.
    - Source: `Quantum-L9/.github` `rulesets/l9-canonical-ci-required.json:17-30` (read via git at `8b7b6bd`).
    - The live ruleset (API, `updated_at 2026-11-17T01:58:00Z`) has the same `workflows` entry: `repository_id 1285564308`, `path .github/workflows/org-ci.yml`, `ref refs/heads/main`.
  - **A `required_status_checks` rule** requires one named context, the `analyze` job's check. Its name is held by `.l9/org-runtime-contract.yaml:27-39` and pinned by `tests/workflows/test_required_check_name.py`.
  - **A failed job blocks a merge even when the named check passed.** Observed on Cognitive.Engine.Graphs #626:
    - head `138705b7`; "Organization CI (Core)" run 46728274289 concluded `failure`;
    - its `gitleaks` job failed, while the named required check was not among the failed checks;
    - GitHub reported the PR `mergeable_state: blocked`.
    - So every org-ci job is effectively required. Docs that call the other eight checks "pending operator action" describe the status-context list only (`docs/security-checks.md:65-78`, `docs/hygiene-checks.md:39-43`, `docs/codeql-check.md:106-109`, `docs/actionlint-check.md:78-82`, `docs/biome-check.md:64-73`).
  - **The rule's exact semantics are not stated by GitHub.** Its docs (enterprise-cloud "Available rules for rulesets") say only that ruleset workflows "require workflows to pass before merging pull requests". They do not state whether the rule reads the run's conclusion or each job's. The conclusions above are observations, not documented contract.
  - **Strict mode differs between file and live ruleset.** The file sets `strict_required_status_checks_policy: true` (`rulesets/l9-canonical-ci-required.json:34`), but the live ruleset returns `false`. Live is what GitHub enforces. The drift belongs to `.github`'s ruleset owner.
- **Five jobs already short-circuit to success on an irrelevant diff:**
  - pip-audit: "dependencies unchanged" (OC:577-583, 729-733).
  - npm-audit: opt-in, hard-coded off (OC:781, 790-793).
  - sha-pins: "no changed workflow or action files" (OC:1065-1067).
  - actionlint: OC:1410-1414.
  - Biome: OC:1640-1642, 1680-1683, 1707-1710.
- **Three jobs never short-circuit:**
  - gitleaks always scans the commit range (OC:179-216).
  - CodeQL detects languages from the whole tracked tree (OC:1159-1168) and analyses both the head and a base worktree (OC:1216-1246). A docs-only PR therefore runs full CodeQL twice.
  - `analyze` always runs repository verification (OC:2092-2111).
- **No path classification exists.**
  - `docs-only` appears only in `docs/campaigns/ci-core-analyze-01/DECISIONS.md:22`.
  - `paths-ignore` is asserted absent (`tests/workflows/test_promotion_canary.py:322`).
  - Nothing reads PR labels.
- **PEG's changed-file list is evidence only.**
  - The docstring says so twice. The module docstring says "A diff that only touches workflow files is not an exemption" (PEG:8-9). The function docstring says "It never exempts a workflow-only change" (PEG:210-211). `_collect` takes no changed files (PEG:267-283).
  - `NOT_APPLICABLE` is returned only for an event outside `JUDGED_EVENTS` (PEG:46-48, 215-216).
  - A docs-only diff in a repo without a bounded selection is still `ZERO_TESTS`, which blocks (`tests/workflows/test_pr_expense_guard.py:242-243`).
- **A job skipped by `if:` reports Success.** OC:54-61 uses that fact to never skip `edited` events.
  - GitHub documents it: "A job that is skipped will report its status as "Success". It will not prevent a pull request from merging, even if it is a required check." ("Using conditions to control job execution").
  - Whether an org-ci run is failed by a skipped job is UNKNOWN (section 3). The runs revision 2 cited with 21 and 22 skipped jobs ("Promotion canary (Core)") and 3 ("Core self analysis") on #401 head `7461cd88` concluded `success`, but they are other workflows, not `org-ci.yml`.
- **Ruleset workflows ignore path filters and always run** on the default activity types of `pull_request`, `pull_request_target` and `merge_group` ("Available rules for rulesets", enterprise-cloud). So a `paths:` filter cannot make org CI skip a PR.
- **Concurrency is keyed on `github.sha` and the event name, with `cancel-in-progress: false`** (OC:146-149).

### Measured time per job (median seconds)

These are pull-request runs of "Organization CI (Core)" on each consumer, read
from the Actions API. Window: the last 15 completed runs since 2026-11-24, each
listed at its window.

| Consumer (window) | analyze | of which repository verification | analyze residual | CodeQL | other 7 jobs (each) | run wall |
|---|---|---|---|---|---|---|
| Cursor-Governance (12-01 20:46-21:20, n=15) | 319 | 304 | 15 | 431 | 8-10 | 438 |
| Cognitive.Engine.Graphs (12-01 20:46-21:25, n=15) | 184 | 168 | 16 | 161 | 6-8 | 207 |
| Enrichment.Inference.Engine (12-01 18:33-21:26, n=15) | 134 | 123 | 11 | 185 | 5-8 | 188 |
| Constellation.Gate (12-01 17:45-21:26, n=15) | 43 | 33 | 10 | 149 | 6-7 | 153 |
| Gate_SDK (11-24 12:31-11-28 07:33, n=11) | 33 | 27 | 6 | 82 | 5-7 | 84 |
| l9-ci-sdk (12-01 18:16-21:26, n=6) | 36 | 27 | 9 | 101 | 5-7 | 105 |
| l9-graphiti-memory (12-01 20:52-21:23, n=15) | 304 | 292 | 12 | 403 | 6-9 | 407 |
| l9-ci-core (self, 12-01 18:30-21:22, n=15) | 58 | 49 | 9 | 134 | 5-8 | 138 |
| l9-semantic-compiler-engine | UNKNOWN (no pull-request org-ci run in the window) | | | | | |

"Analyze residual" is analyze minus its verification step: runtime, checkout,
judge, governance, waivers, summary. That residual is what a lean `analyze`
keeps.

## 1. The classes

The diff decides the class (section 2). Each class names what runs. Where a
job does not run its body, it still reports under its own name, and its
summary says `class=<c>: not applicable` (section 3).

| Class | Definition (all changed paths …) | gitleaks | pip-audit | npm-audit | no-bytecode | sha-pins | CodeQL | actionlint | Biome | analyze |
|---|---|---|---|---|---|---|---|---|---|---|
| **docs** | …match the docs allowlist and none matches a deny rule (section 2) | **run** | as today (its own "dependencies unchanged" pass) | as today (opt-in, off) | run (cheap) | as today (its own "no changed workflow or action files" pass) | **short step** (section 3a) | as today (its own pass) | run (it already only judges changed files) | **lean**: runtime, refusal, checkout, toolchain, class, judge, governance, waivers, summary, enforce (class:not_applicable), drift; **no** apt cache, setup/validate/check/test-fast |
| **tests** | …are under the consumer's declared test roots | run | as today | as today | run | as today | full, or short when no analysed-language file changed (3a) | as today | run | full (setup, validate, check, test-fast) |
| **ci** | …include any workflow or action file, or any `.l9/**` / Makefile / `Repo.mk` | run | as today | as today | run | run | full (`actions` always counts) | run (every workflow) | run | full |
| **pin** | …are dependency manifests or lockfiles only (ties to PIN-4) | run | as today (a manifest change already forces the audit) | run if enabled | run | as today | full, or short (3a) | as today | run | full |
| **code** | anything else, including any mixed diff | run | as today | as today | run | as today | full, or short (3a) | as today | run | full |

Built, every job prints its class line, whatever the class. Two things act on
the class:

- **docs** makes `analyze` lean.
- **The CodeQL short step** (section 3a) applies in every class.

Everything else runs what runs today. The spec names the other classes for two
reasons:

- the class is recorded as evidence;
- a later lane can narrow tests or pin on measured data, not by this spec.

`tests` is deliberately not lean. A test change can break the gate it is part
of, and `test-fast` is what proves it.

### Seconds saved per docs PR, per consumer (from the table above)

Under the whole-workflow rule (section 0) the merge path is the **whole org-ci
run's wall time**, which CodeQL dominates on most consumers. It is not only
`analyze`. Revision 1 counted `analyze` alone and understated the saving.

| Consumer | Org-ci run wall, merge path (median) → lean docs run | Runner time saved: CodeQL plus verification |
|---|---|---|
| Cursor-Governance | 438 → ~15 (−423 s) | ~735 s |
| Cognitive.Engine.Graphs | 207 → ~16 (−191 s) | ~329 s |
| Enrichment.Inference.Engine | 188 → ~11 (−177 s) | ~308 s |
| Constellation.Gate | 153 → ~10 (−143 s) | ~182 s |
| Gate_SDK | 84 → ~7 (−77 s) | ~109 s |
| l9-ci-sdk | 105 → ~9 (−96 s) | ~128 s |
| l9-graphiti-memory | 407 → ~12 (−395 s) | ~695 s |
| l9-ci-core (self) | 138 → ~9 (−129 s) | ~183 s |

These are projections from measured medians. The lean figure is the larger of
the measured analyze residual and the measured gitleaks median: gitleaks runs
in full, in parallel. It is not a lean run. Every figure is NOT RUN until the
canary in section 8 measures it.

For **tests**, **ci**, **pin** and **code** the saving is 0 by design.

On two consumers (Cursor-Governance, l9-ci-sdk) Core is not the slowest
required check. A Core-only change does not shorten their docs PRs (section 6).

### Expected runner time per class (revision 4, built)

The baselines are this spec's medians (section 0), plus Cursor-Governance PR
1347: CodeQL 545 s, and `analyze` repository verification about 320 s. The
class step adds a blob-less depth-1 Core fetch of two files and one classifier
run to every job. Its cost is NOT RUN (unmeasured); 1-3 s per job is assumed
below. Every figure here is a projection until the shadow canary (section 8)
measures it.

| Class (repository `on`) | CodeQL | `analyze` | Other 7 jobs | Merge-path wall |
|---|---|---|---|---|
| **docs** | short step: about the class step (no bundle, no database), vs 82-545 s | lean: the measured residual 6-16 s plus the class step, vs 33-320 s | as today (5-11 s each) plus the class step | **about 15-25 s**, vs 84-438 s (Cursor-Governance #1347: about 560 s) |
| **tests / pin / ci / code, no analysed-language file changed** (for example a non-allowlisted `.md`, a `.txt`, a `.csv` or a lockfile) | short step, vs 82-545 s | full, as today (33-320 s of verification) | as today plus the class step | `analyze`'s full time: CodeQL leaves the merge path. On Cursor-Governance about 545 → about 335 s |
| **tests / pin / ci / code, an analysed-language file changed** | full, as today | full, as today | as today plus the class step | as today, plus about 1-3 s |
| **repository `off` or not listed** (as shipped: every repository) | full, as today | full, as today | as today; the class step makes no network call | as today |
| **repository `shadow`, or the kill switch on** | full, as today | full, as today | as today plus the bounded Core fetch | as today, plus about 1-3 s |

## 2. How Core computes the class

1. **From the diff only.** Every job's class step computes the class:
   - command: `git diff --raw --no-renames --no-abbrev -z <base> <github.sha>`;
   - base: `pull_request.base.sha` for a pull request, `merge_group.base_sha` for a merge group, read from the event payload (`$GITHUB_EVENT_PATH`), the same values Biome and gitleaks take from expressions (OC:192-195, 1605-1610). Built, the payload is read instead of an expression: the promotion canary renders `analyze` verbatim and refuses any `github.event.*` expression it cannot retarget (`tools/promotion_canary.py` `TARGET_SHAPED`).
   - head: `github.sha`, and it must equal the runner's `GITHUB_SHA`. A canary leg retargets `github.sha` to a consumer's main head while `GITHUB_SHA` stays Core's, so every canary leg is class `code` and runs in full.
   - The class is computed once per run over the whole base..head diff. It is never cached and never incremental.
   - Each job then recomputes the class from the same base and revision, because jobs have no `needs:`. A shared tool, `tools/pr_class.py`, guarantees they agree. No job reads another job's output.
2. **Fail closed.**
   - A base the clone does not hold is fetched first (`git fetch --no-tags --depth=1 origin <base>`, CI-CLASS-BASE-FETCH below). Base fetch failed, unreadable base, unknown event, or empty diff: `code`.
   - A mixed diff takes the strictest class it touches. The order is code > ci > pin > tests > docs.
3. **Allowlist, never an extension.** A path is docs only if it matches the consumer's docs allowlist (section 8) and the Core deny list does not match it. `*.md` alone means nothing.
4. **The Core deny list always wins.** A matching path forces at least `ci`, and otherwise `code`:
   - `.github/**`, `**/action.yml`, `**/action.yaml`;
   - `.l9/**`, `Makefile`, `GNUmakefile`, `makefile`, `Repo.mk`, `*.mk`;
   - lockfiles and manifests: `uv.lock`, `requirements*.txt`, `pyproject.toml`, `package.json`, `package-lock.json`, and any file the consumer pins by digest;
   - the consumer's declared code-docs: files tests digest or parse, generator inputs, rules, skills, commands, policies, `generated/**`, protected root files;
   - the classifier's own configuration.
5. **Mode and type are checked from `--raw`.** Anything that is not a regular non-executable file (mode not `100644`, including a symlink `120000`, executable `100755`, or a submodule `160000`) is `code`.
6. **Renames.** `--no-renames` reports a rename as a delete plus an add. Moving a code path to a docs path therefore touches a code path and is `code`.
7. **Labels.**
   - A label may display the class.
   - A label may only make a run stricter: `ci:full` forces `code`.
   - No label can lower a class. A label naming a lower class is ignored, and the summary says so.
8. **Evidence.**
   - `analyze` gains outputs `pr-class` and `pr-class-reason`, next to the current outputs (OC:1771-1777).
   - The class step's own outputs are `class`, `reason`, `mode`, `lean`, `codeql`, `codeql-reason`, `decisive-path`, `path-count` and `path-digest`.
   - The job summary prints the class, the reason, the first denying path (or "all paths allowlisted"), the path count, and a sha256 of the sorted path list.
   - Every other job prints its own class line.

## 3. Required checks still report

Two rules apply at once (section 0): the whole `org-ci.yml` run, and the named
required context. How each way of not doing a job's work behaves:

| Mechanism | Named required context (`analyze`) | Whole-workflow `workflows` rule | Evidence left |
|---|---|---|---|
| Job **skipped** by `if:` | Reports "Success"; does not block (GitHub docs; OC:54-61) | **UNKNOWN.** No skipped org-ci job has been observed: org-ci runs 46751601147 (#401, `7461cd88`) and 46755518882 (#402, `b549b9fd`) had 9 of 9 jobs succeed and 0 skipped, and none was found in the last ~60 org-ci runs of Cognitive.Engine.Graphs, Enrichment.Inference.Engine, Cursor-Governance, Constellation.Gate, Gate_SDK and l9-ci-sdk. Revision 2's "3-22 skipped jobs" were other workflows | **None.** "This check was skipped" records no class and no reason |
| Job **runs a short step** that records `class=docs: not applicable` and exits 0 | Success | Success | The class, reason and path digest in the job summary |
| Job **runs and fails** (any step, any job) | Blocks if it is `analyze` | **Blocks** (observed: CEG #626, `gitleaks`) | The failure |
| Workflow **never triggered** | Pending, blocks ("Associated checks stay in a "Pending" state and block merging", required-checks troubleshooting) | Cannot happen through filters: ruleset workflows ignore them | None |

A short success step is known to pass both rules. A skip is known to pass the
named required context, but its effect under the whole-workflow rule is
unverified. Therefore:

job-level `if:` skipping of a required org-ci job is forbidden in CI-CLASS because its effect under the workflows rule is unverified

The design is option (c), the master's decision of 2026-12-01. A lean class
runs a short step under the same job name that exits 0 and leaves the class
evidence. On any classifier error it falls back to the full body. Each job
therefore records the class and ends `not applicable`, or runs in full. The
required check is named by `.l9/org-runtime-contract.yaml`
`entrypoint.required_check.name`; this spec does not write the name itself.

The whole-workflow rule adds a stricter one: **a lean body must not be able to
fail for a reason a full body would not**. Every job's class step is the same
`tools/pr_class.py` call; if the classifier errors, the class is `code` and
the full body runs (fail closed upward, never to a failure).

Job by job, on a **docs**-class run:

| Job | Docs-class body | Can it block? |
|---|---|---|
| gitleaks | Class step, then the **full scan, unchanged** (6-11 s) | Yes, on a finding. That is intended: a secret in a doc must block |
| pip-audit | Class step, then the existing body, whose "dependencies unchanged" pass covers a docs diff (OC:577-583, 729-733). No gate | As today. The class step cannot fail |
| npm-audit | Class step, then the existing body: "not applicable" while opt-in is off (OC:790-793). No gate | As today |
| no-bytecode | Class step, then the **full check, unchanged** (5-7 s; it already scans only the changed files, OC:891) | Yes, on a compiled file. Intended |
| sha-pins | Class step, then the existing body, whose "no changed workflow or action files" pass covers a docs diff (OC:1065-1067). No gate | As today |
| CodeQL | Class step, then the short step when `codeql=short` (section 3a): **no** bundle download, database build or base worktree. Otherwise the four CodeQL steps in full | Only on a full run's finding. This is the largest saving (82-545 s) |
| actionlint | Class step, then the existing body, whose "no changed workflow or action files" pass covers a docs diff (OC:1410-1414). No gate | As today |
| Biome | Class step, then unchanged: it already judges only changed files and passes when none are Biome-handled (OC:1680-1683, 1707-1710) | As today |
| `analyze` | Lean body below | Yes, on any of its proofs. Intended |

Built, the class step never fails a job. It runs under `set -uo pipefail`
(never `-e`). Each of these falls back to `class=code`, `lean=false`,
`codeql=full`, with a `::warning title=CI-CLASS::` line, and exits 0:

- a workflow SHA that is not a full revision;
- a Core fetch failure;
- a missing classifier or configuration;
- a non-zero exit of the classifier, or an empty output.

The classifier itself also exits 0 on any exception (`tools/pr_class.py`
`main`). A lean body therefore cannot fail for a reason a full body would not:
the only new code on a lean run's path is this step.

The lean `analyze` job, under the required check's name, still proves all of the following:

- **Event and revision identity:** the runtime step (OC:1779-1857) and the checkout of `github.sha` (OC:1908-1936).
- **The class, computed from the diff with its reason** (section 2).
- **The expense judge still passes on the tree** (OC:1946-1980).
  - It is static and cheap.
  - A docs PR must not turn a red judge green, so a pre-existing judge failure still blocks.
  - This is today's behaviour (`test_pr_expense_guard.py:242-243`).
- **Consumer metadata, central governance and waiver pointers resolve** (OC:2013-2057).
- **The summary carries the class evidence** (OC:2153-2173).

It does not prove that the consumer's tests pass. A docs diff cannot change
them, given the deny list in section 2.

How the lean `analyze` treats every step (OC line numbers on `02f74d2`):

| Step | On a lean docs run |
|---|---|
| Resolve central runtime class (1779) | Runs |
| Refuse a pull-request full-suite fallback (1863) | **Runs, unchanged.** It runs before checkout and before the class step, so a forbidden `L9_CI_FULL_SUITE` or an unknown `L9_PR_SCOPE_STATUS` still fails a docs run, exactly as it fails a full one |
| Checkout immutable event revision (1908-1936) | Runs |
| Report toolchain alignment (advisory) (1937) | **Runs, unchanged.** The judge does not need it: it is the advisory alignment report, a pinned Core action that reads the consumer's declarations. The judge runs on the runner's own `python3`. It stays because the drift report below reads its output, and it never fails the job |
| Classify the change (CI-CLASS) | New. Right after the toolchain step, so the toolchain step still runs right after the checkout (`test_org_ci_toolchain_steps`) |
| Judge pull-request test expense (1946-1981) | Runs |
| Validate native push event context (1982) | Runs (not applicable to a pull request) |
| Resolve optional consumer metadata (2013), Resolve central governance (2018), Validate consumer waiver pointers (2030) | Run |
| apt cache routing (2058), apt cache restore (2081), Run repository verification contract (2092-2118) | **Skipped** by `if: steps.pr_class.outputs.lean != 'true'` (step level) |
| Inventory apt package archives (2119), Save apt package archives (2146) | Skipped by their existing conditions, because the routing step did not succeed |
| Write central CI summary (2153-2173) | Runs; adds `Change class (CI-CLASS)` |
| Enforce repository verification (2174) | **Accepts `class:not_applicable`**, below |
| Report toolchain alignment drift (advisory) (2235) | **Runs, unchanged.** It reads the toolchain step's report, which a lean run still writes. It never fails the job |

**`Enforce repository verification` (OC:2174), item (f).** Its existing case
accepts only `migration:pass`, `migration:not_applicable` and `required:pass`.
Unchanged, a skipped verification (empty mode and status) would fail every
docs run. Built, one branch before that case accepts a lean run when all four
of these hold:

- `PR_CLASS` is `docs`;
- `PR_CLASS_LEAN` is `true`;
- `steps.repository_verify.outcome` is `skipped`;
- `steps.repository_verify.outputs.status` is empty.

Then the step prints `class:not_applicable` and exits 0. Anything else falls
through to the existing case unchanged:

- another class;
- docs without lean, that is shadow or off;
- a verification that ran or failed;
- no class at all.

So the branch cannot fail a docs run that a full run would pass, and it cannot
let a non-docs run pass without verification. `EnforceLeanAcceptanceTests` in
`tests/workflows/test_pr_class.py` holds both directions.

## 3a. Item 10: the CodeQL language short-circuit, every class

When the base→head diff touches no file of a language CodeQL analyses, CodeQL
runs the short step: `class=<c>: no analysed-language file changed`, exit 0.
This applies in every class, not only docs.

- **What counts as touched.** A changed path matching any of these runs CodeQL
  in full. Each is OC:1159-1168's detection regex, widened to the files that
  language's extractor also reads:
  - `actions`: anything under `.github/`, or any `action.yml` / `action.yaml`.
  - `python`: `.py`, `.pyi`, `.pyw`, anywhere, docs included.
  - `javascript`: `.js .jsx .mjs .cjs .ts .tsx .mts .cts .vue .svelte .html .htm .hbs .ejs .njk`. Where the repository tracks any JavaScript or TypeScript source, `.json .yml .yaml .xml .raml` count too.
  - `ruby`: `.rb .erb .rake .gemspec`, `Gemfile`, `Rakefile`.
  - `java`: `.java .kt .kts`. Where the repository tracks Java or Kotlin source, `.properties .xml .yml .yaml .gradle` count too. security-extended's Spring Boot actuator and Android manifest queries read `application.properties`, `application.yml`, `AndroidManifest.xml`, `pom.xml` and `web.xml` (auditor finding on #410).
  - `csharp`: `.cs .cshtml .razor .csproj .sln`. Where the repository tracks C# source, `.config .xml .json .resx .props .targets` count too. The `cs/web/*` and `cs/empty-password-in-configuration` queries read `Web.config` and `app.config`.
  - Which of these configuration files the build-mode-none extractors index is UNKNOWN, so each one counts as a doubt.
  - `rust`: `.rs`, `Cargo.toml`, `Cargo.lock`.
- **What else forces full CodeQL.** Any doubt runs the full CodeQL on head and base, as today:
  - a mode other than `100644` (symlink, executable, submodule);
  - an empty diff;
  - an unreadable base;
  - an unclassed event (push, dispatch, schedule);
  - a classifier error;
  - `shadow` or `off`;
  - the `ci:full` label.
- **Where it acts.** The four CodeQL steps carry `if: steps.pr_class.outputs.codeql != 'short'` (step level), and a report step writes the summary line when it is `short`.
- **The nightly sink runs CodeQL without this gate** (`tools/nightly_sink.py` `CODEQL_CLASS_GATE`). A night has no change to classify, and its SARIF must cover the whole tree.

## 4. What a docs PR must still get (non-negotiable)

1. **A secret scan.** A secret pasted into a document is still a pushed secret.
   - gitleaks keeps running in full for every class (6-11 s measured).
   - **It already blocks today.** The whole-workflow `workflows` rule makes a failed gitleaks job block the merge (CEG #626). Revision 1 said otherwise; that was wrong. No ruleset change is needed for a docs PR's secret to block.
2. **The class evidence** (section 2.8) and the lean `analyze` proofs (section 3).
3. **no-bytecode.** It is cheap (5-7 s) and catches a compiled file shipped under a docs path.
4. **Consumer gates the consumer owns** keep running. Examples: Cursor-Governance's root-file append-only gate and repo-hygiene (12 s and 11 s on #1312). Core does not touch them.

Link and Markdown lint is optional and not proposed here.

## 5. "Never hold up a code PR's merge"

What makes a docs PR hold up code today:

| Cause | Where it applies today | Mechanism that removes it |
|---|---|---|
| **Strict up-to-date branches.** Every merge, docs included, forces each open PR to catch up with main and run a second full CI cycle. | Cursor-Governance (ruleset `main-protection` 20855699, `strict: true`) and l9-ci-sdk (ruleset 20147356, `strict: true`). The org ruleset is strict `false`, so no other consumer is affected. | (a) Turn strict off and rely on a merge queue that re-tests on top of the base. (b) Without a queue, strict off removes the catch-up entirely. Class-aware CI does not remove this cost on its own: the code PR's catch-up run is still `code`. On #1312 the catch-up onto a moving strict main was the larger cost: one full extra cycle against about 10 minutes of CI. |
| **The merge_group run** (when a queue exists). | No queue is live on any org repository today: `rules/branches/<default>` shows no `merge_queue` on any of the 9 (read 2026-12-01). | A class-aware merge_group: the group's class comes from `merge_group.base_sha..head_sha`. An all-docs group runs lean; a mixed group is `code` and runs once for all its entries, so a docs entry adds no run. |
| **Serial windows** (a docs PR occupying a CI slot or the queue head). | Strict repos and any future queue. | A lean docs run of about 7-16 s of merge-path wall instead of 84-438 s, the whole org-ci run (section 1). Jumping or batching docs entries within a queue relies on GitHub's queue controls, which Core does not own; whether a non-admin can jump an entry is UNKNOWN. Batching is the default ALLGREEN behaviour and needs nothing. |
| **The PR's own wall time** (minutes a docs PR keeps a reviewer or merger waiting). | Every consumer. | The docs class (section 1). |

**Non-queue consumers with strict off** (CEG, EIE, Constellation.Gate,
Gate_SDK, l9-graphiti-memory, l9-semantic-compiler-engine, Core) are not held
up by a docs PR today. For them the gain is the docs PR's own wall time.

**Queue consumers:** only Cursor-Governance has a queue planned. It gains the
class-aware merge_group run and, if it turns strict off for the queue, the
removed catch-up. That queue requires the method MERGE, because of L10.

## 6. Consumers' own required checks (input for their CTOs)

This was read live from each default branch's `rules/branches/<branch>` on
2026-12-01. No repository has classic branch protection.

**Which org rule applies:** every consumer below carries **both** org rules from
21895545: `workflows` (the whole `org-ci.yml` run) and `required_status_checks`
(the `analyze` context). The rule types per repository, read live:

| Repository | Rules on the default branch (type@ruleset) |
|---|---|
| Cursor-Governance | `workflows@21895545`, `required_status_checks@21895545`; own `deletion`, `non_fast_forward`, `pull_request`, `required_status_checks`@20855699 |
| Cognitive.Engine.Graphs | `workflows@21895545`, `required_status_checks@21895545` |
| Enrichment.Inference.Engine | `workflows@21895545`, `required_status_checks@21895545`; own `deletion`, `non_fast_forward`, `required_linear_history`, `pull_request`@18487091 |
| Constellation.Gate | `workflows@21895545`, `required_status_checks@21895545` |
| Gate_SDK | `workflows@21895545`, `required_status_checks@21895545` |
| l9-ci-sdk | `workflows@21895545`, `required_status_checks@21895545`; own `required_status_checks`@20147356 |
| l9-graphiti-memory | `workflows@21895545`, `required_status_checks@21895545` |
| l9-semantic-compiler-engine | `workflows@21895545`, `required_status_checks@21895545` |
| l9-ci-core | `workflows@21895545`, `required_status_checks@21895545`; own `deletion`, `non_fast_forward`, `pull_request`@27801869 |

EIE's `required_linear_history` (18487091) matters for a future merge queue
there: a linear-history branch cannot take a MERGE-method queue, so lane L10's
`PR_SCOPE_UNKNOWN` would apply.

| Consumer | Required checks besides Core's | Strict | What it would have to change for docs PRs to be short |
|---|---|---|---|
| **Cursor-Governance** | 5, from ruleset 20855699: `Lint and Type Check`, `Test Suite`, `Root-file append-only gate`, `governance-self-check`, `repo-hygiene` | true | See below. |
| **l9-ci-sdk** | 1, from ruleset 20147356: `Lint, type-check, test, coverage` (`ci.yml`) | true | A class-aware short path under the same check name. Its `semgrep rule fixtures` and pytest steps must stay `code` for `l9_ci/**`, `tests/**` and the fixtures. Turn strict off, or add a queue. |
| **Enrichment.Inference.Engine** | none found: only the org required check (Core `analyze`) is required on `main` | false | Nothing for Core's part. The brief mentions EIE's "CI Gate", but it is not required on `main` today. Whether it is enforced elsewhere (another branch, an environment) is UNKNOWN. |
| CEG, Constellation.Gate, Gate_SDK, l9-graphiti-memory, l9-semantic-compiler-engine, l9-ci-core | none: org check only | false | Nothing. A Core change is enough. |

**Cursor-Governance input.** The figures are the CTO's measurements on docs PR
#1312 at `db825b89`. I re-read them from the check-runs API (2026-12-01): the
PR was open 21:02-21:21Z, 19 minutes.

| Check | Measured | Recommendation |
|---|---|---|
| Root-file append-only gate (`root-file-protection.yml`) | 12 s | Keep. Its no-paths-filter comment is at `root-file-protection.yml:15`. |
| repo-hygiene | 11 s | Keep. |
| Lint and Type Check | 11 s | For docs, only the conflict-marker scan (`l9-lint-test.yml:128`) is needed. |
| Test Suite | 258 s | About nothing for docs, except docs that tests read: campaign and pack files that tests digest, `rules/*.mdc`, `skills/**/SKILL.md`, `commands/*.md`. Those must be declared code-docs. |
| governance-self-check | 204 s | Docs need only steps `:43`, `:56`, and `:65` when docs feed a generator. Not `:123` or `:135`. |
| Org CI (Core): `analyze` 225 s; the whole run, CodeQL included, is on the merge path under the `workflows` rule | 225 s (CodeQL 439 s) | Core's docs class: the run median falls from 438 s to ~15 s on recent runs (section 1). |

- **Code-class trees** to declare in Cursor-Governance:
  - `environment/program-execution/**`, which is digested by `MANIFEST.yaml`;
  - `generated/governance/**`.
- **The no-paths-filter comment in `l9-lint-test.yml:14`** has to be rewritten to the class mechanism. A `paths` filter is not a substitute, because a skipped required workflow stays pending.
- **CodeQL ran 439 s on #1312.** It is not a named required context, but under the whole-workflow rule it is effectively required: its 439 s were on the merge path, and a CodeQL failure would have blocked.

## 7. Abuse cases and the test that refuses each

The proposed tests go in `tests/workflows/test_pr_class.py`. They are written
first by an auditor, as in L8 and L11.

| Abuse | Refusal | Test |
|---|---|---|
| A `.md`-named file that is executed or imported. Examples: mode `100755`; a shebang; referenced from a workflow, Makefile or test; under a test or package root. | The mode is not `100644`, so `code`. Paths under consumer code roots and declared code-docs are denied. A file referenced by a workflow, `Makefile` or `Repo.mk` is denied by the classifier's reference scan. | `test_executable_markdown_is_code`, `test_markdown_referenced_by_make_or_workflow_is_code` |
| Docs under a path a generator or test reads. Examples: .github `semantics/`, CEG `docs/contracts`, campaign specs that tests parse. | Each consumer declares code-docs in its `.l9` metadata. Core ships defaults for the known cases. An undeclared path not on the allowlist is `code`. | `test_declared_code_docs_are_code`, `test_unlisted_docs_path_is_code` |
| A rename from code to docs. | `--no-renames` turns it into a delete of a code path, so `code`. | `test_rename_code_to_docs_is_code` |
| A symlink. | Mode `120000`, so `code`, whatever its target. | `test_symlink_is_code` |
| A class that changes between commits. | The class is recomputed on every run over the full base..head diff, never from the last commit or a cache. A later push that adds code reclassifies the run. | `test_class_is_recomputed_over_full_range` |
| A merge_group that mixes classes. | The class over `merge_group.base_sha..head_sha` is the strictest touched, so `code`. | `test_mixed_merge_group_is_code` |
| A label claiming `docs`. | Ignored. Labels can only raise the class. | `test_label_cannot_lower_class` |
| An unreadable base, or a shallow history without the base. | The base is fetched; `code` only when that fetch fails, with reason `base fetch failed: <exit>` (fail closed). | `test_unreadable_base_is_code`, `BaseFetchTests` |
| A change to the classifier's own allowlist or code-docs config in the same PR. | `.l9/**` and the classifier sources are on the deny list, so `ci`/`code`. | `test_classifier_config_change_is_not_docs` |
| A submodule pointer. | Mode `160000`, so `code`. | `test_submodule_is_code` |

## 8. Rollout

1. **Off by default, opted in by Core.** Built, the switch is Core's own
   `.l9/pr-classes.json` (schema `l9.pr-classes/v1`), never the consumer's
   `.l9/ci.json`. Revision 3 proposed the consumer's file, but that would break
   `consumer-metadata-bounded` and AGENTS.md §1 (see Revision 4). The fields:
   - `kill_switch`: a boolean (section 8a).
   - `repositories`: an object keyed by `owner/name`, each entry carrying:
     - `mode`: `off`, `shadow` or `on`;
     - `docs_allowlist`: globs;
     - `code_docs`: globs forced to `code`;
     - `test_roots`: globs.
   - Any unknown key, mode or glob fails closed to `code` for every repository.
   - A repository not listed is `off`: every run is `code` and nothing changes.
   - As shipped, `repositories` is `{}`. A consumer's CTO asks Core to add its
     entry. The consumer's code-docs list (spec section 6) is written into that
     entry by Core.
2. **Shadow, then on, per consumer, item (b).** With `mode: shadow`, the class
   is computed and recorded in every job summary (class, reason, decisive
   path, path count, path digest), but everything runs in full.
   - **Exit criterion.** A consumer leaves shadow only after **at least 48
     hours AND at least 10 docs-class pull requests** classified with **zero**
     lean-versus-full mismatches.
   - **Lifted.** The Founder lifted the 48 hours on 2026-12-20 and the 10 pull
     requests on 2026-12-25. Zero mismatches and zero unknowns still bind.
   - **A mismatch** is a docs-classed run whose full run failed, or whose full
     run produced a finding a lean run would not have.
   - **One mismatch stops trust for that consumer.** The canary reports it with
     the diff (the path list and its digest). The mismatch is the evidence; it
     is never ignored.
   - **Building the comparison** is a later lane. It extends
     `tools/promotion_canary.py`'s differential model (AGENTS.md §40-41), which
     is outside this lane's paths. This build records what that comparison
     reads.
3. **Then `mode: on`.** A per-consumer decision, recorded with the canary's run
   count and mismatch count.
4. **Activation needs no pin advance.** Each job fetches `tools/pr_class.py`
   and `.l9/pr-classes.json` at `github.workflow_sha`, which is Core `main`
   under the org ruleset. A merged change to `.l9/pr-classes.json` therefore
   reaches every consumer on its next run. The class steps themselves land in
   `org-ci.yml` with this pull request. They reach consumers through the org
   ruleset's `refs/heads/main` reference, after the promotion canary has judged
   them on this pull request.

### 8a. Kill switch, item (c)

**One change turns every consumer back to full: `"kill_switch": true` in
Core's `.l9/pr-classes.json`.**

- `tools/pr_class.py` reads it first and returns `mode=off` and `class=code`
  for every repository, with the reason "kill switch: Core forces every
  repository to full".
- It takes effect on every consumer's next run after the change merges, with
  no pin advance (section 8.4).
- `KillSwitchTests.test_the_kill_switch_turns_every_repository_to_full` proves
  it.
- Removing a repository's entry, or setting its `mode` to `off`, does the same
  for one consumer.

## 9. Residual risk

- **Misclassification lets a real change skip verification.**
  - Bounded by: an allowlist, not an extension; a deny list that wins; mode checks; full-range reclassification; the shadow canary.
  - Not removed: an undeclared file a test or generator reads. The consumer owns that list, and the canary is the backstop.
- **Post-merge drift is still caught by the next run on a code class.** A push to the default branch is not classed lean (the spec classes only pull_request and merge_group). The nightly central Semgrep also runs (`central-semgrep.yml`).
- **CodeQL N/A on docs** means no CodeQL result for that PR. Docs carry no analysable source, and the deny list keeps workflow files out of `docs`.
- **The whole-workflow rule's semantics are partly observed, not documented.** A failed job blocks (CEG #626). How a skipped org-ci job counts is UNKNOWN (section 3), which is why skipping is forbidden. The short-step design (section 3, option (c)) is the safe one: it reports Success under any reading.
- **Item 12 stays UNKNOWN (revision 4, item (d)).** Whether a job that a ruleset-required workflow skips by `if:` fails the `workflows` rule is still unobserved. The throwaway-repository experiment that would settle it is **not run**. CI-CLASS does not depend on the answer: no job is skipped by `if:`, and every gate is on a step (`WorkflowTests.test_no_job_is_skipped_by_its_class`).
- **The CodeQL short step trusts the extractor file lists in section 3a.** A file an extractor reads that is outside those lists would go unanalysed on a pull request that changes nothing else. The nightly sink's whole-tree CodeQL run is the backstop.
- **Off pays nothing (CTO REMEDIATE on #410).** The class step decides `off` before any network step. The event must be `pull_request` or `merge_group`, and the repository must be in the step's own `PR_CLASS_REPOSITORIES`. That list is the space-separated set of `.l9/pr-classes.json` entries whose mode is not `off`, and `test_the_opted_in_list_is_the_configurations_non_off_repositories` holds the two equal. Anything else is class `code` with `mode=off`, with no fetch, no warning and no new dependency. As shipped the list is empty, so no consumer runs a new network step. A consumer is opted in by two edits in one Core pull request: its entry in `.l9/pr-classes.json`, and its name in the list.
- **The Core fetch is bounded** (opted-in repositories only). A stalled transfer aborts below 1 kB/s for 20 s (`http.lowSpeedLimit` / `http.lowSpeedTime`). The fetch, each blob read and the classifier each run under `timeout ${PR_CLASS_TIMEOUT}` (60 s). A timeout falls back to the full body with the reason printed ("Core fetch timed out after 60 s"), as any other fetch error does. It is never a job timeout. The cost of the fetch is NOT RUN (unmeasured): a depth-1, blob-less fetch of two files.
- **Every org-ci job is on the merge path.** A lean body that could fail would block docs PRs. The classifier therefore fails closed upward to the full body, never to a failure (section 3).
- **Strict repositories keep the catch-up cost until they turn strict off or adopt a queue.** That decision belongs to Cursor-Governance and l9-ci-sdk, not Core.

## Write paths (built, revision 4)

Lane paths:

- `tools/pr_class.py` (new).
- `.l9/pr-classes.json` (new): Core's switch (section 8).
- `.github/workflows/org-ci.yml`: one class step per job, the CodeQL short
  step, and the lean `analyze` branch with its `Enforce repository
  verification` acceptance.
- `tests/workflows/test_pr_class.py` (new).
- AGENTS.md §59 (append-only).
- This spec.

Paths existing tests force:

- `.github/workflows/promotion-canary.yml` and `.github/workflows/nightly-sink.yml`: both are rendered from `org-ci.yml`, and their tests fail on a stale render.
- `tools/nightly_sink.py`: drops the CodeQL class gate from the nightly leg.
- `docs/blocking-check-classification.md`: one row for the new `analyze` step.
- `Repo.mk` and `tests/repo_execution/test_core_self_hosting.py`: the PR census lists the new test module (`test_self_ci_gating`).
- `tests/tools/test_advance_core_action_pins.py`: the SDK-pin mirror's line anchor in the re-rendered canary, 2794 → 3268, with the same line content.

Consumer metadata is not touched. A consumer's opt-in is a Core change to
`.l9/pr-classes.json`.

## Non-goals

- No change to which checks the org ruleset requires; that is an operator decision.
- No change to the expense judge's verdict logic.
- No `paths:` or `paths-ignore` filters.
- No label that lowers a class.
- No change to a consumer's `.l9/ci.json` contract.

## Shadow opt-in 1 (2026-12-02)

Lane CI-CLASS-SHADOW-OPTIN. Quantum-L9/l9-ci-core and Quantum-L9/Cursor-Governance
are opted in to CI-CLASS in **shadow** mode only.

### What changes

The opt-in is the two edits section 9 names, made in one PR:

1. **`.l9/pr-classes.json`** gains both repositories with `mode: shadow`. The
   kill switch stays `false`. Each entry's lists were derived from the
   repository itself on 2026-12-02. A docs-allowlisted file whose path any
   tracked test, tool or script names is declared `code_docs`.
   - **l9-ci-core**:
     - `docs_allowlist`: `docs/**` and root `*.md`;
     - `code_docs`: the 27 docs files Core's own tests and tools read, e.g.
       `AGENTS.md`, `SECURITY.md`, `docs/blocking-check-classification.md`,
       plus `docs/adr/**`, `docs/campaigns/**` and `docs/release/**`;
     - `test_roots`: `tests/**`.
   - **Cursor-Governance**:
     - `docs_allowlist`: `docs/**` only. Every root `*.md` is read by code, so
       root `*.md` files stay code.
     - `code_docs`:
       - the 11 top-level `docs/` files its code reads;
       - the 8 `docs/` subtrees its code names (`account-fields`, `campaigns`,
         `decisions`, `end-session-briefs`, `evidence`, `governance`,
         `handoffs`, `plans`);
       - the two trees section 6 names, `environment/program-execution/**` and
         `generated/governance/**`.
     - `test_roots`: `tests/**`.
2. **`PR_CLASS_REPOSITORIES`** lists both repositories in each of org-ci.yml's
   nine class steps. The promotion canary and the nightly sink are re-rendered.
   The canary's base leg now renders from current `main`, which carries #410's
   class steps.

In shadow the lists only decide what is logged. They never decide what runs. A
list that is too narrow is exactly what the shadow comparison exists to catch.

### Shadow runs every step in full (proof)

- `tools/pr_class.py` sets `lean=false` and `codeql=full` whenever the mode is
  not `on` (`classify`).
- Every lean or short gate in org-ci.yml reads only
  `steps.pr_class.outputs.lean` or `.codeql`
  (`WorkflowTests.test_no_job_is_skipped_by_its_class`, and the new
  `test_every_lean_gate_reads_lean_or_codeql_which_shadow_keeps_full`).
- `ShadowRunsEveryStepInFullTests.test_every_job_runs_full_and_logs_what_on_would_do`
  runs the real class step for **each of the nine jobs** on a docs change in
  shadow. Each job gets `class=docs`, `mode=shadow`, `lean=false` and
  `codeql=full`, and logs the verdict that `on` would have reached.
- `KillSwitchTests.test_the_shipped_shadow_entries_class_but_never_act` checks
  the shipped entries:
  - a docs path is `docs` and would be lean, but runs in full;
  - a declared code-docs path is `code`.

### Where the shadow record is

This lane adds one record, the would-be verdict. Before it, shadow logged the
class but not what `on` would have done. Per job and per run:

- **Job log**: `CI-CLASS <job>: class=docs ... mode=shadow lean=false codeql=full`,
  then `CI-CLASS <job>: shadow: would be lean=true codeql=short; ran full`.
- **Job summary**: ``- <job>: class=`docs` (all paths allowlisted); pr_classes
  `shadow`; full (shadow: would be not applicable); N path(s), sha256 `…` ``.
  - "would be not applicable" appears only for the two jobs a class acts on:
    `analyze` (lean) and `codeql` (short).
  - The other seven jobs say "would be full", because they run in full in
    every mode.
  - `ACTING_JOBS` is checked against the workflow's gated steps. The Codex
    review of #412 found this; the same correction applies to the `on`
    summary.
- **The `analyze` job's outputs `pr-class` and `pr-class-reason`.**
  They are unchanged from #410.

**There is no mismatch count yet.** A mismatch (section 8.2) needs a comparison
of the would-be lean verdict with the full run's outcome and findings. Section
8.2 assigns that comparison to a later lane, which extends the promotion
canary's differential model. #410 does not build it, and this lane does not
build it either; it is raised to the CTO. Until it exists, the records above
can be read per run, but nothing counts mismatches. The exit criterion
(≥ 48 h and ≥ 10 docs PRs with zero mismatches) therefore cannot be read yet.

### Cost, blast radius, rollback

- **Cost.** Shadow adds the bounded Core fetch to every class step on these
  two repositories' pull requests:
  - a depth-1, blob-less fetch of one commit, then two blob reads;
  - measured from a cloud container on 2026-12-02, over 3 runs: fetch 441-616
    ms, plus 611-680 ms for the two blob reads, so about 1.1-1.3 s per job;
  - about 10-12 s of runner time per org-ci run across the nine jobs;
  - bounded at 60 s per operation, where a timeout falls back to full;
  - a runner measurement is NOT RUN until the first post-merge PR in either
    repository, whose class step duration states it.
- **Live on merge.** Every job fetches `.l9/pr-classes.json` at
  `github.workflow_sha`, which is Core `main` (section 8.4). The next org-ci
  run on either repository's pull requests is in shadow. No other consumer
  changes, because both the list and the configuration still say `off` for
  them.
- **Rollback.** Either set `"kill_switch": true`, which turns every repository
  full on its next run, or revert this PR.

## Shadow opt-in 2 (2026-12-02)

Lane CI-CLASS-SHADOW-OPTIN-2. Master ruling CG-CODE-DOCS = A. Both repositories
stay in **shadow**, and the kill switch stays `false`.

### What changes

1. **Cursor-Governance's `code_docs`** in `.l9/pr-classes.json` becomes exactly
   the eight entries that a named check in its Analyze reads:
   - `docs/CLAUDE_SURFACE_PARITY.md`;
   - `docs/L9_DISPATCHER.md`;
   - `docs/MEMORY_PIPELINE_MAP.md`;
   - `docs/decisions/**`;
   - `docs/adr/**`;
   - `docs/campaigns/12-01-26/CG_Governance_Friction_Campaign_v1/LANE_MATRIX.md`;
   - `docs/plans/BUILT/**`;
   - `docs/plans/built/**`.

   Every other `docs/**` path in Cursor-Governance is `docs`.
2. **l9-ci-core's `code_docs` is unchanged.** The reason is given under
   "Why l9-ci-core's list stays" below.
3. **Every entry names its reader.** `.l9/pr-class-readers.json`
   (`l9.pr-class-readers/v1`) lists, for each `code_docs` entry of each opted-in
   repository:
   - the reader file;
   - one exact line that the reader carries while it still reads the entry;
   - the check that the reader is.

   `tools/pr_class_readers.py` reports three findings:
   - **coverage**: a `code_docs` entry without a reader, or a reader declared
     for a path that is not in `code_docs`. Each fails, so the list cannot rot
     in either direction;
   - **reader**: a reader that no longer exists, or no longer carries its line.
     It fails when a reader stops reading its entry.
4. **Replay tool.** `tools/pr_class_replay.py` produces the replay table that
   every class or opt-in PR now carries.
   - It runs the classifier's own `_class_of_diff` over each merge commit:
     base `<merge>^1`, head `<merge>`, real file modes, as `on` would see it.
   - It never reaches the network. The pull-request list is an input.

### Where each check runs (no network)

`tests/workflows/test_pr_class_readers.py` runs in Core's Analyze subset
(`REPO_TEST_MODULES`). It checks:

- that the shipped Cursor-Governance list is exactly the ruling, still in
  shadow;
- coverage in both directions, for every repository;
- Core's own readers against this checkout. A Core reader that stops reading
  its entry therefore fails Core's Analyze;
- with a fixture repository, that the verifier fails a reader that stops
  reading, a deleted reader, and a malformed manifest;
- with a fixture repository, the replay.

A consumer's readers live in the consumer's tree, and Core's Analyze does not
hold that tree. They are pinned in the manifest by exact line and by the
`verified_at` commit, and checked against a consumer checkout:

    python3 tools/pr_class_readers.py --repository Quantum-L9/Cursor-Governance \
        --root <checkout>

The command reads each reader at the manifest's `verified_at` commit. An
explicit `--revision` that differs from it is refused, so an OK always binds
to the recorded pin; `--worktree` reads the working tree and says it is not
bound. The auditor runs this command against Cursor-Governance for every class PR. At
`a242a43c` it reports `OK Quantum-L9/Cursor-Governance: 8 entries, 15 readers`.

**Limit.** A line pin cannot see one case: a reader that still carries its line
but adds the entry to an exemption list. `test_required_check_name.py`'s
`HISTORICAL` set is an example. Such a change edits the reader, which is a test
file, so that PR is class `tests` or `code` and runs in full. The reviewer
reads it there.

### Readers

**Cursor-Governance**, verified at `a242a43c9f148e1d9d3a0e63c4ea7d8c0fd20ccf`:

| Entry | Reader |
|---|---|
| `docs/CLAUDE_SURFACE_PARITY.md` | `tests/ops/autonomy/test_publish_authority.py:695-706`; `tests/ops/scripts/test_publish_verb_governance_always.py:29-46` |
| `docs/L9_DISPATCHER.md` | the same two files, plus `test_publish_verb_governance_always.py:51` |
| `docs/MEMORY_PIPELINE_MAP.md` | `tests/ops/memory/test_no_agent_lane_interposition.py:303-312` |
| `docs/decisions/**` | `ops/scripts/validate_adr_identity.py:19-32` (`SCAN_DIRS`), run by `tests/ops/scripts/test_validate_adr_identity.py:110-112`; `tests/ops/scripts/test_memory_doctrine_convergence.py:103-117` |
| `docs/adr/**` | `validate_adr_identity.py:19-32`, run by `test_validate_adr_identity.py:110-112` |
| `docs/campaigns/12-01-26/CG_Governance_Friction_Campaign_v1/LANE_MATRIX.md` | `tests/ops/autonomy/test_lane_graph.py:24-31,122` (`LIVE_MATRIX`). `test_lane_graph_r13_sequencing.py` reads only the frozen fixture `tests/ops/autonomy/fixtures/lane_matrix_cg_friction_v1.md`, so it is not declared. |
| `docs/plans/BUILT/**`, `docs/plans/built/**` | `tests/ops/scripts/test_pipeline_audit_built_shelf.py:115-123` |

**l9-ci-core**, verified at the base of this PR. The readers were found by
tracing every file that `make validate` and the 51 `REPO_TEST_MODULES` open:

| Entry | Reader |
|---|---|
| `AGENTS.md` | `tests/workflows/test_org_ci_hygiene_checks.py:264-347`; `.l9/core-repo-policy.json`, read by `make validate` (core-validate) |
| `docs/blocking-check-classification.md` | `tests/workflows/test_blocking_check_classification.py:18`; `test_required_check_name` |
| `docs/adr/**` | `tests/governance/test_ci_runtime_invariants.py:39`; `test_required_check_name` |
| `docs/release/**` | `tests/workflows/test_merge_queue_triggers.py:23`; `tests/repo_execution/test_boundary.py:145`; `test_required_check_name` |
| the other 16 entries (`AGENTS-ADDENDUM.md`, `SECURITY.md`, 13 `docs/*.md` files, `docs/campaigns/**`) | `tests/workflows/test_required_check_name.py:74-110` (`test_no_live_file_writes_the_literal`) |

### Replay table

The last 100 pull requests merged into `main` in each opted-in repository,
classed with `pr_class._class_of_diff` under the old file (`main` before this
PR) and the new file.

**Cursor-Governance** (#1142..#1365):

| Class | Old file | New file |
|---|---:|---:|
| docs | 0 | 28 |
| tests | 2 | 2 |
| ci | 1 | 1 |
| code | 97 | 69 |

The 28 PRs that change from code to docs: #1142, 1191, 1193, 1214, 1221, 1224,
1225, 1231, 1233, 1236, 1239, 1246, 1248, 1252, 1255, 1261, 1265, 1273, 1282,
1285, 1295, 1296, 1297, 1304, 1312, 1344, 1345, 1346.

**l9-ci-core** (#281..#412). The list is unchanged, so 0 PRs change class:
docs 0, tests 1, pin 1, ci 14, code 84 under both files. The three candidates
that were weighed:

| Candidate | docs | ci | code | PRs that change class |
|---|---:|---:|---:|---|
| (a) unchanged (this PR) | 0 | 14 | 84 | none |
| (b) every docs path except `docs/reports/**` | 0 | 14 | 84 | none |
| (c) only the specific readers (`AGENTS.md`, `docs/adr/**`, `docs/blocking-check-classification.md`, `docs/release/**`) | 13 | 16 | 69 | to docs: #379, 382, 383, 385, 388, 389, 391, 394, 396, 401, 402, 405, 407; code to ci: #304, 409 |

### Why l9-ci-core's list stays

`tests/workflows/test_required_check_name.py::test_no_live_file_writes_the_literal`
runs in `make test` (`REPO_TEST_MODULES`). It reads every tracked file except:

- `DEFINING`;
- `HISTORICAL`;
- `reports/` and `docs/reports/`.

It fails when a file writes the required check's name. Campaign documents
therefore avoid the literal today.

The test is a named reader that runs in full Analyze but not in the lean docs
path. Under (c), a docs PR could write the literal into, say, a campaign
document, take the lean path, and break the test on `main` unseen. That fails
the evidence standard, so (a) holds.

**Follow-up.** (c) becomes eligible (docs 0 → 13 over the same window) once
either:

- the literal scan runs in the lean docs path; or
- the test stops reading those documents.

### Exit clock, live on merge, rollback

- **Exit clock.** Cursor-Governance's exit criterion is at least 48 h and at
  least 10 docs PRs with zero mismatches (section 8.2). Its clock starts at
  this PR's merge, because the narrowed list is the one being measured. The
  mismatch count is still not built; see Shadow opt-in 1.
- **Live on merge.** Every class step reads `.l9/pr-classes.json` at
  `github.workflow_sha`, which is Core `main`. The next org-ci run on
  Cursor-Governance and l9-ci-core is classed with the new lists. It still runs
  in shadow, so nothing is skipped.
- **Rollback.** Either set `"kill_switch": true`, or revert this PR.

## CI-CLASS-BASE-FETCH (2026-12-02)

### Evidence

On 2026-12-02, Cursor-Governance org-ci classed `code` for an environment
reason, not its diff: run 46905272656 (#1372 at `bc65e94b`), job `analyze`,
`reason=base 3b01d0c91a93661ea2d2787750bb833b28cf34cb is not in this clone`.
The campaign brief also cites #1373 at `d1c434a4` for the same base; this lane's
log search over that head's org-ci runs did not find the line, so only #1372 is
cited as read. The `analyze` checkout fetches the
merge revision at depth 2, so it holds the merge commit's first parent: the base
tip when GitHub built the merge ref. When the base branch moved between the
event and that build, the payload's `pull_request.base.sha` is another commit,
absent from the clone. The other jobs (CodeQL checks out `fetch-depth: 0`) were
unaffected, so the jobs disagreed on the class.

### Change

- `tools/pr_class.py`: before classifying, a base the clone does not hold is
  fetched: `git fetch --no-tags --depth=1 origin <base>` (a fixed argv, the base
  a checked full commit id, 45 s and stall-bounded inside the class step's own
  timeout). Only a failed fetch falls closed to `code`, with reason
  `base fetch failed: <exit>` (or `timed out`). A base already present makes no
  fetch. The fetch is anonymous: the analyze checkout resets `origin` to the
  public URL, so on a private consumer it fails and the run is `code` with that
  reason, as before but now named.
- `tools/shadow_mismatch.py`: a run where any job's class reason is an
  environment fallback (`base-unavailable`, `base-fetch-failed`,
  `head-unavailable`) gets verdict `fallback`, tallied by reason in its own
  column and never counted as clean, mismatch or unknown; true mismatches
  exclude them. The snapshot schema moves to v2; a v1 snapshot is read again
  from the run logs, so runs the base fallback polluted are told apart.

### Expected effect, live on merge, rollback

- **Expected effect.** A pull request whose base moved after its event is
  classed by its diff instead of `code`; in shadow nothing is skipped either
  way, so no check changes outcome. The shadow count stops reporting those runs
  as `unknown` ("jobs disagree on the class"), and lists them as fallbacks only
  when the fetch itself fails.
- **Live on merge.** Every class step runs `tools/pr_class.py` at
  `github.workflow_sha` (Core `main`); the counter runs from Core `main`.
- **Shadow clock.** The shadow exit clock restarts at this merge.
- **Rollback.** Revert this PR, or set `"kill_switch": true` in
  `.l9/pr-classes.json` (every repository then classes `off`, full body).

# CI-CLASS — diff-derived pull-request classes for Core's org CI (SPEC)

**State: SPEC ONLY. Nothing is built until the master and the operator have seen
it.** This is the upstream form of Cursor-Governance lane E6 (the docs-only fast
path), which now defers to it.

**Operator direction (2026-12-01, verbatim):** "i think what CI scans and checks
run on what PR's can be further optimized especially once tags become fully
implemented - docs pr's should get minimal if any scans and never hold up
another code pr's merge - not all pr's are created equal so they should NOT be
treated equal - this would be an upstream CI change".

**Read at:** l9-ci-core `main` `1640a609`. Here OC is
`.github/workflows/org-ci.yml` and PEG is `tools/pr_expense_guard.py`. Live
GitHub state (rulesets, run timings) was read through the REST API on
2026-12-01 between 21:30Z and 21:45Z. UNKNOWN marks what could not be read.

## 0. What is true today (the baseline this spec changes)

- **Org CI has 9 jobs, all in parallel with no `needs:` edges.**
  - gitleaks: OC:161.
  - pip-audit: OC:506.
  - npm-audit: OC:760.
  - no-bytecode: OC:831.
  - sha-pins: OC:962.
  - CodeQL: OC:1129.
  - actionlint: OC:1355.
  - Biome: OC:1553.
  - `analyze`, the required check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`): OC:1748.
  - Every job shares one `if:` that is false only for a non-default-branch push (OC:162-165, 507-510, 761-764, 832-835, 963-966, 1130-1133, 1356-1359, 1555-1558; `analyze` adds `!cancelled()` at 1755-1759).
  - No job has a path or label condition.
- **Only one check is required today, by the org ruleset `l9-canonical-ci-required` (21895545): the `analyze` job's check, named by `.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`.**
  - The contract is `.l9/org-runtime-contract.yaml:27-39`; `tests/workflows/test_required_check_name.py` pins its name.
  - The org ruleset's `strict_required_status_checks_policy` is `false`. That was read live from `rules/branches/main` on all 9 org repositories.
  - Docs mark the other eight checks as "pending operator action" (`docs/security-checks.md:65-78`, `docs/hygiene-checks.md:39-43`, `docs/codeql-check.md:106-109`, `docs/actionlint-check.md:78-82`, `docs/biome-check.md:64-73`).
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
  - `docs-only` appears only in `DECISIONS.md:22`.
  - `paths-ignore` is asserted absent (`tests/workflows/test_promotion_canary.py:322`).
  - Nothing reads PR labels.
- **PEG's changed-file list is evidence only.**
  - The docstring says so: "It never exempts a workflow-only change" (PEG:8-9, 210-211). `_collect` takes no changed files (PEG:267-283).
  - `NOT_APPLICABLE` is returned only for an event outside `JUDGED_EVENTS` (PEG:46-48, 215-216).
  - A docs-only diff in a repo without a bounded selection is still `ZERO_TESTS`, which blocks (`tests/workflows/test_pr_expense_guard.py:242-243`).
- **A job skipped by `if:` reports Success.** OC:54-61 uses that fact to never skip `edited` events. So this spec never relies on skipping a required job.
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
| **docs** | …match the docs allowlist and none matches a deny rule (section 2) | **run** | report N/A | report N/A | run (cheap) | report N/A | **report N/A** | report N/A | run (it already only judges changed files) | **lean**: runtime, class, judge, governance, waivers, summary; **no** setup/validate/check/test-fast |
| **tests** | …are under the consumer's declared test roots | run | as today | as today | run | as today | run | as today | run | full (setup, validate, check, test-fast) |
| **ci** | …include any workflow or action file, or any `.l9/**` / Makefile / `Repo.mk` | run | as today | as today | run | run | run (`actions` and code languages) | run (every workflow) | run | full |
| **pin** | …are dependency manifests, lockfiles or SHA-pinned references only (ties to PIN-4) | run | **run (forced)** | run if enabled | run | run | run | as today | run | full |
| **code** | anything else, including any mixed diff | run | as today | as today | run | as today | run | as today | run | full |

The only class that skips anything is **docs**. The other four classes run what
runs today. The spec names them for two reasons:

- the class is recorded as evidence;
- a later lane can narrow tests or pin on measured data, not by this spec.

`tests` is deliberately not lean. A test change can break the gate it is part
of, and `test-fast` is what proves it.

### Seconds saved per docs PR, per consumer (from the table above)

| Consumer | Required check `analyze` (wall, on the merge path) | Runner time also saved: CodeQL plus verification |
|---|---|---|
| Cursor-Governance | 319 → ~15 (−304 s) | ~735 s |
| Cognitive.Engine.Graphs | 184 → ~16 (−168 s) | ~329 s |
| Enrichment.Inference.Engine | 134 → ~11 (−123 s) | ~308 s |
| Constellation.Gate | 43 → ~10 (−33 s) | ~182 s |
| Gate_SDK | 33 → ~6 (−27 s) | ~109 s |
| l9-ci-sdk | 36 → ~9 (−27 s) | ~128 s |
| l9-graphiti-memory | 304 → ~12 (−292 s) | ~695 s |
| l9-ci-core (self) | 58 → ~9 (−49 s) | ~183 s |

These are projections from measured medians. The lean figure is the measured
analyze residual, not a lean run. Every figure is NOT RUN until the canary in
section 8 measures it.

For **tests**, **ci**, **pin** and **code** the saving is 0 by design.

On two consumers (Cursor-Governance, l9-ci-sdk) Core is not the slowest
required check. A Core-only change does not shorten their docs PRs (section 6).

## 2. How Core computes the class

1. **From the diff only.** One new step early in `analyze` computes the class:
   - command: `git diff --raw --no-renames -z <base> <github.sha>`;
   - base: `pull_request.base.sha` for a pull request, `merge_group.base_sha` for a merge group (as Biome and gitleaks already do; OC:192-195, 1625-1632).
   - The class is computed once per run over the whole base..head diff. It is never cached and never incremental.
   - Each job then recomputes the class from the same base and revision, because jobs have no `needs:`. A shared tool, `tools/pr_class.py`, guarantees they agree. No job reads another job's output.
2. **Fail closed.**
   - Unreadable base, unknown event, or empty diff: `code`.
   - A mixed diff takes the strictest class it touches. The order is code > ci > pin > tests > docs.
3. **Allowlist, never an extension.** A path is docs only if it matches the consumer's docs allowlist (section 8) and the Core deny list does not match it. `*.md` alone means nothing.
4. **The Core deny list always wins.** A matching path forces at least `ci`, and otherwise `code`:
   - `.github/**`, `**/action.yml`, `**/action.yaml`;
   - `.l9/**`, `Makefile`, `Repo.mk`, `*.mk`;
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
   - The job summary prints the class, the reason, the first denying path (or "all paths allowlisted"), the path count, and a sha256 of the sorted path list.
   - Every other job prints its own class line.

## 3. Required checks still report

A check whose workflow does not run stays pending and blocks a merge. A job
skipped by `if:` reports Success (OC:54-61), and that is not evidence.

So no job is skipped by `if:`. On a docs-class run each job keeps its name and
runs a short body that ends with a recorded `not applicable` or a real pass.
The lean `analyze` job, under the required check's name, still proves all of the following:

- **Event and revision identity:** the runtime step (OC:1779-1857) and the checkout of `github.sha` (OC:1908-1930).
- **The class, computed from the diff with its reason** (section 2).
- **The expense judge still passes on the tree** (OC:1946-1980).
  - It is static and cheap.
  - A docs PR must not turn a red judge green, so a pre-existing judge failure still blocks.
  - This is today's behaviour (`test_pr_expense_guard.py:242-243`).
- **Consumer metadata, central governance and waiver pointers resolve** (OC:2013-2043).
- **The summary carries the class evidence** (OC:2153-2172).

It does not prove that the consumer's tests pass. A docs diff cannot change
them, given the deny list in section 2.

## 4. What a docs PR must still get (non-negotiable)

1. **A secret scan.** A secret pasted into a document is still a pushed secret.
   - gitleaks keeps running in full for every class (6-11 s measured).
   - Recommendation: the operator adds `gitleaks` to the org ruleset's required checks. Until then a docs PR's secret scan reports but does not block (`docs/security-checks.md:77`).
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
| **Serial windows** (a docs PR occupying a CI slot or the queue head). | Strict repos and any future queue. | A lean docs run of about 10-20 s required wall instead of 33-319 s (section 1). Jumping or batching docs entries within a queue relies on GitHub's queue controls, which Core does not own; whether a non-admin can jump an entry is UNKNOWN. Batching is the default ALLGREEN behaviour and needs nothing. |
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
| Core `analyze` (the org required check) | 225 s | Core's docs class (−304 s median on recent runs). |

- **Code-class trees** to declare in Cursor-Governance:
  - `environment/program-execution/**`, which is digested by `MANIFEST.yaml`;
  - `generated/governance/**`.
- **The no-paths-filter comment in `l9-lint-test.yml:14`** has to be rewritten to the class mechanism. A `paths` filter is not a substitute, because a skipped required workflow stays pending.
- **CodeQL ran 439 s on #1312.** It is not a required check, so it did not block the merge, but it spent runner time.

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
| An unreadable base, or a shallow history without the base. | `code` (fail closed). | `test_unreadable_base_is_code` |
| A change to the classifier's own allowlist or code-docs config in the same PR. | `.l9/**` and the classifier sources are on the deny list, so `ci`/`code`. | `test_classifier_config_change_is_not_docs` |
| A submodule pointer. | Mode `160000`, so `code`. | `test_submodule_is_code` |

## 8. Rollout

1. **Off by default.** A consumer opts in through its `.l9/ci.json`. The field names are proposed, not built:
   - `pr_classes.enabled` (default `false`);
   - `pr_classes.docs_allowlist`: globs;
   - `pr_classes.code_docs`: globs forced to `code`.
   - With `enabled: false` every run is `code` and nothing changes.
2. **A shadow canary for one week per consumer.** With `enabled: shadow`, the class is computed and recorded but everything runs in full.
   - A canary compares, per run, the class verdict ("docs: lean would pass") with the full run's verdict.
   - Any docs-classed run whose full run failed, or whose full run produced a finding a lean run would not have, stops trusting the class for that consumer.
   - The mismatch is the evidence; it is never ignored.
   - This extends `tools/promotion_canary.py`'s differential model (AGENTS.md §40-41).
3. **Then `enabled: true`.** A per-consumer decision, recorded with the canary's run count and mismatch count.
4. **Pin.** The build lands in Core and reaches consumers through the §16 pin advance (`tools/advance_core_action_pins.py`), like every Core action change.

## 9. Residual risk

- **Misclassification lets a real change skip verification.**
  - Bounded by: an allowlist, not an extension; a deny list that wins; mode checks; full-range reclassification; the shadow canary.
  - Not removed: an undeclared file a test or generator reads. The consumer owns that list, and the canary is the backstop.
- **Post-merge drift is still caught by the next run on a code class.** A push to the default branch is not classed lean (the spec classes only pull_request and merge_group). The nightly central Semgrep also runs (`central-semgrep.yml`).
- **CodeQL N/A on docs** means no CodeQL result for that PR. Docs carry no analysable source, and the deny list keeps workflow files out of `docs`.
- **gitleaks is not required today.** A secret in a docs PR blocks only once the operator makes it required (section 4).
- **Strict repositories keep the catch-up cost until they turn strict off or adopt a queue.** That decision belongs to Cursor-Governance and l9-ci-sdk, not Core.

## Exclusive write paths (when built; not part of this spec PR)

- `tools/pr_class.py` (new).
- `.github/workflows/org-ci.yml`: one class step per job, and a lean `analyze` branch.
- `tests/workflows/test_pr_class.py` (new).
- A docs section in AGENTS.md (append-only).

Consumer `.l9` metadata changes belong to each consumer's CTO.

## Non-goals

- No change to which checks the org ruleset requires; that is an operator decision.
- No change to the expense judge's verdict logic.
- No `paths:` or `paths-ignore` filters.
- No label that lowers a class.
- No build in this PR.

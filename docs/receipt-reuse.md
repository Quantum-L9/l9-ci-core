# Receipt reuse (RECEIPT-REUSE)

Compute once, publish immutable evidence, let a bounded consumer reuse it.
Authority: AGENTS.md §76. Code: `tools/receipt_reuse.py`; wiring:
`.github/workflows/org-ci.yml` (`analyze` job). Tests:
`tests/tools/test_receipt_reuse.py`, `tests/workflows/test_org_ci_receipt_reuse.py`.

## What it removes

The required check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check`,
org-ci.yml's `analyze` job) verified the same thing twice in one common case:

- **Re-runs on an unchanged tree.** org-ci runs on `pull_request` `edited`
  and on re-requests; a body edit re-ran the full verification of a tree that
  had just passed.

- **A merge group on an unmoved base (2026-12-26).** The merge queue verified
  the tree its pull request had just passed. See "Merge group" below.

When an earlier run of the same pull request already passed the exact same
verification, the job now skips repository verification and the steps that
only serve it (Core's locked Python, the venv, the apt cache), records the
source run, and the enforce step accepts the skip.

## The key

`(repository, pull request, tested tree, core_sha, matrix id, runner image)`.

| Element | Read by this run from |
|---|---|
| repository, pull request | the event payload: `pull_request.number` (head in this repository, never a fork). A merge group: the one pull request its queue ref names |
| tested tree | `git rev-parse HEAD^{tree}` here; the source's tree from GitHub's git database (`git/commits/<tested_revision>`), never from the source's word |
| core_sha | `github.workflow_sha` (Core's tools, workflow and pinned actions are all fixed by it) |
| matrix id | the runtime step |
| runner image | `ImageOS`/`ImageVersion` |

A source run must be this same required workflow (`workflow_id` read from this
run), event `pull_request`, conclusion `success`, for this pull request, from
this repository. Its artifact `l9-core-analyze-receipt-<run>-<attempt>-<matrix>`
must hold a receipt that `analyze_receipt.validate` accepts with verdict
`pass` (or `incomplete` only for the test phase left to the nightly, see "Merge
group") and repository verification `pass`, whose raw report files match their
recorded sha256, and the reuse key `l9-core-reuse-key.json`
(`l9.core-reuse-key/v1`) agreeing on every element. A run that reused evidence
records `reused_from` and is never a source: evidence is not laundered through
a chain. At most five source runs are examined, newest first.

## Fail-safe

Anything unreadable, missing, malformed, expired or different is **no reuse**,
with the reason in the step log and `$RUNNER_TEMP/l9-receipt-reuse.json`
(`l9.core-receipt-reuse/v1`). The job then verifies exactly as before. The
reuse step never fails the job. Reuse never turns a failure into a pass and
grants no authority.

The enforce step accepts a skipped verification only when the reuse step
reported `reused=true` **and** named a source run; any other skip fails as
before. The job summary carries the source run and its receipt sha256.

## Trust

The source receipt was produced in a job that ran the same pull request's code
this job would run, so it can claim nothing this job could not claim itself;
fork pull requests are never bound. The token (`actions: read`, `contents:
read`) is held by the reuse step alone, before any consumer code runs. The
check re-derives the tree independently rather than trusting the recorded
verdict alone, as `Quantum-L9/.github` `receipt_catalog.yaml`
(`verification_must_not_depend_only_on_the_recorded_verdict`) requires.

## What it does not do

- It never reuses across a changed tree.
- It never narrows a merge group: a merge group reuses the whole of its pull
  request's run (§ Merge group) or verifies in full.
- It never applies to `push`, `schedule`, dispatch, or the promotion canary's
  legs (their condition names an event that never happens).
- The receipt of a reusing job is honest: verification `skipped`, so its
  verdict is not `pass`, and it is never a source.

## R2: test only what changed since the proven tree (2026-12-17)

When no earlier run proves this exact tree, the reuse step still records the
newest earlier run of the pull request that passes every check except the
tree: same repository, pull request, Core, matrix leg and runner image, a
valid passing receipt, never itself a reuse, and a tree GitHub's git database
confirms for its tested revision. That run is the decision's `delta`
(`source_run_id`, `source_receipt_sha256`, `prev_revision`, `prev_tree`) and
the step outputs `delta-revision`. `reused` stays false: the job verifies.

The step then fetches `prev_revision` into the workspace at depth 1, with the
step's token in a masked header, never a URL. A failed fetch is a notice.

`run-repository-verification` reads the decision once, before its first phase.
The phases run the repository's own make recipes, which can write
`RUNNER_TEMP` and create local commits; a decision written or replaced after
that read is never used.

`run-repository-verification`, in a repository whose scope mode is `on`,
computes two sound selections and runs the smaller:

| Selection | Diff | Sound because |
|---|---|---|
| `current_base` (today) | scope base to HEAD (`docs/pr-test-scope.md`) | scope law |
| `delta_scope` | `prev_revision..HEAD`, two trees (`pr_test_scope.py --tree-diff`) | a verified passing receipt proves `prev_tree` |

`none` wins, then `scoped` beats `full`, then fewer selected files; a tie
keeps today's. This applies to a `pull_request` only: a merge group has no
reuse decision and no delta, and runs the whole suite. The scope record (`test-scope.json`) carries `rule`,
`delta_source_run_id`, `delta_action`, `delta_selected_files` and
`delta_reason`.

Fallbacks, each keeping today's selection: no decision file, an unreadable or
foreign decision, no delta, a delta naming no full source, a revision not in
the workspace or without the proven tree, a delta scope error. `shadow`
reports the delta and changes nothing. `off`, the kill switch, an unreadable
policy, a merge group and every event that is never scoped do not open the
decision file at all (`read_reuse_delta`, F-682-13).

Trust stays one link: a job that ran the delta selection writes
`l9-receipt-reuse-delta-used.json` to `RUNNER_TEMP`, so its reuse key records
`reused_from` with `rule: delta_scope` and it is never a source. A job that
was offered a delta and did not use it stays a source. The marker is first
written before the final phase, whose recipes can delete or rewrite a file in
`RUNNER_TEMP`, so `run_v2` writes it again from memory after every phase has
ended: present with its source when the delta selection ran, removed
otherwise (`_seal_delta_used`, F-682-14). The key step reads it after that.

Activation: the `receipt_reuse.py` and `org-ci.yml` halves run at
`workflow_sha` and are live on merge, where they only add the `delta` block
and the fetch. The selection itself is in `run-repository-verification`, so it
acts only after Core's action pins advance (AGENTS.md §16, §34). Rollback is
reverting that pin advance.

## Merge group: the pull request's run on the same tree and base (2026-12-26)

Founder decision, 2026-12-26, verbatim: "run ONE time - use receipt to not run
again after enqued". It supersedes the 2026-12-19 rule that a merge group never
reuses. That rule existed because a pull request could have tested less than its
merge group. Since TEST-NIGHTLY (2026-12-21) a merge group runs `setup validate
check` and no test phase, so its pull request's unscoped run did all of it.

A merge group reuses when every condition of the key holds, and also:

- its queue ref `refs/heads/gh-readonly-queue/<base>/pr-<n>-<sha>` names one pull
  request, and agrees with the payload's `base_ref` and `base_sha`;
- the source did not narrow its test phase (`scoped`, `none`, or the bounded
  catalog of an unclear change);
- the source verified the tree from the same base revision. A consumer's
  `validate` may choose its work from the change against that base, so an equal
  tree alone does not prove equal work.

Another pull request ahead in the queue, or a base that moved, gives another tree
or base: the group then verifies in full. It is offered no R2 delta.

**The test phase left to the nightly.** Such a receipt reads `incomplete`, which
also stopped every pull-request re-run from reusing (R1) since 2026-12-21. For a
pull request and a merge group, `incomplete` is accepted when `selected_suite`
is `nightly`, the three obligations about those tests (`expected_derived`,
`collection_complete`, `tests_passed`) are `unknown` and every other obligation is
`satisfied`, from the same base. A failed test phase is never accepted, and such
a run is never an R2 delta base: it proved no test. Core's
push and the nightly keep the strict bar.

**A `validate` stopped at its ceiling (2026-12-29).** On a judged event `validate` runs for at
most 120 s (`docs/test-phase-nightly.md`). A receipt that lists any phase but the deferred test
phase as unfinished is not accepted: the rule above admits that one gap. Such a run is
verified again, on a pull-request re-run and in the merge queue alike.

## Push: Core's own default-branch push (2026-12-17)

**2026-12-22: no push reuses today.** GitHub lists no pull request on a merged
pull request's run, and since TEST-NIGHTLY that run's receipt reads
`incomplete`. Each refuses the reuse (AGENTS.md §78, note of 2026-12-22). The
rules below are what the tool checks.

Only Core verifies its pushes: `org-ci-default-branch-push.yml` calls
`org-ci.yml` with `event: push` on every push to main. A consumer's ruleset
runs `org-ci.yml` on `pull_request` and `merge_group` only
(`.l9/org-runtime-contract.yaml`), so a consumer has no post-merge run to
skip.

Under strict up-to-date (org ruleset), the pushed commit's tree is the tree the
merged pull request's last `pull_request` run tested; #672 is an example
(tree `3575576c`, both runs). The push run reuses that run when:

- the push is to the default branch, from the push caller
  (`REUSE_INPUT_EVENT=push`), and `GITHUB_SHA` is the pushed revision;
- GitHub's `commits/{sha}/pulls` names exactly one merged pull request of this
  repository whose merge commit is that revision, from a head in this
  repository;
- a successful `pull_request` run at that pull request's head, of
  `.github/workflows/org-ci.yml`, passes every R1 check;
- Core: the push run's `workflow_sha` is the pushed commit and the source's is
  its merge ref, so the two can never be equal. GitHub's git database must give
  both the same tree instead.

`push` and `merge_group` both run the `merge` profile, and R1 already accepts a
`pr_fast` receipt for a `merge_group`; the push relies on the same equivalence.
A push run is never a source: sources are `pull_request` runs only. Promotion
canary legs never reuse.

## Push reuse shadow: self-ci.yml and self-analysis.yml (2026-12-29)

**It records. It skips nothing.** No job, step or test is skipped, shortened or
judged by it, and no check, ruleset, merge gate or tool reads its record.

A push to Core `main` runs `self-ci.yml` and `self-analysis.yml` again on a
commit whose tree is usually the tree of its merged pull request's head. This
shadow measures how often that holds and whether reuse would have been right.

`.github/workflows/push-reuse-shadow.yml` starts when a push run of either
workflow on the default branch has completed, and runs
`tools/push_reuse_shadow.py record` from the default branch with `contents:
read` and `actions: read`. It is a workflow of its own, so it cannot fail,
delay or cancel a job of the push it describes, and it is not a required
check. Each run uploads one `l9-push-reuse-shadow.json`
(`l9.push-reuse-shadow/v1`) as the artifact
`l9-push-reuse-shadow-<run id>-<attempt>`, kept 14 days, and writes one line to
the step summary. A push yields up to two records, one per completed workflow;
the later one has both of the push's results.

`would_reuse` is true only when all of this is read and holds:

- GitHub's `commits/{sha}/pulls` names exactly one merged pull request whose
  merge commit is the pushed revision, into the default branch, from a head in
  this repository (the rule of § Push above);
- GitHub's git database gives the pushed revision and the pull request's head
  the same tree;
- for each of the two workflows, the newest `pull_request` run on that head is
  `completed` with `success`, created in the last seven days.

Anything else is `would_reuse: false` with every reason in `reasons`: no pull
request or several, a fork, another tree, a missing, failed, cancelled, skipped
or unfinished run, a run list that does not fit one page, a GitHub read that
fails, or any unexpected error. The command always exits 0.

The record also holds `actual`, the push's own newest run of each workflow,
and `agrees`: `true` when a push that would have been reused passed both,
`false` (`MISMATCH` in the summary) when one failed, `null` when no reuse was
proposed or a push run has no verdict yet. `actual` never changes
`would_reuse`.

**Not compared**, and named in every record (`not_compared`), because the runs
API does not expose them:

- the runner image of the source runs (both workflows run on `ubuntu-latest`);
- the tree of the merge ref the pull-request runs checked out. Those runs test
  `refs/pull/N/merge`, not the head. The two trees are equal only when the head
  already contained the base as it was when the run started.

**What a later decision would need.** At least a week of records covering every
push to `main` in that week, with zero `agrees: false`, and an answer for each
item of `not_compared`. Turning this into a skip is a separate, approved
change; nothing here prepares one.

Tests: `tests/tools/test_push_reuse_shadow.py`.

## Push reuse shadow: the first day, and the corrected rule (2026-12-29)

**Still a shadow. Nothing here turns reuse on.** This section supersedes the
rule, the record and the "later decision" paragraph of the section above. The
workflow, its permissions and its trigger are unchanged.

### What the first day's records showed

Eighteen `l9.push-reuse-shadow/v1` records, two per push, cover nine pushes to
`main` (#816, #823 to #830). Eight were recorded `would_reuse: true`; #828 had
another tree. Read against the job logs of the pull-request runs:

| Pushes | Pull-request run of `self-ci.yml` | Push run | Reuse would have been |
|---|---|---|---|
| #816, #823, #824, #827 | whole lanes: 125 or 126 of the unit lane, 105 of 105 | the same tests | sound |
| #825, #826, #829, #830 | scoped: 102 of 126 and 102 of 105 modules, 2,185 + 2,728 tests | whole lanes, 2,432 + 2,760 tests | unsound: 279 tests never run on that tree |

So whole-run reuse of `self-ci.yml` was sound for four pushes in nine.

### The defect

The v1 decision compared trees and run conclusions only. A pull-request run of
`self-ci.yml` passes after running the modules its change can affect
(`tools/render_test_modules.py --select`, docs/pr-test-scope.md); the push runs
the whole lane. A green scoped run does not prove the whole lane, and live
reuse already refuses exactly this (`tools/receipt_reuse.py` `check_scope`:
"the source ran a scoped test phase; it proves no push"). The shadow had no such
check and did not name scope under `not_compared`.

### How the selection reaches the shadow

`render_test_modules.py --select <lane>` writes the selection it prints as JSON
(`l9.test-selection/v1`) to the file `TEST_SELECTION_RECORD` names: lane, event,
the tree at `HEAD`, modules selected and total, `full`, the reason, the modules
left out, and how many tests the selected and all modules define (a static
count by `tools/expected_tests.py`; `null` when it cannot be read). Each test
lane's job in `self-ci.yml` uploads it as `l9-test-selection-<lane>`, kept 14
days. The shadow reads it from the pull-request run with the `actions: read` it
already holds. No second selector exists: the file is written by the tool that
selects, from the same answer.

### The corrected rule (`l9.push-reuse-shadow/v2`)

Each workflow has its own entry in `decisions`: `would_reuse` or `would_run`
with `reason_codes`.

| Workflow | `would_reuse` only when | Otherwise `would_run` with |
|---|---|---|
| `self-ci.yml` | one merged pull request is bound, the trees are equal, the newest pull-request run is `success` within seven days, and every lane's selection is read, names the pushed tree and ran N of N modules | `push_not_bound`, `tree_differs`, `source_run_not_passed`, `selection_unreadable`, `selection_other_tree`, `scoped_pull_request_run` |
| `self-analysis.yml` | never today | `profile_differs` (and any of the first three above) |

- **Scope** is judged by `receipt_reuse.check_scope` itself, asked as a push
  asks it. The shadow adds no second predicate. `self-ci.yml` has no deferred
  or time-bounded test phase: a lane that stops on time fails its job, and the
  run is then not `success`.
- **The complement.** For each lane the record keeps
  `complement: {modules, tests_defined}`: what the pull request did not run.
  The record's top-level `complement` adds the lanes up. An uncounted lane is
  `null`, never zero.
- **`profile_differs`.** `self-analysis.yml` runs profile `merge` on a push and
  `pr_fast` on a pull request. Core's own defaults give the two profiles the
  same SDK profile, strictness, mode, provider, policy, thresholds and rule
  mode (`.github/actions/resolve-governance/defaults/`). That is not a proof:
  what the SDK does with the profile name and the event is not readable from
  this repository, and a repository's governance may set the two apart.
  UNKNOWN, so it stays `would_run`.
- **`push_duties: ["sonar_coverage"]`.** On a push, `self-ci.yml`'s Sonar job
  reads the coverage reports of that same run. A reused push would still have
  to run or carry coverage.
- **The merge ref's tree** is now compared: each selection names the tree its
  job checked out. `not_compared` keeps that line only when a lane was unread.
- **`comparison`**, per workflow and for the whole push: `agrees`, `mismatch`,
  `push_run_cancelled` (the next push cancelled it; no verdict),
  `push_run_unfinished`, or `not_proposed`. `agrees` keeps its meaning.
- **`would_reuse`** at the top is true only when every workflow would reuse,
  which `profile_differs` rules out today.

The schema is `v2` because the meaning of `would_reuse` changed, as
`tools/shadow_mismatch.py` did for its snapshots. Every v1 field is still
present. A v1 record's `would_reuse` is unqualified and is never counted as a
reuse.

### Reading a week of records

```
python3 -I tools/push_reuse_shadow.py summarize --records <folder> [--json]
```

One record counts per pushed revision. It reports, per workflow, how often
reuse was proposed and how it compared (`unsound` is the number of
mismatches), why the others would run, and the complement totals per lane. The
first day, replayed through the new rule: `self-ci.yml` would reuse 4 (agrees
4, unsound 0) and would run 4 for `scoped_pull_request_run`, leaving out 27
modules and 279 tests each time (24 modules and 247 tests in the unit lane, 3
and 32 in the repository lane).

### What would justify switching whole-run reuse on for Core

An operator decision, on this evidence at least:

- a week of v2 records covering every push to `main` in that week;
- zero `unsound` for `self-ci.yml`, and no `would_reuse` whose comparison is
  still `push_run_cancelled` or `push_run_unfinished` left unexplained;
- an answer for the runner image (`not_compared`) and for `sonar_coverage`;
- for `self-analysis.yml`, a proof that `pr_fast` proves what `merge` proves.

### Recorded option, not built: run only the complement on push

After a scoped pull-request run, a push could run only the modules that run
left out, on the same tree, instead of the whole lane. The records now measure
what that would cover. Nothing implements it and nothing here prepares it.

Tests: `tests/tools/test_push_reuse_shadow.py`,
`tests/tools/test_render_test_modules.py`.

## A canary leg as a consumer's delta base: not possible today (2026-12-17)

A promotion-canary leg could seed a consumer's R2 delta only from a
`merge_group` canary run: a `pull_request` canary run executes the pull
request's own copy of the canary. Core's `main` has no merge-queue rule
(`rules/branches/main`: deletion, non_fast_forward, pull_request,
required_status_checks, workflows), and Core has no `merge_group` runs. No
trusted canary source exists. If Core adopts a merge queue, this becomes
buildable as designed in the 2026-12-17 plan (source a successful
`merge_group` canary run whose head is on main; leg record pass; steps digest
equal to this run's Core `org-ci.yml`; offered only as an R2 delta).

## Proven scope base: record only (2026-12-17)

A scoped pull request or merge group tests only the change since its scope
base. Nothing used to check that the base itself passed. `receipt_reuse.py
locate` now records that in the decision file's `base_proof`, and
`run.py` copies it into `test-scope.json`. That record is hash-bound into the
receipt (`raw_report.test_scope`), so the receipt schema is unchanged.

- **Base:** as run.py `scope_base`: a pull request's merge commit's first
  parent when HEAD merges the pull request head, else the payload base; a
  merge group's `merge_group.base_sha`. Other events record no proof.
- **Proof:** a successful `merge_group` run of this workflow at that revision,
  whose receipt for this matrix id passes (verdict pass, repository
  verification pass, raw report digests), names `tested_revision` equal to the
  base, and whose reuse key names the tree GitHub's git database records for
  it. A merge group's head is the queue's main tip under the `MERGE` method.
- **Rule:** `full` or `scoped` from the proving run's own `test-scope.json`;
  `scoped` when it used an R2 delta; `reused` when it skipped through R1, after
  one hop proves the reused run's receipt digest, pass and tree. A second hop is
  refused.
- `proven: false` always names its reason. Nothing runs differently: the field
  is evidence for a later decision on enforcing it, and each job summary says
  whether its base was proven.
- The decision-file half is live on merge (org-ci runs this tool at
  `workflow_sha`). The `test-scope.json` half rides the pinned action and
  arrives with the next §16 pin advance.

## Nightly: a leg skips on an unchanged consumer and Core (2026-12-17)

Every night `nightly-full-suite.yml` runs each consumer's whole suite, even
when neither the consumer nor Core changed since the night before. Each leg
now runs `tools/receipt_reuse.py nightly` right after checking the consumer
out, before any consumer code runs. It skips verification when a
`nightly-full-suite.yml` run (`schedule` or `workflow_dispatch`) of the last
7 days has a leg receipt that:

- names this consumer, this exact consumer revision and matrix id, and passed
  repository verification (digests checked as in R1);
- has a reuse key with the same tree, runner image and `reused_from` null;
- ran under a Core revision with the same tree as this run's `workflow_sha`
  (GitHub's git database). An equal Core tree means the same workflow file, so
  the shadow job's SDK, Assurance and Harness pins are equal too.

The skipped leg's receipt records `reused_from` with rule `nightly_same_tree`,
so it is never a source: each leg runs in full at least every 7 days, and the
chain is one link. The enforce step accepts a reused leg only when the reuse
step named a source and verification was skipped. The reuse key now records the
verified repository (`RECEIPT_REPOSITORY`), not Core's. This runs in Core's own
workflow, so no pin advance is needed.

The shadow join (advisory) sees a reused leg's receipt with no test
observation of its own; its comparison for that leg reflects the skip.

### Drift and the 7-day bound (NIGHTLY-SKIP-SAFE, 2026-12-18)

The trade-off: a skipped leg reruns nothing for up to 7 days, and the key above
does not change when external data does. That data includes advisory databases
(pip-audit/OSV, CodeQL query packs, gitleaks or GitGuardian rules), floating
references (a branch, a tag, a `latest` image) and dependency resolution that no
lockfile pins. Without mitigation, a nightly could miss a new advisory or an
upstream break for a week. Three mitigations apply (AGENTS.md §81), each fail
closed. When one cannot be proven, the leg runs in full.

| Mitigation | Rule |
|---|---|
| Security legs never skip | Only a leg whose `REUSE_LEG_CLASS` is `test` or `build` may reuse. `security`, `advisory`, `scanner`, `dependency-audit`, `codeql`, `secret-scan`, `sbom` and an empty or unknown class never skip, and neither does a matrix id naming a scanner. A consumer whose make surface (`Makefile`, `*.mk`, `pyproject.toml`, `.pre-commit-config.yaml`, `tox.ini`, `noxfile.py`, `package.json`) names a scanner tool (pip-audit, osv-scanner, gitleaks, ggshield, trivy, grype, syft, CodeQL, Semgrep, npm audit, ...) counts as a security leg, because its suite's verdict moves with that tool's database. |
| Drift joins the key | The key gains `drift.inputs`: each tool or image digest (`sha256:`) and advisory database version the workflow declares in `REUSE_DRIFT_INPUTS`, the resolved commit of each floating reference the verification action reads (today `Quantum-L9/.github@refs/heads/main`, the registry snapshot), and `dependencies: locked`, which requires a lockfile for every root manifest and fully hashed `requirements*.txt`. The source leg's key must carry an equal `drift`, so a changed scanner digest, advisory version or upstream commit means a full run. An unknown input means no skip, and a key written before this section has no `drift`, so it never matches. |
| `force_full` | The boolean `workflow_dispatch` input `force_full` (default false) disables every skip for the run. The decision and each leg's reuse key (`l9-core-reuse-key.json`, uploaded beside the receipt) record `force_full`, `leg_class` and `drift`. |

A stamped Python consumer does not skip today. Core's stamp writes
`requirements-ci.txt` with `==` pins and no hashes, and a requirements file
counts as locked only when every entry carries `--hash` and no option line
(`-r`, `-c`, `-e`, an index) reaches outside it. Every requirements file in the
tree is checked, not only the root's, and a `setup.py` or `setup.cfg` root needs
a lockfile. Such a leg records the unknown input and runs in full (F-689-1,
F-689-4).

The source run is a run GitHub records on Core's default branch, and the Core
revision in its receipt must be that run's recorded head. A `workflow_dispatch`
on another branch is never a source (F-685-2).

A reused leg's receipt: the leg is green, and the receipt's own verdict reads
`incomplete`, because no phase ran in this job, so its scope and test
obligations are unknown here. The evidence is the source run named in
`reused_from` (`l9-core-reuse-key.json`). A reader of the verdict follows that
reference; it must not read `incomplete` as a failed leg (F-685-6).

What still skips: a `test` or `build` leg whose consumer revision and tree, Core
tree, matrix leg, runner image and every resolved external input equal a full
pass of the last 7 days. The 7-day bound stays. A skipped leg is never a source,
so each leg still runs in full at least weekly. Lockfile presence is a proxy:
it shows the resolution is pinned in the tree, which is part of the key. It does
not prove the consumer's setup installs from that lockfile.

## A canary leg seeds no consumer delta (2026-12-18) — supersedes the 2026-12-17 canary section

A promotion-canary leg seeds no consumer delta, because Core has no merge
queue by Founder decision on 2026-12-18. Without a merge queue there is no
`merge_group` canary run, and a `pull_request` canary run executes the pull
request's own copy of the canary, so it is never a trusted source. Step 4 of
the 2026-12-17 plan is dropped, not deferred. The sentence above that says
this "becomes buildable" if Core adopts a merge queue no longer describes a
plan: reopening it needs a new Founder decision to queue Core's `main`.

## Qualification bounds: scope and age on every path (2026-12-19)

Founder policy (2026-12-19): reuse is the preferred behavior whenever an
equivalent qualification is provable, and a narrower qualification never
satisfies a stronger obligation. Authority: AGENTS.md §82. Two bounds now hold
on the pull-request re-run (R1), on Core's push and on the nightly. Each fails
closed, and each refusal is named in the decision's `refused` list.

### Scope

A job's obligation and what a source proved are compared before a skip:

| This job | Owes | A source that ran the whole suite | A source whose test phase was scoped |
|---|---|---|---|
| `pull_request` | the scope law's selection from its scope base | reused | reused only from the same scope base |
| `push` (Core's default branch) | the whole suite: a push is never scoped | reused | never reused |
| nightly leg | the whole suite | reused | never reused |
| `merge_group` | what its pull request ran, unscoped (2026-12-26) | reused, same scope base | refused |

What a source ran is read from its own `test-scope.json`, which its receipt
binds by sha256 (`_scope_rule`): `scoped` or `none` is a selection, anything
else is the whole suite. A `shadow` run records `shadow_action` and runs
everything, so it is a full source.

The scope base is the revision a pull request's test scope diffs from
(`scope_base_revision`, as run.py `scope_base` computes it). Every reuse key
now records it as `scope_base`; it is `null` for an event that is never scoped.
A scoped source is accepted for a pull request only when its key's `scope_base`
is a full revision equal to this job's. A key written before this section has no
`scope_base`, so a scoped source with such a key is refused once and the job
verifies; a full source is unaffected.

R2 is not narrowed. Its delta diffs two whole trees, so the base a scoped
source diffed from does not enter the selection (§ R2 above). A scoped source
on another tree is still offered as the delta base.

Core's own scope mode is `shadow` today (`.l9/pr-test-scope.json`), so its pull
request runs are full and its push still reuses. The push rule matters on the
day that mode becomes `on`: from then a push whose pull request ran a selection
verifies in full.

> **2026-12-26 correction.** Core's scope mode has been `on` since 2026-12-24
> (`AGENTS.md` §95), so the push rule above is in force. Independently of it, no
> Core push has reused: all 27 pushes read on 2026-12-26 found no successful
> earlier run (`docs/campaigns/ci-operational-consumption-01/LEDGER.md`, R-07).

### Age

A source run created more than `MAX_SOURCE_AGE_DAYS` (7) days ago, or whose
creation time is missing or unreadable, is refused before its artifact is
read. It is neither reused nor offered as an R2 delta base. The nightly already
held this bound; R1 and the push had only artifact expiry. The bound is the
organization's: `Quantum-L9/.github` `semantics/receipt_catalog.yaml`
`reuse_rule` (reuse does not lift an evidence age limit) and
`policies/ORG_INVARIANTS.yaml` `evidence_freshness.default_maximum_age: P7D`.

### What is deliberately not added

A pull-request re-run and Core's push carry no drift key (Founder decision,
2026-12-19). Their source is that pull request's own required check on the
same merge tree, which GitHub already accepted for merge. The nightly keeps its
drift key unchanged.

Tests: `tests/tools/test_receipt_reuse.py` (`ScopeTests`, `SourceAgeTests`,
`PushTests`, `NightlyTests`).

## Nightly: the executed-inputs rule, in shadow (2026-12-22) — CI-SELECTIVE-REUSE-01 P2 L-F

The nightly rule above compares Core's whole tree and the `.github` commit. Both
move almost daily, so no leg has ever reused. A second rule,
`nightly_same_inputs`, compares only what a leg reads. It is recorded and
**skips nothing**; the tree rule still decides alone.

| Coordinate | Tree rule (decides) | Executed-inputs rule (shadow) |
|---|---|---|
| Core | the whole tree | `core_inputs_digest` |
| `Quantum-L9/.github` | the commit of `main` | the consumer's lifecycle in the repository registry, or `absent`; the commit too, unless a search of the consumer's tracked files shows that its suite cannot name the repository |
| everything else (consumer revision and tree, matrix leg, runner image, dependencies, declared drift, whole-suite source, no reused source, 7 days) | compared | the same comparison, same code |

`core_inputs_digest(core, revision)` in `tools/receipt_reuse.py` is the one
definition of Core's executed inputs. It is `sha256:` over the sorted path, mode
and git object id of every file in Core's tree except the ones
`CORE_NOT_EXECUTED` names: docs, tests, reports, root Markdown, every workflow but
`nightly-full-suite.yml`, the binding, release and settings engines, Core's own
operator tools, and `Repo.mk`. A path nobody listed is an input, so a new file
forces the leg until someone excludes it. The list lives in an input itself, so
editing it changes every digest. A test follows the imports and the named files of
the four programs a leg starts and fails if one reaches an excluded path.

The source run's digest is computed from GitHub's record of the revision that run
used, never from the source's own key.

A leg the tree rule runs in full writes `shadow` in its decision, and
`core_inputs`, `drift_inputs` and `shadow_reuse` in its reuse key. When the shadow
would have skipped the leg, the key step prints one line: `agrees` when this leg's
own receipt meets the bar a source leg must meet (`check_pass` and a whole test
phase), `MISMATCH` for anything else, an `incomplete` receipt included. It is a log
line, not an annotation.

The `.github` commit leaves the shadow key only when every tracked file was searched,
ignoring case, and none can name `Quantum-L9/.github`: by its full name, by a
computed owner (`$(ORG)/.github`), or as a bare value (`".github"`). Not searched:
Markdown and reStructuredText, and the files only GitHub acts on (`CODEOWNERS`,
`dependabot.yml`, issue templates, workflows). A submodule, or a search that fails or
answers more than 8 MiB, keeps the commit. The search reads text, so a name put
together from smaller pieces, or a dependency that reads the repository, is not seen.

Anything that goes wrong while the shadow is computed is recorded in it, and the tree
rule's decision is written as it was.

No shadow is computed where a leg may never skip: a forced full run, a security
leg, or a leg whose external drift is unknown.

Tests: `tests/tools/test_receipt_reuse.py` (`NightlyInputsShadowTests`,
`NightlyShadowReceiptTests`, `NightlyShadowFailureTests`, `NightlyShadowGithubReadTests`).

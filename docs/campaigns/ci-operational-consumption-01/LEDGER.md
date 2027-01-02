# L9-CI-CORE-SDK-OPERATIONAL-CONSUMPTION-01: campaign register

Operator mission, 2026-12-26: move l9-ci-core and l9-ci-sdk from built and
qualified to consumed, operated and measured, with no new architecture.

This file is the reconciled register. Every row names an existing
implementation, its live state and the evidence. A state is one of:

- **implemented**: the code is on `main`;
- **configured**: policy or a ruleset turns it on;
- **operating**: a real run shows it deciding;
- **valuable**: a real run shows computation avoided or a failure prevented;
- **shadow**: it measures and decides nothing;
- **blocked**: it cannot act until the named owner acts.

Times are UTC. Run links: `https://github.com/Quantum-L9/<repository>/actions/runs/<id>`.
Read on 2026-12-26 at Core `2daf17c` and SDK `86c4de2` unless a row says otherwise.

**Brought up to date on 2027-01-01** at Core `2104d56c`. A row with a 2027-01-01 entry was re-read or
decided that day, and its older facts follow as history. Every other row is **not re-read since
2026-12-26**, or since the later date it carries. "Parked" means the operator has set it aside: no
question is open and nobody acts.

## Register

### Control plane (P1)

| Id | Obligation | Implementation | State | Evidence | Owner | Next action |
|---|---|---|---|---|---|---|
| R-01 | Core's check required on every repository | Organization ruleset 21895545; record `Quantum-L9/.github` `rulesets/l9-canonical-ci-required.json` | **2027-01-01: parked by the operator.** Before: **blocked**: configured empty since 2026-12-21; record merged 2026-12-24 (`.github`#441), not applied | `repos/Quantum-L9/l9-ci-core/rules/branches/main`; `AGENTS.md` §87, §97 | Operator | None while parked |
| R-02 | Core's check required on the three qualified consumers | Organization ruleset 30479387 (created 2026-12-25T05:05:57Z) | **2027-01-02: operating, not strict, and now wider than the batches: 19 repositories read live, including l9-ci-core and l9-command-center. `.github` PR records the membership. Before: **2027-01-01: operating, not strict, and wider: the operator extended the ruleset on 2026-12-29 (AGENTS.md §104), and l9-ci-core is in it.** Before: **operating**, not strict | 2027-01-02: `GET /repos/Quantum-L9/l9-ci-sdk/rulesets/30479387` (updated_at 2026-12-29T19:34:05Z, strict still false) and per-repository `rules/branches/main` reads: 30479387 reaches main of l9-ci-sdk, l9-semantic-compiler-engine, Cursor-Governance, l9-ci-core, l9-deploy, l9-ci-debt-resolver, l9-ci-debt-intelligence, Cognitive.Engine.Graphs, Enrichment.Inference.Engine, l9-assurance, l9-harness, l9-ci-debt-lsp, l9-constellation-topology, l9-conformance, l9-state, l9-meta-injector, l9-graphiti-memory, l9-repo-template, l9-command-center | Operator | Recorded in `.github` rulesets/README.md (PR pending); turn strict on (open decision) |
| R-03 | Core `main` bound and attested | `control-plane-attestation.yml`, `tools/verify_control_plane.py` | **2027-01-01: closed, operating.** Before: **blocked**: failing since the last pass, run 50706035118 (2026-12-21T01:13Z); latest 51912197590 | 2027-01-01: l9-ci-core is in 30479387, and the three newest runs read pass: 53142285740, 53142252312, 53137898049. Item #771 closed on 2026-12-30. The strict policy is not on. Before: Item #771 | Operator | None |
| R-04 | No repository red on the day the rule widens | `contract-policy.json` `required_repositories` (60); `tools/pr_expense_guard.py` | 19 of 21 readable repositories hold a contract; `l9-wip` and `odoo-enterprise` do not; 39 unreadable from an agent session | Reconciliation section of the lane file | Operator (contract or retire) | Give the two a contract with `python3 -m tools.l9_repo reconcile`, or retire them in the registry |
| R-05 | Administrator bypass matches org law | `.github` `policies/ORG_INVARIANTS.yaml` L9-ORG-013; `.github`#453 | **2027-01-01: parked by the operator.** Before: **blocked**: live carries the bypass, the record does not | `.github` `rulesets/README.md` "Bypass actors" | Owner | None while parked |

### Selective execution (P2)

Authorized scope: l9-ci-core, l9-ci-sdk, l9-semantic-compiler-engine,
Cursor-Governance, and no other repository (`AGENTS.md` §95, §96).

| Id | Obligation | Implementation | State | Evidence | Owner | Next action |
|---|---|---|---|---|---|---|
| R-10 | Core pull requests run scoped tests | `self-ci.yml`, `.l9/pr-test-scope.json` | **operating** | self-ci 51862824644 (99 + 101 of 227 modules), 51748298185 (48 + 56) | Core | none |
| R-11 | Cursor-Governance pull requests are classed and scoped | `org-ci.yml` `analyze`, `.l9/pr-classes.json` | **operating**; value limited by the ceiling (R-14) | 51899732546, 51896378739 (386 of 881 files), 51887094645 (34 of 880), 51812188635 (docs, 23 s) | Core | R-14 |
| R-12 | Compiler pull requests are classed and scoped | same | **operating**, one run | 51860558332 (bounded catalog, 975 passed, 163 s) | Core | Record the next ordinary pull request |
| R-13 | SDK pull requests are classed and scoped | same | **configured**, never exercised: no pull request into `main` since 30479387 | none | Core | Record the first ordinary SDK pull request; none is manufactured |
| R-14 | A green check means the selection ran | 120 s test ceiling in `run-repository-verification` | **2027-01-01: implemented, not operating: #878 is open, and it acts in a repository only when Core's action pin moves there.** Before: **friction, cause found**: all 29 test phases read (28 Cursor-Governance, 1 compiler) stopped at the ceiling. The median run had passed 667 tests, 4 % of its selection; eight had passed fewer than 100. Start-up is the cost: a median 58 s passed before the first progress line, about 100 s on the catalog fallback, which ran with coverage on. A controlled pair on the Cursor-Governance catalog starts in 65 to 70 s with coverage and 39 to 40 s without | 2027-01-01: 17 of the last 70 Cursor-Governance receipts (artifacts uploaded 2027-01-01 02:04Z to 12:41Z, each read) record a test phase stopped at 120 s. In #2550 and #2556 the one changed test file ran none of its tests; #2553 reused a stopped run (53133886087, 69 selected tests never run) as if it had passed. Rule in #878: the changed test files run first, a cut one is red and named, a stopped run is never reused; the 120 s stay. Replay of the last 30 merged Cursor-Governance pull requests with four workers: 0 red at 120 s, 1 red (#2533) at 50 s, which is close to the hosted speed. Before: Receipts of every completed `Organization CI (Core)` pull-request run since 2026-12-25T05:05Z; for example 52006482516 (25 passed of 20,151), 51792661541 (367 of 22,619) | Core for coverage; Founder for the ceiling | Merge #878, then #879 (the same tests for l9-repo-template), let the binding engine move the pin, then read the first stopped run in a consumer |
| R-15 | The nightly is the test authority | `nightly-full-suite.yml` | **2027-01-02: operating, last night fully green — 19 of 19 suites.** Before: **2027-01-01: operating, last night red in 1 of 19 suites.** Before: **operating**, red every scheduled night 2026-12-16 to 2026-12-26 | 2027-01-02: run 53283353904 (schedule, 10:15Z): 19 suite legs all success — Cursor-Governance green (the 2027-01-01 temp-folder failure did not recur; whether fixed in CG or intermittent was not read), `.github` green, topology still has no leg (0 jobs match). 22 jobs success, 1 skipped (`Unresolved repositories skipped`, a reporting job). Before: 2027-01-01: run 53124463136 (schedule, 10:16Z): 18 suites green, among them `.github`. Cursor-Governance (job 164507017603) failed with one test. Its log ends eight pytest calls: added up, 25,112 passed, 1 failed, 15 expected failures and 139 skipped; its few unittest calls are not counted. The failing test expects a clean working tree while another test's temporary folder is in it. l9-constellation-topology is not in this run's list and was not read. Before: 51933330090 (2026-12-26), two legs failed. `.github`: two `RecipeTests` cannot find `scripts/verify-pack.sh` since `.github`#441; `.github`#467 fixes it and waits for the owner's merge. l9-constellation-topology: `tests/test_previous_publication.py` (added by its #194) is in neither test list of `Repo.mk`; its item #196. Cursor-Governance passed, after failing 12-22, 12-23, 12-25 | Each leg's repository | Cursor-Governance: confirm whether the temp-folder test was fixed or the failure is intermittent (read CG, their repo). Topology: read its own nightly; why it has no leg is still open |
| R-16 | Post-activation class evidence | `shadow-mismatch.yml`, `tools/shadow_mismatch.py`, item #421 | **2027-01-02: honesty fix implemented (B-3).** Before: **by design, misleading report**: the counter reads only repositories in `shadow`, so after activation it scans nothing and #421 still showed the old rows as `met` — vacuously, because the Founder lifted `EXIT_DOCS`/`EXIT_HOURS` to 0 and `exit_met` needed no evidence. Now `tally` requires at least one clean docs PR, `render` states `Shadow scope: none` and marks carried rows historical, and `summary` mirrors it. | #421 body read 2027-01-02 (both rows `met` with 0 docs-classed runs, 0.0 h window); config `.l9/pr-classes.json`: 25 `off`, 4 `on`, 0 `shadow`; tests `EmptyShadowScopeTests` | Core; Founder for any full-against-lean comparison under `on` | Merge the honesty fix; the next scheduled scan then posts the honest body. Under `on` no full run exists to compare, so real post-activation evidence remains a design decision, not a filter change |
| R-17 | A pull request runs the tests of the files it changes | Each repository's own workflows, and R-14 where Core runs the tests | **2027-01-01: 13 of 33 repositories do, 13 do not, 7 are mixed** | One reading of 33 repositories on 2027-01-01: 14 judged from run logs, 19 from configuration alone. The auditor of this register did not verify the counts again. Numbers only, since this file is public | Core, each repository | #879 adds one. The others need an entry in `.l9/pr-test-scope.json` each, on the word of their owner |

### Evidence reuse (P3)

Read on 2026-12-26: no reuse mechanism skipped any computation. Since then R-20 does, seldom.

| Id | Mechanism | Implementation | State | Evidence | Owner | Next action |
|---|---|---|---|---|---|---|
| R-20 | Exact-tree pull-request reuse (R1) | `tools/receipt_reuse.py`, `docs/receipt-reuse.md` | **2027-01-02: counted again — 0 of 2 fresh receipts reused.** Before: **2027-01-01: operating, seldom.** Before: implemented, **never hits** | 2027-01-02: Cursor-Governance receipts of runs 53297889058 and 53295142089 (downloaded, read): `l9-core-reuse-key.json` has `reused_from: null` in both; `test-scope.base_proof.proven: false` with reason `no merge_group run of this workflow proves <base>`. #878's stopped-run refusal is in the path; the base-proof absence is the recorded blocker. Before: 2027-01-01: 2 of the last 70 Cursor-Governance receipts reused an earlier run, one of them a stopped run (R-14) | Founder | Merge #878 (done 2027-01-01); next reading counts again — the lever is a merge_group run proving the base, not the reuse rule |
| R-21 | Changed-tree delta (R2) | same | **2027-01-02: counted — no delta keys in either fresh receipt; reuse key records no delta revision.** Before: **2027-01-01: same rule as R-20; no hit was looked for.** Before: implemented, **never hits**, same cause | 2027-01-02: runs 53297889058, 53295142089 reuse keys carry no delta field; `test-scope.action` is `nightly` in both | Founder | Same lever as R-20 (base proof); count again at the next reading |
| R-07 | Core default-branch push reuse | `AGENTS.md` §78 | implemented, **never hits**: 0 of 27 pushes; the skippable step is 10 to 16 s | 51870687192, 51755733991, 51749670027 | Founder | Low value; no action proposed |
| R-22 | Nightly full-suite skip | `AGENTS.md` §80, §81 | implemented, **never hits**: 0 of 83 legs over three nights; 16 legs a night stop on unhashed inputs | 51768979678, 51563660683, 51307438139 | Core | Ledger only |
| R-23 | Promotion canary reuse | `canary-reuse-shadow.yml`, `tools/promotion_canary.py` | **shadow**: 27 of 372 legs agree, 0 mismatch, 3 pull-request branches of the 10 required | 51275733108, 51674166750, 51682767018 | Founder | Keep counting; criteria in `lanes/P2-LE-CANARY-REUSE.md` |
| R-24 | Nightly sink scan-key reuse | `nightly-sink.yml`, `docs/nightly-sink-reuse.md` | **shadow, three nights of agreement**: CodeQL 14 of 29, 7 of 28, 11 of 24 keys matched; bandit 12 of 23, 6 of 23, 11 of 21; Semgrep 11 of 24 and Biome 1 of 7 on the third night only. 0 mismatches | 51549241322, 51758113762, 51924180898 (scan-key artifacts) | Founder | Condition 1 of `lanes/P2-LG-SINK-REUSE.md` holds for CodeQL and bandit. Still open: the bandit dependency lock (2), the §81 amendment (3), a kill switch and the feedback hold (4) |
| R-25 | One run of a workflow per head | concurrency groups in `org-ci.yml`, `promotion-canary.yml` | **explained, by design**: `30ef921f` ran again when its base pull request #779 merged and GitHub retargeted it. `79ec0244` and `29963b7a` have a second run 1 to 3 s after the first, which supersedes it; `org-ci.yml` re-evaluates on every `edited` event on purpose, because a skipped required job reads as a pass | #780 `automatic_base_change_succeeded` 2026-12-24T22:02:43Z; the second runs cost 148 s and 153 s | Core | None. `3901441b` and `8c845517` were not read |
| R-26 | Toolchain provisioned once per run | canary legs | **diagnosed**: the repetition is six repositories at two sets of pins on separate machines, plus Core's own scan, and costs 192 of 1,720 job-minutes (11 %) over the 199 pull-request canary runs completed 2026-12-22 to 2026-12-26. The larger waste was legs that could not run the change: 8 of the 30 runs with legs, 317 job-minutes (18 %), and one run already refused at planning, 36 | #789, #798; canary runs 51755749172, 52016063591, 51954879138 | Core | Legs run only when they can judge the change (`AGENTS.md` §40, 2026-12-27). Provisioning stays as it is |
| R-27 | A dependency cache for organization CI setup | `org-ci.yml` setup steps | **closed 2026-12-29, not added**: on sampled `Organization CI (Core)` runs of 2026-12-22 to 2026-12-29 Python setup took 6 to 8 s, the receipt-reuse step 3 to 6 s and the CodeQL install 5 to 7 s. The repository's own make phases dominate: `.github` 976 to 1,752 s, Cursor-Governance 146 s, the compiler 142 s | Step durations of the sampled runs; run ids not recorded here | Core | None. Reopens only if a setup step exceeds 30 s |
| R-28 | Core's two parallel self-CI test jobs (`make test`, `make test-unit`) | `tests/pr-modules.mk`, `tools/render_test_modules.py` | **closed 2026-12-29, not overlapping**: the manifest lists every test module exactly once across `REPO_TEST_MODULES` and `UNIT_TEST_MODULES`, so the two jobs split one suite | `tests/tools/test_render_test_modules.py::CommittedManifestTests::test_every_test_module_is_in_exactly_one_lane` | Core | None |

### Distribution (P4)

| Id | Obligation | Implementation | State | Evidence | Owner | Next action |
|---|---|---|---|---|---|---|
| R-30 | An SDK release reaches library consumers unattended | Binding engine (`binding-schedule.yml` in l9-repo-template), `.l9/bindings.yaml` | **operating**: 2.6.0 published 2026-12-24T17:57Z, merged by the bot in l9-ci-debt-lsp (#148) and l9-ci-debt-intelligence (#217) 13 h 40 m later | Core #785; binding run 51748614193 (34 converged, 8 merged) | Core | none |
| R-31 | An SDK release reaches the scans Core runs over consumers | `.l9/sdk-compatibility.yaml` `default` | manual by contract (`AGENTS.md` "SDK promotion is one governed Core PR"); the default is 2.4.0 (`8d866bc0`). **No consumer value is waiting on it:** 2.5.0 and 2.6.0 add `evaluated_rules`, yamllint profiles and `observation project-leg`, none of which Core's scan or gate path calls; requirements and lock are identical | sink 51758113762 provisioned `8d866bc0`; precedent #645 | Core | Do not advance for its own sake. Advance with 2.6.1 (it carries SDK #220, which changes external-config rule ids and fingerprints) when a Core step needs it. Trap to repair then: `tests/tools/test_advance_core_action_pins.py:368-378` rejects the engine-owned shadow pin as an unrendered copy of the default |
| R-32 | SDK admission follows a release | `sdk-contract-check.yml`; Core #788 was written by hand | manual | #788 | Founder (engine feature, as G1 to G4) | Ledger only |
| R-33 | Core's self-pin advances unattended | `core-self` binding | **2027-01-01: operating unattended.** Before: **operating** with friction: #789 stalled on an HTTP 503 from a scanner download, superseded by #794 | 2027-01-01: the engine moved `core-self` by itself at 06:58Z (#871). Before: canary 51755749172 | Core | None |
| R-34 | SDK #207 | draft since 2026-12-15, conflicts with `main` | stale | `repos/Quantum-L9/l9-ci-sdk/pulls/207` | Its author | Close or refresh; not touched here |
| R-35 | A settle wait is spent only on proposals that can still turn green | `tools/l9_bindings/converge.py` `_await_settle`, `docs/CONVERGENCE.md` (MC-A558) | **2027-01-01: fixed in two steps, #815 and #874.** Before: **diagnosed and fixed 2026-12-29**: over 2026-12-22 to 2026-12-29, 51 of the 803 converge jobs `binding-schedule.yml` started ran about 2,740 s each, about 140,000 of 198,000 job-seconds, all inside the 2,700 s settle wait on a proposal whose workflows had completed red or that conflicted with its base. Such a refusal now ends the wait for that proposal at once; one whose checks are running or not started is waited on as before, and the merge gate is unchanged | 2027-01-01: #815 (2026-12-29) ends the wait for a proposal that can no longer turn green. #874 (2027-01-01) ends it after 10 instead of 45 minutes for one on which no workflow ran; that one is still never merged. Before: LLM-Router #154 and l9-dependency-template #33 (`l9-analysis.yml`, `l9-governance.yml` not green), l9-ci-core #794 (`org-ci.yml` not green), Enrichment.Inference.Engine #641 (update-branch HTTP 422, merge conflict); `tests/bindings/test_settle_final.py` | Core | Read one week of converge job durations |

### Failure learning (P5)

| Id | Stage | Implementation | State | Evidence | Owner | Next action |
|---|---|---|---|---|---|---|
| R-40 | A nightly failure opens an item and closes it on green | `nightly-remediation-items.yml`, `tools/remediation_items.py` (#769) | **2027-01-01: operating.** Before: **operating** since 2026-12-24 | 2027-01-01: newest run 53142326206 (13:03Z), success. Before: `.github`#466, l9-ci-debt-intelligence #219 | Core | none |
| R-41 | A diagnosis reaches the corpus | `core-nightly-feedback.yml` to l9-ci-debt-resolver `resolver-feedback.yml` to l9-deploy `corpus-ingest.yml` | **2027-01-01: operating.** Before: **operating** | 2027-01-01: newest forwarding run 53130580398 (11:14Z) and newest corpus ingest in l9-deploy 53131041660 (11:19Z), both success. The number of records in the corpus was not read. Before: 51776712727 (6 events, all accepted); l9-deploy 51776758086 (456 to 477 records) | Core, Resolver | none |
| R-42 | The corpus yields a prevention rule | l9-ci-debt-intelligence compiler and `publish-defense-pack.yml` | **operating for one rule** (`L9-PYTHON-BROAD-EXCEPT`); job-failure outcomes name no rule, so they teach nothing | l9-ci-debt-intelligence 51787034176; its campaign `ci-learning-consumption-closure-01` | l9-ci-debt-intelligence | Theirs; not duplicated |
| R-43 | Prevention changes outcomes | Defense pack in agent sessions; l9-ci-debt-lsp | **not shown**: 8.2 % before, 7.4 % after, p = 0.88 | l9-ci-debt-intelligence `docs/evidence/INT-PREVENTION-MEASURE-2026-12-25.md` | l9-ci-debt-intelligence | Theirs |
| R-44 | A shared cause is fixed once, upstream | Core preset `presets/python-tooling/mypy.ini` (targets 3.12); each repository's `uv.lock` | **gap, cause established**: rpds-py 2026.12.2 (PyPI, 2026-12-24T20:36Z) ships a stub in Python 3.12 syntax. Three repositories install with `pip install -e ".[dev]"`, ignoring their own `uv.lock`, and set mypy `python_version = "3.11"`, so `make check` failed. Core's pins did not change. Four local workarounds exist: `follow_imports = "skip"` in l9-ci-debt-resolver #137, l9-ci-debt-intelligence #220, l9-ci-debt-lsp #151, and an `rpds-py` pin in l9-semantic-compiler-engine. All three legs are green in 51933330090 | 51768979678; 51933330090 | Each repository | Backlog B-1: install from `uv.lock` in `repo-setup`, or adopt Core's mypy preset. The class stays open until then |
| R-45 | Pull-request failures feed the loop | `resolver-feedback` callers; `pr-failure-harvest.yml`, `tools/pr_failure_harvest.py` | **2027-01-01: shadow, 2 of the 7 nightly records exist.** Before: **shadow** (2026-12-29): failed pull-request and merge-queue runs of the nightly set are listed daily and built by the Resolver with `publish: false`; one nightly record, nothing forwarded (AGENTS.md §103). No run yet. Before: **gap**, Core's caller listens to the nightly only; `l9.core-gate-event/v1` is never emitted; `pr-receipt-shadow.yml` has never run | 2027-01-01: 3 harvest runs, all green: 52577436953 (dispatch, 2026-12-29), 52972834440 and 53144749254 (schedule, 2026-12-31 and 2027-01-01). Resolver #146 recognises a nightly leg in a repository's own nightly; #147 recognises gates that end a job in their own words. Of a recorded set of 12 events, 5 are recognised and 7 are not measured. Before: `docs/pr-failure-harvest.md`; l9-ci-debt-intelligence `.l9/producer-compatibility.json` | l9-ci-debt-intelligence campaign (G08); Core for the harvest | Five more nightly records, then the comparison with the hand classification |

### Measurement (P6)

| Id | Measure | Kind | Where |
|---|---|---|---|
| R-50 | About 85,800 job-minutes in 14 days over six repositories | production, partly scaled | `../ccvc/L0-INVENTORY.md` |
| R-51 | Core pull-request check medians | production | `../../reports/L9-CORE-PR-CHECK-EXPENSE-2026-11-20.md` |
| R-52 | Realised avoided minutes from reuse | 2027-01-01: 2 of 70 receipts reused, minutes not measured. Before: **measured: zero** | R-20 to R-24 |
| R-53 | SDK release to consumer: 13 h 40 m (library), 17 h 20 m (nightly shadow), not reached (default) | production | R-30, R-31 |
| R-54 | Shared failure to merged fix: 2 h 20 m, three pull requests | production | R-44 |
| R-55 | Cost per merged change; repair attempts per fix; operator interventions per change | **missing**; `phase-durations` artifacts are uploaded and nothing reads them | `org-ci.yml` upload step |

## Backlog, from observed friction only

| Id | Friction | Smallest change | Owner |
|---|---|---|---|
| B-1 | An unpinned upstream release broke `make check` in three repositories in one night (R-44) | `repo-setup` installs from the repository's own `uv.lock` | l9-ci-debt-resolver, l9-ci-debt-intelligence, l9-ci-debt-lsp |
| B-2 | **2027-01-01: implemented in #878, open (R-14).** A green pull-request check usually means "stopped at 120 s", after a median 4 % of the selection (R-14) | Coverage off on the capped catalog (done here); then a Founder ruling on the ceiling with a fresh measurement | Core, then Founder |
| B-3 | **2027-01-02: fixed.** #421 read as a live pass when nothing was scanned (R-16): vacuous `exit_met` at lifted thresholds plus folded history presented as live rows | `tally` requires >= 1 clean docs PR; `render` states the empty shadow scope and marks rows historical; `summary` mirrors it (`tools/shadow_mismatch.py`) | Core |
| B-4 | **2027-01-01: done since §99 (R-20).** Reuse never hits because receipts are `incomplete` (R-20) | Founder ruling, or per-unit receipts | Founder |
| B-5 | A canary verdict read as proof of a change no leg had run (R-26) | Done: "Not exercised" verdict, no legs. Open: no canary leg runs the pull-request test phase, so a change to it is proven only on consumer pull requests | Core |
| B-6 | A new test module reached `main` unlisted and failed only at night (R-15, topology) | Find why the guard test did not run on the pull request | l9-constellation-topology |
| B-7 | **2027-01-02: closed as drift.** Ruleset 30479387's record existed (`rulesets/observed/` in `.github`) but its membership account was stale after the 2026-12-29 extension | `.github` rulesets/README.md refreshed from a live read (19 repositories); PR pending owner merge | Owner |

## Operator actions

Read again on 2027-01-01. Settled and removed: the ruling on reuse (given 2026-12-26, §99) and on the
ceiling (the 120 s stay, R-14). Parked and
removed: R-01, R-05. Closed: R-03.

1. Two organization secrets for evidence delivery are missing. Create them.
2. Contract or retire `l9-wip` and `odoo-enterprise` (R-04). Not re-read since 2026-12-26.

## Not inspected

l9-pr-repair, Gate_SDK, Website-Bot, SEO-Bot and the other 35 repositories an
agent session cannot read.

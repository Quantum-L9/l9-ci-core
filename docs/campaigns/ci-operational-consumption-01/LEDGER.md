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

## Register

### Control plane (P1)

| Id | Obligation | Implementation | State | Evidence | Owner | Next action |
|---|---|---|---|---|---|---|
| R-01 | Core's check required on every repository | Organization ruleset 21895545; record `Quantum-L9/.github` `rulesets/l9-canonical-ci-required.json` | **blocked**: configured empty since 2026-12-21; record merged 2026-12-24 (`.github`#441), not applied | `repos/Quantum-L9/l9-ci-core/rules/branches/main`; `AGENTS.md` §87, §97 | Operator | Decide `.github`#453, then apply. Steps: `../ci-selective-reuse-01/lanes/P2-LK-REQUIRE-CORE-CHECK.md` |
| R-02 | Core's check required on the three qualified consumers | Organization ruleset 30479387 (created 2026-12-25T05:05:57Z) | **operating**, not strict | `rules/branches/main` of l9-ci-sdk, l9-semantic-compiler-engine, Cursor-Governance | Operator | Record it in `.github` `rulesets/`; turn strict on |
| R-03 | Core `main` bound and attested | `control-plane-attestation.yml`, `tools/verify_control_plane.py` | **blocked**: failing since the last pass, run 50706035118 (2026-12-21T01:13Z); latest 51912197590 | Item #771 | Operator | Add l9-ci-core to 30479387 with strict on; the item closes itself |
| R-04 | No repository red on the day the rule widens | `contract-policy.json` `required_repositories` (60); `tools/pr_expense_guard.py` | 19 of 21 readable repositories hold a contract; `l9-wip` and `odoo-enterprise` do not; 39 unreadable from an agent session | Reconciliation section of the lane file | Operator (contract or retire) | Give the two a contract with `python3 -m tools.l9_repo reconcile`, or retire them in the registry |
| R-05 | Administrator bypass matches org law | `.github` `policies/ORG_INVARIANTS.yaml` L9-ORG-013; `.github`#453 | **blocked**: live carries the bypass, the record does not | `.github` `rulesets/README.md` "Bypass actors" | Owner | Authorize or refuse #453 |

### Selective execution (P2)

Authorized scope: l9-ci-core, l9-ci-sdk, l9-semantic-compiler-engine,
Cursor-Governance, and no other repository (`AGENTS.md` §95, §96).

| Id | Obligation | Implementation | State | Evidence | Owner | Next action |
|---|---|---|---|---|---|---|
| R-10 | Core pull requests run scoped tests | `self-ci.yml`, `.l9/pr-test-scope.json` | **operating** | self-ci 51862824644 (99 + 101 of 227 modules), 51748298185 (48 + 56) | Core | none |
| R-11 | Cursor-Governance pull requests are classed and scoped | `org-ci.yml` `analyze`, `.l9/pr-classes.json` | **operating**; value limited by the ceiling (R-14) | 51899732546, 51896378739 (386 of 881 files), 51887094645 (34 of 880), 51812188635 (docs, 23 s) | Core | R-14 |
| R-12 | Compiler pull requests are classed and scoped | same | **operating**, one run | 51860558332 (bounded catalog, 975 passed, 163 s) | Core | Record the next ordinary pull request |
| R-13 | SDK pull requests are classed and scoped | same | **configured**, never exercised: no pull request into `main` since 30479387 | none | Core | Record the first ordinary SDK pull request; none is manufactured |
| R-14 | A green check means the selection ran | 120 s test ceiling in `run-repository-verification` | **friction, cause found**: all 29 test phases read (28 Cursor-Governance, 1 compiler) stopped at the ceiling. The median run had passed 667 tests, 4 % of its selection; eight had passed fewer than 100. Start-up is the cost: a median 58 s passed before the first progress line, about 100 s on the catalog fallback, which ran with coverage on. A controlled pair on the Cursor-Governance catalog starts in 65 to 70 s with coverage and 39 to 40 s without | Receipts of every completed `Organization CI (Core)` pull-request run since 2026-12-25T05:05Z; for example 52006482516 (25 passed of 20,151), 51792661541 (367 of 22,619) | Core for coverage; Founder for the ceiling | The capped catalog runs with coverage off (this campaign, `docs/pr-test-scope.md`). Re-measure after the binding engine advances `core-self`. The rest is import and collection time, and the ceiling itself is the Founder's |
| R-15 | The nightly is the test authority | `nightly-full-suite.yml` | **operating**, red every scheduled night 2026-12-16 to 2026-12-26 | 51933330090 (2026-12-26), two legs failed. `.github`: two `RecipeTests` cannot find `scripts/verify-pack.sh` since `.github`#441; `.github`#467 fixes it and waits for the owner's merge. l9-constellation-topology: `tests/test_previous_publication.py` (added by its #194) is in neither test list of `Repo.mk`; its item #196. Cursor-Governance passed, after failing 12-22, 12-23, 12-25 | Each leg's repository | Merge `.github`#467 (owner). Topology: one-line fix published from this campaign |
| R-16 | Post-activation class evidence | `shadow-mismatch.yml`, `tools/shadow_mismatch.py`, item #421 | **by design, misleading report**: the counter reads only repositories in `shadow` (`tools/shadow_mismatch.py:322-326`; `lanes/SHADOW-MISMATCH-COUNTER.md` of `ci-core-analyze-01`), so after activation it scans nothing (run 51991942761 logged `Shadow scope: none`) and #421 still shows the old rows as `met` | #421; Cursor-Governance 51812188635 (`class=docs mode=on lean=true`, correctly not counted) | Core; Founder for any full-against-lean comparison under `on` | Backlog B-3: make `render` say that no repository is in shadow and mark carried rows historical. Under `on` no full run exists to compare, so real post-activation evidence is a design decision, not a filter change |

### Evidence reuse (P3)

No reuse mechanism skipped any computation in the runs read.

| Id | Mechanism | Implementation | State | Evidence | Owner | Next action |
|---|---|---|---|---|---|---|
| R-20 | Exact-tree pull-request reuse (R1) | `tools/receipt_reuse.py`, `docs/receipt-reuse.md` | implemented, **never hits**: a receipt must be `pass` and every pull-request receipt is `incomplete` since tests moved to the nightly (§85) | Core 51674852547 repeated 51673681186 on the same head, tree, Core revision and image; 0 hits in 13 Core, 29 Cursor-Governance, 9 `.github` deciding runs | Founder | Decide whether an `incomplete` receipt whose only gap is the deferred test phase may prove the phases that ran, or wait for per-unit receipts (`lanes/L2-UNIT-EVIDENCE.md`, not built) |
| R-21 | Changed-tree delta (R2) | same | implemented, **never hits**, same cause | `delta-revision=` empty in every decision | Founder | with R-20 |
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
| R-33 | Core's self-pin advances unattended | `core-self` binding | **operating** with friction: #789 stalled on an HTTP 503 from a scanner download, superseded by #794 | canary 51755749172 | Core | #796 (open, another session) retries the downloads; not duplicated here |
| R-34 | SDK #207 | draft since 2026-12-15, conflicts with `main` | stale | `repos/Quantum-L9/l9-ci-sdk/pulls/207` | Its author | Close or refresh; not touched here |
| R-35 | A settle wait is spent only on proposals that can still turn green | `tools/l9_bindings/converge.py` `_await_settle`, `docs/CONVERGENCE.md` (MC-A558) | **diagnosed and fixed 2026-12-29**: over 2026-12-22 to 2026-12-29, 51 of the 803 converge jobs `binding-schedule.yml` started ran about 2,740 s each, about 140,000 of 198,000 job-seconds, all inside the 2,700 s settle wait on a proposal whose workflows had completed red or that conflicted with its base. Such a refusal now ends the wait for that proposal at once; one whose checks are running or not started is waited on as before, and the merge gate is unchanged | LLM-Router #154 and l9-dependency-template #33 (`l9-analysis.yml`, `l9-governance.yml` not green), l9-ci-core #794 (`org-ci.yml` not green), Enrichment.Inference.Engine #641 (update-branch HTTP 422, merge conflict); `tests/bindings/test_settle_final.py` | Core | Read the next week's converge job durations |

### Failure learning (P5)

| Id | Stage | Implementation | State | Evidence | Owner | Next action |
|---|---|---|---|---|---|---|
| R-40 | A nightly failure opens an item and closes it on green | `nightly-remediation-items.yml`, `tools/remediation_items.py` (#769) | **operating** since 2026-12-24 | `.github`#466, l9-ci-debt-intelligence #219 | Core | none |
| R-41 | A diagnosis reaches the corpus | `core-nightly-feedback.yml` to l9-ci-debt-resolver `resolver-feedback.yml` to l9-deploy `corpus-ingest.yml` | **operating** | 51776712727 (6 events, all accepted); l9-deploy 51776758086 (456 to 477 records) | Core, Resolver | none |
| R-42 | The corpus yields a prevention rule | l9-ci-debt-intelligence compiler and `publish-defense-pack.yml` | **operating for one rule** (`L9-PYTHON-BROAD-EXCEPT`); job-failure outcomes name no rule, so they teach nothing | l9-ci-debt-intelligence 51787034176; its campaign `ci-learning-consumption-closure-01` | l9-ci-debt-intelligence | Theirs; not duplicated |
| R-43 | Prevention changes outcomes | Defense pack in agent sessions; l9-ci-debt-lsp | **not shown**: 8.2 % before, 7.4 % after, p = 0.88 | l9-ci-debt-intelligence `docs/evidence/INT-PREVENTION-MEASURE-2026-12-25.md` | l9-ci-debt-intelligence | Theirs |
| R-44 | A shared cause is fixed once, upstream | Core preset `presets/python-tooling/mypy.ini` (targets 3.12); each repository's `uv.lock` | **gap, cause established**: rpds-py 2026.12.2 (PyPI, 2026-12-24T20:36Z) ships a stub in Python 3.12 syntax. Three repositories install with `pip install -e ".[dev]"`, ignoring their own `uv.lock`, and set mypy `python_version = "3.11"`, so `make check` failed. Core's pins did not change. Four local workarounds exist: `follow_imports = "skip"` in l9-ci-debt-resolver #137, l9-ci-debt-intelligence #220, l9-ci-debt-lsp #151, and an `rpds-py` pin in l9-semantic-compiler-engine. All three legs are green in 51933330090 | 51768979678; 51933330090 | Each repository | Backlog B-1: install from `uv.lock` in `repo-setup`, or adopt Core's mypy preset. The class stays open until then |
| R-45 | Pull-request failures feed the loop | `resolver-feedback` callers; `pr-failure-harvest.yml`, `tools/pr_failure_harvest.py` | **shadow** (2026-12-29): failed pull-request and merge-queue runs of the nightly set are listed daily and built by the Resolver with `publish: false`; one nightly record, nothing forwarded (AGENTS.md §103). No run yet. Before: **gap**, Core's caller listens to the nightly only; `l9.core-gate-event/v1` is never emitted; `pr-receipt-shadow.yml` has never run | `docs/pr-failure-harvest.md`; l9-ci-debt-intelligence `.l9/producer-compatibility.json` | l9-ci-debt-intelligence campaign (G08); Core for the harvest | Seven nightly records, then the comparison with the hand classification |

### Measurement (P6)

| Id | Measure | Kind | Where |
|---|---|---|---|
| R-50 | About 85,800 job-minutes in 14 days over six repositories | production, partly scaled | `../ccvc/L0-INVENTORY.md` |
| R-51 | Core pull-request check medians | production | `../../reports/L9-CORE-PR-CHECK-EXPENSE-2026-11-20.md` |
| R-52 | Realised avoided minutes from reuse | **measured: zero** | R-20 to R-24 |
| R-53 | SDK release to consumer: 13 h 40 m (library), 17 h 20 m (nightly shadow), not reached (default) | production | R-30, R-31 |
| R-54 | Shared failure to merged fix: 2 h 20 m, three pull requests | production | R-44 |
| R-55 | Cost per merged change; repair attempts per fix; operator interventions per change | **missing**; `phase-durations` artifacts are uploaded and nothing reads them | `org-ci.yml` upload step |

## Backlog, from observed friction only

| Id | Friction | Smallest change | Owner |
|---|---|---|---|
| B-1 | An unpinned upstream release broke `make check` in three repositories in one night (R-44) | `repo-setup` installs from the repository's own `uv.lock` | l9-ci-debt-resolver, l9-ci-debt-intelligence, l9-ci-debt-lsp |
| B-2 | A green pull-request check usually means "stopped at 120 s", after a median 4 % of the selection (R-14) | Coverage off on the capped catalog (done here); then a Founder ruling on the ceiling with a fresh measurement | Core, then Founder |
| B-3 | #421 reads as a live pass when nothing is scanned (R-16) | `render` states that no repository is in shadow | Core |
| B-4 | Reuse never hits because receipts are `incomplete` (R-20) | Founder ruling, or per-unit receipts | Founder |
| B-5 | A canary verdict read as proof of a change no leg had run (R-26) | Done: "Not exercised" verdict, no legs. Open: no canary leg runs the pull-request test phase, so a change to it is proven only on consumer pull requests | Core |
| B-6 | A new test module reached `main` unlisted and failed only at night (R-15, topology) | Find why the guard test did not run on the pull request | l9-constellation-topology |
| B-7 | Ruleset 30479387 is recorded nowhere (R-02) | Add it under `.github` `rulesets/observed/` | Owner |

## Operator actions

1. Decide `Quantum-L9/.github`#453 (R-05).
2. Add l9-ci-core to ruleset 30479387 with strict on, or apply the merged
   record (R-01, R-03). Steps, verification and rollback are in the lane file.
3. Contract or retire `l9-wip` and `odoo-enterprise` (R-04).
4. Rule on R-14 (the ceiling) and R-20 (reuse on `incomplete` receipts).

## Not inspected

l9-pr-repair, Gate_SDK, Website-Bot, SEO-Bot and the other 35 repositories an
agent session cannot read.

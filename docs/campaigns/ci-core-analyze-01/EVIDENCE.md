# Evidence — ci-core-analyze-01

## E1 Reproduction (2026-12-01, CTO session)

Judge `tools/pr_expense_guard.py` at Core `20261b6ed1f07cb2d66b4c7165b8300e5f4dc921`,
run as the required step runs it (`org-ci.yml:1946-1980`), on a `push` event
whose `before` is the checked-out commit:

```bash
GH_EVENT=push GUARD_WORKSPACE="$PWD" GUARD_BEFORE="$(git rev-parse HEAD)" \
  python3 -I <core>/tools/pr_expense_guard.py
```

| Tree | Verdict | Exit |
|---|---|---|
| `Quantum-L9/.github` `main` `d0d29272` | `UNKNOWN_SCRIPT make test runs no command the judge can classify: …`; `UNKNOWN_SCRIPT script escapes the revision /tmp/download-actionlint.bash` | 1 |
| `Quantum-L9/.github` PR #285 `bd4f713a` | `UNKNOWN_SCRIPT make test runs no command the judge can classify: …` | 1 |

Matches the upstream report.

## E2 Root cause

1. `.github` is make-v1 (`.l9/repo-workflow.json`), so the required phase is
   `test` (`required_test_phase`, `tools/pr_expense_guard.py:2178-2195`), whose
   recipe is `bash ops/validate-starters.sh` — a whole suite of
   self-running `node` scripts.
2. Those commands are unclassifiable by design (`node <script>`,
   `:1361-1393`) and, through A1/A2, are not even reached as test commands, so
   `_walk_make_test` reports `runs no command the judge can classify`
   (`:2218-2228`).
3. Even when classified, a whole suite is `REPO_TEST_FULL`, and `_decide`
   (`:156`) passes only `BOUNDED_FAST` and `NOT_APPLICABLE`. The judge
   measures cost by selection shape and has no notion of a cheap whole suite.
   Under make-v1 the only passing shape is a strict subset of the suite, i.e.
   removing required tests from the required phase.

## E3 Delivery route

See [CAMPAIGN_CONTRACT.md](CAMPAIGN_CONTRACT.md) "How the change reaches
consumers": judge at Core `main` head (ruleset `ref: refs/heads/main`), contract
and enforcement at the `CORE_ACTIONS_PIN` (`7657bbfa`), activated by L2.

## E4 Blast radius (design)

Required-check consumers: the 30-member projection in
`.github/actions/run-repository-verification/required-repositories.receipt.json`
(`rule: lifecycle == current`), including `Quantum-L9/.github`,
`Quantum-L9/Cursor-Governance`, `Quantum-L9/l9-ci-core`.

| Consumer | Verdict changes? | Why |
|---|---|---|
| every consumer without `pr_test_budget_seconds` | no | the new branch is reachable only through the field; L1 test 2 and the canary prove it |
| a consumer that already carries the key | no change in outcome | today the pinned contract rejects any unknown key, so no green consumer can carry it |
| `Quantum-L9/.github` | yes, after X1 | it declares the budget after L2; only intended change |

Baseline verdicts for the post-change comparison:

| Consumer @ revision | Judge `20261b6` verdict | Exit |
|---|---|---|
| `Quantum-L9/Cursor-Governance` @ `943a7e7` | `BOUNDED_FAST` (`bounded:6`) | 0 |
| `Quantum-L9/l9-ci-core` @ `20261b6` | `BOUNDED_FAST` (`bounded:3`) | 0 |

## E5 Follow-up findings (not fixed here)

Owner of every row: the l9-ci-core CTO (role `ci-core-architect`,
`governance/cto-mode/ownership.yaml`). Each is a separate, scoped Core PR with
its own canary evidence, because each can change another consumer's verdict.

| Id | Finding | Why excluded | Next step |
|---|---|---|---|
| A1 | followed scripts are scanned without `test_recipe` (`:2069-2077`); the message names a dependency's recipe line (`:2221-2228`) | changes verdicts for other consumers | lane: pass `test_recipe` through `_follow_path`; canary every consumer |
| A2 | `if`/`elif`/`while`/`until`/`!` taken as `argv[0]` (`_strip_command_prefix`, `:1709`) | same | lane: strip compound keywords in `_strip_command_prefix`; canary |
| B-core | `_follow_path` reports any absolute path as `UNKNOWN_SCRIPT` even outside a test recipe (`:2053-2056`) | same; `.github` fixed its side in #285 | lane: apply the test-recipe condition before the escape hit; canary |
| F1 | a `repo-test` recipe of `cd sub && make test` sends the judge into unbounded recursion (`RecursionError`, `_classify_make` → `_walk_make_target` → `_scan_shell`); found by the L1 builder, present at `20261b6` | parser defect, same family | lane: bound the make walk (depth/seen set) with a failing test first |
| F2 | `curl … \| bash` passes the judge **without** a budget on `main` (found by the L1 auditor) | pre-existing gap; L1 leaves the no-budget path unchanged | lane: fetch-and-execute fails without a budget too; canary (verdicts can change) |
| F3 | under a budget the judge does not see network I/O: `curl`/`wget` to a file only marks a download (`check_download`), and JavaScript/Python test code is never read (`check_interpreter` follows shell scripts only). Measured at `4d35a36`: `curl … -o s.json && node t.js` and `node t.js` calling `fetch()` → `BUDGETED_FULL` exit 0 with a budget; `UNKNOWN_SCRIPT` exit 1 without (same as `main`) | a static judge cannot see it; the faithful fix is runtime | operator decision: run the budgeted test phase with network egress denied in `run-repository-verification` (and optionally fail a visible `curl`/`wget` under a budget); pin advance + canary |
| F4 | Dependabot PRs on Cognitive.Engine.Graphs (#589, #590) fail the required check: run 46458438000 / job 141987731309 shows `L9_EXTERNAL_READ_TOKEN` empty (log line 375) while `L9_GITHUB_READ_TOKEN` is present (356/365/374); `checkout.py:136-148` falls back to the org token → `403` on `cryptoxdog/IB-Odoo_19` (379). Only declarer of an outside-org `.l9/external-checkout.json`: Cognitive.Engine.Graphs (indexed repos; others UNKNOWN) | not a Core code defect; the secret is absent from the Dependabot secret store | (A) operator/admin: add `L9_EXTERNAL_READ_TOKEN` to the org Dependabot secrets, scoped to CEG; (B) held lane [L3](lanes/L3-external-checkout-signal.md) only if (A) is declined |
| F5 | nightly sink cannot open Cognitive.Engine.Graphs' rolling issue: run 46611383828 / job 142517315924 `nightly sink: cannot open the rolling issue (HTTP 422)` (`tools/nightly_sink.py:771-791` discards the response body); cause unproven (hypothesis: body > 65,536 chars) | Core sink defect in diagnosability at least | lane [L4](lanes/L4-sink-issue-body.md): log GitHub's body, bound the rendered body, keep the snapshot intact |
| F6 | Constellation.Gate `l9-nightly.yml` (cron `0 3`) calls `l9-ci-core/.github/workflows/nightly.yml@0d3d8d3c…`; 87 runs since 2026-09-06 end as startup failure. The callee exists at that sha (workflow_call only, 14 optional inputs, no declared secrets) and was deleted on main by `06a70587` (2026-10-22). The failure predates the deletion: callee top-level `packages: read` and nested `analyze-semgrep.yml@01f5b16b` `security-events: write` exceed the caller job's grant (`actions: read, checks: write, contents: read`) | consumer calls a retired, mis-permissioned workflow | no build (D8); see E13 |
| F7 | nightly sink scans the SDK it installs inside the consumer checkout (`nightly-sink.yml:165`, `:219`, `:363`, `:2026`, `:2033`; `provision-sdk/action.yml:31-34`); applies to every sink consumer | Core sink scope defect | lane [L5](lanes/L5-sink-scan-scope.md) part (a) |
| F8 | the ratchet compares one global set (`tools/nightly_sink.py:526-556`); Cursor-Governance 35 → 1661 when nine categories started (run 45045102416 vs 44931898648: + actionlint, bandit, biome, codeql-actions, codeql-javascript, codeql-python, gitleaks, no-bytecode, sha-pins; bandit and biome advisory) | design gap: new categories have no baseline | lane L5 part (b), HELD for the operator (D7) |

## E6 Proofs (CTO, the judge extracted with `git show` and run as `org-ci.yml` runs it)

No field, judge `20261b6` vs L1 — output byte-identical at every L1 head
checked (`90be6ca`, `07c5b93`, `1f99ea3`):

| Tree | Verdict |
|---|---|
| `.github` `d0d2927` | `UNKNOWN_SCRIPT`, exit 1 |
| `.github` #285 `bd4f713a` | `UNKNOWN_SCRIPT`, exit 1 |
| Cursor-Governance `943a7e7` | `BOUNDED_FAST`, exit 0 |
| l9-ci-core `ad21239` | `BOUNDED_FAST`, exit 0 |

With the field on the real `.github` #285 tree:

| L1 head | budget 60 / 120 | budget 121 |
|---|---|---|
| `90be6ca` | `BUDGETED_FULL`, exit 0 | `UNKNOWN_SCRIPT` (must be 1..120), exit 1 |
| `07c5b93` | `UNKNOWN_SCRIPT` exit 1 — `$ORG_ROOT`/`$case_dir` paths (ruling too broad; narrowed, D2c) | same |
| `1f99ea3` | `UNKNOWN_SCRIPT` exit 1 — `git fetch escapes the revision` (`ops/fetch-composer.sh`); correct under D3 | same |

`.github` #284 `cbfd998` and #286 `c86f8a7` additionally keep
`script escapes the revision /tmp/download-actionlint.bash` until they merge
#285's actionlint fix.

## E7 `.github` wall time

`.github` at `bd4f713a`, `bash ops/validate-starters.sh` (the `repo-test` recipe,
`Repo.mk:52-53`; `make test` itself is refused in-session by the governance
gate), measured by the `.github` CTO: 7.66 s, 6.08 s, 6.61 s; exit 0; 26 passed /
0 failed; node v22.23.5, nproc 4. Not measured: the first-run venv and pip
install of `repo-setup` (`Repo.mk:38-46`). Confirmation on a real runner: the
promotion canary's `.github` leg. The 120 s ceiling is about 15× the measured phase.

## E8 D3 facts (judge at L1 `1f99ea3`, `.github` `bd4f713a` + budget 60)

| `.github` shape | Verdict |
|---|---|
| V1: fetch moved into `repo-setup`, `repo-test: repo-setup` kept | `UNKNOWN_SCRIPT`, exit 1 (prerequisites are judged) |
| V2: fetch in `repo-setup`, `repo-test` without the prerequisite | `BUDGETED_FULL`, exit 0; setup is not judged and runs first at runtime |
| V3: test fails closed when `SEED_COMPOSER_ROOT` is unset | `BUDGETED_FULL` statically, fails at runtime (the required check does not set it) |

Accepting git fetches would be unsafe: git sets no download mark, and
variable-rooted execution is accepted, so `git clone <url> "$D" && bash
"$D/run.sh"` would pass in any budgeted repository.

Consumers with a budget injected: Cursor-Governance `943a7e7` (make-v2) →
`BUDGETED_FULL` exit 0; l9-ci-core `ad21239` → `BUDGETED_FULL` exit 0.

## E9 Known unknowns

- Org code search covered `Repo.mk` in indexed repositories only. Hits:
  `git fetch` in `Quantum-L9/l9-graphiti-memory` (a suite-base `git fetch … origin
  main` recipe — it **would fail** if that repository declared a budget on the
  target that runs it) and in `Cognitive.Engine.Graphs` (an ssh deploy target,
  not a test); `curl` in `SplitWisely.ai` (a sha256-checked Node tarball) and
  `Cognitive.Engine.Graphs` (health checks). No `git clone` or `git submodule`.
- Recipes in scripts outside `Repo.mk`, and unindexed repositories, were not
  surveyed. No consumer carries the field today, so none of them changes verdict
  until it declares one.

## E10 Audit log (L1, auditor `session_017xwbxuxD5abcHbHj6fsX5U`)

| Round | Audited head | Findings (failing `test_a1_*`) | Fix | Builder touched auditor tests? |
|---|---|---|---|---|
| 1 | `3930698` | V1 budgets honoured; escapes passed under a budget; writers dropped an invalid budget | `90be6ca` | no |
| 2 | `90be6ca` | node/vitest code "not in the revision" passed under a budget | `7294bb3` | only added lines |
| 3 | `7294bb3` | provenance escapes (CTO ruling D2c) | `19748fe`, `07c5b93` | only added lines |
| 4 | `07c5b93` | narrowed rule; `$ORG_ROOT`/`$case_dir` guard (auditor amended its own tests) | `d3f6fe6`, `9ad67af`, `1f99ea3` | no deletions |
| 5 | `26a3352` | explicit git network cases (D3); `node ${ORG_ROOT}/…` wrongly failing | `4d35a36` | no |
| 6 | `4d35a36` | `vitest --config/--dir/--root` rooted at `$HOME` passed | `55b2095`, `a4a592f` | no |
| 7 | `a4a592f` | runner path options behind `python -m` / `uv run` passed | `d215827`, `32460e9` | no |
| 8 | `32460e9` | class sweep: 4592-cell runner × launcher × option × value matrix, 1662 wrong | `e8252c0` | no |
| 9 | `e8252c0` | **PASS** — matrix green (3556 must-fail, 1036 guard), all earlier tests and guards green | — | — |

## E11 Authoritative `.github` run and merge

- `.github` #285 at `5579279d` (shape V2: `repo-test` without the `repo-setup`
  prerequisite; the composer fetch lives only in setup), judge at L1 `e8252c0`:
  no budget → `UNKNOWN_SCRIPT` exit 1 (identical to `main`'s judge);
  `pr_test_budget_seconds=60` → `BUDGETED_FULL` exit 0, no blocking line. No
  shell script reachable from the judged phase names a git network subcommand
  or a downloader; JavaScript stubs are subject to F3.
- No-field output at `e8252c0` byte-identical to `20261b6` on `.github`
  `d0d2927`, `bd4f713a`, `5579279d`, Cursor-Governance `943a7e7`, l9-ci-core
  `ad21239`.
- L1 merged as #381 (squash) → Core `main` `626a7440`, 2026-12-01T06:00:02Z,
  after audit PASS at `e8252c0`, 85 checks success / 15 skipped, 0 threads.
- Activation: the judge is live for consumers at `main`; the contract key and
  the timeout reach consumers only at L2 (§16 pin advance), which also carries
  #374 (`reconcile --facade`) and #371 (registry receipt source pointer, member
  list unchanged). #375, #378, `b0b2e16` and the tool-ownership manifest are
  not in any pinned action Core's workflows use, so L2 does not activate them.

## E12 Core nightly CI (2026-12-01, operator request via master)

| Workflow (cron UTC) | Fired | Run | SHA | Result |
|---|---|---|---|---|
| Control plane attestation (17 4) | 04:31Z | 46576332338 | `70200aa6` | failure (also 11-29, 11-30) |
| Core toolchain audit (17 5) | 05:29Z | 46583332405 | `63eda1b9` | success |
| Core self supply chain (43 6) | 07:02Z | 46595115742 | `3ca063f6` | success |
| Organization nightly plan and apply (17 7) | 07:32Z | 46599221411 | `3ca063f6` | success |
| Nightly deep tests (17 7) | 07:35Z | 46599614397 | `3ca063f6` | success |
| Nightly findings sink (47 8) | 08:55Z | 46611383828 | `3ca063f6` | failure, 5/5 consumer jobs (also 11-29, 11-30) |

Failures predate #381. Attestation: ruleset 21895545
`strict_required_status_checks_policy=False` (FAIL) and `L9_CONTROL_PLANE_TOKEN`
unset (UNKNOWN immutable releases) — environment, operator. Sink: CodeQL SARIF
refused on l9-ci-core and l9-ci-sdk because CodeQL default setup is enabled
(the sink fails by name by design, `tools/nightly_sink.py` upload docstring) —
environment, operator; Cursor-Governance 35 → 1703 and
Enrichment.Inference.Engine 11 → 541 open findings over the accepted bar —
consumer findings, ratchet working as designed; Cognitive.Engine.Graphs HTTP
422 — F5.

## E13 Consumer nightly findings (2026-12-01)

Gate nightly (F6). Callers of the retired path
`l9-ci-core/.github/workflows/nightly.yml`, by code search on default branches:

| Repository | File | Status |
|---|---|---|
| Constellation.Gate | `.github/workflows/l9-nightly.yml` | confirmed caller (dead) |
| l9-pr-repair | `.github/workflows/l9-nightly.yml` | confirmed caller (dead) |
| LLM-Router | `.github/workflows/l9-nightly.yml` | confirmed caller (dead) |
| l9-harness | `.github/workflows/deep-plan.yml` | search match only; caller or mention UNKNOWN |
| l9-observability-core | `.github/workflows/deep-plan.yml` | search match only; caller or mention UNKNOWN |
| l9-assurance | `.github/workflows/deep-plan.yml` | search match only; caller or mention UNKNOWN |

The repository's Actions access-for-reuse setting is UNKNOWN (the endpoint is
refused by this session's proxy).

**What admitting a consumer as a deep entry point requires.** The supported
nightly is Core's `org-nightly-dispatch.yml` (plan, then apply, at 07:17 UTC;
apply opened by operator decision 2026-11-20 in #299 `8584d13d`,
`org-nightly-dispatch.yml:12-18`, `:109-183`) over the admitted entry points, plus the central nightly sink.

| Requirement | Where |
|---|---|
| The repository is a current member of Core's registry projection | `.github/actions/run-repository-verification/required-repositories.receipt.json` (Constellation.Gate is a member; Cognitive.Engine.Graphs is a member) |
| One admission entry: `repository`, `workflow`, `contract`, `scheduling` (`dispatch`) | `.github/nightly/deep-entrypoints.json` (schema `l9.nightly-deep-entrypoints/v1`, read by `tools/nightly_dispatch.py:742-760`) — a Core PR |
| The consumer exposes one `workflow_dispatch`-only workflow with inputs `expected_sha`, `utc_slot`, `deep_contract`, `dispatch_key`, `mode`, the load-bearing `run-name`, admission before any heavy step, slot concurrency, `contents: read` | [`docs/nightly-deep-consumer-contract.md`](../../nightly-deep-consumer-contract.md) — a consumer PR, owned by that consumer's CTO |
| Approval | `.github/**` in Core is CODEOWNERS-gated to `@Quantum-L9/platform` and the operator; whether to admit is the operator's decision (D8) |

Cognitive.Engine.Graphs is **already admitted** (`deep-plan.yml`,
`ceg-deep/v1`, `dispatch`) and was dispatched today. Constellation.Gate is
not admitted.

Run 46599221411 (2026-12-01, `3ca063f6`), job `Nightly apply` 142475994849:
`status=APPLIED switch=open dispatch_count=4`.

| Entry point | Scheduling | Verdict |
|---|---|---|
| l9-ci-core | self | not in apply; own `nightly-deep.yml` run 46599614397, success |
| Cognitive.Engine.Graphs | dispatch | DISPATCHED |
| Enrichment.Inference.Engine | dispatch | DISPATCHED |
| Cursor-Governance | dispatch | DISPATCHED |
| l9-ci-debt-intelligence | dispatch | DISPATCHED |
| l9-ci-debt-lsp | dispatch | SKIPPED_INACTIVE |
| l9-ci-debt-resolver | dispatch | SKIPPED_INACTIVE |
| l9-assurance | dispatch | SKIPPED_INACTIVE |
| l9-harness | dispatch | SKIPPED_INACTIVE |
| l9-observability-core | dispatch | SKIPPED_INACTIVE |

Doc drift (finding, not fixed here): `docs/nightly-deep-consumer-contract.md:19`
still says apply is "Closed by default" and `tools/nightly_dispatch.py:14-17`
describes the closed switch; both predate the 2026-11-20 opening recorded at
`docs/nightly-deep-consumer-contract.md:195`.

## E14 Resume, 2026-12-01 (CTO session_013kCcgMJhgAbGdAQ3qtoDwH)

**L2 canary (#384 @`12f378d`, 175 check runs, 0 red).**
- All 10 legs passed on both pin sets (626a744 and 7657bbf) for each consumer in the canary matrix: `.github`, Cognitive.Engine.Graphs, Cursor-Governance, Enrichment.Inference.Engine, l9-ci-core, l9-ci-sdk.
- UNKNOWN: the "admitted SDK" leg (skipped) and every consumer outside the matrix.
- Merged by operator M4 as `f1962f4`.

**G02 (declared merge method ignored).**
- The L2 spec declares a merge commit; `stack_safe_merge` chose squash.
- No functional impact. The pins name `626a744`, and the rollback target `7657bbf` is an ancestor of `main`. `tools/advance_core_action_pins.py` has no ancestry logic.

**#384 post-merge watch.**
- Constellation.Gate: required check (`entrypoint.required_check.name`) success, run 46705234093 (17:37:51Z, Gate#89 @`813d45a`). The baseline was success, so there is no verdict change.
- `.github`: NOT_RUN. The pre-merge baseline was failure on #295/#286/#285 (no budget declared; X1 is now released).

**L4 (#390 → `d4018c3`).** The runtime proof is NOT_RUN until the first scheduled sink run (2026-12-02 ~08:47Z).

**L8 (SDK) evidence.** Real `l9-ci semgrep run` on CEG `d10d88b`, before → after:

| Rule | Before | After | Note |
|---|---|---|---|
| gateclient-bypass-execute | 45 | 0 | |
| httpx-direct-node-dispatch | 6 | 0 | |
| raw-execute-dict-contract | 5 | 0 | |
| hardcoded-peer-node-url | 5 | 2 | the 2 remaining are the L6-held hits |

**F9 (OPEN until L8b merges): deferred rule-test fixtures.**
- Core's pinned SDK `4a887396` judges l9-ci-sdk's own tree with the old rules. Three L8 `ok:` fixtures (`l9-routing.py:212`, `l9-transport.py:72`, `:82`) are therefore new blocking findings, and the pin can only advance to L8's merge.
- Decision M5: L8a ships without them; L8b restores them after L9b.
- Owner: the auditor. Trigger: L9b merged.

**F10 (held design, operator): rule-test fixtures inside the organization scan.**
- The central Semgrep scope (SDK `scan-scope.yaml`) includes every tracked file, so it judges l9-ci-sdk's semgrep rule-test fixtures. Those fixtures contain matches by design (`ruleid:`) and the very false-positive shapes a fix removes (`ok:`).
- Effect, observed in F9: any SDK rule fix that carries its false-positive fixtures is red until the Core pin advances to that fix.
- Options for the operator: (a) exclude declared rule-fixture paths (`tests/fixtures/semgrep/rules/**`) from the central scan of l9-ci-sdk only, by an SDK `scan-scope` entry with a reason; (b) keep the full scope and accept a two-phase pattern for every rule fix (M5 precedent); (c) judge fixture paths in advisory mode only.
- Not designed further until asked.

**F11 (lane L11): render-publication refuses gate-result 1.1.0.**
`render.py:23,71` accepts only `1.0.0`, while l9-ci-sdk #147 (in `7de738e9`)
emits `1.1.0`. The only caller is Core's self-analysis, which runs on self SDK
pin `bc678190`, so no consumer is affected. It is a latent break for Core's
next self-SDK advance.

**L9a canary (#395 @`cd87094`, run 46724137029).** On all six matrix consumers
the gate passed with SDK `4a887396` and with SDK `7de738e9`, and blocking
findings went 0 → 0. Per-rule advisory counts are not in the canary leg record
(`l9.promotion-canary-leg/v2`).

## Evidence added 2026-12-01 evening, to the halt

- **L9b consumers:** the first org-ci runs after `01a053cf` all succeeded, each with CORE_SHA `01a053cf` and actions from `cf7b7eba`:
  - CEG 46743101142;
  - EIE 46743388167;
  - Constellation.Gate 46744118764;
  - Cursor-Governance 46744498788.
- org-ci provisions no SDK and runs no Semgrep. The SDK reaches consumers only through the nightly scan and the sink.
- **Acceptance re-scans** (absolute, no baseline or waivers; recipe in the brief, section 6a):
  - CEG `73bce660` with SDK 7de738e9: 31 → 2 (both L6-held).
  - EIE `717a1a08` with SDK `e9407b71`: 24 → 11 (4 TRUE credential, 7 refused routing).
- **Org ruleset:** every consumer carries the `workflows` rule for the whole org-ci run, so every org-ci job is effectively required (CEG #626). Whether a skipped job passes that rule is UNKNOWN.
- **Merge queue:** none is live. The earlier "MERGE, ALLGREEN" reading came from disabled ruleset 19344980.
- **Cursor-Governance fast lane at `51ac9cb2`:** 5696 tests in 216 s, judge verdict BOUNDED_FAST.
- **Registry mirror:** the campaign ledger could not be mirrored. Registry comment 7298308795 belongs to cto_session `session_017xwbxvDwsnH14WuudDBcCy`. The local `.l9/cto-mode/decisions.json` is authoritative and is copied verbatim in the brief.

## E-CI-LAT-2 Scoped merge groups and a scope-keyed budget (2026-12-07)

CTO answers A-CL-002 (assignment) and A-CL-004 (Q5 write paths, Q6 budget
keyed on scope mode). The judge at `origin/main` `4135df7` and the judge at
the CI-LAT-2 head were each run in-process (`judge(root, event,
scope_resolved=True, changed_files=("README.md",))`) on the consumers' current
`main`, with `GITHUB_REPOSITORY` set to each consumer and Core's shipped
`.l9/pr-test-scope.json`:

| Consumer (`main`) | budget | scope mode | pull_request | merge | push | equal |
|---|---|---|---|---|---|---|
| Cursor-Governance `ea11dc9` | none | on | `BOUNDED_FAST` `bounded:6` | same | same | yes |
| Cognitive.Engine.Graphs `d5493ec` | none | off | `BOUNDED_FAST` `bounded:1` | same | same | yes |
| Enrichment.Inference.Engine `d7f7b81` | none | off | `BOUNDED_FAST` `bounded:5` | same | `bounded:4` | yes |
| `.github` `aa10386` | 37 | off | `BUDGETED_FULL` `budgeted:test:37s` | same | same | yes |
| l9-ci-core `4135df7` | none | off | `BOUNDED_FAST` `bounded:3` | same | same | yes |

All 15 verdicts are byte-equal (status, exit code, selected suite).
`Quantum-L9/l9-ci-sdk` is private and not attached to this session: NOT RUN. No
consumer has both a budget and scope `on`, so the judge change cannot move a
verdict until one does. `ScopedRepositoryBudgetTests` pins `.github`'s
recorded shape (`bd4f713a`, budget 60, scope off) as `BUDGETED_FULL` under
every non-`on` mode.

Selection on `pull_request` is unchanged. `run.py` still reads
`pull_request.base.sha` through the same function, and
`MergeGroupScopeTests.test_pull_request_still_reads_only_its_own_base` and
every pre-existing `ScopeAppliedTests` / `ScopeNotAppliedTests` case pass
unmodified, except `test_other_events_are_never_scoped`, which loses
`merge_group` by decision A-CL-002.

The change is inert for consumers until the operator-reserved pin advance
(CI-LAT-1 Q1): org-ci pins `run-repository-verification@6209f25`.

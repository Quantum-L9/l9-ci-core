# CI-SELECTIVE-REUSE-01: selective execution and granular evidence reuse

Campaign record. Approved by the founder on 2026-12-20. Lane records are under
`lanes/`; this file is the plan they execute.

## Context

Two monolithic verification surfaces run on every pull-request head across the Quantum-L9
constellation: **Organization CI (Core)** (`l9-ci-core/.github/workflows/org-ci.yml`) and the
repo-local **L9 Lint and Test** family (plus per-phase workflows). Both execute work a change
cannot affect, repeat each other, and bind all evidence to one whole-tree verdict, so one
failure discards everything that passed.

Objective (founder directive): decompose both into the smallest economically viable units with
independently reusable evidence; re-execute only failed, stale, missing or impacted
obligations; one owner per obligation; no loss of coverage, security freshness or merge
protection; applied across the constellation and carried through to activation.

### Founder decisions (standing authorization for this campaign)
1. **MB-12** — MC-A371 is superseded. Duplicate `test-fast` stays only until L1/L2 are active
   and L0 exists; once equivalence is proven it is retired without a further ask.
2. **Required contexts** — names and protections stay; each conclusion must come from real
   verification evidence.
3. **R3** — on by default for Cursor-Governance and l9-ci-core after shadow qualification;
   other repos by qualified per-repo policy.
Implementation, qualification, convergence and activation are authorized; no return for
approval once acceptance conditions hold.

## Verified state (read this session; Core HEAD `1456918`)

| Area | Finding |
|---|---|
| Cost | Cursor-Governance runs `make test-fast` twice per PR head: local 18–26 min (30-min timeout) + Core Analyze 25–31 min. Merge group 36.5 min. 15,918 tests. |
| Duplication | 13 of 17 repos re-run Core's test phase locally; ruff/mypy up to 8× per PR (debt-resolver), `test-fast` 3× (meta-injector, pr-repair). Core runs its own contract twice (self-ci + Analyze). Source: one copied template, `l9-ci-core/docs/templates/l9-lint-test.yml`. |
| Evidence grain | One receipt per job, keyed by whole tree (`tools/receipt_reuse.py`). Failed runs refused at 4 gates. No per-phase/per-test digest; per-test outcomes not persisted. Scanner and CodeQL results never reused; sidecar and phase-durations artifacts are uploaded and read by nothing. |
| Selection | PR-TEST-SCOPE (import-graph, per test file) is `on` in most repos but falls back to full on any non-Python file no test names. CI-CLASS: `shadow` in 2 repos, `off` elsewhere; only `docs` changes execution. |
| Provisioning | `scanners`/`codeql` do full-history checkout before any decision; class computed 3×; Core tools fetched 6× per run; no pip/uv/npm/tool cache (apt only); xdist used only in Cursor-Governance. |
| Aggregation | The three Core jobs have no `needs`; scanner/CodeQL verdicts never reach the one org-required context (`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`). |
| Law | Org receipt catalog (`.github/semantics/receipt_catalog.yaml`, v3.61.0 admitted) already defines `reuse_basis`/`reuse_rule`: consumer re-derives the key, outcome must itself be passing, no chains, age ≤ `P7D`. Core's receipt is unregistered, has no `reuse_basis`, and no P7D check was found. Merge group never reuses (AGENTS.md §77). |
| Owners | No sibling can run "unit X under key K" (Harness is barred from the required path). Assurance has the control registry (shadow only). Debt-intelligence lists Core as a *planned* producer. |

Design consequence: reuse from a "failed run" is lawful only when **each unit has its own
receipt whose own outcome is pass**. That is the architecture below.

## Target architecture (one engine, extended at its owners)

**Verification unit** = the grain of execution and evidence. Kinds: `phase`
(setup/validate/check), `test-file` (pytest/unittest file), `test-phase` (runners without a
file graph, e.g. vitest), `scanner`, `codeql-language`.

**Unit receipt** = an entry in the existing Analyze receipt, bumped to
`l9.core-analyze-receipt/v5` (`units[]`), each entry kernel-conformant to
`l9.receipt/validation@1`: subject = **input digest**, producer identity (Core sha + tool
versions), execution context (runner image, interpreter), outcome, own digest, `reuse_basis`.
No second format; `l9-core-reuse-key.json` folds into `reuse_basis`.

**Input digest** per unit:
- `test-file`: sha256 over the blobs of its transitive closure from `tools/pr_test_scope.py`
  (imports, ancestor conftests, string-named files) + discovery config + lockfile. Unresolvable
  closure, `live_repo_tree`/whole-checkout tests, or any `FULL_BASENAMES` change → whole-tree
  digest (today's behaviour).
- `phase`: declared `inputs` globs added (optional) to `l9.repo-execution/v2`
  (`tools/l9_repo/contract.py`); undeclared → whole tree.
- `scanner`/`codeql-language`: judged file set + pinned tool/bundle/rules digest. pip-audit
  and gitleaks keep live semantics (advisory DB unpinned; commit-range incremental) — never
  reused, only applicability-gated.

**Reuse rule R3** (extends `tools/receipt_reuse.py`): a unit is reused when a prior *executed*
unit receipt in the same repo has the same input digest + producer + context, verifies by
digest, has outcome pass, and is ≤ P7D old. Sources: earlier runs of the PR and the base
branch's merge-group/push runs. A reused unit records a pointer to the executing receipt and
carries no `reuse_basis` (no chains). Anything unreadable → execute.

**Plan → execute → aggregate**, still one required context:
1. `plan` (new first job, shallow checkout + compare API): class, scope, per-unit digests,
   reuse lookups, scanner/CodeQL applicability — computed once, consumed via `needs`.
2. Execution jobs provision only if the plan leaves them work; cheap units (`check`) gate
   expensive ones; test units shard across runners only where the policy threshold says it pays.
3. `analyze` keeps its required check name and becomes the aggregator: every
   applicable unit must hold executed-or-reused passing evidence; completeness
   (`tools/expected_tests.py`) counts reused units; scanners and CodeQL verdicts join it.
Merge group: no reuse (law unchanged); gains only from sharding, caches and ordering.

**Ownership rule:** Core owns every obligation expressible as a make phase. A repo-local job
may own only obligations Core does not run. Retained required contexts (e.g.
Cursor-Governance `Lint and Type Check`, `Test Suite`) keep running real checks they solely
own (type check, controller guard, conflict markers, contract validator); they stop
re-running Core-owned work. *(My reading of decision 2: a context's conclusion is the verdict
of obligations it actually executes; test evidence is enforced by the still-required Analyze.)*

## Lanes (l9-ci-core unless noted; each lane = PR via the governed `make pr` path)

**L0 Baseline** — `tools/ci_execution_report.py` reading existing artifacts and the Actions
API: wall-clock, runner minutes, minutes in failed runs by failing phase, repeated-test counts,
duplicate executions, scope-fallback reasons, per repo and per scenario. Upload
`l9-receipt-reuse.json`. Extends the CCVC `L0-INVENTORY` method rather than replacing it.

**L1 Selection correctness** — docs data files stop forcing the full suite in
`pr_test_scope.py:850-852` (allowlist + `pr_class._docs_refusals` + readers manifest + new
glob-literal check); fix the expense judge missing late `+=` (`pr_expense_guard.py:4037-4088`
vs `Cursor-Governance/Repo.mk:348`); scope for unittest (Core) to leave `shadow`.

**L2 Unit evidence** — persist per-test outcomes
(`pytest_report/l9_analyze_report.py`, unittest twin); receipt v5 with `units[]`; closure
digests; phase `inputs`; SDK vendored schema + reader (`l9-ci-sdk`), Core
`.l9/sdk-compatibility.yaml`, `.github` admission reader; register the Core family in the org
receipt catalog through `l9-projection-admission`; enforce P7D.

**L3 Reuse R3** — per-unit lookup and deselection through the existing `PYTEST_ADDOPTS`
path in `run-repository-verification/run.py`; shadow mode = execute everything and count units
that *would* have been reused but did not pass; promotion gate reusing
`tools/pr_class_promotion.py` and `shadow_mismatch.py`; then `on` for Cursor-Governance and
Core. Replaces `test_a_failed_or_skipped_verification_is_never_a_source` with the new boundary.

**L4 Plan job and provisioning** — `plan` job; bounded checkouts; single class computation;
one Core-tools fetch; `actions/cache` for pinned tool binaries and for the dependency
environment keyed by lockfile digest + interpreter + image; scanner/CodeQL unit receipts and
reuse for the deterministic ones; `analyze` as aggregator; re-render `promotion-canary.yml`
and `nightly-sink.yml` (512,000-byte limit); pin advance per AGENTS.md §16.

**L5 Parallelism** — per-repo policy for xdist and runner sharding, set from L0 numbers
(Cursor-Governance first: 25-min suite; enable installed-but-unused xdist where suites are
proven order-independent).

**L6 Single ownership, both surfaces, all repos**
- Fix the template at its owner (`docs/templates/l9-lint-test.yml`, Node variant) to the
  ownership rule; regenerate copies.
- Move locally-owned generic checks into repo contracts where Core lacks them (mypy/tsc into
  `check`); remove Core's own double work (`self-ci` "Repository contract" vs Analyze;
  `l9-deploy` validate≡check; `l9-graphiti-memory` validate→check).
- Retire duplicate lint/test in every repo; fold per-phase workflows (debt-lsp, -resolver,
  -intelligence) into contract phases or keep as sole owners of non-duplicated suites.
- MB-12 retirement in Cursor-Governance when the equivalence proof holds: over the shadow
  window, no test failed in local `test-fast` that Core did not execute at PR or merge group.
- Waves: A = Cursor-Governance, l9-ci-core · B = python repos with local duplication
  (assurance, sdk, debt-*, pr-repair, deploy, graphiti, harness, cognitive-runtime, topology)
  · C = meta-injector (vitest, phase-level units), `.github`, conformance, semantic-compiler.
  CI-CLASS and R3 promoted per repo through the existing gates.

**L7 Telemetry** — Core emits `l9.core-gate-event/v1` (debt-intelligence 4-step producer
onboarding + adapter); scheduled `ci_execution_report` issue like `shadow-mismatch.yml`.

**L8 Qualification and activation** — fixture PRs on wave-A repos, then replay on each wave:

| Scenario | Must show |
|---|---|
| docs-only / docs data | no product tests; scanners still judge |
| code | only impacted units execute |
| mixed | strictest obligations apply |
| late failure → fix | passed units reused; only failed + impacted re-run |
| repeated attempt | zero re-execution |
| dependency change | all dependent units invalidated |
| merge group | full execution, no reuse, lower wall-clock |

Reported before/after: wall-clock, runner minutes, repeated test count, reuse rate, duplicate
executions removed, coverage preserved (expected-test completeness + zero shadow mismatches).

## In-scope deficiencies found, fixed in their owning repo
- Cursor-Governance mypy checks nothing (duplicate `tests` module); stale `docs/ci/CI-DEDUP-CG.md`
  references and AGENTS.md CI-DEDUP text; uv pin mismatch (`Repo.mk:165`); `memory-cross-repo`
  header claims "required".
- l9-assurance ruff 0.15.5 vs 0.16.1; xdist installed but unused (debt-intelligence, -resolver).
- Core: stale plugin docstring; CODEOWNED law amendments AGENTS.md §59, §64, §69, §76–§81 +
  ADR 0003. `.github`: ADR-053 status line; ruleset README vs workflow comments contradiction.

## Guardrails
- Every behaviour change ships `shadow` → gate → `on`, with existing kill switches; any
  doubt resolves to execute.
- No test skipped, weakened or reclassified to get green; merge-group full run and nightly
  full suite remain the completeness authority.
- No ruleset, required-context, or secret-plane change. No collision with CORE-SONAR wiring.
- At execution start: record the three founder decisions in governed memory.

## Verification
- Per lane: targeted tests for touched tools/actions/workflows
  (`tests/tools/test_receipt_reuse.py`, `test_pr_test_scope.py`, `test_analyze_receipt.py`,
  `tests/actions/test_repository_verification_*`, `tests/workflows/test_org_ci_*`,
  `test_promotion_canary.py`, `test_nightly_sink.py`); full suites are CI's.
- Promotion canary legs for a reused-unit run and a failed-then-fixed run.
- Shadow counters at zero for the gate window before each `on`.
- L8 table produced from `ci_execution_report` for every wave; campaign closes only when all
  17 repos are either activated or recorded with a named, evidenced blocker.

## Not verified
Live rulesets beyond Cursor-Governance; whether Analyze runs on `.github`; Analyze
scoped-vs-full on recent PRs; per-directory test durations; whether the org catalog validator
accepts a new family; local Core checkout vs remote `main`.

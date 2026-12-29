# P2 L-K: require Core's check again (decided, not live)

Campaign CI-SELECTIVE-REUSE-01, phase P2-REUSE-ACTIVATION. In this file "the
required check" is `.l9/org-runtime-contract.yaml`
`entrypoint.required_check.name`.

## Decision

Founder, 2026-12-22: Core's check, as it runs today, is to be required again on
every repository. On a pull request and a merge group it is test-free
(`docs/test-phase-nightly.md`): the scanners and CodeQL on what the change
brings in, and `make setup`, `make validate`, `make check`.

This supersedes FO-11 as `CI-RECEIPT-INTEGRITY.md` § Merge protection records it
("will not restore it"), which removed the workflow rule and the check on
2026-12-21.

**Status: recorded, not live.** Org ruleset 21895545 was read on 2026-12-22
(`updated_at` 2026-12-21T10:45:07Z). It is active and requires a pull request,
but it has no required workflow and an empty required-check list. No agent
edits it; the operator applies the recorded file.

The recorded file carries the approved state once `Quantum-L9/.github`#441
merges. On 2026-12-22 #441 is open (head `61b0f3a5`), and the file on `.github`
main (`1eeddcc0`) is the old record: it excludes `.github`, has no pull-request
rule and an empty bypass list.

## Preflight, 2026-12-22

`org-ci.yml` cannot be dispatched for a consumer revision: a dispatch judges
Core itself, and the ruleset never runs it on a push. The evidence is therefore:

- **28 repositories in the nightly:** nightly full-suite run 51031810112
  (Core `f0a4e02d`, the revision `org-ci.yml` still pins). Each leg runs the
  same verification action on the repository's default-branch head, in the order
  setup, validate, check, test, and its receipt records each phase.
- **Core:** Organization CI run 51099537313.
- **Everything else:** whether the default branch holds
  `.l9/repo-workflow.json`, and the last Organization CI run on a pull request.

The scanners and CodeQL judge only what a change brings in, so a default-branch
head cannot predict them.

The step `Judge pull-request test expense` (`tools/pr_expense_guard.py`) runs on
a pull request and a merge group but not in the nightly, so the nightly evidence
says nothing about it. It reads every pull-request workflow in the repository,
not only the change, so a default-branch head does predict it. Its results are
under "Expense judge" below.

### Red on day one: 28 repositories

**One fails the expense judge:** Cognitive.Engine.Graphs, at `7d8a01fa`. The
judge returns `UNKNOWN_SCRIPT` and exits 1: `node-seam-acceptance.yml` runs
scripts from checkouts it makes in subdirectories
(`constellation-gate/tests/e2e/seam/run_live_seam.sh`,
`_siblings/Cognitive.Engine.Graphs/tools/deps/install_locked.sh`), and those
paths do not exist in the repository's own tree. `d5222ca2`, before
Cognitive.Engine.Graphs#858 (merged 2026-12-22T20:09:07Z), passes. Every pull
request there fails until that workflow or the judge changes. Its nightly leg
passed setup, validate, check and test at `0cb11b49`.

**27 have no contract.** Failing step: `Enforce repository verification`, with
"contract; required mode and .l9/repo-workflow.json absent". Core's
`run-repository-verification/contract-policy.json` lists each of them in
`required_repositories` (projected from the registry, where each is
`lifecycle: current`), and none has a contract. **Every pull request in them
fails, whatever it changes.**

| Evidence | Repositories |
|---|---|
| Observed failing: nightly leg, same action and policy | Quantum-Website-Cursor |
| Default-branch tree read, file absent | IB-IdentityOS, infisical-config, l9-cto, l9-dependency-template, l9-devpack-compiler, l9-goose, l9-node-chain-of-search, venture-forge-toolbox |
| Code search finds no contract; the repository is indexed | clawdbot, DeckhouseOdoo, emma_v1.0, Governance-Active, igorbot, L9-Prompt-Generator, L9_Original_Repo, l9-wip, odoo-enterprise, quantum-dashboard, safehavenrr-site, SM-MicroBidLocal, SustainabilitySolutions1 |
| Code search finds no contract; not confirmed to be indexed | Deckhouse, IB-Founderos-Runtime, l9-codegen, openclaw, platform-state-service |

Pushed to since 2026-12-13, so in use: safehavenrr-site, l9-wip,
Quantum-Website-Cursor, SustainabilitySolutions1, infisical-config, l9-goose.

### Green: 27 repositories

Core passed at the head of the pull request merged as `749e823`. The other 26
passed setup, validate and check. The last column is the nightly test phase,
which does not decide a pull request.

Head unchanged since the nightly:

| Repository | Judged | Head | Nightly tests |
|---|---|---|---|
| .github | `1eeddcc0` | `1eeddcc0` | pass |
| Gate_SDK | `8cbbf01e` | `8cbbf01e` | pass |
| l9-assurance | `b5bb3104` | `b5bb3104` | pass |
| l9-ci-debt-lsp | `f6995a65` | `f6995a65` | pass |
| l9-ci-sdk | `85b47988` | `85b47988` | pass |
| l9-conformance | `f7d144a9` | `f7d144a9` | pass |
| l9-harness | `e37ed72c` | `e37ed72c` | pass |
| l9-node-template | `3a03fb13` | `3a03fb13` | pass |
| l9-observability-core | `3f2947a5` | `3f2947a5` | pass |
| l9-pr-repair | `f5e2549a` | `f5e2549a` | pass |
| SEO-Bot | `67866372` | `67866372` | pass |
| Website-Bot | `8151accd` | `8151accd` | fail |

Head moved since the nightly, so the current head itself is not judged:

| Repository | Judged | Head | Nightly tests |
|---|---|---|---|
| Constellation.Gate | `5c891df5` | `8a3e7801` | pass |
| Cursor-Governance | `520caeed` | `8759f8c6` | pass |
| Enrichment.Inference.Engine | `bff4c90f` | `544fd794` | pass |
| l9-ci-debt-intelligence | `3e3c1962` | `1186fd1f` | pass |
| l9-ci-debt-resolver | `7bb83f41` | `8afaa293` | fail |
| l9-graphiti-memory | `a6ac6848` | `5b8f1943` | pass |
| l9-meta-injector | `e2160040` | `cd5fcc21` | pass |
| l9-semantic-compiler-engine | `bcc4686d` | `d2488487` | pass |

Private, current head not read in this session:

| Repository | Judged | Head | Nightly tests |
|---|---|---|---|
| l9-cognitive-runtime | `8bc2643c` | not readable here | pass |
| l9-constellation-ingest | `a150effa` | not readable here | pass |
| l9-constellation-topology | `4f82492c` | not readable here | pass |
| l9-deploy | `bf309fcb` | not readable here | fail |
| l9-repo-template | `1e6483ef` | not readable here | pass |
| l9-state | `4737799d` | not readable here | pass |

### Not judged at a current head: 6 repositories

These have a contract but no nightly leg. The evidence is the last Organization
CI run on a pull request, when the check was still required.

| Repository | Last run | Result |
|---|---|---|
| IdeaOS | 50412294475, 2026-12-18 | pass |
| L9-Ops-MCP | 49208582590, 2026-12-14 | pass |
| l9-feedback-gateway | 50699803240, 2026-12-21 | pass |
| LLM-Router | 49272253433, 2026-12-14 | pass |
| Mack-5.0 | 49726784840, 2026-12-16 | pass |
| SplitWisely.ai | 49220050582, 2026-12-14 | pass |

### Expense judge

`judge()` from Core main `5cbc3952`, event `pull_request`, with the scope policy
of the pinned action (`f0a4e02d`), run on 2026-12-22 on the default-branch head
of each repository that has a contract and could be read: 22 of 34. Event
`merge_group` gives the same result for all 22. These heads are newer than some
in the tables above.

| Result | Repositories and heads |
|---|---|
| Fail, `UNKNOWN_SCRIPT` (1) | Cognitive.Engine.Graphs `7d8a01fa` |
| Pass, `BOUNDED_FAST` (18) | .github `1eeddcc0`, Constellation.Gate `2a6b9e5d`, Cursor-Governance `16b6aa22`, Enrichment.Inference.Engine `72a394a7`, Gate_SDK `8cbbf01e`, l9-assurance `b263bf76`, l9-ci-core `5cbc3952`, l9-ci-debt-intelligence `e39c23e8`, l9-ci-debt-lsp `44dbd999`, l9-ci-debt-resolver `d82f2f60`, l9-ci-sdk `2bb8fb29`, l9-graphiti-memory `15e79d78`, l9-harness `214015af`, l9-observability-core `3f2947a5`, l9-pr-repair `50fe6d66`, LLM-Router `d6a685b2`, SEO-Bot `67866372`, Website-Bot `8151accd` |
| Pass, `NOT_APPLICABLE` (3) | l9-conformance `f7d144a9`, l9-node-template `1e9838f3`, l9-semantic-compiler-engine `d2488487` |
| **Not read:** no access from this session (12) | IdeaOS, l9-cognitive-runtime, l9-constellation-ingest, l9-constellation-topology, l9-deploy, l9-feedback-gateway, l9-meta-injector, L9-Ops-MCP, l9-repo-template, l9-state, Mack-5.0, SplitWisely.ai |

The 12 that could not be read may hold another failure of this kind. The
evaluate step below shows it.

## Operator steps

28 repositories would be red, so evaluate first. In evaluate mode GitHub runs
the workflow and reports the result without blocking, and a pass there still
counts once the rule is active. It needs GitHub Enterprise.

1. Merge the `Quantum-L9/.github` record, #441 (`rulesets/`). Steps 3 and 5 use
   that file; before the merge it is the old record.
2. The administrator bypass stays (founder decision 2026-12-22). With #441 the
   record carries the live entry, `OrganizationAdmin`, `always`, so applying it
   changes nothing there. Org law as written does not admit it: L9-ORG-013 allows only
   break-glass, and it is critical, so it cannot be exempted. Amending that rule,
   or dropping the entry later, is an open owner decision; it does not block the
   steps below.
3. From a `Quantum-L9/.github` checkout, add an evaluate copy beside the live
   ruleset. The live one is not touched:

   ```bash
   jq '.name += " (evaluate)" | .enforcement = "evaluate"' rulesets/l9-canonical-ci-required.json | gh api -X POST orgs/Quantum-L9/rulesets --input -
   ```

4. Read Organization settings, Rules, Insights after a day of pull requests.
   Give each red repository in use a contract, and archive or retire in the
   registry the ones that are not. Cognitive.Engine.Graphs needs its workflow or
   the judge changed instead.
5. Apply the record, then delete the evaluate copy in the same settings page:

   ```bash
   DRY_RUN=0 bash scripts/apply-rulesets.sh
   ```

   On an Enterprise plan the script also applies the two advisory rulesets, in
   evaluate mode.
6. Tell the P2 lane the rule is live. It then checks three consumer pull
   requests for a run of the check that was required, and records the run ids
   here.

## After apply

NOT RUN. Waits for step 6.

## Reconciliation, 2026-12-26 (L9-CI-CORE-SDK-OPERATIONAL-CONSUMPTION-01)

Read on 2026-12-26 through `repos/Quantum-L9/<repository>/rules/branches/main`.
Nothing here was applied; rulesets stay the operator's.

**What changed since this file was written.**

- `Quantum-L9/.github`#441 merged on 2026-12-24T23:41:51Z. Operator step 1 is
  done.
- **The merged record does not carry the administrator bypass.** Step 2 above
  says it does; that was true of #441's head on 2026-12-22 and stopped being
  true in its remediation commit `5896859`. The record on `.github` main has
  `"bypass_actors": []`, because org policy 4.1.0 admits no standing entry.
  Live 21895545 still carries `OrganizationAdmin`, `always`. **Applying the
  record as merged removes that entry.** `Quantum-L9/.github`#453 (policy
  4.2.0, standing entry `SBE-001`) is the amendment that would keep it. It is
  open and waits for the owner. Decide #453 before step 5.
- **A second organization ruleset is live: 30479387**, created
  2026-12-25T05:05:57Z. It carries a `workflows` rule for `org-ci.yml` at
  `refs/heads/main` and requires the required check, with
  `strict_required_status_checks_policy: false`. It is present on l9-ci-sdk,
  l9-semantic-compiler-engine and Cursor-Governance, and absent on l9-ci-core
  and l9-ci-debt-lsp. Its name and full target list cannot be read from an
  agent session. No file in Core or `.github` records it.
- **Ruleset 21895545 is unchanged:** active, a pull-request rule, no
  `workflows` rule, an empty check list (`updated_at` 2026-12-21T10:45:07Z).
- **Core `main` is bound by neither.** The control-plane attestation has failed
  on every push and schedule since its last pass, run 50706035118 on
  2026-12-21T01:13:34Z. Latest: 51912197590. Item: #771.

**Day-one preflight, refreshed for what an agent session can read.** Of the 60
repositories in `contract-policy.json` `required_repositories`, 21 were
readable. 19 hold `.l9/repo-workflow.json` on the default branch. Two do not,
and every pull request in them would fail `Enforce repository verification`:
`l9-wip` and `odoo-enterprise`. The other 39 were not readable (state
unknown from here; the 2026-12-22 table above is their last evidence).

**Smallest safe path, for the operator.** Either path ends the same way; the
first exposes no repository that is red on day one.

1. Decide `Quantum-L9/.github`#453.
2. Bind Core `main` first. In Organization settings, Rules, Rulesets, open
   ruleset 30479387, add `l9-ci-core` to its target repositories, and turn on
   "Require branches to be up to date before merging" (the attestation's
   freshness rule accepts strict checks or a merge queue, nothing else:
   `.l9/release-plane.yaml` `admission_freshness`).
3. Verify. `[]` means the binding is not live:

   ```bash
   gh api repos/Quantum-L9/l9-ci-core/rules/branches/main \
     --jq '[.[].parameters | .workflows[]?.path, .required_status_checks[]?.context]'
   ```

   Then run `make attest-control-plane`, or wait for the next push to `main`;
   item #771 closes itself when the job passes.
4. Widen 30479387 to the repositories this file lists as green, or continue
   with the evaluate copy and step 5 above once the red repositories have a
   contract or are retired in the registry.

**Rollback.** Remove `l9-ci-core` from the ruleset's targets. Nothing in a
repository changes when the rule is added or removed.

**Expected effect on Core.** A pull request into Core `main` already runs
`org-ci.yml` natively; the rule makes its `analyze` job required and makes a
stale head unmergeable until it is updated.

## Expense judge, 2026-12-29

The Cognitive.Engine.Graphs failure under "Red on day one" is repaired in the
judge, not in that repository's workflow: `EXTERNAL_CHECKOUT` in
`docs/repository-execution-runtime.md`, AGENTS.md §105.

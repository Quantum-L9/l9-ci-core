# P2 L-K: require Core's check again

Campaign CI-SELECTIVE-REUSE-01, phase P2-REUSE-ACTIVATION. In this file "the
required check" is `.l9/org-runtime-contract.yaml`
`entrypoint.required_check.name`.

## Decision

Founder, 2026-12-22: Core's check, as it runs today, is required again on every
repository. On a pull request and a merge group it is test-free
(`docs/test-phase-nightly.md`): the scanners and CodeQL on what the change
brings in, and `make setup`, `make validate`, `make check`.

This supersedes FO-11 as `CI-RECEIPT-INTEGRITY.md` § Merge protection records it
("will not restore it"), which removed the workflow rule and the check on
2026-12-21.

**Status: recorded, not live.** Org ruleset 21895545 was read on 2026-12-22
(`updated_at` 2026-12-21T10:45:07Z). It is active and requires a pull request,
but it has no required workflow and an empty required-check list. No agent
edits it; the operator applies the recorded file.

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

### Red on day one: 27 repositories

Failing step: `Enforce repository verification`, with "contract; required mode
and .l9/repo-workflow.json absent". Core's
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

### Green: 28 repositories

Core passed at the head of the pull request merged as `749e823`. The other 27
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
| Cognitive.Engine.Graphs | `0cb11b49` | `d5222ca2` | pass |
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

## Operator steps

27 repositories would be red, so evaluate first. In evaluate mode GitHub runs
the workflow and reports the result without blocking, and a pass there still
counts once the rule is active. It needs GitHub Enterprise.

1. Merge the `Quantum-L9/.github` record (`rulesets/`).
2. The administrator bypass stays (founder decision 2026-12-22). The record now
   carries the live entry, `OrganizationAdmin`, `always`, so applying it changes
   nothing there. Org law as written does not admit it: L9-ORG-013 allows only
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
   registry the ones that are not.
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

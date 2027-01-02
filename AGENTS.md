# Agent Instructions — `l9-ci-core`

This file is the in-repo agent SSOT for the active L9 CI architecture.

Read before changing Core:

1. `.l9/architecture.yaml`
2. `.l9/ownership.yaml`
3. `.l9/org-runtime-contract.yaml`
4. `.l9/org-runtime-interface.yaml`
5. `.l9/sdk-compatibility.yaml`
6. `.l9/release-plane.yaml`

## 1. Cardinal architecture

`l9-ci-core` is the **central CI orchestrator** for Quantum-L9.

> A Quantum-L9 repository may describe itself, but it may not define how
> Quantum-L9 CI governs it.

The authority split is:

```text
GitHub organization rulesets
    ├─ target repositories
    └─ require Core's organization workflow
                 │
                 ▼
Quantum-L9/l9-ci-core
    ├─ orchestration
    ├─ central governance defaults
    ├─ permissions and trust boundaries
    ├─ SDK/tool version selection
    ├─ enforcement
    └─ publication
                 │
                 ▼
Quantum-L9/l9-ci-sdk
    ├─ repository capability detection
    ├─ provider execution
    ├─ canonical evidence/findings
    ├─ technical gate evaluation
    └─ deterministic projections
```

`Quantum-L9/.github` is **not** a CI distribution plane. Do not seed or sync L9
CI workflows or governance packs from it.

There is no separate `l9-ci-control-plane` in the active architecture.

## 2. Organization entrypoint

The organization enforcement source is:

`.github/workflows/org-ci.yml`

It declares:

- `pull_request` for normal required PR execution;
- `merge_group` for merge-queue execution;
- `workflow_dispatch` for controlled canaries;
- `workflow_call` only as a compatibility/test surface.

Normal organization enforcement is through a GitHub organization ruleset that
requires this workflow. Consumers do not copy it.

For direct ruleset events Core owns the event/profile mapping:

- `pull_request` → `pr_fast`
- `merge_group` → `merge`

Manual canaries default to `nightly`, which is advisory in the central defaults.

## 3. Consumer repository contract

A consumer repository may optionally contain `.l9/ci.json` using
`l9.ci-consumer/v1`.

The only allowed fields are:

```json
{
  "schema": "l9.ci-consumer/v1",
  "owner": "Quantum-L9/platform",
  "repo_class": "auto",
  "waiver_refs": []
}
```

`repo_class` is `auto`, `python`, or `typescript` and is only a consistency
assertion against SDK capability detection. It cannot enable a capability the
SDK does not observe.

Consumer metadata may never set:

- organization workflow source or revision;
- Core or SDK revision for required CI;
- provider enablement or requiredness;
- `blocking` / `advisory` / `shadow` / `disabled` mode;
- tool versions;
- workflow permissions;
- organization policy;
- required checks.

Unknown metadata fields fail closed.

## 4. Central governance

The standard organization governance bundle is shipped with the pinned
`resolve-governance` action under:

`.github/actions/resolve-governance/defaults/`

Exactly six documents are permitted:

- `execution-profiles.yaml`
- `rule-modes.yaml`
- `provider-requiredness.yaml`
- `quality-thresholds.yaml`
- `waivers.yaml`
- `promotion-policy.yaml`

`resolve-governance` uses `@core-defaults` for the normal organization path.
The consumer checkout is not expected to contain `.github/governance` or a
copied Core defaults directory.

A repository may reference a centrally issued waiver ID in `.l9/ci.json`; the
reference is valid only if the central waiver registry says that waiver applies
to the repository/ref/profile/provider. A consumer cannot mint a waiver.

## 5. Core ⇄ SDK boundary

Dependency direction is one-way:

`l9-ci-core → l9-ci-sdk`

Core must not implement SDK-owned semantics.

Core owns:

- GitHub Actions topology and permissions;
- exact-revision checkout;
- immutable SDK provisioning and compatibility probing;
- central execution/profile/provider governance;
- exact CI tool pins;
- the single toolchain-version authority,
  `.github/actions/install-consumer-ci/toolchain-lock.json`, every Core copy of
  which is test-bound to it;
- the consumer-facing Biome check (`install-biome`, `run-biome-check`) and
  advisory toolchain-alignment reporting (`check-toolchain-alignment`);
- artifact routing, retention, and publication;
- organization enforcement of the SDK technical gate.

SDK owns:

- repository capability detection (`l9-ci providers detect`);
- provider execution and provider-native parsing;
- canonical evidence/findings and identity;
- canonical bundle validation;
- technical gate evaluation;
- agent-review and SARIF projections.

`gate evaluate` is a **technical SDK gate**, not the final organization
Assurance decision. The future constellation boundary is: SDK observes,
Assurance decides, Core publishes/enforces the authoritative decision.

## 6. SDK pinning

`.l9/sdk-compatibility.yaml` is the only Core compatibility allowlist.

SDK revisions must be full 40-character commit SHAs. Floating refs, branches,
tags, short SHAs, and unlisted revisions are refused.

Compatibility selection has no ambient package bootstrap. `provision-sdk` parses
the bounded compatibility manifest with the Python standard library, verifies
the selected checkout's `requirements.txt` digest, and installs only a
Core-owned, platform-specific wheel closure with `--require-hashes` and
`--only-binary :all:`. Never install the SDK checkout requirements file. Generate
locks with `.github/actions/provision-sdk/lock_runtime.py`; land lock and manifest
support before a successor commit activates new workflow pins.

The active Core path requires these SDK capabilities, including:

- `providers detect`
- `semgrep run`
- `gate evaluate`
- `bundle validate`
- `bundle project-agent-payload`
- `bundle project-sarif`
- `compatibility check`

When an SDK candidate is promoted, update the compatibility manifest only after
its public contract and tests prove the required surface.

## 7. Workflow inventory

`tests/workflows/test_phase_scope.py` locks the workflow inventory.

The central public organization surface is `org-ci.yml`.

Other reusable workflows remain implementation, compatibility, or historical
surfaces until separately retired. Do not create a new consumer distribution
path or another organization entrypoint as an opportunistic change.

Legacy copy-first surfaces under `docs/templates/`, `presets/`, starter
workflows, and `skills/l9-ci-activation*` are frozen. They receive no new
features and should be removed after the central required-workflow canary is
proven. Do not distribute them from `Quantum-L9/.github`.

## 8. Cross-repository execution rules

A ruleset-required workflow executes against a consumer repository checkout.
Therefore:

- Core composite actions referenced from the central workflow use fully
  qualified immutable Core SHAs.
- Never assume a Core repository file exists in `GITHUB_WORKSPACE`.
- Data that is part of Core policy must ship inside the pinned Core action or
  be produced by Core itself.
- Consumer-relative paths must remain inside `GITHUB_WORKSPACE`.
- External actions are SHA-pinned.
- The integrity checker scans workflow and composite-action `.yml` and `.yaml`
  recursively; every remote `uses:` edge is a full lowercase commit SHA.
- Composite actions are local leaf adapters and may not nest a remote
  `Quantum-L9/l9-ci-core` action edge.
- Never use floating `@main` references.

## 9. Publication and failure semantics

A technical finding and an infrastructure/contract failure are not equivalent.

- `blocking`: a non-passing SDK technical gate fails the required workflow.
- `advisory`: findings are visible without blocking; contract/infrastructure
  failures remain fatal.
- `shadow`: retain evidence without treating it as a required decision.
- `disabled`: provider is not invoked.

The publication job must execute with `always()` after an enabled analysis so a
blocking failure still produces the failure publication. Never derive a green
publication solely because a scanner process was allowed to exit zero.

## 10. MANIFEST.sha256

`MANIFEST.sha256` is not a required tracked ledger. Do not add one, and do not
regenerate digest entries as a merge requirement. §10.1 records the retirement.

### 10.1 Retired (2026-10-20) — supersedes §10 above and the manifest sentence in §14

`MANIFEST.sha256` is no longer tracked and no acceptance path verifies it.
Every concurrent pull request rewrote adjacent lines of the digest ledger, and
the resulting merge conflicts outweighed what it added on top of SHA-pinned
actions and the hash-locked toolchain. `L9_MANIFEST_CHECK` is now opt-in:
`L9_MANIFEST_CHECK=1` makes `core-validate` and
`tests/tools/test_manifest_integrity.py` verify a locally generated manifest
during a salvage or bisect. The `manifest-integrity` companion rule and the
manifest entries of the other companion rules in `.l9/core-repo-policy.json`
are gone; the `self-ci.yml` reconciliation-hints step is gone. Do not
reintroduce a tracked digest ledger as a merge requirement.

## 11. Repository execution runtime

The repository execution contract is `.l9/repo-workflow.json`, validated by
`.l9/repo-workflow.schema.json`.

Before declaring a Core change complete:

1. `make validate`
2. `make change-policy`
3. `make check`
4. `make test`
5. `make agent-check`

`make test` is `repo-test`, the explicit PR unittest subset. `make test-deep`
is the full `unittest discover` over `tests/`.

The repo-local runtime preserves:

- evidence emission;
- argv-only command execution;
- toolchain resolution through the workspace interpreter: `commands.check` and
  `self-ci.yml`'s lint job both run ruff and mypy as `python -m <tool>`, so
  `PATH` cannot decide which code the gate executes, and
  `tools/check_toolchain_versions.py` runs first in each to assert the
  resolved versions against `toolchain-lock.json`, the canonical version
  owner. It also resolves each module under the gate's own `sys.path` — `-m`
  puts the working directory first, so metadata proves what is installed, not
  what would be imported. `make setup` alone does not remediate a shadowed
  `PATH`: installing the pin and resolving it are different problems. See
  `docs/repository-execution-runtime.md`;
- deterministic change-policy behavior;
- non-mutation of the worktree during validation;
- single-flight locking (`reconcile` is the one remaining mutating target);
- generated-facade parity between `Makefile` and `tools/l9_make/Makefile.template`;
- the Core → SDK dependency boundary.

Cursor-Governance owns, and this runtime must not reimplement:

- branch publication policy;
- protected-branch publication denial;
- push semantics;
- pull-request creation and reuse;
- publication single-flight and overlap policy;
- publication remediation.

A change duplicating SDK behavior is invalid even if functional tests pass.
A change reintroducing publication into this runtime is invalid for the same
reason: it would recreate a second publication authority.

### The generated adapter and local extension layers

The root `Makefile` is generated by `tools/l9_make` from
`tools/l9_make/Makefile.template`; it owns only the universal bootstrap
vocabulary and Governance delegation.
`tools/l9_make` validates the authoritative `l9.make-plan/v1` schema and
renders deterministic `Repo.mk` output from a resolved capability plan.

`tools/l9_repo/Makefile.template` is a byte-identical compiler-generated
compatibility projection retained only for the currently pinned Organization CI
action. It is not source authority and must be rendered and checked together
with `Makefile`; remove it only when the CI pin advances.

Standard capability names are `doctor`, `setup`, `build`, `lint`, `test`,
`validate`, `package`, `generate`, `benchmark`, `status`, and `clean`; inspect
their explicit `supported`, `not_required`, or `unsupported` state with
`make capabilities`. `make check` is a documented compatibility alias during
the V2 migration. `NOT_REQUIRED` returns zero and `UNSUPPORTED` returns two.
Never silently omit a known standard capability.

`Repo.mk` is generated and must never be hand-edited. `Repo.local.mk` is an
optional repository-authored extension layer; when present, it may add
Core-native extensions but may not override a generated or universal target, a
reserved Governance target, `pr`, `push`, `release`, or `deploy`. Neither layer
may implement organization governance. The generated `Repo.mk` include is
mandatory; a missing optional local extension is valid for a newly adopting
repository. If either generated artifact drifts, run
`python3 -m tools.l9_repo reconcile`; use `make make-render` for the explicit
two-artifact render, and `make make-check` to verify schema, rendered bytes, and
local-layer ownership.

The Core compiler does not detect repository capabilities, infer languages, or
consume a provider at render time. The permanent downstream plan path is
`.l9/make-plan.json`, but it remains unavailable until the SDK/Core owner
approves a versioned immutable envelope. Until then, no hand-authored plan may
pretend to be SDK evidence; this Core reference uses its checked-in plan only.
Governance verbs (`make start`, `make pr`, `make workspace-clean`,
`make wiring-check`) route only to the `l9` dispatcher.

### The contract shape is pinned

`.l9/repo-workflow.json` still declares `push` and `pull_request`. No code path
reads them except `pull_request.base`, which survives as the comparison ref.
They stay because `org-ci.yml` pins `run-repository-verification@<sha>` to a
Core checkout whose validator requires them and rejects an unknown
`repository.default_branch`. **Do not remove them, and do not add
`default_branch`, until that pin advances** — either change fails organization
CI. See `docs/repository-execution-runtime.md` for the removal trigger.

## 12. Release plane

Contract: `.l9/release-plane.yaml` (`l9.release-plane/v1`), asserted by
`tests/workflows/test_release_plane.py`. Runbook: `docs/release/README.md`.

- **`main` is the production CI runtime.** The GitHub organization ruleset
  binds governed repositories to `Quantum-L9/l9-ci-core` / `main` /
  `.github/workflows/org-ci.yml` directly. A merge to `main` is production
  for the next governed `pull_request` or `merge_group` evaluation. Nothing
  is propagated to or pinned in a consumer.
- **Releases are immutable audit anchors** (`vMAJOR.MINOR.PATCH`): audit,
  provenance, rollback identity, release notes. They carry no runtime
  authority and distribute nothing.
- **No moving major release alias.** Core releases never create or move
  `v2`. `refs/tags/v2` is a mutable compatibility tag, not a Core release;
  it serves `install-consumer-ci@v2` and the narrowly declared optional
  Cognitive Runtime release integration, and is moved only by
  `tools/publish_consumer_ci_tag.sh` after review.
- **The release gate reads the version from `.l9/repo-spec.yaml`.** Do not
  hard-code a release number in `release-validation.yml`.
- **Ruleset events are `pull_request` and `merge_group` only.** Core's
  native `push` trigger is not organization-wide push fanout.
- **SDK promotion is one governed Core PR** editing
  `.l9/sdk-compatibility.yaml` at an exact 40-character SHA. Never a
  downstream change.
- **A tool-version bump is one human pin-file PR** editing
  `toolchain-lock.json` together with its test-bound copies and any new
  `install-semgrep` / `install-biome` lock file. Merging it is production for
  `org-ci.yml`; `tools/publish_consumer_ci_tag.sh` then moves `v2` for
  `install-consumer-ci@v2` users. No Dependabot entry maintains the lock.
- The L9-ORG-008 clarification (ruleset source-branch binding is not a
  reusable-workflow `@main` reference) is recorded in the contract as a
  proposal. It is organization law only once Cursor-Governance records it.
- **One writer per tag namespace.** `release_writers` in the contract names
  the single authorized writer for exact `vX.Y.Z` releases
  (`docs/release/tag-and-release.sh`) and for the transitional `v2` installer
  tag (`tools/publish_consumer_ci_tag.sh`); neither may mutate the other's
  namespace. `tools/check_release_writers.py` (`make check-release-writers`,
  and part of the `unittest` suite) proves it. Do not add a second executable
  surface that creates, moves, or pushes either namespace.
- **Live GitHub state is attested, never assumed.**
  `tools/verify_control_plane.py` (`make attest-control-plane`, workflow
  `.github/workflows/control-plane-attestation.yml`) compares GitHub against
  `core_main_protection`, `production.source`, and `core_release.immutable`
  in the contract. It is read-only — only `GET` requests, and it mutates no
  ruleset, branch, setting, release, or tag. `UNKNOWN` is not `PASS`: report
  what it reported, and never restate an unverified state as confirmed.
- **External action pin discovery covers `.yml` and `.yaml`.** GitHub loads a
  workflow or composite action from either spelling; do not add a second
  discovery mechanism that reads only one.

<!-- BEGIN L9 FORMATTER OWNERSHIP (generated — do not edit) -->

## Formatter ownership

Workspace class: `biome_default` — Default for every governed workspace: Biome owns JS/TS/JSON, VS Code JSON language features owns JSONC (the Biome extension cannot format jsonc), Ruff owns Python, Prettier owns Markdown (format-on-save off so governance docs do not churn).

Exactly one formatter owns each language. Do not reformat a file with a tool other than its owner, and do not add config for a competing formatter: the result is a diff that churns on every save.

| Languages | Owner | Note |
|---|---|---|
| `javascript`, `javascriptreact`, `typescript`, `typescriptreact`, `json` | **biome** | bound by the governed IDE profile |
| `jsonc` | **vscode-json** | bound by the governed IDE profile |
| `python` | **ruff** | bound by the governed IDE profile |
| `markdown` | **prettier** | bound by the governed IDE profile |

Generated from `environment/ide/policy.json` in the governance clone by `ops/scripts/adapters/agentdocs.sh`. Edit the policy, not this block.

<!-- END L9 FORMATTER OWNERSHIP -->

## 13. Repository contract admission (2026-10-15)

`.github/actions/run-repository-verification` is the organization admission
point for `.l9/repo-workflow.json` and owns three decisions; see
`docs/repository-execution-runtime.md` § Organization admission of repository
contracts.

- Contract generation is classified by Core: a `schema` key means Repository
  Execution V2, validated only by `tools/l9_repo/contract.py`; it never falls
  through to V1. Do not add a second V2 validator.
- A V2 consumer is admitted only with a byte-exact `make-v1` facade and an
  unconditional `Repo.mk` ABI, verified before any phase runs.
- Whether a contract is required is `contract-policy.json` in the pinned
  action, keyed by `github.repository`. Never add an action input, consumer
  metadata field, or contract field that selects or weakens the mode.
- (2026-10-20) "Unconditional `Repo.mk` ABI" includes implementation, not
  only declaration: each required leaf must carry an unconditional recipe or
  prerequisite. A bare `.PHONY` leaf with neither, or one whose only recipe is
  inside a conditional, exits zero without doing anything and is rejected at
  admission. This remains structural; proving that a recipe did real test
  work is a separate Core enforcement concern, never a `Repo.mk` text rule.

## 14. Repository Execution V2 (2026-09-25) — supersedes §11 except its completion sequence

This section supersedes all of §11 except the completion sequence at its top
(`make validate`, `make change-policy`, `make check`, `make test`,
`make agent-check`) and the Cursor-Governance ownership list, which are
unchanged. Superseded in particular: the contract being "validated by
`.l9/repo-workflow.schema.json`", `commands.check`, the parity invariant
naming `tools/l9_make/Makefile.template`, "The generated adapter and local
extension layers", and "The contract shape is pinned". Toolchain resolution
through the interpreter now lives in `Repo.mk`'s `repo-check` leaf.

### The consumer contract

`.l9/repo-workflow.json` is the exact three-field Repository Execution V2
declaration and nothing else:

```json
{
  "schema": "l9.repo-execution/v2",
  "facade": "make-v1",
  "required_phases": ["setup", "validate", "check", "test"]
}
```

It carries no commands, no policy, and no metadata. Any additional field,
another schema, an unsupported facade, or a phase list that is not exactly
`setup, validate, check, test` in that order fails closed, both in the
organization admission bridge (`.github/actions/run-repository-verification`)
and in `tools/l9_repo`. `.l9/repo-workflow.schema.json` is retired; validation
is standard-library only.

### The Make ownership model

```text
Makefile   generated, Core-owned: the released make-v1 facade, byte-for-byte
           setup -> repo-setup   validate -> repo-validate
           check -> repo-check   test     -> repo-test
Repo.mk    repository-owned, hand-maintained, never generated or rewritten
```

`make-v1` is a real version: `tools/l9_repo/facades/make-v1.mk` is mapped
explicitly by `FACADE_TEMPLATES` in `tools/l9_repo/contract.py` and is
immutable once released. An incompatible facade change is `make-v2`, never a
silent edit of `make-v1`. The portable facade exposes exactly `help` plus the
four phases. It contains no publication or Governance target and no `l9`
dispatcher variable: Cursor-Governance owns its own commands, and
`l9-ci-core` does not proxy them. `Repo.local.mk`, the capability-plan
compiler (`tools/l9_make`), the generated `Repo.mk`, and the
`tools/l9_repo/Makefile.template` projection are retired.

`Repo.mk` must declare `repo-setup`, `repo-validate`, `repo-check`, and
`repo-test`, each `.PHONY`, and may not redefine a facade verb. `repo-test`
is the explicit PR unittest subset: `python -m unittest --verbose` of the
named modules, not `unittest discover`. It fails if any listed path is missing
or if collection is zero. `test-deep` is the full discover: `python -m
unittest discover --start-directory tests --pattern 'test_*.py' --verbose`.
Everything else in it is this repository's business: Core keeps `test-deep`,
`lint`, `doctor`, `clean`, `status`, `change-policy`, `agent-check`,
`core-validate`, `reconcile`, `attest-control-plane`, and
`check-release-writers` there as Core-local targets outside the portable ABI.
`python3 -m tools.l9_repo reconcile` regenerates only `Makefile`,
idempotently; it never writes `Repo.mk`. Its one widening is
`reconcile --facade <facade>`: it also rewrites the Core-owned contract when a
repository moves onto another released facade, and it refuses without writing
anything unless `Repo.mk` already implements that facade's leaves
(`docs/repository-execution-runtime.md` §make-v2).

### Core-local policy

Policy that is Core's and not a consumer's — the comparison ref, clean paths,
the reconcile lock, change gates and companion rules, agent-contract wiring,
evidence reporting, and authority paths — lives in
`.l9/core-repo-policy.json` (`l9.core-repository-policy/v1`). `make validate`
runs the portable V2 validation (`validate`) and then `core-validate`, which
adds contract wiring and authority-path checks. The checksum manifest is not
a required tracked ledger; `core-validate` verifies a locally generated
manifest only when `L9_MANIFEST_CHECK=1` (§10.1). The
Repository Execution V2 test suite is `tests/repo_execution/`; the
`repository-execution` change gate runs it whenever `tools/l9_repo/`,
`tests/repo_execution/`, `.l9/repo-workflow.json`, `.l9/core-repo-policy.json`,
`Makefile`, or `Repo.mk` changes.

### The V1 compatibility path

`RepositoryWorkflow` in `tools/l9_repo/__main__.py` is retained only for the
admission bridge, which delegates a repository still declaring
`schema_version: 1` to it in `migration` mode (§13). The bridge pinned in
`org-ci.yml` imports its *own* checkout's `RepositoryWorkflow`, so this bounded
executor takes effect for V1 consumers only once the pin advances to a
revision of this tree. It runs that contract's `commands` matrices argv-only
under the executable allowlist and nothing more; the superseded V1 structural
validation is retired with the compiler it depended on. Core itself is a V2
consumer.

## 15. Legacy surfaces retired (2026-10-22) — supersedes §7 paragraphs 3–4, the §2 trigger list, and the §9 publication-job sentence

The central required-workflow canary is proven: organization ruleset
`L9 canonical CI required` (id 21895545) has been `active` since 2026-08-31,
binding every governed repository's default branch to
`Quantum-L9/l9-ci-core` / `main` / `.github/workflows/org-ci.yml` with the
required check `Analyze (central Core)`, and that check has been green on
`pull_request` and `push` evaluations across the fleet. The copy-first
surfaces §7 froze are therefore removed rather than evolved:

- `presets/python`, `presets/typescript/.github`, `starter-workflows/`,
  `docs/templates/`, and `skills/l9-ci-activation*` are gone. Only the locked
  consumer Biome contract (`presets/typescript/biome.json`, `stamp.sh`)
  remains; see `docs/ACTIVATION.md` for how a consumer activates.
- The v1 reusable kernels `pr-pipeline.yml`, `pre-commit-ci.yml`,
  `nightly.yml`, `release-publish.yml`, `trio-governance.yml`,
  `scorecard.yml`, `sbom.yml`, and the consumer-concept `baseline-ratchet.yml`
  are deleted from `main`. A consumer that pinned one at a full SHA keeps
  resolving that revision; none may be referenced from Core again.
- The dead `.github/governance/` dogfood pack (which overrode `pr_fast` and
  `merge` Semgrep to advisory and was read by no runtime path) is deleted.
  The one governance pack is `.github/actions/resolve-governance/` (§4);
  `self-analysis.yml` resolves the same `@core-defaults` consumers get.
- `tests/workflows/test_phase_scope.py` locks the reduced inventory and
  asserts the retired names and trees do not return.
- Historical migration evidence (`docs/central-ci-bridge/`,
  `docs/org-runtime/baseline-inventory.md`, `docs/v1-compatibility.md`,
  `docs/pipeline-runs/`) is removed from the tree; git history keeps it.

§2 is corrected: `org-ci.yml` also declares a native `push` trigger, narrowed
at runtime to the repository's own default branch and resolved to the `merge`
profile (`.l9/org-runtime-contract.yaml`). §9's "publication job with
`always()`" describes `analyze-semgrep.yml` / `publish-analysis.yml`; the
required `org-ci.yml` surface is read-only on `pull_request` and its job
conclusion is the enforcement signal.

Still retained, deliberately: `security.yml` (dogfooded by
`self-security.yml`), `analyze-semgrep.yml` + `publish-analysis.yml` (the
self-analysis dogfood and the bounded Cognitive Runtime `v2` channel in
`.l9/release-plane.yaml`), and the Phase 2/4 reusable surfaces
`normalize-semgrep-report.yml`, `profile-normalize-semgrep.yml`,
`publish-sarif.yml` (declared capabilities of `.l9/publication-contract.yaml`;
retire them only with a contract change).

## 16. Enforcement capability and the pin-advance step (2026-10-22)

Organization CI is merge-blocking only where every layer says so: the
organization ruleset (`active`, strict required status checks — recorded as
code in `Quantum-L9/.github` `rulesets/l9-canonical-ci-required.json`), the
central rule mode (`blocking` for `pr_fast`/`merge`), the finding policy's
`mode` for the rule that fired, and the step that enforces the result. Before
this section the finding policy defaulted every Semgrep finding to `advisory`,
so "blocking mode" could never fail a job on a finding; the Biome check had
only an `advisory` mode; and repository verification tolerated an absent
contract everywhere. This section records the capability that closes those
gaps and the one step that activates it.

- `.github/actions/resolve-governance/semgrep-policy.yaml` (version 2):
  `defaults.mode: blocking`. A rule is advisory only by explicit entry with
  a `policy_key`, after org review; the entries and their reasons are in the
  file. Fleet evidence at the flip (latest `org-ci.yml` bundles): Core 1
  finding (the env-sourced-argv audit rule, classified advisory),
  `l9-ci-sdk` 0, `l9-deploy` 2 (`broad-except`, advisory),
  `l9-semantic-compiler-engine` 2 medium `insecure-hash-algorithm-sha1`
  findings that will block that repository's next evaluation unless fixed or
  classified. `sdk-contract-check.yml` now proves the blocking verdict end to
  end (`tests/workflows/test_sdk_contract_smoke_verdict.py`).
- `run-biome-check` defines `advisory` and `blocking`; `blocking` fails the
  step on findings after the record and summary are written, and
  infrastructure failures stay fatal in both. The mode is set in
  `org-ci.yml` by Core, never by a consumer (AGENTS-ADDENDUM.md).
- `run-repository-verification/contract-policy.json` enrols
  `Quantum-L9/l9-ci-core` in `required` mode: Core's own contract must be
  present, valid, and pass `make setup → validate → check → test`. The fleet
  default stays `migration`; a repository is enrolled by a Core PR once it
  declares the contract (`docs/ACTIVATION.md`).
- `docs/release/rulesets/core-main-protection.json` is the evidence-backed
  payload for the Core `main` ruleset `.l9/release-plane.yaml` expects
  (`pull_request` with code-owner review, strict required self-CI checks).
  Applying it is an organization-admin action; `make attest-control-plane`
  proves it.

### Activation is a pin advance

Composite actions and their bundled data reach the fleet only at the
revision `org-ci.yml` pins (§8). The changes above are therefore inert until
the pins advance to a `main` revision that carries them. The procedure is
one mechanical PR, after this section's change has merged:

```bash
python3 tools/advance_core_action_pins.py <merge sha of this change>
# and, in the same PR, switch run-biome-check to blocking:
#   org-ci.yml:  mode: advisory  ->  mode: blocking
python3 tools/advance_core_action_pins.py <merge sha> --check
make validate && make change-policy    # workflow gate + tests/workflows
```

`tools/advance_core_action_pins.py` rewrites only the SHA on
`uses: Quantum-L9/l9-ci-core/.github/actions/<name>@<sha>` lines, refuses
anything but a full lowercase SHA, and `--check` proves every Core action pin
is at one revision. Never pin a branch or tag; never advance to a revision
that is not an ancestor of `main`.

What stays advisory on purpose: toolchain-alignment reporting
(`check-toolchain-alignment`) — it reports consumer pin drift against the
lock and is a drift *report*, not a test of the repository. Promote it only
with a governed change to the action and this section.

## 17. Required repositories are a projection of the L9 registry (2026-11-02) — supersedes the §16 enrolment sentence

`run-repository-verification/contract-policy.json` `required_repositories` is
no longer enrolled by hand. It is a projection of the canonical L9 member list,
`semantics/repository_registry.yaml` in `Quantum-L9/.github`
(`l9.repository-registry/global@1`), where "a repository is a member because it
is listed here with a class_ref" and an unlisted repository has no implied
membership. Every member whose `lifecycle` is `current` is required;
`superseded` and `retired` coordinates are historical and are not. The policy's
`schema` and `default_mode` (`migration`, for non-members) are unchanged.

- Generate with `python3 tools/project_required_repositories.py --ref main`; it
  reads the registry over git at an exact commit, fails closed on any entry it
  cannot classify, and writes the policy plus
  `required-repositories.receipt.json` (source repository, path, commit,
  sha256, rule, members, members digest). The receipt is a non-canonical
  projection record; the registry stays the authority.
- `--ref <sha> --check` compares the shipped files with the registry at that
  commit; `--verify` checks offline that the policy list is exactly the
  receipt's members (`tests/tools/test_project_required_repositories.py`).
  Never hand-edit `required_repositories`: change the registry, then
  re-project.
- `required` admits only a valid V2 contract (§14) and fails an absent one.
  Projecting a member therefore makes its organization CI fail until it
  declares that contract. As projected from `Quantum-L9/.github@133f243`,
  33 members are required; at that time only Core declared V2.
- Activation is still the §16 pin advance, to the merge revision of the
  projection, never to an unmerged commit.

## 18. Fleet activation (2026-11-02) — the §16 pin advance, applied

`org-ci.yml`'s 16 Core action pins advance to `1bc4df6` (the merge of the
§17 projection, an ancestor of `main`), and `run-biome-check` switches from
`mode: advisory` to `mode: blocking`. What this makes live for every governed
repository's next evaluation:

- repository verification is `required` for every current member of the
  `Quantum-L9/.github` registry (33 at `133f243`): an absent or V1
  `.l9/repo-workflow.json` fails `Analyze (central Core)`. At activation only
  Core declared V2;
- Semgrep findings block by default (`semgrep-policy.yaml` v2);
- Biome findings block where a `biome.json`/`biome.jsonc` exists; a
  repository without one is not applicable, and infrastructure failures stay
  fatal.

`analyze-semgrep.yml`'s `install-semgrep` pin moves with it, to `1bc4df6`,
so every Semgrep-installing workflow keeps one locked install path
(`tests/workflows/test_workflow_toolchain_pins.py`); the action's bytes are
identical between `def55c5` and `1bc4df6`, so nothing it installs changes.

Prove the pins with `python3 tools/advance_core_action_pins.py <sha> --check`.

## 19. SDK `6d70e829` activation (2026-11-05) — the §16 pin advance, applied

Two-step promotion per §16, never to an unmerged commit. Step 1
(`0e23a1b`, PR #232) made `l9-ci-sdk` `6d70e829` the default compatible
revision in `.l9/sdk-compatibility.yaml` (bc678190 kept as the rollback) and
regenerated the provision-sdk runtime lock. This step activates it:

- `org-ci.yml`'s 16 Core action pins advance to `0e23a1b`, an ancestor of
  `main`, and its `sdk-revision` fallback moves from `bc678190` to `6d70e829`;
- `analyze-semgrep.yml`'s `install-semgrep` pin moves with it, to `0e23a1b`,
  keeping one locked Semgrep install path. Its bytes and `invoke-sdk`'s are
  identical between `1bc4df6` and `0e23a1b`, so nothing it installs changes.

Between `1bc4df6` and `0e23a1b` the only action changes are `provision-sdk`
(it now admits `6d70e829`) and `resolve-governance/semgrep-policy.yaml` v3
(PR #231: `python-logger-credential-disclosure` is advisory). What this makes
live for every governed repository's next evaluation:

- `l9-ci-sdk` `6d70e829` rulesets (its ADR-0018): AST-LOGGING-001/002/003
  match secret-like names in code positions, not message prose, and
  AST-ROUTING-004 reports outbound `/execute` dispatch, not a node's own
  ingress route. Detection of real secret logging and outbound dispatch is
  kept or widened;
- the format-string credential heuristic no longer blocks; its findings are
  still reported.

`publish-analysis.yml`, `publish-sarif.yml` and `normalize-semgrep-report.yml`
keep their own pins; they are not part of required Organization CI.

Prove the pins with `python3 tools/advance_core_action_pins.py 0e23a1b9404babacb87481289b694d860076d5f6 --check`.

## 20. SDK `d09d3963` activation (2026-11-06) — the §16 pin advance, applied

Two-step promotion per §16, never to an unmerged commit. Step 1
(`de4b514`, PR #235) made `l9-ci-sdk` `d09d3963` the default compatible
revision in `.l9/sdk-compatibility.yaml` (`6d70e829` kept as the rollback) and
regenerated the provision-sdk runtime lock (header only: `requirements.txt` is
byte-identical). This step activates it:

- `org-ci.yml`'s 16 Core action pins advance to `de4b514`, an ancestor of
  `main`, and its `sdk-revision` fallback moves from `6d70e829` to `d09d3963`;
- `analyze-semgrep.yml`'s `install-semgrep` pin moves with it, to `de4b514`,
  keeping one locked Semgrep install path. Its bytes and `invoke-sdk`'s are
  identical between `0e23a1b` and `de4b514`, so nothing it installs changes.

Between `0e23a1b` and `de4b514` the only action change is `provision-sdk` (it
now admits `d09d3963`). What this makes live for every governed repository's
next evaluation, from the `l9-ci-sdk` `d09d3963` rulesets (its ADR-0019):

- AST-LOGGING-001/002/003 stop reporting LLM token-usage counts
  (`tokens=total_tokens`, `prompt_tokens=...`) unless the name also carries a
  credential qualifier;
- the f-string form of L9-PYTHON-SQL-STRING-FORMAT is reported unless every
  interpolation is a proven string constant (UPPER_CASE names are not proof);
- AST-ROUTING-001/002 and AST-TRANSPORT-004 report dispatch to an L9
  node/peer/Gate destination or `/execute` route, including client instances,
  `url=` and put/patch/request/stream, instead of every requests/httpx post;
- AST-HANDLER-002 requires handler identity; AST-ROUTING-003 now matches
  `https://<host>.internal`.

Witness (rule, file and line, against `6d70e829`): the 26 SDK-rule false
positives that blocked `Enrichment.Inference.Engine` at `12d8b351` clear;
nothing else clears in Cognitive.Engine.Graphs, l9-ci-core, l9-ci-sdk or
l9-constellation-topology; two findings appear in
l9-constellation-topology `evidence/live-qualify-2026-08-02/run_gate_qualify.py`
(a raw dict posted straight to Gate `/execute`, already suppressed there for
AST-ROUTING-004 only). `python.lang.security.audit.insecure-file-permissions`
stays blocking: it becomes advisory only after the SDK's replacement rule
(L9-PYTHON-WRITABLE-FILE-MODE, l9-ci-sdk#109) is promoted and proven blocking.

`publish-analysis.yml`, `publish-sarif.yml` and `normalize-semgrep-report.yml`
keep their own pins; they are not part of required Organization CI.

Prove the pins with `python3 tools/advance_core_action_pins.py de4b5147f5ad97e9972ea584f078fcdad5f20a32 --check`.

## 21. Gate routing rules bind declared Constellation nodes only (2026-11-08) — amends §3 and §4

Organization CI ran the `l9-ci-sdk` Gate routing rules
(`l9_ci/rulesets/semgrep/python/l9-routing.yml`) as blocking on every governed
repository. Those rules enforce one obligation of the Quantum-L9/.github
ProductKind `node` (`semantics/product_kinds.yaml`, `l9.product-kinds/global@1`):
a node *forbids* `direct_peer_routing_when_gate_is_required` and *requires*
`gate_routed_inter_product_work`. A repository that is not a Constellation node
behind Constellation.Gate (Gate_SDK, Cursor-Governance, Core itself) carries no
such obligation, yet was failed by it.

- §3 is amended: `.l9/ci.json` may also carry `product_kind`, one of the
  admitted ProductKinds `node` or `dependency`. It is descriptive — a
  repository says what it is. An unadmitted kind (including the unresolved
  `sdk`), an empty string, or a non-string fails closed. Absent means not
  declared.
  *(2026-12-27, INFRA-SERVICE-READINESS-01: Semantic Foundation v3.64.0 also
  admits `website` and `service`. Both are accepted, and neither is bound to
  Gate, so each gets the scope of a `dependency`.)*
- §4 is amended: `resolve-governance` takes a `product-kind` input and emits
  `constellation-scope` (`node` | `non-node`). The Core-owned
  `.github/actions/resolve-governance/constellation-node-rules.json`
  (`l9.constellation-node-rules/v1`, beside `semgrep-policy.yaml`, so the
  exact-six `defaults/` rule holds) names the admitted kinds, the kind bound to
  Gate (`node`), the four routing rule IDs, and the `.github` commit whose
  ProductKind semantics it mirrors.
- A declared `node` receives `semgrep-policy.yaml` byte-for-byte: the routing
  rules block exactly as before. Every other repository receives the same
  policy with only those four rules classified `disabled` under policy key
  `routing.constellation-node-only`. They still run and are reported in the
  bundle; the SDK technical gate fails only on `blocking` findings. No other
  rule changes, and the scoped bytes are bound into `governance-digest`.
- A consumer still cannot select a mode: the mapping from kind to rules is
  Core's file, not the consumer's. Declaring `node` is the only way to receive
  the routing rules, so a Constellation node that has not declared it is not
  held to them — declaration is the node's obligation.
- Witness (`l9-ci-sdk` `d09d3963`, Core's `.l9/runtime/sdk/source` layout,
  `semgrep-policy.yaml` v3): Gate_SDK `main` produces 3 routing findings
  (`hardcoded-peer-node-url` ×2, `httpx-direct-node-dispatch` ×1); `gate
  evaluate` exits 1 under the node policy and 0 under the scoped policy.
- Tests: `tests/governance/test_constellation_scope.py` and
  `tests/governance/test_consumer_metadata.py`.

### Activation

This change is inert until the §16 pin advance, to its merge revision, which
also passes the declaration through in `org-ci.yml`:

```yaml
# resolve-governance step
product-kind: ${{ steps.consumer.outputs['product-kind'] }}
```

Order matters for nodes: once the pins advance, an undeclared node stops being
held to the routing rules. Constellation nodes (Enrichment.Inference.Engine,
Cognitive.Engine.Graphs, and every other repository behind
Constellation.Gate) add `"product_kind": "node"` to `.l9/ci.json` immediately
after the advance merges; before it, the field is an unknown key and fails
closed.

## 22. Constellation node scope activation (2026-11-08) — the §16 pin advance, applied

Two-step promotion per §16, never to an unmerged commit. Step 1
(`53d422d`, PR #237, §21) taught `resolve-consumer-metadata` to accept and
emit `product_kind` and `resolve-governance` to scope the Gate routing rules
to declared Constellation nodes. This step activates it:

- `org-ci.yml`'s 16 Core action pins advance to `53d422d`, an ancestor of
  `main`, and the `resolve-governance` step now passes
  `product-kind: ${{ steps.consumer.outputs['product-kind'] }}`;
- `analyze-semgrep.yml`'s `install-semgrep` pin moves with it, to `53d422d`,
  keeping one locked Semgrep install path.

Between `de4b514` and `53d422d` the only action changes are
`resolve-consumer-metadata` and `resolve-governance` (§21); `install-semgrep`,
`invoke-sdk` and `provision-sdk` are byte-identical, and the SDK revision
stays `d09d3963`. What this makes live for every governed repository's next
evaluation:

- `.l9/ci.json` may declare `"product_kind": "node"` or `"dependency"`; an
  unadmitted value fails the consumer-metadata step;
- a repository that declares `node` is held to the four `l9-routing.yml`
  rules exactly as before; every other repository receives them `disabled`
  (still run and reported, never blocking). Gate_SDK, Cursor-Governance and
  Core are not nodes and stop being failed by them.

Follow-up owed by every Constellation node behind Constellation.Gate
(Enrichment.Inference.Engine, Cognitive.Engine.Graphs, and the rest): declare
`"product_kind": "node"` in `.l9/ci.json`. Until a node does, it is not held to
the routing rules.

Prove the pins with `python3 tools/advance_core_action_pins.py 53d422d302f01484eac3202f89b90f34e2ec6ba8 --check`.

## 23. Semgrep policy v4 activation (2026-11-08) — the §16 pin advance, applied

`e69de8b` (PR #239) moved `resolve-governance/semgrep-policy.yaml` to version 4.
That version classifies the Semgrep audit rule `insecure-file-permissions` as
`advisory`. The rule flags `os.chmod` / `lchmod` / `fchmod` when the literal
mode satisfies `$BITS >= 0o650`. That is a comparison of size, not of
permission bits: owner-only `0o700` is reported as widely permissive while
`0o555` passes. It was the last blocking finding in Organization CI for
Quantum-L9/Enrichment.Inference.Engine (issue #287: `os.fchmod(stage_fd,
0o700)`, an owner-only staging directory). This step activates it:

- `org-ci.yml`'s 16 Core action pins advance to `e69de8b`, an ancestor of
  `main`;
- `analyze-semgrep.yml`'s `install-semgrep` pin moves with it, to `e69de8b`,
  keeping one locked Semgrep install path.

Between `53d422d` and `e69de8b` the only action change is
`resolve-governance/semgrep-policy.yaml`. Every other Core action is
byte-identical, and the SDK revision stays `d09d3963`. What this makes live
for every governed repository's next evaluation:

- `insecure-file-permissions` findings are still reported but no longer block.
  This includes the rule's bit-based stat-constant branches (`S_IWOTH`,
  `S_IRWXO`, …), which are reviewed per finding like the other advisory
  classifications. The blocking default is unchanged.

Prove the pins with `python3 tools/advance_core_action_pins.py e69de8b4bb4a1d0a732596ac968c22aadc483947 --check`.

## 24. Core-owned consumer files are stamped, and the live registry raises required mode (2026-11-13) — amends §3, §11/§14 tooling, §16 and §17

Decision record for campaign L9-NODE-PIPELINE-01 lane P1. Before this section
every Core-owned file in a newly born repository was hand-made: the V2
contract, the `make-v1` `Makefile`, the Biome trio, and `requirements-ci.txt`
copied from `toolchain-lock.json`. Core had no Python tooling preset, and a
repository became `required` only through a Core PR re-projecting §17 plus a
§16 pin advance.

### One stamp, one proof

`tools.l9_repo` gains `stamp`; `validate` gains the byte-identity proof. No
second tool.

```bash
python3 -m tools.l9_repo --workspace <consumer> stamp --profile <python|typescript|python+typescript>
python3 -m tools.l9_repo --workspace <consumer> validate
```

- Core-owned consumer files (closed set, `tools/l9_repo/stamp.py`): every
  profile writes `.l9/repo-workflow.json` and `Makefile`; `python` adds
  `requirements-ci.txt` (rendered from `toolchain-lock.json`; same pins and
  order as `install-consumer-ci/requirements-consumer-ci.txt`), `ruff.toml`,
  `mypy.ini`, `pytest.ini` from `presets/python-tooling/`; `typescript` adds
  `biome.json`, `.biomeignore`, `.editorconfig` from `presets/typescript/`;
  `python+typescript` is the union. Product-owned files (`Repo.mk`,
  `pyproject.toml`, `package.json`, source) are never written. The Python
  preset is standalone files because each tool reads them ahead of
  `pyproject.toml`; Core never edits a consumer's `pyproject.toml`.
- The directory is `presets/python-tooling/`, not `presets/python/`: the §15
  tripwires keep the retired copy-first `presets/python` tree from returning,
  and this tree holds configuration only, never a workflow.
- The stamp record is `.l9/core-stamp.json`, schema `l9.core-stamp/v1`:
  exactly `schema`, `core` (`repository: Quantum-L9/l9-ci-core`, 40-hex
  `revision`), `profile`, and `files` (each profile path → `sha256:<hex>`).
  `stamp` records the Core checkout's `HEAD` and refuses to run when any stamp
  source (`presets/`, `tools/l9_repo/`, `toolchain-lock.json`) differs from
  `HEAD`. It is idempotent; it overwrites a drifted Core-owned file.
- `validate` re-renders each recorded file from the Core checkout it runs
  from and fails on a differing byte, a missing file, or a record digest that
  does not match. A record from another Core revision is not itself drift:
  equal bytes are the proof, the revision is the attribution. A consumer
  without a record is validated exactly as before.
- Python preset policy is derived, not invented: `l9-repo-template` (the
  birth template, a required consumer) supplies Ruff line-length 100 and
  `E F B I UP` / ignore `E501`, a superset of Core's own `E4 E7 E9 F`; the
  interpreter target follows `toolchain-lock.json` (`py312` / mypy 3.12); mypy
  is `strict = True`, the L9 standard the template already runs. Core's own
  `ruff.toml` and `[tool.mypy]` are unchanged.

### Required mode without a hand edit

`run-repository-verification` resolves the mode as: the static projection
(§17) says `required` → `required`, with no network read; otherwise the action
reads `semantics/repository_registry.yaml` from `Quantum-L9/.github`
`refs/heads/main` over Git, and a repository the registry names with
`lifecycle: current` is `required`; otherwise `default_mode`.

- The key is the existing §17 rule, `lifecycle == current`. The registry has
  no birth/factory field and explicitly does not own `repository_birth_profile`
  (`does_not_own`); membership, not birth, is the obligation. A born node is
  `required` the moment its registry entry lands on `.github` `main`.
- The registry can only raise the mode; nothing in the consumer and no action
  input selects or lowers it. Matching is case-insensitive, like the static
  list.
- Fail closed: an unreachable, unparseable, or non-canonical registry fails the
  run as `infrastructure` (`contract-mode: unresolved`). The reader is standard
  library only, validates registry identity and every entry's `id`,
  `class_ref`, `lifecycle` and GitHub coordinate, and skips additional entry
  keys so an additive registry field does not break the fleet.
- The static projection and its receipt are kept: they are the audit trail and
  the no-network fast path. Re-projection remains the way to record a member
  in Core; it is no longer the way to make one required.

### Stamp drift mode

For a V2 consumer carrying `.l9/core-stamp.json`, after the contract, facade
and `Repo.mk` admission and before any phase runs:

| Mode | Stamp aligned | Stamp drift | Malformed record |
|---|---|---|---|
| `required` | pass | `fail`, `failure-kind: contract`, no phase runs | `fail`, `contract` |
| `migration` | pass | `::warning::` annotation per file; phases run | `fail`, `contract` |

`check-toolchain-alignment` stays advisory (§16); the blocking stamp check
lives where the mode is known.

### Activation

Inert until the §16 pin advance moves `org-ci.yml`'s
`run-repository-verification` pin to this change's merge revision. Stamp from
the revision `org-ci.yml` pins: organization CI compares bytes with that
revision. Tests: `tests/repo_execution/test_stamp.py`,
`tests/workflows/test_registry_required_mode.py`.

## 25. The stamp covers every CI-tool config, and stamp drift blocks in every mode (2026-11-14) — amends §24

Decision record for lane C1. §24 stamped Ruff, mypy, pytest, Biome,
`.editorconfig` and `requirements-ci.txt`. However, `toolchain-lock.json` also
pins the interpreter and pre-commit, and §24 let stamp drift through as a
warning in `migration` mode.

### Stamped files per profile

| Profile | Core-owned files |
|---|---|
| `python` | `.l9/repo-workflow.json`, `Makefile`, `requirements-ci.txt`, `.python-version`, `.pre-commit-config.yaml`, `ruff.toml`, `mypy.ini`, `pytest.ini` |
| `typescript` | `.l9/repo-workflow.json`, `Makefile`, `biome.json`, `.biomeignore`, `.editorconfig` |
| `python+typescript` | the union |

- `.python-version` is the lock's exact `python` (`3.12.14`).
- `.pre-commit-config.yaml` is rendered from the lock. It contains only
  `repo: local` hooks (`ruff check --fix`, `ruff format`, `mypy`, each
  `python -m <tool>`) with `language: unsupported`, pre-commit 4.4.0's name for
  `system`. `minimum_pre_commit_version` is the lock's `pre-commit`. No hook
  carries a `rev`, so the only tool versions are the ones `requirements-ci.txt`
  installs. The TypeScript profile has no pre-commit file because pre-commit is
  not part of its toolchain. Biome is checked centrally by `run-biome-check`.
- Semgrep is not stamped. Its rulesets belong to `l9-ci-sdk`, and their modes
  are `resolve-governance` data. Both run centrally in `org-ci.yml`, so a
  consumer Semgrep file would be a second source (L9-OWNER-001).
- Pyright is not stamped. The Python profile type-checks with strict mypy, and
  the lock pins no Pyright. Adding Pyright is a §12 pin-file change, not a
  stamp change.

### Drift semantics

`tools/l9_repo` `validate` and the organization admission bridge
(`run-repository-verification`) both fail on any stamp finding. That covers a
differing byte, a missing file, a record digest mismatch, and a profile file
absent from the record. They fail in every enforcement mode. Supersedes the
§24 table's `migration` warning row. A stamp record is the repository's own
claim that those files are Core's, so the claim is held to. A record that names
a file outside its profile, or no file at all, is malformed. A record from an
earlier Core revision that lacks a newly owned file is drift, not malformed:
re-stamp.

**Fleet safety:** a repository with no `.l9/core-stamp.json` is never
stamp-checked. Existing unstamped repositories see no change.

Re-stamp from the Core revision `org-ci.yml` pins:

```bash
python3 -m tools.l9_repo --workspace <consumer> stamp --profile <python|typescript|python+typescript>
python3 -m tools.l9_repo --workspace <consumer> validate
```

### Repository-specific settings

Not provided yet. A stamped file is the repository's whole policy for that tool,
so a product conforms to it. Examples are pytest `asyncio_mode` and extra
markers. A Core-owned overlay would change `l9.core-stamp/v1` and needs its own
decision; it is not built here.

### Activation

This change is inert until the §16 pin advance. The pin must be this change's
merge revision, never an unmerged commit. The `run-repository-verification`
pin at `e69de8b` predates §24, and pinning to `110f173` would reject an
expanded record as malformed. Run:

```bash
python3 tools/advance_core_action_pins.py <merge sha of this change>
python3 tools/advance_core_action_pins.py <merge sha> --check
```

Tests: `tests/repo_execution/test_stamp.py`,
`tests/workflows/test_registry_required_mode.py`.

## 26. Core owns every CI tool: lock, stamp, and the tool-ownership manifest (2026-11-14) — amends §5, §12, §24 and §25

Decision record for lane C2. Operator decision: `l9-ci-core` owns every CI
tool a repository uses, both the version (`toolchain-lock.json`) and the
config content (stamp profiles). A tool is locked only when Core runs it in a
workflow step or a stamped profile configures and runs it; a tool nothing
runs is not added (L9-UNKNOWN-001: absent evidence is not ownership).

### Per-tool decisions

| Tool | Decision | Version | Core-owned config | Profiles | Where Core runs it |
|---|---|---|---|---|---|
| gitleaks | **locked** (was an unbound literal) | 8.24.3 | `.gitleaks.toml` (`[extend] useDefault = true`) | all | `security.yml` "Secret scan (gitleaks)" |
| bandit | **locked** (was an unbound literal) | 1.8.6 | — | — | `security.yml` "Python static security scan (bandit)" |
| pip-audit | **locked** (was an unbound literal) | 2.9.0 | — | — | `security.yml` "Python dependency audit (pip-audit)" |
| pyright | **not locked, never a gate** (CTO decision) | — | — | — | nowhere; strict mypy is the single type gate |
| uv | **locked** (CTO decision, 2026-11-15) | 0.13.8 | `uv.toml` (`required-version = "==<lock>"`) | python, python+typescript | installed by `install-consumer-ci` and the stamped `requirements-ci.txt` |
| node | not locked | — | — | — | Core runs no Node program; Biome is a standalone binary |
| eslint (+ typescript-eslint) | not locked: **Biome alone owns JS/TS lint and format** | — | — | — | `org-ci.yml` runs Biome only |
| prettier | not locked | — | — | — | Core runs no Markdown formatter |
| typescript (tsc), tsconfig | not locked; product-owned | — | — | — | Core runs no tsc |
| vitest | not locked; product-owned | — | — | — | Core runs no TS test runner |
| actionlint, markdownlint, yamllint | not locked | — | — | — | no Core workflow or stamped hook runs them |

The existing tools (ruff, mypy, pytest, pip, pre-commit, python, biome,
semgrep) are unchanged. The full joined table is
`.github/actions/install-consumer-ci/tool-ownership.json`.

- The `security.yml` literals for gitleaks, bandit and pip-audit stay where
  GitHub needs them and are now test-bound copies of the lock
  (`tests/workflows/test_workflow_toolchain_pins.py`). The install-consumer-ci
  pin file does not gain them: semgrep, bandit and pip-audit are each
  installed by exactly one other Core surface
  (`tests/actions/test_install_consumer_ci.py` `NOT_INSTALLER_TOOLS`).
- `check-toolchain-alignment` now also reports a consumer's own bandit,
  pip-audit and gitleaks pins against the lock (advisory, §16).
- **ESLint migration note** (`l9-meta-injector` ADR-095, Proposed): Biome
  already blocks there through `org-ci.yml`. ESLint is not a Core-owned tool;
  it remains a product-local check under the repository's own `Repo.mk`, and
  the organization standard for JS/TS lint is Biome. Retiring the injector's
  ESLint is that repository's decision; Core stamps no `eslint.config.js`.

### Type checker: strict mypy is the single organization CI type gate

CTO decision (2026-11-15, operator decision): strict mypy is the only CI type
gate in the organization. Core keeps locking mypy and stamping strict
`mypy.ini` for the `python` and `python+typescript` profiles, byte-identical
to §25. Pyright is a gate nowhere: Core does not lock it, stamps no
`pyrightconfig.json`, and org CI never runs it. A repository may still use
Pyright as optional editor tooling outside Core. Evidence: every governed
Python repository read (l9-repo-template, Gate_SDK, l9-constellation-topology,
l9-ci-sdk) runs mypy. Consumer follow-ups, owned by those repositories:

- `l9-conformance` migrates from Pyright strict to the stamped strict mypy
  gate;
- `Constellation.Gate` adopts the stamped mypy gate (`stamp --profile python`).

### uv is Core-owned (CTO decision, 2026-11-15)

uv drives every Python install and lock check in the fleet: l9-repo-template's
`repo-setup` runs `uv sync` whenever uv is present, so repository verification
otherwise depends on whichever uv the runner image carries. Core therefore
locks uv (0.13.8), installs it with the other consumer CI pins
(`install-consumer-ci/requirements-consumer-ci.txt` and the stamped
`requirements-ci.txt`), and stamps `uv.toml` with
`required-version = "==<lock>"` in the Python profiles, so any other uv
refuses to run. `check-toolchain-alignment` reports a consumer's own `uv==`
pins against the lock. A `uv.toml` takes precedence over `[tool.uv]` in
`pyproject.toml`, which uv then ignores; none of the governed repositories
read carries a `[tool.uv]` table. A product that needs uv settings conforms to
the stamped file (no overlay, below).

### No per-repository overlay (CTO decision, 2026-11-15)

There is no repository-specific extension point for stamped files. Products
conform to them. This confirms §25 "Repository-specific settings"; a future
overlay would change `l9.core-stamp/v1` and needs its own decision.

### `.gitleaks.toml` in every profile

Gitleaks' built-in rules for the locked version, nothing else. A reviewed false
positive goes in the repository's own `.gitleaksignore` (fingerprints, read by
gitleaks from the repository root), never in the stamped file. There is still
no general per-repository overlay (§25).

### The tool-ownership manifest (`l9.tool-ownership/v1`)

One machine-readable view of Core tool ownership, derived (L9-DERIVED-001)
from `toolchain-lock.json` (versions), `core-owned-tools.json` (identity),
`tools/l9_repo/stamp.py` (profiles and files) and
`tools/l9_repo/tool_ownership.py` (where each tool runs, the not-owned
decisions). It records each input's sha256 (L9-PROV-001). Per tool: version,
config paths, profiles, the profiles whose stamped pre-commit runs it, and the
Core workflow steps that run it; per language: formatter, linter and type
checker (mypy for Python); plus `unowned_languages` (`jsonc`,
`markdown`) and `not_owned`.

```bash
python3 tools/render_tool_ownership.py          # regenerate after any input change
python3 tools/render_tool_ownership.py --check  # also asserted by tests/tools/test_tool_ownership.py
```

The tests prove one entry per lock key, one owning tool per stamped file,
every named workflow step exists, and every owned tool is run or stamped.

**Consumer change owed by Cursor-Governance** (not made here):
`environment/ide/policy.json` declares formatter ownership a second time.
Generate its `governance`-authority rows from this manifest's `languages`
(ruff for python; biome for javascript, javascriptreact, typescript,
typescriptreact, json) at the Core revision `org-ci.yml` pins, and keep only
IDE-local choices (`jsonc`, `markdown`, which Core owns no tool for) declared
there.

### Fleet safety

No repository carries `.l9/core-stamp.json` on its default branch (code search,
2026-11-14), so the new `.gitleaks.toml` stamp file turns nobody red. A
repository stamped from the §25 revision is drift until it re-stamps (§25
semantics). Unstamped repositories are untouched. Activation is the §16 pin
advance, to this change's merge revision.

Tests: `tests/repo_execution/test_stamp.py`, `tests/tools/test_tool_ownership.py`,
`tests/workflows/test_workflow_toolchain_pins.py`,
`tests/actions/test_install_consumer_ci.py`,
`tests/actions/test_check_toolchain_alignment.py`.

## 27. Private SDK and registry reads (2026-11-17) — amends §5, §8 and §17

`Quantum-L9/l9-ci-sdk` and `Quantum-L9/.github` went private on 2026-11-16.
From then on `provision-sdk` failed every governed repository's
`Analyze (central Core)` with `could not read Username` (an anonymous fetch of
the SDK), and the §17 live registry read would fail the same way.

- `provision-sdk` and `run-repository-verification` take a
  `github-read-token` input (default empty: anonymous, as before). The value
  is the organization secret `L9_GITHUB_READ_TOKEN` (fine-grained, read-only:
  Contents + Metadata on the organization's repositories).
- The token reaches git only as a per-command `http.https://github.com/.extraheader`
  through `GIT_CONFIG_COUNT/KEY/VALUE` environment: never argv, a URL or a
  file. `provision-sdk` pops it at import so no child process inherits it.
- `run-repository-verification` runs the consumer's `make` targets, so its
  verify step must never hold the token. A separate `registry` step, which runs
  no consumer code, reads the registry first and writes a run-scoped snapshot
  under `$RUNNER_TEMP`; the verify step reads only that snapshot and, without
  one, falls back to the anonymous live read and fails closed as before.
- Suite: `tests/provisioning/test_private_repository_auth.py`.

Activation is the §16 pin advance: after this merges, one PR advances
`org-ci.yml`'s Core action pins to the merge revision and passes
`github-read-token: ${{ secrets.L9_GITHUB_READ_TOKEN }}` to both steps. The
secret must be visible to every governed repository, public ones included
(organization secret repository access: all repositories).

## 28. Private-read activation (2026-11-17) — the §16 pin advance, applied

`org-ci.yml`'s 16 Core action pins advance to `44d85a6` (the merge of §27,
Quantum-L9/l9-ci-core#259, an ancestor of `main`), and both private reads
receive `github-read-token: ${{ secrets.L9_GITHUB_READ_TOKEN }}`:
`provision-sdk` and `run-repository-verification`. Core's own self-CI gets the
same token: `sdk-contract-check.yml` (local action), and `analyze-semgrep.yml`,
whose `provision-sdk` and `install-semgrep` pins advance to `44d85a6` with it
and which now declares the optional `L9_GITHUB_READ_TOKEN` secret that
`self-analysis.yml` passes. The pin constants in
`tests/workflows/test_org_repository_verification.py` and
`tests/workflows/test_workflow_toolchain_pins.py` move with them.

`L9_GITHUB_READ_TOKEN` must be visible to every governed repository, this
public one included. Prove the pins with
`python3 tools/advance_core_action_pins.py 44d85a66149b0d22d1b298af9b0ee14f1ee24473 --check`.

## 29. Core's own pull requests run Core's own contract (2026-11-17) — amends §12 and §14

Three defects, found at `9bd8863`:

- **A.** `self-ci.yml`'s `Unit tests` job set up no Python and installed
  nothing: the suite ran on the runner image's system `python3`, so the cases
  needing PyYAML, jsonschema or the pinned ruff/mypy depended on whatever the
  image shipped, and the `REQUIRES_REAL_TOOLCHAIN` cases in
  `tests/tools/test_check_toolchain_versions.py` skipped there on the false
  premise that `make check` runs that module (it runs
  `tools/check_toolchain_versions.py`, not the tests). Those cases ran nowhere
  in CI.
- **B.** No self-CI job ran Core's own repository contract
  (`.l9/repo-workflow.json`, make-v1: `make setup → validate → check → test`)
  at the pull request's revision; `make validate` was reached only through
  org-ci's pinned `run-repository-verification`.
- **C.** `docs/release/rulesets/core-main-protection.json` required the bare
  context `validate`, which both `governance-ci.yml` and
  `release-validation.yml` produce, and required no contract, analysis or
  security check.

Fix:

- `Unit tests` uses the lint job's SHA-pinned `actions/setup-python`
  (Python 3.12), installs `requirements-ci.txt` and
  `requirements-repo-runtime.txt`, and runs the same discovery with that
  interpreter. The real-toolchain cases now execute on every Core pull request.
  Their skip guard stays, restated to its one real condition: Phase 4 release
  validation (`.github/actions/validate-release/validate_release.py`) runs the
  same suite on the runner's bare `python3`, which has no ruff or mypy.
- New `self-ci.yml` job `Repository contract` checks out the event revision,
  sets up the same Python and runs `make setup`, `make validate`, `make check`,
  `make test` as separate steps, stopping at the first failure. It adds nothing
  to the Makefile; it uses the `Repo.mk` `repo-*` leaves.
- `governance-ci.yml`'s job is named `Governance validate`.
- The ruleset payload requires `Lint and Type Check`, `Unit tests`,
  `Repository contract`, `Governance validate`, `sdk-contract`,
  `Analyze (semgrep) / Analyze (semgrep -> SDK)` and `Security scan / security`.
  The last two are reusable-workflow callers, so their check runs carry the
  `<caller> / <called>` name GitHub actually emits. Applying the payload is an
  organization-admin action this change does not perform
  (`docs/release/rulesets/README.md`).
- Suite: `tests/workflows/test_self_ci_gating.py`.

Out of scope here, a follow-up: Core pull requests are still evaluated by
pinned older actions — `analyze-semgrep.yml` pins `resolve-governance`,
`detect-language` and `invoke-sdk` to `a0c7178` rather than the revision
under review.

## 30. Proposed CI control-plane decisions live in `docs/adr/` (2026-11-20)

Decision record for where two proposed decisions are kept. It decides nothing
else and repeats none of their text.

- `docs/adr/0001-top-down-ci-control-and-runtime-inheritance.md` and
  `docs/adr/0002-governed-promotion-native-provider-boundaries-and-cost.md`
  are **Proposed**. `docs/adr/README.md` is their index and carries the status.
  Neither is in force until its owner admits it; until then §1 to §29 are
  unchanged.
- Their scoped statements are `.l9/governance-contract.yaml`
  `ci_runtime_invariants`, `L9-CI-CORE-001` to `006`. A statement there is a
  proposal, not enforcement.
- Witnesses: `tests/governance/test_ci_runtime_invariants.py`, one known-good
  and one known-bad per ID, over `tools/ci_runtime_invariants.py`. The `002`
  and `003` witnesses fail closed on a named missing capability. The `004` and
  `006` witnesses prove gate logic only; no live canary, ruleset read or hosted
  run is claimed.
- This file stays the one decision trail. A later decision that realizes or
  admits either record is a new dated section here that points at it.

## 31. Required instances are aggregated by one action; activation is a pin advance (2026-11-20)

Decision record for the first realization step of the proposed
`docs/adr/0001-top-down-ci-control-and-runtime-inheritance.md` decision 4
(`L9-CI-CORE-003`). The ADR stays Proposed; this section records what exists.

- `.github/actions/aggregate-required-instances/` takes Core's plan of the
  provider/language instances for one evaluated revision
  (`l9.core-required-instances/v1`) and one Core record per executed instance
  (`l9.core-instance-result/v1`), and emits one aggregate
  (`l9.core-instance-aggregate/v1`): `fail` if a required instance failed,
  else `incomplete` if any required instance is missing, skipped, timed out,
  cancelled, duplicated, unreadable or bound to another repository, revision
  or SDK revision, else `pass`. An empty plan passes only with a stated reason
  for non-applicability. Exit codes follow the SDK gate (0, 1, 6).
- An instance is `provider:target`, with the target in the SDK inventory's
  grammar (`language:<name>` or `framework:<name>`). An instance whose SDK
  prerequisite is not `applicable`, and a plan marked `unresolved`, can never
  aggregate to `pass`. An instance the plan marks optional never gates.
- `.github/actions/plan-required-instances/` builds that plan from the SDK's
  `l9.capability-inventory/v1` record. The record carries no requiredness;
  Core adds it. Every `applicable` prerequisite becomes an instance, so no
  language is chosen over another. An instance is required when central
  governance resolved its provider as required and Core executes the target
  (`executable-targets.json`: today `language:python` and
  `language:typescript`, the identity maps Core ships). An applicable target
  Core cannot execute is planned and visible, and not required. An inventory
  that is `failed`, `incomplete` or bound to another revision makes the plan
  `unresolved`. Unsupported languages are listed, not planned.
- Both actions read only the inventory and Core's own records. They open no
  SDK bundle, finding or gate result and derive no verdict: an instance's
  `pass` or `fail` is the status the SDK technical gate returned (§3,
  `.l9/governance-contract.yaml` `prohibited`).
- Proof: `tests/actions/test_plan_required_instances.py` over
  `tests/fixtures/capability-inventory/` (four records the SDK inventory
  command printed, held as contract fixtures; Core's SDK pin is unchanged and
  no Core job runs an unmerged SDK),
  `tests/actions/test_aggregate_required_instances.py` over
  `tests/fixtures/required-instances/mixed/` (Python plus TypeScript), and
  three steps in `sdk-contract-check.yml` that run both languages through the
  provisioned SDK, aggregate them with the action at the event revision, then
  aggregate the same records with one instance removed and require
  `incomplete`.
- **Not active.** `org-ci.yml` still resolves one language
  (`detect-language`) and does not call this action. Calling it is a pin
  advance after this change is on `main` (§16), and it needs an SDK pin that
  carries `l9-ci providers inventory`. Until then
  `tests/governance/test_ci_runtime_invariants.py` keeps the
  `required-instance-scheduling` witness failing closed.

## 32. A stamp record may inherit tool configuration from Core at runtime (2026-11-20) — amends §24 and §25

Decision record for the first realization step of the proposed
`docs/adr/0001-top-down-ci-control-and-runtime-inheritance.md` decision 3
(`L9-CI-CORE-002`). The ADR stays Proposed. §25 "Repository-specific
settings" said an overlay would change `l9.core-stamp/v1` and needed its own
decision; this is that decision for inheritance only. It adds no
repository-specific setting.

- **Record.** `l9.core-stamp/v2` is v1 plus `inherited`: a non-empty list of
  the profile's paths the repository does not carry. `files` holds digests
  for the carried paths only. The key set is exact per schema. A v1 record is
  read exactly as before, and `stamp` without `--inherit` still writes v1.
- **What may be inherited.** Every Core-owned file of the profile except
  `.l9/repo-workflow.json` and `Makefile`, which are what make a repository
  verifiable, and `biome.json`, `.biomeignore` and `.editorconfig`.
  `org-ci.yml`'s blocking Biome check reads those three from the checkout
  before the bridge runs and treats a repository without `biome.json` as not
  applicable, so inheriting them would switch off the only JS/TS gate. They
  become inheritable when that check resolves its configuration from Core,
  which is an `org-ci.yml` change. Today that leaves the Python tool
  configuration and `.gitleaks.toml`.
- **Resolution.** `tools/l9_repo/inherited_config.py` `resolve` returns the
  bytes this Core revision renders for the inherited paths, one sha256 per
  file and one configuration digest over the set. Nothing in the consumer
  selects content.
- **Drift.** An inherited path that is absent is aligned, whatever Core's
  bytes are, so a Core preset change no longer fails a repository that
  inherits it. A profile path that is neither carried nor inherited is still
  drift, and a carried path is still byte-checked (§25).
- **Override.** A local file at an inherited path is accepted only when it is
  Core's exact bytes. Any other content is a finding that names the central
  and the local digest, in every mode. The same applies to a symlink.
  A consumer cannot change version, mode or ignore scope this way.
- **Bridge.** `run-repository-verification` prints the resolved configuration
  digest after admission and writes the absent inherited files into the
  workspace before the first phase. `tools.l9_repo` gains `materialize` for
  the same step on a developer machine.
- **Adoption.** A repository adopts inheritance by re-stamping with
  `--inherit`. `stamp` then removes the Core-owned copy at each inherited path
  (this revision's bytes, or the bytes the previous record stamped), because a
  tracked copy left behind would become an override at the next Core change.
  It refuses to convert a path whose content is anything else. It deletes
  nothing outside the inherited paths.
- **Not decided.** No repository is migrated to v2 here and no stamped file
  is retired. That needs the canary the ADR names.

Activation: inert until the §16 pin advance moves `run-repository-verification`
to this change's merge revision; a v2 record evaluated by an older pin is
rejected as malformed, so no repository should carry one before that.

Tests: `tests/repo_execution/test_inherited_config.py`,
`tests/governance/test_ci_runtime_invariants.py` (`L9-CI-CORE-002`).

## 33. Nightly deep runs are change-gated; apply is closed by default (2026-11-20)

Operator requirement: expensive checks run once a night, only for
repositories that changed since their last successful nightly, never on
every pull request and never on every repository every night.

- **Plan.** `org-nightly-dispatch.yml` plans from two committed inputs and no
  network: the registry projection
  (`.github/actions/run-repository-verification/required-repositories.receipt.json`,
  digest checked) and the admitted deep entry points
  (`.github/nightly/deep-entrypoints.json`). While apply is closed, a dispatch
  entry point is `SKIPPED_APPLY_CLOSED`, not unknown. Only an unreadable input
  alerts.
- **Core's own suite.** `nightly-deep.yml` skips a scheduled run, recording
  the reason, when main's HEAD already has a successful scheduled run.
  Unreadable history runs the suite.
- **Apply.** `tools/nightly_apply.py` dispatches ELIGIBLE entry points through
  `workflow_dispatch`, and only when `L9_NIGHTLY_APPLY=open`. No workflow sets
  that switch or holds its credential. Opening it is an operator decision.
  Apply dispatches; it never merges.
- **Consumers.** The contract each consumer exposes, and the schedules it
  replaces, are in `docs/nightly-deep-consumer-contract.md`. No consumer
  schedule is retired before CURSOR_CANARY_PASS.
- **PR expense.** No Core pull-request check is heavy enough to move
  (`docs/reports/L9-CORE-PR-CHECK-EXPENSE-2026-11-20.md`).

Tests: `tests/workflows/test_org_nightly_dispatch.py`,
`tests/workflows/test_nightly_apply.py`.

## 34. Core self-pins name commits `main` contains; SDK `dc783c64` promoted (2026-11-20) — amends §16

Operator decision, 2026-11-20 (recorded by the CTO for lane L2f): Core may
re-pin `org-ci.yml`, wire the required job through the instance planner and
aggregator, and advance the SDK pin.

- **Orphaned pins.** A squash merge orphans the commits of the branch it
  merged. `org-ci.yml` pinned `run-repository-verification@043f50a`, a #280
  branch commit that `main` never contained, and `publish-analysis.yml` and
  `publish-sarif.yml` pinned `59cb364`. Every `org-ci.yml` Core pin now names
  `10464765` (`main`, after #286, #287, #290 and #291); the publish workflows
  name `75c74f16`, whose action bytes are identical to `59cb364`.
- **Guard.** `tools/check_core_pin_ancestry.py` fails when a Core self-pin in a
  required-path workflow (`org-ci.yml`, `analyze-semgrep.yml`,
  `publish-analysis.yml`, `publish-sarif.yml`, `normalize-semgrep-report.yml`)
  is not an ancestor of `main`, or names a commit the clone does not have.
  self-ci.yml's Repository contract job fetches `main`'s commit graph
  (`--filter=tree:0`) and runs it. §16's rule "never advance to a revision
  that is not an ancestor of `main`" is now checked, not only stated.
- **SDK step one.** `l9-ci-sdk` `dc783c64` (SDK #122–#127) is the default
  compatible revision, with `providers inventory` in its required CLI paths;
  `9fd4efe7` is the tested rollback. The runtime lock changes only its header.
  `sdk-contract-check.yml` now inventories a real mixed Python and TypeScript
  snapshot with that SDK and plans it (L9-CI-CORE-003 across owners).
- **Not yet live.** `org-ci.yml`'s `sdk-revision` fallback stays `d09d3963`:
  `provision-sdk` reads the compatibility manifest from its own pinned
  revision, and `10464765` does not list `dc783c64`. Step two, after this
  merges, pins `org-ci.yml` to this change's merge revision, moves the
  fallback to `dc783c64`, and wires `Analyze (central Core)` through
  `plan-required-instances` → per-instance execution →
  `aggregate-required-instances`, which needs `providers inventory`.

Tests: `tests/tools/test_check_core_pin_ancestry.py`,
`tests/provisioning/test_compatibility_manifest.py`,
`tests/workflows/test_org_repository_verification.py`.

## 35. SDK `dc783c64` activation and the required-instance verdict (2026-11-20) — the §16 pin advance, applied; step two of §34

- `org-ci.yml`'s Core action pins advance to `8554ce96` (#292's merge, an
  ancestor of `main`), and its `sdk-revision` fallback moves from `d09d3963`
  to `dc783c64`. Between `d09d3963` and `dc783c64` the fleet gains
  `9fd4efe7`'s L9-PYTHON-WRITABLE-FILE-MODE rule (group or other write
  permission on chmod) and the `providers inventory` command; `semgrep run`
  otherwise scans the same rules.
- `Analyze (central Core)` keeps its name and becomes the L9-CI-CORE-003
  verdict. The SDK inventories the snapshot before repository verification
  can touch the tree; `plan-required-instances` plans every applicable
  provider/language instance (requiredness from central governance's
  `required-provider`); the detected language reuses its full pipeline's gate
  status and every other planned language runs `semgrep run` → `bundle
  validate` → `gate evaluate` with the same policy, identity map and
  strictness; `aggregate-required-instances` turns the records into one
  status. The blocking-mode enforcement reads that aggregate: a required
  instance that is missing, skipped or unfinished is `incomplete` (exit 6),
  never pass, and no aggregate at all is `incomplete`.
- An SDK execution error in a second language (`semgrep run` or `bundle
  validate` failing, or `gate evaluate` exiting outside 0/1/6) fails the job in
  every mode, as the detected language's own steps do; it is never folded into
  an advisory aggregate.
- Only the detected language's bundle is published (artifact set, SARIF,
  agent payload); a second language contributes its verdict, not artifacts.

Tests: `tests/workflows/test_org_ci_required_instances.py` (the embedded
runner against a fake SDK, with Core's real planner and aggregator).

## 36. One reusable Sonar step reuses the consumer's coverage (2026-11-20)

CI_CONFIG_FINDINGS row 6 (Cursor-Governance campaign evidence): coverage reached
Sonar in two of six campaign repositories, and each repository carried its own
`sonarcloud.yml`. Core offers the #289 pattern as one step instead.

- `.github/actions/run-sonar/` is a composite action a consumer workflow calls
  after its test run and checkout (`fetch-depth: 0`), passing the organization
  `SONAR_TOKEN` as `sonar-token`. It runs no second test: it imports the
  Cobertura `coverage.xml` that run wrote (`coverage-reports`, default
  `coverage.xml`, relative to `project-base-dir`).
- It fails closed before scanning when the token is blank, or a named report is
  missing, empty, not well-formed XML, not Cobertura (`<coverage>` root), or
  outside the workspace (`check_coverage.py`). A scan that would read 0% because
  coverage never arrived does not run.
- `SonarSource/sonarqube-scan-action@70bad232163b09d998ea0707ee80c0ec80798c16`
  (v8.5.1) with `scannerVersion: 8.4.0.16527`, the pins of `self-sonar.yml`;
  `tests/actions/test_run_sonar.py` binds the two.
- `quality-gate: advisory` (default) uploads without waiting; `blocking` waits up
  to 300 s and fails the step on a failed gate. The caller decides, and skips the
  step on fork pull requests, which carry no token.
- Not a required check and not an organization gate: nothing in `org-ci.yml`
  calls it. Consumers reach it by full-SHA pin once it is on `main` (§8); moving
  EIE and CEG onto it is their canary agents' work.

Tests: `tests/actions/test_run_sonar.py`.

## 37. `security.yml` scans a consumer on what it changes, with the Core rules (2026-11-20) — step one of the org-ci security wiring

`security.yml` (gitleaks required, pip-audit required for a Python project,
bandit advisory) is about to run for every governed repository through
`org-ci.yml`. Step one (this section) makes it correct for a consumer. Step two
pins it from `org-ci.yml` at this change's merge commit (§16, §34).

- **Core rules, plus a consumer allowlist.** The scan config is
  `[extend] useDefault = true`, the Core rules in
  `presets/security/.gitleaks.toml`, and the repository's `[allowlist]` when
  it has one. A repository's `[[rules]]` and `[extend].path` are not copied
  and do not fail the job (§52). Reviewed false positives go in
  `.gitleaksignore`.
- **Scope.** `gitleaks-scope: event` scans what the event adds: base..head
  for a pull request or merge group, before..after for a push (the pushed
  commit alone for a new branch), and full history otherwise.
  `gitleaks-log-opts` sets a range explicitly. A range that does not resolve
  in the clone is refused before gitleaks runs, because gitleaks exits 1 for a
  git error as it does for a finding.
- **pip-audit audits the project.** `requirements.txt` when present, else the
  `pyproject.toml` project by path; the runner environment only when neither
  exists. Before this, `pip-audit --desc` audited the runner's own toolchain
  and passed without reading the project.

Tests: `tests/workflows/test_security_consumer_scope.py` (config layering
executed, the scan invocation with a stub gitleaks, event ranges, pip-audit
target selection). Layering was also checked with gitleaks 8.24.3 itself: a
consumer config alone reports only its own rule; the layered copy reports it
and gitleaks' default `github-pat`.

## 38. SDK `fbe14fec` activation (2026-11-20) — the §16 pin advance, applied; P0 step two

Step one (#307) admitted l9-ci-sdk `fbe14fec` (#133 on `9af1a202`, #305): a
required central Semgrep run carries a declared analysis budget, 30 s per rule
and file and `--timeout-threshold 0`. Under Semgrep's default (5 s, a file's
remaining rules dropped after three timeouts) Cursor-Governance's required
Python instance ended `incomplete`, and with it `Analyze (central Core)` on
every Cursor-Governance pull request.

- `org-ci.yml`'s 18 Core action pins advance from `8554ce96` to `eba72ac3`
  (#307's merge, an ancestor of `main`), and the `sdk-revision` fallback moves
  from `dc783c64` to `fbe14fec`. `analyze-semgrep.yml`'s `install-semgrep` pin
  moves with them (identical bytes).
- Between `8554ce96` and `eba72ac3` the actions `org-ci.yml` uses change in two
  places: `provision-sdk` admits `fbe14fec` (and `9af1a202`, the tested
  rollback), and the advisory `check-toolchain-alignment` reports drift on
  every declaration surface (#295). Nothing else that `org-ci.yml` runs
  changes.
- The fleet gains `9af1a202`'s scan-scope planning (#130: a language whose
  files the scan never reaches is not applicable, not a required instance that
  scans nothing) and its incomplete-coverage accounting (#131), plus the B5
  budget.

Tests: `tests/workflows/test_org_repository_verification.py`,
`tests/workflows/test_workflow_toolchain_pins.py`,
`tests/workflows/test_org_ci_required_instances.py`;
`tools/check_core_pin_ancestry.py --main origin/main`.

## 39. Core owns each repository's supply-chain exemptions (2026-11-21) — follow-up to the supply-chain lane

`run-supply-chain` now reads a Core-owned data file per repository,
`.github/actions/run-supply-chain/repositories/<owner>__<name>.json` (lower
case), selected by `$GITHUB_REPOSITORY` (or `--repository`). Schema
`l9.supply-chain-core-repo-policy/v1`: `repository` (must name the file's
repository), `exemptions` (`{purl, license, reason}`) and
`additional_allowed_licenses` (`{license, reason}`). Every entry needs a
reason; a Core-denied licence can never be allowed; a name that is not
`<owner>/<name>` is refused rather than resolved to a path.

- This puts exemption authority in Core (§3): a consumer changes its data by a
  Core pull request. The consumer-authored `.l9/supply-chain-policy.json` is
  still read and merged additively; whether to retire it is an open contract
  question, so this change only adds.
- Data shipped: Cursor-Governance exempts `pkg:pypi/l9-graphite-memory`;
  cognitive.engine.graphs and enrichment.inference.engine exempt
  `pkg:pypi/constellation-node-sdk` — the three findings predicted in
  `docs/supply-chain.md`, all first-party and Proprietary.

Tests: `tests/actions/test_run_supply_chain.py`.

## 40. The promotion canary judges a Core change against the fleet before merge (2026-11-21)

A Core pull request that changes what `Analyze (central Core)` runs is checked
against the current main heads of the repositories declared in
`.l9/promotion-canary.json` (Cursor-Governance, Cognitive.Engine.Graphs,
Enrichment.Inference.Engine, l9-ci-sdk, l9-ci-core) and judged
**differentially**: it fails only when it makes a repository worse than the
base pins do. This is the #308 hand canary made a blocking check,
`Promotion canary (Core)`. A repository already red for its own reasons does
not block the Core change, so the pin advance that fixes it is never
deadlocked.

- **What counts as such a change:** `org-ci.yml`,
  `.l9/sdk-compatibility.yaml`, any `.github/actions/<name>/` that `org-ci.yml`
  calls (read from its `uses:` lines), and the canary itself. Any other pull
  request passes the verdict without running a leg. The workflow has no
  `paths:` filter, so the check always reports.
- **How it runs the pull request's pins:** `org-ci.yml` targets
  `github.repository` at `github.sha` and no caller can redirect it, so the
  canary does not call it. `tools/promotion_canary.py render` generates
  `.github/workflows/promotion-canary.yml` from the `analyze` job's steps,
  verbatim, replacing only the target identity (repository, revision, ref, the
  checkout token, and the matrix id that names the leg's artifacts) with a
  matrix entry. A pull request runs its own workflow files, so the leg runs the
  pull request's steps and pins. A change to `org-ci.yml` must regenerate the
  canary in the same pull request: `tests/workflows/test_promotion_canary.py`
  (self-ci) fails on drift, and `render` refuses an `org-ci.yml` that gains a
  target reference it cannot retarget.
- **The base pins, and the reuse:** the plan compares the `analyze` steps at
  the base tip (`HEAD^1` of the merge commit) and at the pull request by sha256
  digest. When they are equal, the base pins would run the same steps against
  the same heads, so the base result *is* the pull request's: one run per
  repository, nothing cached or guessed. When they differ, the verdict requires
  a base-pins leg record per repository whose digest is the base's, and fails
  closed without one. How that leg runs is an open decision (the CTO question
  of 2026-11-21: AGENTS.md §8 forbids both a composite action nesting Core
  action edges and a floating `@main`).
- **Verdict, per repository, base pins → pull request pins:** a pull-request
  leg that is incomplete, cancelled or errored (no verdict reached) always
  fails, as does a missing leg or one whose steps digest is not the plan's.
  Pass → findings or verification fails; findings → verification fails; a
  blocking finding id (the SDK gate results' `blocking_finding_ids`) present
  at the pull request's pins and absent at the base's fails. Keeping a result
  or improving it (fail → pass) passes. The verdict prints the before/after
  table in the run summary. The leg record names why a leg failed: `findings`,
  `verification`, `incomplete`, `cancelled` (superseded, or over its time
  limit) or `error`.
- **Two-step pins (§16):** a step-one pull request that changes only action
  code leaves `org-ci.yml`'s pins unchanged, so its canary re-runs today's
  behaviour; the change is judged on the step-two pin advance, the #308 case.

  > **2026-12-27 amendment (owner decision).** Such a pull request no longer
  > runs its legs. They ran the old action and compared its result with itself,
  > so a green verdict read as proof of a change nothing had run (#798). Two
  > plans now run no leg:
  > - **Not exercised (passes).** Every changed canary path is a Core action or
  >   `.l9/sdk-compatibility.yaml`, `org-ci.yml`'s steps and pins stand, no SDK
  >   revision is newly admitted, and no file a leg reads from the pull request
  >   changed (`LEG_SOURCES` in `tools/promotion_canary.py`). **A green
  >   `Promotion canary (Core)` that says "Not exercised" is not evidence for the
  >   change.** The canary judges it when the pins advance, and a pin advance
  >   always runs its legs.
  > - **Refused (fails).** The inlined jobs or the embedded base leg are stale.
  >   The verdict already failed on this; it no longer runs the legs first.
  >
  > A dispatch still runs every leg unless the render is stale. Known limit: a leg
  > runs as a push (§45), so no canary leg runs the pull-request test phase (§95),
  > before or after an advance. Only consumer pull requests exercise it.
- **First live run (#311, run 44848185909):** Cognitive.Engine.Graphs,
  Enrichment.Inference.Engine and l9-ci-core green; Cursor-Governance red (29
  Semgrep findings, CG-CUTOVER); l9-ci-sdk main `0fa99e8` red at Core
  `eba72ac3` on one high `subprocess-injection` finding at
  `l9_ci/providers/semgrep/provider.py:153`, which #308's hand canary did not
  cover. Both reds are pre-existing, so a pull request that leaves them as
  they are passes.
- **Access:** public repositories are read with `github.token`; l9-ci-sdk with
  the existing read-only `L9_GITHUB_READ_TOKEN`. No App token and no write
  access. A fork pull request has no secrets, so its l9-ci-sdk leg cannot
  check out and the canary fails closed.

Tests: `tests/workflows/test_promotion_canary.py`,
`tests/workflows/test_artifact_handoff_producers.py`,
`tests/workflows/test_phase_scope.py`.

## 41. The promotion canary's base pins run inline (2026-11-21) — amends §40

§40 left the base-pins leg undecided ("How that leg runs is an open
decision"), so the verdict failed closed on every pull request that changes
the `analyze` steps. The first one after #311 merged, #312, failed exactly
that way ("no base-pins leg record" for every repository). The leg could not
be a composite action at `@main` (§8 forbids a composite nesting Core action
edges and a floating `@main`), a `workflow_dispatch` of main's copy (it needs
`actions: write` in a pull-request workflow;
`tests/workflows/test_workflow_permissions.py`), or `pull_request_target`
(absent from Core by design).

- **Two inline legs.** `promotion-canary.yml` now carries a `head` job,
  rendered from the tree's `org-ci.yml`, and a `base` job, rendered from
  `origin/main`'s `org-ci.yml` when `tools/promotion_canary.py render` ran
  (between `base pins leg: begin/end` markers). Both run in the pull request's
  own run, read-only, and upload `promotion-canary-<side>-<slug>`; the verdict
  downloads both from that run.
- **The base leg is proven, not trusted.** The plan re-renders the base tip's
  (`HEAD^1`) `analyze` steps and runs the `base` job only when that render is
  byte-identical to the embedded one (`base-current`). Otherwise the verdict
  fails with the fix: fetch `origin/main`, run `render`, push. A pull request
  that leaves the `analyze` steps unchanged never runs the base leg, so an
  embedded base that main has since moved past never blocks it.
- **Every org-ci job, not only `analyze`.** A job `org-ci.yml` adds that calls
  a Core reusable workflow at a full sha (#312's `security`) is inlined into
  each leg ahead of the `analyze` steps, from that workflow at that pin, so a
  pull request that adds a job to Analyze is canaried with that job. The
  inlined steps are retargeted like `analyze`'s, describe a push of the
  evaluated head for event-scoped values (a main head has no pull request
  range), continue on error, and their outcomes become the result `analyze`
  reads as `needs.<job>.result`; the workspace is cleared before the `analyze`
  checkout. Any other job shape (own steps, `needs`, `secrets`, a matrix, a
  multi-job workflow, an unmapped `needs.` read) is refused, never left out.
  The inlined bytes are embedded; the plan, which has the history the pins
  need, re-renders them (`head-current`) and a stale render fails the verdict.
  The differential digest now covers all of org-ci.yml's `jobs:`.
- **`render --check`** (self-ci drift test) verifies the head leg against the
  tree's `org-ci.yml` and the rest of the file against its own embedded base.
- **`enforcement`** joins the leg statuses: verified and analysed, then a later
  gate step failed (for example a security enforcement step). It is a real
  failure of the repository, not `error`.
- **Main was red, and this repairs it.** #302 changed `org-ci.yml` after #311's
  last run, and #311 merged with its earlier render, so main's canary was stale
  and its drift test failed; #311's tool also wrote the required check's
  literal name, which #302's `tests/workflows/test_required_check_name.py`
  forbids. Both are fixed here.

Tests: `tests/workflows/test_promotion_canary.py`.

## 42. Core owns the central finding-waiver ledger (2026-11-21) — step one of N1e-LEDGER

Required Semgrep rules accept no inline `nosemgrep` and no consumer ignore
(l9-ci-sdk #128). A required finding can now be waived only by an entry in
Core's ledger, `.github/actions/resolve-governance/finding-waivers.yaml`
(`l9.finding-waivers/v1`, l9-ci-sdk #138). The SDK owns what an entry means:
it matches one exact finding by repository, provider, provider rule ID, path,
`Finding.fingerprint` and `source_sha256`, never a rule or a line number. It
applies only from `created` through `expires`, and its only effect is to turn
a `blocking` classification into `advisory`. Core owns the file, its review,
and getting it to the SDK.

- **Resolve.** `resolve-governance` checks only the transport envelope: a JSON
  object holding exactly `schema` and `waivers`, the right schema, and entries
  with unique string ids. Anything else fails closed. It stages the ledger in
  `RUNNER_TEMP`, never the workspace, because the SDK refuses a ledger inside
  `--root` and Core scans with `--root` at the workspace. It emits the
  absolute path as `finding-waivers`. The ledger's bytes are now part of the
  governance digest.
- **Invoke.** `invoke-sdk` takes `waivers`, `waiver-repository` and
  `waiver-date` for `semgrep-run` and `semgrep-normalize`. It forwards them as
  `--waivers`, `--repository` and `--waiver-date`, and only when a ledger is
  set. The ledger must be an absolute regular file outside
  `GITHUB_WORKSPACE`. A repository or a date without a ledger is refused.
- **Inert until step two.** Core's pinned SDK has no `--waivers`, so
  `org-ci.yml` does not pass the ledger yet. Step two (§16) advances the pins
  to an admitted SDK revision that contains #138 and wires `waivers` into the
  primary semgrep run and every required instance. `waiver-repository` must be
  the analysed repository, which in a canary leg is `matrix.repository`, not
  `GITHUB_REPOSITORY`.
- **Entries.** The ledger ships empty. Its first planned entry, Django's
  `subprocess-injection` rule applied to code in l9-ci-sdk that is not Django,
  was made unnecessary when l9-ci-sdk #141 merged (the SDK applies Django
  rules only where it detects Django). Each entry needs an owner, a reason and
  an expiry, and is removed once the fix it stands in for is pinned.

Tests: `tests/governance/test_finding_waiver_ledger.py`,
`tests/invocation/test_invoke_sdk_finding_waivers.py`.

## 43. SDK `2796d7a4` activation, and the canary runs the revision a pull request admits (2026-11-21) — amends §40, §41

**Activation (PIN-ADVANCE-1, #315 and #316).** Step one (#315, merged as
`df3b2eaf`) admitted l9-ci-sdk `2796d7a4`: #141 applies framework-scoped
Semgrep rules only where the framework is detected, so the Django
`subprocess-injection` rule no longer fires on code that is not Django. #137
adds a test witness only. Step two (#316, merged as `fb9fa789`) moved
`org-ci.yml`'s 18 Core action pins and `analyze-semgrep.yml`'s
`install-semgrep` pin from `eba72ac3` to `df3b2eaf`, and the `sdk-revision`
fallback from `fbe14fec` to `2796d7a4`.

- Between those Core pins, the actions `org-ci.yml` uses also gained #300 (an
  unresolved merge conflict fails repository verification) and #310
  (housekeeping never blocks). `run-supply-chain` and `install-consumer-ci`
  changed too, but `org-ci.yml` does not call them.
- #316's canary showed the effect. The l9-ci-sdk leg went from `findings` (1
  blocking) to `pass` (0). Cursor-Governance went from 29 blocking findings to
  28: exactly one finding is gone, the one at
  `repository_event_bridge.py:279`, which the SDK now withholds as "django is
  not detected", and no finding is new.

**Row 25: an admission-only pull request was never canaried at the revision
it admits.** #315's verdict passed while both of its legs still ran
`fbe14fec`. Every Core action pin in `org-ci.yml`, `provision-sdk`'s
included, names a commit already on main, and `provision-sdk` reads its
allowlist from its own commit. So a pull request that changes only the
default revision does not move what `org-ci.yml` runs.

- **Admitted leg.** The plan compares the tree's `.l9/sdk-compatibility.yaml`
  default revision with `org-ci.yml`'s `sdk-revision` fallback. When they
  differ, it emits that revision as `admitted` and uploads the pull request's
  `.github/actions/provision-sdk/` and `.l9/sdk-compatibility.yaml` as the
  `canary-admitted-core` artifact.
- **What the leg runs.** The `admitted` job is the head leg with one
  difference: its `id: sdk` step downloads that artifact into `RUNNER_TEMP`,
  never the workspace, and runs the action's own composite steps inline. Its
  inputs are org-ci's `with:` values, with `sdk-revision` set to the admitted
  revision, and the step id stays `sdk`, so every later step reads the same
  outputs. Any action shape the tool cannot map is refused, never left out:
  outputs that are not one-to-one with the `provision` step, an unmapped
  input, or no single `id: sdk` step.
- **Judgement.** The admitted leg is judged against the pull request's own
  pins with §40's rules, and the verdict prints it as its own table. A missing,
  `incomplete`, `cancelled` or `error` admitted leg fails; a regression or a
  new blocking finding fails; `improved` and `kept` pass.
- Replaying the rule on history: on #315's merge it names `2796d7a4` as
  admitted; on #316's merge it names nothing, because org-ci already runs the
  default.

Tests: `tests/workflows/test_promotion_canary.py` (`AdmittedLegTests`,
`AdmittedVerdictTests`).

## 44. CENTRAL-DIFF: findings are judged by what a run brings in (2026-11-21) — PIN-ADVANCE-3

Step one (#323, merged as `284a5eb6`) admitted l9-ci-sdk `4a887396`, and
step two activates it. It brings #144 (CENTRAL-DIFF: `semgrep run
--baseline-commit` classifies findings new or pre-existing, SDK ADR 0023),
#138 (the finding-waiver ledger, §42), #136 (B3: `semgrep consumer-run`, SDK
ADR 0021) and #134 (tests in required scope).

- **Baseline (operator decision 2026-11-21, row 23).** A run judges only the
  code it brings in, and only nightly judges the whole tree.
  - The `baseline` step passes the evaluated revision's first parent for the
    event classes `pull_request`, `merge` and `push`. On a pull request or
    merge group that revision is GitHub's merge commit, whose first parent is
    the target tip (the merge-base, or the group's base). On a push it is the
    previous tip.
  - `nightly`, `release` and `supply_chain` pass no baseline, so the whole
    tree is judged by policy alone.
  - A baseline that does not resolve blocks the job.
  - This supersedes SDK ADR 0023's "omit the option on a push to the default
    branch" for Core. The SDK-side amendment to that ADR belongs in
    l9-ci-sdk.
- **Effect.** A pre-existing blocking finding is reported as advisory. Only
  new blocking findings and incomplete results fail. #134's pre-existing test
  findings (row 26: SDK 104, CEG 91, EIE 19) therefore warn.
  - The advisory step `Report CENTRAL-DIFF pre-existing findings (advisory)`
    prints each bundle's `baseline <sha>: N new, M pre-existing …` count.
  - The SDK fails closed on tracked changes, so the `baseline` step names any
    tracked file that differs from HEAD before the scan.
- **Ledger.** `resolve-governance` stages `finding-waivers.yaml` in
  `RUNNER_TEMP`. The primary run and every instance run pass `--waivers` and
  `--repository` with it.
- **Consumer rulepack (B3).**
  - The inventory runs with `--consumer-rules`.
  - The planner executes `consumer:*` targets, and a declared consumer
    rulepack is a required instance.
  - The instance runner runs it as `semgrep consumer-run`, its own execution
    and bundle. Its gate result is aggregated like a language's.
  - The baseline is not applied to it.
- **Canary.** The head leg is the acceptance run. #317's admitted leg would
  have judged `4a887396` without this wiring had step one made it the default,
  which is why it was admitted as supported but not default.

Tests: `tests/workflows/test_org_ci_required_instances.py`,
`tests/invocation/test_invoke_sdk_baseline_consumer.py`,
`tests/actions/test_plan_required_instances.py`.

## 45. Consumer verification runs under the event it checks out (2026-11-21) — row 27, CANARY-EVENT

The promotion canary checks out a consumer's main SHA inside a Core
`pull_request` run, so the consumer's `make` inherited the Core PR's
`GITHUB_EVENT_NAME=pull_request` (and its `GITHUB_SHA`, refs and event file).
Cursor-Governance's `ops/scripts/lib/ci_pr_scope.sh` correctly refuses a
`pull_request` whose HEAD is not a two-parent merge commit
(`PR_SCOPE_UNKNOWN`), so its leg failed repository verification at both pins
and "kept: already red at base pins" masked every later CG regression.

Decision: **push semantics**, not a synthesized merge commit. A consumer's main
SHA is the state that consumer actually runs after a push to main; it has no
pull request, so a synthesized merge would need an invented base and PR head,
and CG's scope would then test a change set that never exists. Push states
only facts about the checked-out commit.

Mechanism: a workflow `env:` cannot overwrite `GITHUB_*` (GitHub "Variables"
reference: "You can't overwrite the value of the default environment
variables named `GITHUB_*` and `RUNNER_*`"), so `run-repository-verification`
gains inputs `event-name` (empty or `push`) and `event-ref`
(`refs/heads/<branch>`). With `push`, `run.py` sets, before any consumer
command, `GITHUB_EVENT_NAME=push`, `GITHUB_SHA` = workspace HEAD,
`GITHUB_REF`/`GITHUB_REF_NAME`/`GITHUB_REF_TYPE` from the ref,
`GITHUB_REPOSITORY` from the verified identity, clears `GITHUB_BASE_REF` and
`GITHUB_HEAD_REF`, and points `GITHUB_EVENT_PATH` at a push payload written for
that commit. Any other value, or a ref without an event, fails verification as
`infrastructure` before a consumer command runs. Empty changes nothing, so
org-ci's own runs keep their native context.

Step one (this change) ships the inputs. Step two moves org-ci's Core pins to
step one's merge, has org-ci pass `event-name: ''` / `event-ref: ''`, and the
canary retargets those to `push` / `refs/heads/${{ matrix.branch }}` for every
consumer leg, with a canary test that no leg's verification runs under the
Core PR's event.

The CENTRAL-DIFF baseline per event class, a dated amendment of l9-ci-sdk ADR
0023 (operator row 23), is recorded in `docs/central-diff-baseline.md`.

Row 27 step two (2026-11-21): org-ci's Core pins name the change that ships
`event-name`, and org-ci passes `event-name: ''` / `event-ref: ''`. The canary
retargets them to `push` / `refs/heads/${{ matrix.branch }}` for every leg,
through `OPTIONAL_REPLACEMENTS`, since a base leg may render an org-ci.yml
older than them. The current org-ci.yml must carry them
(`ConsumerEventTests`). The same change makes the merge-group baseline
`merge_group.base_sha` (`docs/central-diff-baseline.md`).

## 46. Core's pinned toolchain is audited (2026-11-21) — TOOLCHAIN-AUDIT

Nothing audited the tools Core pins for every governed repository
(`.github/actions/install-consumer-ci/toolchain-lock.json`): a consumer's lock
export excludes them by design, and Core's own lock holds two packages.
`tools/audit_core_toolchain.py` resolves every Python tool that
`core-owned-tools.json` lists under `pip` (pip, pre-commit, ruff, mypy, pytest,
semgrep, bandit, pip-audit, uv) into pinned requirements, from the installs
Core actually performs: the consumer CI toolchain resolved together (as
`install.sh` installs it), Semgrep's hash-locked closure as written, and every
other tool resolved alone (as `security.yml` installs each). Each must be
covered at the lock's version, or the audit refuses. Separate installs can pin
one package at different versions, so the set is written as layers that each
name a package once, and `pip-audit --disable-pip --no-deps` audits every
layer. The log names the count. biome (npm), gitleaks (a binary) and the
interpreter are not Python packages and are out of this audit's scope.

`.github/workflows/self-toolchain-audit.yml` (`Core toolchain audit`) reports
on every pull request and merge group. It audits when the change touches the
lock, an audited install or the audit itself, where a known vulnerability
blocks; otherwise it reports not applicable. It audits nightly and by dispatch
regardless; there a finding fails the run, and the run, its summary and the
`toolchain-audit` artifact are the report. Org-ci does not consume it, so no
two-step activation applies. Making it a required check is a ruleset change
(the ruleset binds contexts from real runs, `.l9/release-plane.yaml`).

**Exceptions and the Semgrep re-lock (2026-11-21, addendum to §46).** The first
audit found 30 known vulnerabilities, all in Semgrep 1.171.0's hash-locked
closure. `locks/semgrep-1.171.0.txt` is re-locked with `lock_semgrep.py`
(urllib3 2.8.0, certifi 2026.11.20 and other patch updates; the engine stays at
1.171.0). Core's one exceptions file,
`.github/actions/install-semgrep/audit-exceptions.yaml`
(`l9.toolchain-audit-exceptions/v1`, a JSON document like the finding-waiver
ledger, whose entries need a Semgrep finding fingerprint and so cannot name an
advisory on a package), excepts one advisory on one `package@version`. Each
entry carries a concrete reason that it is not reachable in Core's use (checked
against how the pinned SDK invokes Semgrep), owner `l9-ci-core`, a creation
date, an expiry at most 14 days later, and a removal trigger. `audit_core_toolchain.py
judge` reads pip-audit's JSON, which is run without any ignore. The audit fails
on any of these:

- an open finding;
- a stale entry;
- an expired or malformed entry;
- a pinned package that pip-audit did not audit.

The log reads `<n> pinned package(s) audited, <m> finding(s) excepted, <k>
open`. pip-audit's readable report takes each exception as `--ignore-vuln`.
The subcommands are `resolve`, `exceptions` and `judge`. Promoting Semgrep
1.186.0 makes the pyjwt and mcp PYSEC entries stale, and they must then be
removed.

**wcmatch exception (2026-11-21, CTO decision).** GHSA-53pm-wgxf-c6qf on wcmatch
8.5.2 is reachable: `semgrep scan` matches the file names a PR author controls
against globs. It is still excepted, because the effect is on availability
only, the time it can take is bounded, and the bound fails closed:

- **Bounded time.** The SDK kills a scan after 300 s, and every Core job that
  runs Semgrep has `timeout-minutes`: 30 for each job, 60 for the nightly sink.
- **Fails closed.** A timed-out scan is a fatal TIMEOUT failure. A cancelled job
  publishes as `cancelled`, which
  `test_a_timed_out_or_cancelled_analysis_never_passes` covers. A cancelled
  canary leg is incomplete.
- **No shipped multi-star glob.** No glob that Core or the SDK ships has 3 or
  more stars.

The exception is removed when Semgrep allows wcmatch 11.2 or later.

**Semgrep 1.186.0 activated (2026-11-21, step B, step two).** The admit step
(#338) added Semgrep 1.186.0. This step makes it the default:

- **Pins.** The Core action pins in org-ci (and so in the inlined canary and
  nightly-sink) and analyze-semgrep's `install-semgrep` advance to `2ee1720b`.
  The only action change these pins pick up is `install-semgrep`.
- **Versions.** Every 1.171.0 default moves to 1.186.0: org-ci, analyze-semgrep,
  sdk-contract-check, `toolchain-lock.json` and the regenerated
  `tool-ownership.json`.
- **Exceptions.** At 1.186.0 the closure locks pyjwt 2.15.1 (no findings) and
  mcp 1.29.0. The 15 pyjwt and 8 mcp@1.23.3 exceptions are therefore stale and
  removed. Five mcp GHSAs, which need mcp 1.30.0, remain on mcp@1.29.0, as do
  opentelemetry-api (2) and wcmatch (1). Each reachability claim was
  re-checked against 1.186.0's source. The audit reads "105 pinned
  package(s) audited, 8 finding(s) excepted, 0 open".
- **Test.** The lock-binding test now skips the canary's base leg, which renders
  `origin/main` and so carries main's version during a version change.

`locks/semgrep-1.171.0.txt` stays for rollback.

## 47. Semgrep runs nightly, not on pull requests (2026-11-21) — amends §35, §40, §44

Operator decision: "the semgrep scan inside analyze must be removed and the
semgrep check moved to nightly". It supersedes row 23 for Semgrep. Record:
[`docs/semgrep-runs-nightly.md`](docs/semgrep-runs-nightly.md).

- **Required check.** `org-ci.yml` `Analyze (central Core)` runs repository
  verification, Biome, toolchain alignment and the security scan. It does not
  provision the SDK or run Semgrep, so no Semgrep result reaches a merge
  verdict. The scan tree and the CENTRAL-DIFF baseline (§44) left with it.
- **One Semgrep source.** `.github/workflows/central-semgrep.yml`
  (`workflow_call`, called by nothing) holds the whole chain: every planned
  instance (§35, L9-CI-CORE-003), the SDK gate, SARIF and artifacts.
- **Nightly.** `nightly-sink.yml` renders its scan from `central-semgrep.yml`
  (`python3 tools/nightly_sink.py render`): default branch, clean checkout,
  whole tree, findings to code scanning and the rolling issue.
- **Canary (§40).** `promotion-canary.yml` keeps the org-ci head and base legs
  and adds the nightly-scan legs `scan` and `scanbase`; the admitted-SDK leg
  (§43) is a scan leg. Scan legs run as a `nightly` event, as the sink does
  (whole tree, advisory), and are judged on concluding and on the findings the
  pull request adds. The verdict prints and judges both tables.

Tests: `tests/workflows/test_central_semgrep_required_instances.py`,
`tests/workflows/test_instance_runner_scan_root_paths.py`,
`tests/workflows/test_promotion_canary.py` (`ScanVerdictTests`),
`tests/tools/test_nightly_sink.py`.

## 48. Biome is its own check, judging incoming code only (2026-11-21) — amends §16

Operator decision. Record: [`docs/biome-check.md`](docs/biome-check.md).

- **Check.** `org-ci.yml` job `biome`, named `Biome`, beside `security` and
  `analyze`; `analyze` no longer installs or runs Biome. Blocking. It always
  reports: no `biome.json` / `biome.jsonc`, or no changed file in Biome's
  scope, is a success that says so.
- **Incoming code only.** A pull request is judged on the files it changes
  against its base, a merge group against `merge_group.base_sha`, a
  default-branch push against `before`; other events judge the whole tree.
  The paths come from `git diff --name-only --diff-filter=d <base> <revision>`
  and go to `biome ci` as arguments (Biome 2.5.8; `--changed --since` needs a
  merge base a shallow checkout cannot promise).
- **Nightly.** `nightly-sink.yml` renders the job's steps on the whole default
  branch, advisory, to code scanning category `l9-central/biome/`.
- **Canary (§40).** org-ci.yml jobs that run their own steps are siblings of
  every leg; their result is part of the leg record (`checks`).
- **Required.** Adding `Biome` to ruleset 21895545 is the operator's; GitHub
  lists the check only after it has reported once.

Tests: `tests/workflows/test_org_ci_biome_job.py`,
`tests/workflows/test_promotion_canary.py` (`StepJobTests`),
`tests/tools/test_nightly_sink.py`.

## 49. gitleaks, pip-audit and npm-audit are checks of their own; bandit is nightly (2026-11-21) — amends §47, §48

Operator decisions ("same approach for all tools"; bandit option A). Record:
[`docs/security-checks.md`](docs/security-checks.md).

- **Checks.** `org-ci.yml` jobs `gitleaks`, `pip-audit` and `npm-audit`, each
  named as its job, beside `Biome` and `analyze`. `analyze` no longer `needs`
  a security job and has no "Enforce security scan" step; `org-ci.yml` no
  longer calls `security.yml` (kept for `self-security.yml`). Each check
  always reports.
- **Incoming code only.** gitleaks scans the commits the event adds;
  pip-audit audits the full resolved lock only when a dependency manifest or
  lock changes, otherwise "dependencies unchanged"; npm-audit stays opt-in
  (off: "not applicable"), and when enabled audits only when `package.json` /
  `package-lock.json` change.
- **Modes unchanged.** gitleaks and pip-audit block; npm-audit is opt-in.
- **Nightly.** `nightly-sink.yml` runs the `gitleaks` check's step on the whole
  tree (`gitleaks dir`, SARIF `l9-central/gitleaks/`, counted), the
  `pip-audit` check's audit (ratcheted), and bandit: nightly only, advisory,
  SARIF `l9-central/bandit/` listed and never counted, the full JSON report
  kept as an artifact, tests excluded at any depth.
- **Signal.** Findings are annotated at file and line; a secret's value is
  never printed (gitleaks `--redact`; only file, line, rule and commit read).
- **Canary (§40, §48).** Each check is a sibling step job of every leg; its
  result is part of the leg record.
- **Required.** Adding `gitleaks`, `pip-audit` and `npm-audit` to ruleset
  21895545 is the operator's; each must report once first.

Tests: `tests/workflows/test_org_ci_security_checks.py`,
`tests/tools/test_nightly_sink.py`, `tests/workflows/test_promotion_canary.py`.

## 52. Core gitleaks rules for every repository (2026-11-21) — amends §37 and §49

Operator-directed correction. Record:
[`docs/gitleaks-core-rules.md`](docs/gitleaks-core-rules.md).

- **Preset only.** The gitleaks step (org-ci.yml and security.yml, the same
  script) writes `[extend] useDefault = true`, the Core `[[rules]]` block,
  and the repository's `[allowlist]` when it has one. Repository `[[rules]]`
  are not copied, so a default id in `.gitleaks.toml` cannot replace a
  default rule and does not fail the job. EIE and CEG keep their files.
- **Core rules.** Consumer rules that caught what the defaults miss are Core
  rules (`l9-*`) in `presets/security/.gitleaks.toml`; the step embeds the
  same block (test-bound) and applies it in every repository.

Tests: `tests/workflows/test_gitleaks_core_rules.py`,
`tests/workflows/test_security_consumer_scope.py`.

## 50. CodeQL is one org-wide check, judging only what a change introduces (2026-11-21)

Operator decision. Record: [`docs/codeql-check.md`](docs/codeql-check.md).

- **Check.** `org-ci.yml` job `codeql`, named `CodeQL`, beside the other
  checks; `contents: read` only (L9-CI-CORE-005), so it uploads nothing on a
  pull request and does not use `codeql-action`. The CodeQL CLI comes from the
  checksum-pinned official bundle (2.27.5).
- **Only new results.** The revision and the event's base are both analyzed
  (build-mode none, `security-extended`; `actions` for workflow or action
  files, and python, javascript, ruby, java, csharp, rust by their files). A
  result the base lacks (rule, path, `primaryLocationLineHash`) at level error
  or security severity 7.0+ fails; other new results warn. No base (dispatch,
  canary): nothing is new.
- **Nightly.** `nightly-sink.yml` runs the check's steps on the whole tree and
  publishes `l9-central/codeql-<language>/`, counted. Default setup blocks
  CodeQL uploads: the sink publishes every other category first, then fails
  the night naming the refused CodeQL categories.
- **Migration.** (a) the check lands, (b) per-repository CodeQL files are
  deleted, (c) default setup is turned off; file and click lists in the
  record. Requiredness (ruleset 21895545) is the operator's.

Tests: `tests/workflows/test_org_ci_codeql_job.py`,
`tests/tools/test_nightly_sink.py`, `tests/workflows/test_promotion_canary.py`.

## 51. actionlint is one org-wide check, judging changed workflows (2026-11-21)

Operator decision. Record: [`docs/actionlint-check.md`](docs/actionlint-check.md).

- **Check.** `org-ci.yml` job `actionlint`, named `actionlint`, blocking,
  `contents: read`. A pull request, merge group or push judges the workflow
  files it changes (every workflow when an action definition changes);
  other events and the nightly sink judge every workflow. It always reports.
- **Pin.** Core's toolchain lock: `toolchain-lock.json` `actionlint` and
  `install-consumer-ci/locks/actionlint-<version>.json` (sha256), bound to the
  job's literals by test; `tool-ownership.json` now owns actionlint.
- **Deterministic.** shellcheck and pyflakes integrations are off (the runner
  image's copies are unpinned). A repository's `.github/actionlint.yaml`
  applies; Core's ignores only `job.workflow_sha` in `settings-runner.yml`.
- **Generated workflows.** The canary and sink renderers write an undeclared
  `inputs.X || default` as its default and the leg record reads only its own
  leg's steps, so Core's generated workflows pass actionlint.
- **Nightly.** `l9-central/actionlint/`, counted.

Tests: `tests/workflows/test_org_ci_actionlint_job.py`,
`tests/tools/test_nightly_sink.py`, `tests/workflows/test_promotion_canary.py`,
`tests/workflows/test_workflow_toolchain_pins.py`.
- **No base (amendment, same day).** A dispatch or a promotion-canary leg
  has no base: actionlint judges every workflow and reports the findings as
  warnings, never failing, as CodeQL does (§50). Changed files still block.

## 53. no-bytecode and sha-pins are org-wide checks (2026-11-21)

Operator-directed correction. Record: [`docs/hygiene-checks.md`](docs/hygiene-checks.md).

- **Checks.** `org-ci.yml` jobs `no-bytecode` and `sha-pins`, blocking,
  `contents: read`, always reporting: what a pull request, merge group or push
  adds or changes; with no base (dispatch, canary) every file, reported; the
  nightly sink every file, to code scanning, counted.
- **sha-pins** ports `.github` `ops/audit-sha-pins.sh` (full 40-character SHA,
  frozen Core tags `@v1`/`@v2`/`@v2.0.0`), adding action definitions and
  docker digests. **no-bytecode** is new: the named `.github` script does not
  exist.

Tests: `tests/workflows/test_org_ci_hygiene_checks.py`, `tests/tools/test_nightly_sink.py`.

## 54. The pull-request service tier is a dormant capability (2026-11-30) — Quantum-L9/l9-ci-core#377

Operator decisions recorded on #377 (2026-11-30): option A (derive, never
copy), the optional `Repo.mk` target `repo-test-services` run directly after
the existing `implemented_leaves()` check (no `make-v3` facade), and the check
name `Services (central Core)`, advisory and non-required. Merge only if
dormant: no repository gets a new job or check until activation.

- **What lands.** `.github/actions/resolve-service-tier/` (`action.yml`,
  `service_tier.py`), referenced by **no** workflow. `--resolve` reads the
  runner-supplied repository's admitted deep entry point
  (`.github/nightly/deep-entrypoints.json`, through
  `tools/nightly_dispatch.py::load_entrypoints`) at the pull request's base
  revision and emits the one service job's containers and the env of its
  `make test-deep` step for the fixed service ids `neo4j` and `postgres`. An
  absent id has an empty image ("the service will not start"). An image not
  pinned by `@sha256`, an expression, an unsupported service key, a service id
  outside the fixed set, or an ambiguous job or step fails closed. Core holds
  no copy of any pin or env. `--check-leaf` proves `repo-test-services` is
  declared, `.PHONY` and implemented, all unconditionally. The action installs
  PyYAML at Core's `requirements-ci.txt` pin into a virtual environment of its
  own (`--only-binary :all:`) and writes outputs in GitHub's delimiter form, so
  a multi-line `options` value stays one output.
- **What does not land.** No `org-ci.yml` job, no change to any workflow
  (`promotion-canary.yml` included), no pin advance, no enrolment, no ruleset
  change, no `.l9/repo-workflow.json` field (§13, §14). Admission is unchanged:
  `repo-test-services` is not a required leaf of `make-v1` or `make-v2`.
- **Dormancy is tested.** `tests/actions/test_resolve_service_tier.py`
  `DormancyTests` fails if any workflow or other action references the
  resolver, or if `org-ci.yml` gains a job with `services:` or the name
  `Services (central Core)`. The activation PR replaces those assertions.
- **Activation.** The operator's activation PR, step by step, including the
  promotion-canary change it requires and the open fork-PR decision:
  `docs/ACTIVATION.md` § "Activate the pull-request service tier".

Tests: `tests/actions/test_resolve_service_tier.py`,
`tests/repo_execution/test_service_tier_leaf.py`.

## 55. Budgeted full suite (2026-12-01) — amends §14 — campaign ci-core-analyze-01

Operator decision D1: a repository whose required make test phase is a cheap
whole suite passes the pull-request expense judge by declaring a measured
budget. Design approved as D2 (ceiling 120 s). Full text:
`docs/repository-execution-runtime.md` § "Budgeted full suite (2026-12-01)";
decision record `docs/campaigns/ci-core-analyze-01/DECISIONS.md` (D1, D2).

- **§14 amended.** `.l9/repo-workflow.json` is the three required fields plus
  one optional key, `pr_test_budget_seconds`: an integer from 1 to
  `PR_TEST_BUDGET_CEILING_SECONDS` (120, defined once in
  `tools/l9_repo/contract.py`; `tools/pr_expense_guard.py` mirrors it under an
  equality test). Every other field still fails. It neither selects nor weakens
  the enforcement mode (§13).
- **Judge.** Under a valid budget the required phase's findings become one
  passing `BUDGETED_FULL`; workflow, pre-commit, parse and contract findings,
  and code run from outside the revision, keep their verdicts and every
  failing status outranks it. Only a V2 contract declares a budget. Unknown
  stays fail-closed. No allowlist and no per-repository exemption exist.
- **Writers.** `stamp` and `reconcile --facade` carry a declared budget and
  refuse an invalid one, writing nothing; they never erase a declaration.
- **Enforcement.** `run-repository-verification` runs the budgeted phase with
  the budget as its timeout and fails naming phase, budget and measured
  seconds.
- **Activation is the §16 pin advance.** The judge is live at Core `main`; the
  contract key and its enforcement activate when `CORE_ACTIONS_PIN` advances
  to a commit `main` contains (§34), so a budget cannot be declared before the
  workflow enforces it. A consumer declares its budget only after that pin
  advance.

Tests: `tests/workflows/test_pr_expense_guard.py` `BudgetedFullSuiteTests`,
`tests/repo_execution/test_contract.py` `TestBudgetTests`,
`tests/repo_execution/test_stamp.py`, `tests/repo_execution/test_facade.py`,
`tests/workflows/test_signal_law_failures.py` `BudgetedPhaseTests`.

## 56. The §16 pin advance to 626a744, applied (2026-12-01) — campaign ci-core-analyze-01 L2

Every Core composite-action pin at `7657bbfa87a2c329f4af892f416742412d352245`
advances to `626a7440d465ef5b04667b366049f5d437ca05fa`, the merge commit of
#381 on `main` (§16, §34), so the budgeted full suite (§55) reaches the fleet.
Built for canary evidence (operator decision D4): merged only on the master's
directive after the operator decides on the per-consumer canary verdicts.

- **Rewritten:** `org-ci.yml`, `central-semgrep.yml`, `nightly-sink.yml`
  (`python3 tools/advance_core_action_pins.py --workflow <file>
  626a7440d465ef5b04667b366049f5d437ca05fa`), the one `7657bbfa` pin in
  `analyze-semgrep.yml` (its `a0c7178` and `44d85a6` pins are older and stay
  as they are), and `promotion-canary.yml` re-rendered
  (`python3 tools/promotion_canary.py render`): its head leg carries the new
  pins and its base leg keeps `main`'s `7657bbfa`, by design.
- **Activated** (code under the pinned actions that changed since `7657bbfa`:
  `run-repository-verification` and the `tools/l9_repo` it runs):
  - #381 (L1): `pr_test_budget_seconds` (1..120) is a valid contract key;
    `run.py` runs the required test phase under that timeout.
  - #374: `python3 -m tools.l9_repo … reconcile --facade` can migrate a
    consumer between released facades (acts only when a consumer runs it).
  - #371: the required-repositories receipt's registry source moves from
    `08b2d07` to `d0d2927`; the member list is unchanged.
- **Not activated** (no Core workflow pins them): #378
  `resolve-service-tier`, #375 `container-release`, `b0b2e16`
  `run-supply-chain --no-build`, and `install-consumer-ci/tool-ownership.json`
  (served by the frozen `v2` tag).
- **Rollback:** `python3 tools/advance_core_action_pins.py
  7657bbfa87a2c329f4af892f416742412d352245` (and `--check`) on the same
  workflows, the canary re-rendered, in one PR. If any consumer has declared
  `pr_test_budget_seconds` by then, that consumer removes the field **first**;
  otherwise the rolled-back contract rejects the key as unsupported.

## 57. The §16 pin advance to cf7b7eb, SDK 7de738e9 (2026-12-01) — campaign ci-core-analyze-01 L9b

Every Core composite-action pin at `626a7440d465ef5b04667b366049f5d437ca05fa`
advances to `cf7b7ebac07f9bc26e73123e27ddc8cebb898858`, the merge commit of
#395 (L9a) on `main` (§16, §34). The scan's SDK fallback moves with them, from
`4a887396990a59ffb4a7108790b2fa1005c7865d` to
`7de738e9d33193f2ca72bbd6f8de4d1b92f5011c` (l9-ci-sdk#149, L8a). This is the
second of the two promotion steps (§43); L9a was the first. It was built for
evidence (operator decision M5): it merges only on the master's directive,
after the operator decides on the per-consumer canary verdicts.

- **Rewritten:**
  - `org-ci.yml` and `central-semgrep.yml`, by
    `python3 tools/advance_core_action_pins.py --workflow <file>
    cf7b7ebac07f9bc26e73123e27ddc8cebb898858`; `--check` passes on both and
    on `nightly-sink.yml`.
  - The one `626a744` pin in `analyze-semgrep.yml` (`install-semgrep`). Its
    `a0c7178` and `44d85a6` pins are older and stay as they are, as in §56.
  - The `sdk-revision` fallback in `central-semgrep.yml`.
  - `nightly-sink.yml` (`python3 tools/nightly_sink.py render`) and
    `promotion-canary.yml` (`python3 tools/promotion_canary.py render`),
    re-rendered. The canary's head leg carries the new pins and the new
    fallback; its base leg keeps `main`'s `626a744` and `4a887396`, by
    design.
- **Activated:** the only change under the pinned actions since `626a744`
  is #395, the `provision-sdk` manifest that admits SDK `7de738e9` by
  default. Through it, consumers receive the SDK delta from `4a887396` to
  `7de738e9`:
  - #149 (L8a): four routing and transport rules narrowed by code shape;
  - #145: SHA-1 with `usedforsecurity=False`;
  - #146: Semgrep 1.186.0, the same as Core's lock;
  - #147: gate-result `schema_version` 1.1.0, with reasons that name their
    subjects;
  - #148, #115 and #116: SDK CI and dev dependencies only.

  `requirements.txt` is byte-identical, so the runtime lock is unchanged.
- **Known reader limit:** `render-publication` accepts gate-result 1.0.0
  only (F11, lane L11). It is reached only by `publish-analysis.yml`, whose
  pins and `analyze-semgrep.yml` fallback (`bc678190`) this advance does not
  move.
- **Rollback, in this order:**
  1. Revert L8b if it has merged.
  2. Run `python3 tools/advance_core_action_pins.py
     626a7440d465ef5b04667b366049f5d437ca05fa` (and `--check`) on the same
     workflows, with the `sdk-revision` fallback back to `4a887396` and the
     canary re-rendered, in one PR.
  3. Revert L9a's default to `4a887396`.

## 58. Core references its own actions by `$/`: the checkers first (2026-12-01) — amends §8 and §16 — operator decision M14, campaign ci-core-analyze-01 PIN-2a

Operator decision M14: Core will reference its own composite actions as
`uses: $/.github/actions/<name>` instead of a Core commit SHA. GitHub documents
the form in "Example: Using an action in the same repository as the workflow at
the running commit (recommended)"
(https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax):
a `$/` reference "resolves to that repository at the running commit (the same
SHA as the running workflow or action)", needs no checkout, "must not include
an `@{ref}` suffix", and "always resolves against the repository of the file it
appears in, not the repository that called it". It is not available on GitHub
Enterprise Server, and it needs runner 2.336.0 or newer (GitHub changelog,
2026-07-30).

The organization's sha-pins and actionlint checks run from Core `main`, so no
pull request that uses `$/` can pass them until `main` accepts it. The change
therefore lands in two steps (CTO split): **PIN-2a** (this section) teaches
Core's checkers the `$/` form and changes no `uses:` line; **PIN-2b** converts
the workflows, reduces the pin-advance tooling and amends §16's activation.

### §8 as amended

- "External actions are SHA-pinned." → every action outside the file's own
  repository is SHA-pinned (40-hex lowercase); `$/.github/actions/<name>` is the
  only reference without a ref.
- "The integrity checker scans … every remote `uses:` edge is a full lowercase
  commit SHA." → and a `$/` edge names one of the repository's own
  `.github/actions/`, carries no `@<ref>` and no `..`; any other `$/` edge is
  refused.
- "Composite actions are local leaf adapters and may not nest a remote
  `Quantum-L9/l9-ci-core` action edge." → nor a `$/` edge (GitHub allows one;
  L9 does not).
- "Core composite actions referenced from the central workflow use fully
  qualified immutable Core SHAs." and "Never use floating `@main`
  references." → unchanged by PIN-2a; PIN-2b amends the first.

### §16

Unchanged by PIN-2a: `org-ci.yml` still pins Core's actions by SHA and
activation is still a pin advance. PIN-2b moves activation to the Core merge.

### Enforcement (the same rule in four places)

`org-ci.yml` sha-pins (rendered into `nightly-sink.yml` and the promotion
canary), `tools/check_workflow_integrity.py`,
`.github/actions/validate-release/validate_release.py` and
`tests/architecture/test_external_action_pins.py`: `$/.github/actions/<x>`
passes; `$/` with `@<ref>`, with `..`, outside `.github/actions/`, or inside an
action definition fails; an `owner/repo` reference without a 40-hex SHA, and
Core at `@main`, still fail.

## 59. CI-CLASS: a change's class decides what org CI runs, off by default (2026-12-02) — campaign ci-core-analyze-01 CI-CLASS

Spec: `docs/campaigns/ci-core-analyze-01/lanes/CI-CLASS-spec.md` (revision 4).
Operator direction (2026-12-01): "not all pr's are created equal so they
should NOT be treated equal".

- **One classifier.** Every org-ci job runs the same class step, `Classify the
  change (CI-CLASS)`. It fetches `tools/pr_class.py` and `.l9/pr-classes.json`
  from Core at `github.workflow_sha`, as the expense judge fetches its module,
  and classes the `pull_request` or `merge_group` diff (base from the event
  payload, head `github.sha`) as `docs`, `tests`, `pin`, `ci` or `code`. A mixed
  diff takes the strictest class. It never fails a job: every error, an
  unclassed event, an unreadable base, an empty diff, or a revision that is not
  the run's own (`GITHUB_SHA`) is `code`.
- **Core decides, never the consumer.** `.l9/pr-classes.json` is Core's: a kill
  switch and, per repository, `mode` (`off`, `shadow`, `on`), `docs_allowlist`,
  `code_docs` and `test_roots`. A repository not listed is `off`. The class
  step also carries `PR_CLASS_REPOSITORIES`, the non-`off` entries of that
  file (held equal by a test). A repository not in it, or an event other than
  a pull request or merge group, is `code` before any network step, so an
  `off` consumer pays nothing. The fetch, blob reads and classifier are
  bounded by `PR_CLASS_TIMEOUT` (60 s) and git's low-speed limit; a timeout is
  `code`. Consumer
  `.l9/ci.json` is unchanged (`consumer-metadata-bounded`, §1: a repository may
  not define how CI governs it). As shipped, `kill_switch` is `false` and no
  repository is listed, so every run is `code` and runs exactly as before.
- **What changes, and only under `on`.** A `docs` change runs `analyze` lean:
  no apt cache and no repository verification, and `Enforce repository
  verification` accepts `class:not_applicable` only when the class is `docs`,
  the class step said lean, and verification was skipped, never when it ran.
  CodeQL runs its short step when the diff touches no file of a language it
  analyses, in every class; any doubt runs it in full. gitleaks, no-bytecode,
  Biome, pip-audit, npm-audit, sha-pins and actionlint run as before and print
  the class. No job is skipped by `if:`; every gate is on a step.
- **Kill switch.** `"kill_switch": true` in `.l9/pr-classes.json` turns every
  repository back to `code` on the next run of every consumer, with no pin
  advance: the classifier reads it at the running workflow's own revision.
- **Labels only raise.** `ci:full` forces `code`; any other `ci:` label is
  ignored and the summary says so.
- **Renders.** The promotion canary's legs retarget `github.sha`, so the class
  step sees a revision that is not the run's own and runs every leg in full.
  The nightly sink runs CodeQL without the class gate.

Tests: `tests/workflows/test_pr_class.py`.

## 60. CodeQL on a change: head only, changed lines, touched languages (2026-12-03) — amends §59 and docs/codeql-check.md

Operator direction (2026-12-03): "drop the base from PRs entirely … judge only
the PR's own lines … scan only languages the PR touches". The base analysis
was half of the CodeQL job's time (Cursor-Governance #1325: 211 s of 424 s),
and base reuse rarely hit because consumers run no org-ci on default-branch
push.

- **Head only.** With a base (pull request, merge group, default-branch push)
  the `codeql` job analyses the evaluated revision and nothing else.
- **Changed lines.** `codeql_scope` records, per file, the line spans the
  change adds or modifies (`git diff --unified=0 -M --diff-filter=AMR`).
  `codeql_verdict` judges only results whose region overlaps one; at level
  `error` or security severity 7.0 or above they fail the check. Results
  elsewhere are counted in the summary and left to the nightly run. Unrecorded
  lines with a base fail closed.
- **Touched languages.** A language is analysed only when the change adds,
  modifies or renames a file of it. A change touching none skips install and
  analysis and passes. Without a base (dispatch, the canary, the nightly sink)
  every tracked language is analysed, as before.
- **Accepted gap.** A change in one file producing a result in another,
  untouched file passes the pull request; the nightly full scan reports it.
- **Permissions.** CODEQL-BASE-REUSE is retired: `tools/codeql_base_reuse.py`
  and its fixture are deleted, the job and the default-branch push caller hold
  `contents: read` only, and `JOB_READ_ONLY_PERMISSIONS` is empty.
- **Renders.** `nightly-sink.yml` drops the CI-CLASS gate and keeps the
  language condition; `promotion-canary.yml` is re-rendered.

Tests: `tests/workflows/test_org_ci_codeql_job.py`,
`tests/tools/test_nightly_sink.py`, `tests/governance/test_ci_runtime_invariants.py`.

## 61. The §16 pin advance to 6209f25: PR test scope reaches the fleet, Cursor-Governance on (2026-12-03)

Operator instruction, verbatim: "advance the Core action pin and turn off
shadow mode". Every current Core composite-action pin at
`cf7b7ebac07f9bc26e73123e27ddc8cebb898858` advances to
`6209f251d49b607f11ed08983f1ea17503274772`, the merge commit of #424
(PR-TEST-SCOPE, `docs/pr-test-scope.md`) on `main`, by the §57 procedure:

- **Rewritten:** `org-ci.yml` and `central-semgrep.yml`, by
  `python3 tools/advance_core_action_pins.py --workflow <file> 6209f25…`;
  `--check` passes on both and on `nightly-sink.yml`. The one `cf7b7eb` pin in
  `analyze-semgrep.yml` (`install-semgrep`); its older pins stay, as in §56.
- **Re-rendered:** `nightly-sink.yml` (`tools/nightly_sink.py render`) and
  `promotion-canary.yml` (`tools/promotion_canary.py render`); the canary's
  base leg keeps `main`'s `cf7b7eb` by design. The SDK default is unchanged
  (`7de738e9`), and `tools/render_sdk_pins.py --check` passes.
- **Tests that pin the current revision:** `PIN` in
  `tests/workflows/test_org_repository_verification.py` and
  `LOCKED_SEMGREP_ACTION` in `tests/workflows/test_workflow_toolchain_pins.py`.
- **Activated:** the scoped pull-request test phase in
  `run-repository-verification`. `.l9/pr-test-scope.json` turns
  `Quantum-L9/Cursor-Governance` from `shadow` to `on`; every other
  repository stays `off`. `merge_group`, push and the nightly full suite are
  never scoped, and an unmappable change, a missing base or a tool failure runs
  the whole suite.
- **Rollback:** the same procedure back to `cf7b7eb`, or set
  `kill_switch: true` (or the repository to `shadow`) in
  `.l9/pr-test-scope.json` without moving a pin.

## 62. The promotion canary is committed compact (2026-12-08) — amends §40 and §41 — campaign ci-core-analyze-01 CORE-CANARY

GitHub starts no run for a workflow file over 512,000 bytes. After #439's
272-byte `MERGE_GROUP_BASE` block, `tools/promotion_canary.py render` would
have written 512,042 bytes, so the canary could not be re-rendered and
`test_the_committed_canary_fits_githubs_workflow_file_limit` failed. Most of
the file was repetition: each side's eight sibling jobs and three legs repeat
steps (the CI-CLASS step alone was 18 copies, 61 KB), and the base side
repeats every head step a pull request leaves unchanged.

- **What is committed.** `render` still builds the full workflow, exactly as
  §40/§41 describe. A final pass (`compact`) then writes every step that repeats
  an earlier step byte for byte as `- *c<12 hex>`, an alias of that first
  occurrence. The first occurrence carries the anchor `- &c<12 hex>` on its own
  line. The name is the sha256 digest of the step's text. A YAML alias is the
  same node, so GitHub, actionlint and every YAML reader see the expanded
  workflow: no step, pin, condition or verdict changes. No merge key (`<<`) is
  written, since GitHub does not support it, and every anchor is used.
- **Everything compares expanded text.** `expand` restores the full text byte
  for byte. `embedded_base` and `embedded_provider` read the expanded workflow.
  `render --check`, the plan's `head-current` and `base-current` proofs and
  `tools/render_sdk_pins.py` therefore keep §41's byte-identity semantics.
  `compact` refuses a result that does not expand to its render.
- **Mirror lines stay literal.** A step that carries the SDK revision fallback
  (`['sdk-revision'] || '`) is never aliased. `render_sdk_pins` rewrites that
  line in place, and an advance must not move it or change another leg through
  an anchor.
- **A hand edit is drift.** An edited anchor expands to what it now says. The
  re-render names it by its new digest, and `render --check` reports the line.
- **Size:** 512,042 bytes expanded, 295,727 compact. The limit is 512,000; the
  test now also requires at most 460,800 (10% headroom).
- **Rollback:** revert. The expanded render is over the limit, so rolling back
  also needs a canary that fits by other means.

Tests: `tests/workflows/test_promotion_canary.py` (`CompactFormTests`,
`test_the_committed_canary_keeps_a_tenth_of_the_limit_free`),
`tests/tools/test_advance_core_action_pins.py`, `tests/tools/test_render_sdk_pins.py`.

## 63. The §16 pin advance to f750d4b (2026-12-08) — campaign ci-core-analyze-01 CORE-CANARY, decision CL2=A

Every current Core composite-action pin at
`6209f251d49b607f11ed08983f1ea17503274772` advances to
`f750d4bbc740b88637035c01f395c58e9efd3ddd`, the merge commit of #439 (CI-LAT-2)
on `main`. It follows §57 and §61, and lands in the same pull request as §62,
whose compact canary this render needs.

- **Rewritten:**
  - `org-ci.yml` (5 pins) and `central-semgrep.yml` (14 pins), by
    `python3 tools/advance_core_action_pins.py --workflow <file> f750d4b…`.
    `--check` passes on both and on `nightly-sink.yml` (15).
  - The one `6209f25` pin in `analyze-semgrep.yml` (`install-semgrep`, line
    295). Its older pins stay, as in §56.
- **Re-rendered:** `nightly-sink.yml` (`tools/nightly_sink.py render`) and
  `promotion-canary.yml` (`tools/promotion_canary.py render`).
  - The canary is 306,305 bytes compact while head and base differ.
  - Its base leg keeps `main`'s `6209f25` by design. All 17 remaining
    `6209f25` uses are inside the base-leg markers.
  - The SDK default is unchanged (`7de738e9`), and
    `tools/render_sdk_pins.py --check` passes.
- **Tests that pin the current revision:** `PIN` in
  `tests/workflows/test_org_repository_verification.py`,
  `LOCKED_SEMGREP_ACTION` in `tests/workflows/test_workflow_toolchain_pins.py`,
  and the canary mirror line in `tests/tools/test_advance_core_action_pins.py`.
- **Activated** (code under the pinned actions that changed since `6209f25`):
  - #439 (CI-LAT-2), `run-repository-verification`: a merge group is scoped by
    its own range. Only a scoped run is budgeted, and only in scope-on
    repositories. `.l9/pr-test-scope.json` is read at the running workflow's
    revision, so Cursor-Governance's `on` (#425) is already live.
  - #436 (H3), `check-toolchain-alignment`: reports tool pins in Makefile and
    Repo.mk recipes. Advisory.
  - #434 (CORE-OBS-SHADOW), `provision-sdk`'s manifest: SDK `7de738e9` admits
    the `observation project-*` subcommands that the shadow Assurance
    producers call.
- **Not activated:** #438's `install-consumer-ci` binary locks
  (`install-consumer-ci` is not pinned by these workflows). #437 and #419
  (`pr_expense_guard.py`) and #420 (`pr_class.py`) are fetched at
  `github.workflow_sha`, not at a pin. #418 and #435 are nightly.
- **Canary plan:** Cursor-Governance, then Semantic Compiler, then Website-Bot.
  Baseline Analyze times: 14m24s (CG#1600), 11m54s (#1555), 10m17s (#1557).
- **Rollback:** revert. Alternatively, run the same procedure back to
  `6209f25` and re-render the canary.

## 64. Every Analyze job uploads a receipt (2026-12-08) — campaign ci-core-analyze-01 CORE-RECEIPT, #447

`Analyze (central Core)` ends with `Write the Analyze receipt`, `Upload the
Analyze receipt` and `Confirm the Analyze receipt artifact`. All three run with
`if: always()` and fail closed. They upload
`l9-core-analyze-receipt-<run_id>-<run_attempt>-<matrix_id>`, which holds
`l9.core-analyze-receipt/v3` (`.l9/core-analyze-receipt.schema.json`,
`tools/analyze_receipt.py`) and the raw report. Consumer: Quantum-L9/.github#333
(D7). Details are in `docs/analyze-receipt.md`.

- **Counts come only from structured runner output, per phase**
  (`l9.core-analyze-receipt/v2`, CTO answer (a)). `run-repository-verification`
  runs every phase with the `l9_analyze_report` pytest plugin. It uses
  `PYTEST_PLUGINS`; the test scope keeps `PYTEST_ADDOPTS`. Each phase writes
  its own session file, `phases.json` lists every planned phase, and the test
  phase's scope decision goes to `test-scope.json`. A phase without a
  structured report, for example a `unittest` run, is listed with counts
  `unknown` and the reason, never left out.
- **Collection completeness** (CTO REMEDIATE 449, PEC-CORE-5): the receipt
  compares the test ids the test phase collected with the set
  `tools/expected_tests.py` derives from the git tree at the tested revision,
  bounded by the repository's declared `test_roots` in Core's
  `.l9/pr-classes.json`; the run's own configuration only widens it.
  `complete` is true only when nothing is missing, no declared root is
  uncovered (`uncovered_roots`), and the run was full and not partial. No
  declared roots, or anything else that cannot be derived, gives
  `complete: "unknown"`.
- **unittest test phases** (CORE-UNITTEST-HOOK): `pytest_report/sitecustomize.py`
  loads `l9_analyze_unittest`, which writes the same session line for a
  `python -m unittest` run (Core's own `REPO_TEST_RUNNER` included), so such a
  phase is proven complete or incomplete too. It reaches the fleet with the
  next §16 pin advance. `verdict.result` is `pass` only when every obligation
  (`revision_bound`, `scope_recorded`, `expected_derived`,
  `collection_complete`, `tests_passed`) is satisfied. The job fails when the
  upload names no receipt artifact.
- **Unchanged:**
  - no option a phase runs with, and no budget or scope rule;
  - the expense judge;
  - the required check's name;
  - which checks are required.

  A consumer whose pytest cannot load the plugin runs the phase again without
  it, and that run decides.
- **Activation:** the receipt steps are live with this change. The structured
  report needs the next §16 pin advance, because `run-repository-verification`
  is pinned by `CORE_ACTIONS_PIN`. Until then the receipts list no phases and
  say why in `phases_reason`.
- **Retention:** 90 days. Longer resolution for D7 is an operator item.

## 65. The §16 pin advance to 0e64377 (2026-12-08) — campaign ci-core-analyze-01 CORE-PIN-ADVANCE

Every current Core composite-action pin at
`f750d4bbc740b88637035c01f395c58e9efd3ddd` advances to
`0e64377df3805ffe6cf8dffbe4937875fed59481`, the merge commit of #461 on
`main`, by the §63 procedure. It activates §64's structured report, so an
Analyze receipt carries its phase record and a `complete` value.

- **Rewritten:**
  - `org-ci.yml` (5 pins) and `central-semgrep.yml` (14 pins), by
    `python3 tools/advance_core_action_pins.py --workflow <file> 0e64377…`.
    `--check` passes on both and on `nightly-sink.yml` (15).
  - The one `f750d4b` pin in `analyze-semgrep.yml` (`install-semgrep`, line
    295). Its older pins stay, as in §56.
- **Re-rendered:** `nightly-sink.yml` (`tools/nightly_sink.py render`) and
  `promotion-canary.yml` (`tools/promotion_canary.py render`). The canary's
  base leg keeps `main`'s `f750d4b` by design; all 17 remaining `f750d4b` uses
  are inside the base-leg markers.
- **Tests that pin the current revision:** `PIN` in
  `tests/workflows/test_org_repository_verification.py` and
  `LOCKED_SEMGREP_ACTION` in `tests/workflows/test_workflow_toolchain_pins.py`.
  The canary mirror line in `tests/tools/test_advance_core_action_pins.py` did
  not move.
- **Activated:** only `run-repository-verification` changed between the two
  revisions:
  - #449: every phase runs with the `l9_analyze_report` plugin; session lines
    carry `items` and `rootdir`; the test scope records `selected_paths`;
  - #456: the plugin drops itself from `PYTEST_PLUGINS` once loaded, so a test
    that starts its own pytest with its own `PYTHONPATH` is unaffected. A first
    advance to `2ec6257` (#449 alone) failed the EIE canary leg on exactly that
    (run 48070868346, job 147495820541);
  - #455: a `python -m unittest` test phase writes the same session line
    (`pytest_report/sitecustomize.py`, `l9_analyze_unittest`);
  - #460: the unittest hook installs once whatever copies of it are on
    `PYTHONPATH`. An advance to `94f715e` (without it) failed Core's own canary
    leg: its tests run with the pinned copy and the repository's copy, which
    installed each other without end (run 48089649947, job 147563240699).

  #461 changes tests only. An advance to `bf2e85c` (with #460, without #461)
  failed Core's own canary leg again (run 48147026803, job 147767379584):
  under the activated hook the hook's in-process tests inherited the
  already-wrapped `TextTestRunner.run`, #460's once-only marker rightly
  refused a second wrap, and their own reporters never wrote (1 failure,
  5 errors). The tests now measure a pristine runner.

  The SDK default is unchanged (`7de738e9`), and
  `tools/render_sdk_pins.py --check` passes.
- **Effect on receipts:** a pytest or unittest consumer with declared
  `test_roots` (Cursor-Governance, Core) gets `complete` true or false. Every
  other consumer stays `complete: "unknown"`, never `pass`.
- **Rollback:** revert, or run the same procedure back to `f750d4b` and
  re-render the canary.

## 66. The §16 pin advance to b892d2a: Semgrep 1.188.0 activated (2026-12-09) — CI-FR01 B8 step two

Step two of #479 (`docs/campaigns/ci-fr01/SEMGREP-MCP.md`, Packaging). The
`Core toolchain audit` had failed on `main` and on every Core pull request
since the eight Semgrep 1.186.0 exceptions expired on 2026-12-05
(`GHSA-5h93-6whr-6q8j expired on 2026-12-05; fix or renew it`). No exception
is renewed or added.

- **Pins.** Every current Core composite-action pin at
  `0e64377df3805ffe6cf8dffbe4937875fed59481` advances to
  `b892d2aebed8117c1809c3b5789f5ac8b31e7305`, the merge commit of #479 on
  `main`, by the §63 procedure: `org-ci.yml` (5) and `central-semgrep.yml`
  (14) by `tools/advance_core_action_pins.py`, `--check` passing on both and on
  `nightly-sink.yml` (15), and the one `install-semgrep` pin in
  `analyze-semgrep.yml`.
- **Versions.** Every 1.186.0 default moves to 1.188.0: `toolchain-lock.json`,
  the regenerated `tool-ownership.json`, org-ci, central-semgrep,
  analyze-semgrep and sdk-contract-check.
- **Re-rendered:** `nightly-sink.yml` and `promotion-canary.yml`. The canary's
  base leg keeps `main`'s `0e64377` and 1.186.0 by design.
- **Exceptions.** The audited closure is now `locks/semgrep-1.188.0.txt`
  (mcp 1.30.0, wcmatch 11.2, opentelemetry-api fixed), so all eight entries
  match no finding and are deleted; `audit-exceptions.yaml` is empty. The
  audit reads `105 pinned package(s) audited, 0 finding(s) excepted, 0 open`.
- **Activated** besides `install-semgrep` (#479: `--no-deps` install and
  `verify_closure.py`): #491's `resolve-governance/semgrep-policy.yaml`
  classification of the location-independent SDK rule id.
- **Consumer effect** (SEMGREP-MCP.md, "Semgrep 1.188.0 itself re-anchors rule
  `paths` globs"): rule `paths` globs with a non-trailing slash become
  root-anchored. On the measured trees no finding changes.
- **Rollback:** revert. `locks/semgrep-1.186.0.txt` stays.

## 67. Documentation is never generic code-quality scope (2026-12-09) — realizes `Quantum-L9/.github` ADR-0021; amends §24, §25 and §48

Operator decision, recorded at its owner as `Quantum-L9/.github`
`docs/adr/0021-documentation-is-not-code-quality-scope.md`: every
repository excludes the root `docs/` tree, recursively, from generic linting,
formatting, static type checking, conflict-marker detection and automatic
test discovery. Witnesses: Cursor-Governance main and merge groups red on
tests reading deleted docs, and #1733 ejected from the merge queue on a
`=======` prose divider (Cursor-Governance#1807 is that repository's own
repair; Core changes nothing there).

- **Stamped presets** (§24, §25). `ruff.toml` gains
  `extend-exclude = ["docs/**"]` and `force-exclude = true`, so the exclusion
  holds for the explicit paths pre-commit passes; `mypy.ini` gains
  `exclude = ^docs/`; `pytest.ini` gains `addopts = --ignore=docs`, which
  holds when `testpaths` matches nothing and pytest falls back to the
  invocation directory; `biome.json` gains `!docs/**` and `.biomeignore`
  `docs/`. The rendered `.pre-commit-config.yaml` carries the top-level
  `exclude: '^docs/'` (`tools/l9_repo/stamp.py` `DOCUMENTATION_EXCLUDE`) for
  every hook; a `.l9/format-exclude.json` declaration neither narrows nor
  widens it.
- **Central checks.** `run-repository-verification`'s conflict-marker scan
  skips paths under the root `docs/`. The `Biome` job (§48) drops `docs/**`
  from the changed paths and judges the whole tree as each top-level tracked
  entry except `docs`, so an unstamped repository's own `files.includes`
  cannot bring documentation back. `nightly-sink.yml` and
  `promotion-canary.yml` are re-rendered from it.
- **Root-anchored.** Only the repository's top-level `docs/` is
  documentation. A package or test directory named `docs` anywhere else is
  executable source and stays in every scan.
- **Unchanged.** gitleaks, pip-audit, npm-audit, CodeQL, Semgrep, actionlint,
  no-bytecode and sha-pins keep their scope: security scanning and
  explicitly registered validators of machine-consumed artifacts under
  `docs/` are not generic code-quality scope. Required check contexts and job
  names are unchanged.
- **Propagation.** The `Biome` job is `org-ci.yml` itself and takes effect
  with this change. The conflict-scan change and the stamped bytes take
  effect at the §16 pin advance to this change's merge revision; a stamped
  `l9.core-stamp/v1` repository then re-stamps (§25 drift), and an
  `l9.core-stamp/v2` repository that inherits the Python configuration (§32)
  receives it at runtime with no re-stamp. Stamp drift keeps a consumer from
  carrying a preset copy without the exclusion.
- **Not decided.** No consumer's own `pyproject.toml` or workflow is edited:
  an unstamped repository's local tool configuration remains its own until it
  stamps.

Tests: `tests/repo_execution/test_documentation_scope.py` (the real ruff,
mypy and pytest on the stamped bytes: each docs witness passes and the same
defect in code, or in a nested `docs/`, still fails),
`tests/actions/test_repository_verification_conflict_markers.py`,
`tests/workflows/test_org_ci_biome_job.py`,
`tests/repo_execution/test_format_exclude.py`.
`requirements-repo-runtime.txt` pins pytest from `toolchain-lock.json` beside
ruff and mypy so that suite runs it in every job that installs Core's runtime;
on Phase 4's bare python3 it skips under the same named condition as
`tests/tools/test_check_toolchain_versions.py`.

## 68. The §16 pin advance to ca586f3: documentation scope activated (2026-12-09) — realizes §67 for the fleet

Every current Core composite-action pin at
`b892d2aebed8117c1809c3b5789f5ac8b31e7305` advances to
`ca586f31d535bacc0ab57d0a429af532f253780c`, the merge commit of #505 (§67) on
`main`, by the §63 procedure.

- **Rewritten:** `org-ci.yml` (5 pins) and `central-semgrep.yml` (14 pins) by
  `python3 tools/advance_core_action_pins.py --workflow <file> ca586f3…`;
  `--check` passes on both and on `nightly-sink.yml` (15). The one
  `install-semgrep` pin in `analyze-semgrep.yml`; its older pins stay, as in
  §56.
- **Re-rendered:** `nightly-sink.yml`, `promotion-canary.yml` and the SDK
  revision mirrors (`tools/render_sdk_pins.py`, default unchanged at
  `7de738e9`). The canary's base leg keeps `main`'s `b892d2a` by design.
- **Tests that pin the current revision:** `PIN` in
  `tests/workflows/test_org_repository_verification.py`,
  `LOCKED_SEMGREP_ACTION` in `tests/workflows/test_workflow_toolchain_pins.py`,
  and the canary mirror line in `tests/tools/test_advance_core_action_pins.py`.
- **Activated** (`git diff b892d2a ca586f3 -- .github/actions`):
  - §67 (#505), `run-repository-verification`: the root `docs/` is not
    scanned for conflict markers.
  - #502, `install-semgrep` and `install-consumer-ci`: the lock's Semgrep
    1.188.0 and the deletion of the eight expired audit exceptions, as read by
    the pinned actions (`tool-ownership.json` re-rendered with it).
  - #500, `provision-sdk` and `run-sonar`: the github-actions minor/patch bumps.
- **Not activated by a pin:** the §67 preset bytes reach a consumer when it
  re-stamps (v1) or resolves inherited config (v2); the Biome job's docs
  exclusion is in `org-ci.yml` itself and was live at #505's merge.
- **Rollback:** revert, or run the same procedure back to `b892d2a` and
  re-render the canary.

## 69. One authoritative PR test selector; Analyze receipt v4 (2026-12-10) — CCVC L3; amends §64

Record: `docs/campaigns/ccvc/L3-AUTHORITATIVE-SELECTOR.md`. CTO answer B24
(L3 design) approved all four parts.

- **The selection is the test set.** On a scoped `pull_request` or
  `merge_group`, `tools/pr_test_scope.py` writes every selected test file into
  the `PYTEST_ADDOPTS` argsfile as an absolute positional path, ahead of the
  `--ignore`/`--deselect` lines. pytest unions them with the consumer's own
  test paths, so a selected test outside the consumer's catalog is added. The
  consumer contract is unchanged: the final test phase runs pytest once, from
  the workspace, honouring `PYTEST_ADDOPTS`.
- **The fail-safe is the whole suite.** In a repository Core has `on`, a scope
  that resolves to `full`, or a scoped run that misfires, runs the facade's
  `test` (make-v2), never `test-fast`'s catalog alone
  (`run-repository-verification/run.py` `full_suite_argv`).
- **Receipt v4 amends §64.** `l9.core-analyze-receipt/v4`
  (`.l9/core-analyze-receipt.schema.json`) has completeness states
  `complete_scoped`, `omitted`, `unscoped` and `unknown`. `omitted` fails the
  job (`verdict.omission_gate: fails`; `analyze_receipt.py write` exits 1 after
  writing) only for a scope record marked `selection: authoritative`. That
  condition is in effect lifted at the §16 pin advance that carries this
  change.
- **`Quantum-L9/.github` still reads v3.** Its admission checker
  (`check_admission_closure.py`) requires `l9.core-analyze-receipt/v3`; see the
  record's merge-order dependency.

## 70. SDK `342f80b5` (l9-ci 2.1.0 RC) is the default (2026-12-10) — CI-FR01 INT-SDK step two

`.l9/sdk-compatibility.yaml` `default.revision` moves from
`7de738e9d33193f2ca72bbd6f8de4d1b92f5011c` to `342f80b5` (l9-ci-sdk v2.1.0 RC,
SDK-REL-2 l9-ci-sdk#171), the entry INT-SDK step one (#499, merge `2aa99691`)
admitted. It is the second of the two promotion steps (§43, §57).

- **No action-pin rewrite.** Step two advances the Core action pins to a
  revision whose `provision-sdk` lists `342f80b5`. Every current pin is
  already at `ca586f3` (§68), which descends from `2aa99691`, and
  `provision.py` admits any revision its own manifest lists. Moving the pins
  further would activate later, unrelated changes.
- **Rendered:** `python3 tools/render_sdk_pins.py` rewrote every mirror of the
  default: the scan's `sdk-revision` fallback (`central-semgrep.yml`,
  `nightly-sink.yml`, the canary's head leg), the `provision-sdk` input default
  and constants, `sdk-contract-check.yml`, `.l9/architecture.yaml`,
  `.l9/artifact-protocol.yaml` and the test constants. `--check` passes. The
  canary's base leg keeps `main`'s `7de738e9` by design.
- **Manifest order:** the default is `supported[0]`, so the `342f80b5` entry
  comes first and `7de738e9` second, as the tested rollback.
- **Unchanged:** `requirements.txt` is byte-identical at both revisions
  (sha256 `96cad347…`), so `requirements_sha256` and the runtime lock
  `cpython-3.12.14-linux-x86_64.txt` are unchanged.
- **Activated** for consumers by the scan fallback (SDK `7de738e9` →
  `342f80b5`): #163, manifest exclusions in the metadata projector (the
  l9-ci-sdk nightly `REPOSITORY_METADATA` false fail); #160, a declared target
  Semgrep did not scan reported as partial coverage; #161, the stateless
  source evaluator; #162, the detected Semgrep version reused in-process;
  #154, SDK CI.
- **Tests:** `tests/provisioning/test_sdk_admit_342f80b.py` now asserts step
  two (the release candidate is the default and first, `7de738e9` listed
  second with the default's fields).
- **Rollback:** set `default.revision` back to `7de738e9`, move its entry
  first, and run `tools/render_sdk_pins.py`, in one PR.

## 71. Nightly-only repositories: the declaration's `canary` field (2026-12-11) — amends §40 and §48

CodeQL default setup is being turned off org-wide, so Core's nightly sink
becomes the full-branch CodeQL source (SARIF to code scanning) for every
repository it plans. Adding a repository to the nightly sink must not add it
to the promotion canary, which runs a leg per declared repository on every
qualifying Core pull request.

- **Field:** each `.l9/promotion-canary.json` entry may carry an optional
  boolean `canary` (default `true`, so every earlier entry is unchanged).
  `"canary": false` makes the entry nightly-only: `tools/nightly_sink.py plan`
  (the nightly sink and the nightly full suite) still plans it, and
  `tools/promotion_canary.py plan` leaves it out of the canary matrix
  (`canary_entries`). An entry declaring both `"canary": false` and
  `"nightly": false` would run nowhere and is refused by the loader, as is a
  non-boolean `canary`.
- **Data:** 13 nightly-only entries, all branch `main`. Private (read with
  `L9_GITHUB_READ_TOKEN`): l9-deploy, l9-repo-template, l9-meta-injector,
  l9-constellation-topology, l9-state. Public: l9-ci-debt-intelligence,
  l9-ci-debt-lsp, l9-assurance, l9-ci-debt-resolver, l9-conformance,
  l9-harness, l9-node-template, l9-semantic-compiler-engine. `Quantum-L9/.github`
  loses `"nightly": false`: it keeps its canary leg and is now scanned nightly
  too.
- **Result:** the shipped declaration plans 6 canary legs and 19 nightly legs.
- **Tests:** `tests/workflows/test_promotion_canary.py` (`DeclarationTests`,
  `PlanTests`) and `tests/tools/test_nightly_sink.py`.
- **Rollback:** remove the 13 entries and restore `"nightly": false` on
  `.github`; the field itself is inert while no entry sets it.

## 72. SDK `0ce94d7d` (l9-ci 2.1.1) is the default, with the §16 pin advance to 6d5e866 (2026-12-12) — CIA-CORE-SDK-PIN-2.1.1 step two

`.l9/sdk-compatibility.yaml` `default.revision` moves from `342f80b5` to
`0ce94d7dff969cc0dc2c5474875ed33774ef796a` (l9-ci-sdk v2.1.1; the annotated
tag object is `94a9eec6`), the entry step one (#555, merge `6d5e866f`)
admitted. Unlike §70, the Core action pins did not already list it, so the
same pull request advances them (§43: the pinned `provision-sdk` admits only
revisions its own manifest lists).

- **Pins, §63 procedure:** every current Core composite-action pin at
  `ca586f3` advances to `6d5e866f089486830fe02807b999adb3737e8a03`:
  `org-ci.yml` (5) and `central-semgrep.yml` (14) by
  `python3 tools/advance_core_action_pins.py --workflow <file> 6d5e866f…`;
  `--check` passes on `nightly-sink.yml` (15). In `analyze-semgrep.yml`, the
  `install-semgrep` pin (`ca586f3`) and the `provision-sdk` pin
  (`44d85a6`) advance too. Its nine former `a0c7178` pins
  (`resolve-governance`, `detect-language`, `invoke-sdk` x3,
  `validate-bundle`, `route-artifacts`, `build-artifact-manifest`,
  `create-artifact-handoff`) moved to `6d5e866` in the prerequisite #565
  (merge `156c8ed`), which this branch merged. The nine are byte-identical at `ca586f3` and `6d5e866`, so they run what
  `org-ci.yml` and `central-semgrep.yml` already run. They had to move:
  `resolve-governance@a0c7178` stages semgrep-policy version 2, which keys
  broad-except only by the checkout-path id. SDK v2.1.1 reports the
  location-independent `l9_ci.rulesets.semgrep.python.l9.baseline.python.broad-except`
  (l9-ci-sdk #165), so under version 2 that finding is unclassified and
  blocking; version 4 (#491) keys both ids as advisory. #560's first head
  failed `Analyze (semgrep -> SDK)` on exactly this (8 broad-except findings,
  6 of them bound forms that #178 newly reports).
- **Scan scope:** at v2.1.1 the semgrep run scans every git-tracked file
  (`l9.semgrep-scan-scope/v1`, `consumer_semgrepignore.honored: false`):
  298 paths on #560 against 100 on main's last self analysis, which scanned no
  `tests/` path. Findings in tests are therefore reported from this default
  on, for Core and for every consumer that runs it.
- **Publication path:** `self-analysis.yml` forwards the analyzed SDK
  revision (now the default) to `publish-analysis.yml`, whose
  `provision-sdk@44d85a6` does not list `0ce94d7d` and whose
  `render-publication@75c74f1` read gate-result 1.0.0 only (the §-recorded
  F11 reader limit). The prerequisite #565 therefore advanced its
  `provision-sdk`, `validate-bundle`, `render-publication` and both
  `publish-check` pins to
  `6d5e866` (`render-publication` accepts 1.0.0 and 1.1.0 since #397);
  `retrieve-artifacts` stays at `c6f256a`, the pin it shares with
  `publish-sarif.yml`. #560's first head failed `Publish terminal analysis
  check` at `sdk.provision` on exactly this (Codex review, P1).
- **Release fallback:** `analyze-semgrep.yml`'s `sdk-revision` fallback moves
  from `bc678190` to the default and becomes a rendered mirror
  (`tools/render_sdk_pins.py` `MIRRORS`, and `PIN1_REQUIRED_MIRRORS`), so a
  caller that passes no `sdk-revision` (a consumer's `l9-release.yml`) runs
  the default from now on. Before this, that path ran `bc678190`, which
  predates l9-ci-sdk#107 and reported AST-ROUTING-004 on Constellation.Gate
  1.2.1's own `@app.post("/v1/execute")` route.
- **Rendered:** `python3 tools/render_sdk_pins.py` rewrote every mirror of the
  default (now including the release fallback), `nightly-sink.yml` and the
  canary's head leg; `--check` passes. The canary's base leg keeps `main`'s
  `ca586f3` by design.
- **Manifest order:** `0ce94d7d` first, `342f80b5` second as the tested
  rollback, `7de738e9` third.
- **Unchanged:** `requirements.txt` is byte-identical at `0ce94d7d`,
  `2b5e8bd8` and `342f80b5` (sha256 `96cad347…`), so `requirements_sha256`
  and the runtime lock are unchanged; every required CLI path answers
  `--help` at `0ce94d7d`.
- **Activated** (`git log ca586f3..6d5e866 -- .github/actions`):
  - SDK default `342f80b5` → `0ce94d7d` (l9-ci-sdk #165, #169, #170, #173,
    #177, #178, #180-#183, #185, #186: see the manifest comments).
  - #521 (§69), `run-repository-verification`: the authoritative PR test
    selector and Analyze receipt v4. This is the §16 pin advance §69 names:
    an `omitted` completeness now fails the job for a scope record marked
    `selection: authoritative`.
  - #537, `run-repository-verification`: a pull request is diffed from its
    merge commit's first parent.
  - #541, `publish-check`, `run-biome-check`, `run-repository-verification`:
    Sonar-driven path containment and quoting.
  - #540, `install-biome`, `install-consumer-ci`: installer downloads are
    restricted to HTTPS.
  - `provision-sdk` from `44d85a6` (`analyze-semgrep.yml` only): the runtime
    lock refinement and the `setup-python` v7.1.0 bump (#500, #525, #541);
    inputs and outputs unchanged.
- **Not activated for an existing consumer release:** a consumer that pins
  `analyze-semgrep.yml` at an older Core revision (Constellation.Gate pins
  `89c9bc4e`) keeps that revision's fallback until it re-pins to this merge.
- **Tests:** `tests/provisioning/test_sdk_admit_0ce94d7.py` asserts step two;
  `GOVERNANCE_RESOLVER_PIN` (`test_analyze_semgrep_event_class.py`) moved in
  #565 with the `resolve-governance` pin;
  `test_sdk_admit_342f80b.py` asserts `342f80b5` is the tested rollback;
  `PIN` (`test_org_repository_verification.py`), `LOCKED_SEMGREP_ACTION`
  (`test_workflow_toolchain_pins.py`) and the canary mirror line (4017) in
  `test_advance_core_action_pins.py` follow the new pin.
- **Rollback:** in one PR, set `default.revision` back to `342f80b5`, move its
  entry first, run `tools/render_sdk_pins.py`, and run
  `tools/advance_core_action_pins.py` back to `ca586f3`, with every
  `analyze-semgrep.yml` pin at `ca586f3` too (not `44d85a6` for
  `provision-sdk`: the rendered release fallback becomes `342f80b5`, which
  `44d85a6`'s `provision-sdk` does not list, while `ca586f3`'s does; and not
  `a0c7178` for `resolve-governance`, whose policy version 2 would not
  classify the location-independent broad-except id); `publish-analysis.yml`'s
  five advanced pins go to `ca586f3` too, not back to `44d85a6`/`75c74f1`:
  the forwarded `342f80b5` is not in `44d85a6`'s manifest, and `ca586f3`
  carries #397's 1.1.0 reader.

## 73. The §16 pin advance to `5657506` activates P0 C.1 (2026-12-15) — CICV-M68/M96 C.1b

C.1 (#595, merge `95546acd`) made a deleted `.l9/repo-workflow.json` fail
(G1) and an untested Python change run the whole suite (G3), and C.3 (#605,
merge `56575065`) made the six scanners one job. Both live in Core actions,
so they reach the fleet only at the revision the workflows pin (§16). This
step advances every Core composite-action pin from `b47e057d` to
`56575065666b833890b1a0930e910fd9cc36ab20`, an ancestor of `main` that
carries both.

- **Pins:** `python3 tools/advance_core_action_pins.py 56575065… --workflow
  <file>` on `org-ci.yml` (5), `central-semgrep.yml` (14),
  `analyze-semgrep.yml` (11), `normalize-semgrep-report.yml` (8),
  `profile-normalize-semgrep.yml` (1), `publish-analysis.yml` (6) and
  `publish-sarif.yml` (4); `--check` passes on each. They move together
  because the entrypoint and the central scan must compose one Core revision
  (`tests/workflows/test_org_runtime_contract.py`), and every one stood at
  `b47e057d`.
- **What moves with them:** between `b47e057d` and `56575065` the actions
  gain #589 (a revision is exactly 40 hex digits), #590 (validate-bundle
  checks the minimum SDK version before argv), #595 (G1, G3) and #605's
  regenerated tool-ownership manifest. No SDK revision changes
  (`.l9/sdk-compatibility.yaml` is untouched).
- **Generated:** `nightly-sink.yml` and `promotion-canary.yml` are
  re-rendered; the canary's base pins leg still names `b47e057d`, because it
  is rendered from `main` and judges the old revision against the new.
- **Qualification:** the promotion canary's head and base legs across
  `.l9/promotion-canary.json` consumers are green at this change's head
  before merge.

## 74. grype is Core-owned: lock key, digest lock and `action_runs` (2026-12-16) — amends §26

Lane L-GRYPE-LOCK (campaign CI-CONVERGENCE-2026-12-13), the follow-up to
MC-A346 (#650, the container-release image scan). §26 makes Core own the
version of every tool it runs. grype runs in the `container-release`
composite action, so it is now locked the way biome is: a version in the
toolchain lock, and the bytes in a per-version digest lock beside the action.

| Tool | Decision | Version | Core-owned config | Profiles | Where Core runs it |
|---|---|---|---|---|---|
| grype | **locked** (was an action-local literal) | 0.122.1 | — | — | `container-release` "Scan the built image (grype, offline)" |

- **Version:** `toolchain-lock.json` key `grype`.
- **Digest and provenance:** `.github/actions/container-release/locks/grype-<version>.json`
  (`l9.grype-image-lock/v1`: `image` `anchore/grype`, `tag` `v<version>`,
  the image index `digest`, and the upstream `release` URL).
- **Read at run time:** the scan step runs `image_scan.py grype-image`, which
  reads both files from the same pinned Core revision as the action and
  builds `anchore/grype:v<version>@<digest>`. A version with no digest lock, a
  symlinked or malformed lock, or any field that disagrees with the version
  fails the scan step before grype runs. The action carries no image literal.
- **Not a dependency:** grype is listed under `core-owned-tools.json`
  `non_dependency_lock_keys` (beside `python`). No consumer declares it in a
  package manager, so Dependabot ignore lists and `check-toolchain-alignment`
  do not change.
- **`action_runs` in the tool-ownership manifest:** `runs` names Core
  workflow steps only, and no Core workflow calls `container-release`. Each
  tool entry in `l9.tool-ownership/v1` therefore also carries `action_runs`:
  `{action, step}` pairs naming a step of `.github/actions/<action>/action.yml`.
  The field is additive and empty for every other tool. "Run or stamped" now
  accepts `runs`, `action_runs` or a stamping profile, and every
  `action_runs` step is checked to exist.
- **Upgrading grype:** add `locks/grype-<new>.json` (digest from the upstream
  image index), move the lock key, and run `python3 tools/render_tool_ownership.py`.

Consumers are unaffected until the §16 pin advance moves them to a Core
revision carrying this change: `container-release` reads the lock beside
itself, and no stamped file renders the new key.

Tests: `tests/workflows/test_container_image_scan.py` (`GrypeLockTests`),
`tests/tools/test_tool_ownership.py`,
`tests/workflows/test_workflow_toolchain_pins.py`,
`tests/actions/test_install_consumer_ci.py`.

## 75. container-release fails on a fixable Critical by default (2026-12-16) — amends §74

Lane L-SCAN-FLIP (campaign CI-CONVERGENCE-2026-12-13), the planned follow-up to
MC-A346 (#650). `container-release` input `vulnerability-fail-on` now defaults
to `critical`: a Critical finding with a fix available in the built image fails
the release before any push, attestation or dispatch. `none` remains an
explicit opt-out that reports only. Nothing else about the scan changes: the
scanner and database pins (§74), the fixable-only rule, High staying
report-only, the ignore file (`.l9/image-scan-ignore.yaml`, entries expire
within 90 days) and the evidence artifact are as before.

- **Why now:** the three consumer base-image digest pins merged
  (Constellation.Gate#146, l9-cognitive-runtime#83, l9-graphiti-memory#380).
  Their current runtime base images and runtime locks, and l9-state's, carry no
  fixable Critical finding (grype 0.122.1 at the locked digest, offline, DB
  built 2026-12-16).
- **Reach:** no consumer sets the input. Every consumer pins a Core revision
  older than #650 (`f0f679f`, `db7fc903`), so the scan, already at `critical`,
  arrives with each consumer's next Core pin advance (§16).

Tests: `tests/workflows/test_container_image_scan.py` (the default is
`critical`; the action's enforcement step fails a fixable Critical by default
and passes it under an explicit `none`).

## 76. RECEIPT-REUSE: a pull request's own passing receipt is reused on an identical tree (2026-12-16) — amends §59 and §64

Operator decision (2026-12-16, org CI efficiency): compute once, publish
immutable evidence, let a bounded consumer reuse it. The `analyze` job of
`org-ci.yml` gains one read-only permission and one step; details are in
`docs/receipt-reuse.md`.

- **Permission:** the `analyze` job holds `actions: read` beside `contents:
  read` (approved by the operator for this change). Only the new step
  "Reuse a passing receipt" uses it, through `GH_TOKEN`, before any consumer
  code runs. `org-ci-default-branch-push.yml` grants it to its call, since a
  called workflow cannot hold more than its caller.
- **Decision:** on `pull_request` and `merge_group` (never a reusable call,
  never a lean change), `tools/receipt_reuse.py locate`, fetched from Core at
  `github.workflow_sha`, looks for an earlier successful run of this same
  required workflow for the same pull request whose receipt proves a `pass`
  of the exact key `(repository, pull request, tree, core_sha, matrix id,
  runner image)`. The tree is re-derived from GitHub's git database, never
  taken from the source. Anything unproven is no reuse; the step never fails.
- **Effect:** on a proof, repository verification and the steps that only
  serve it (`verification_python`, `verification_venv`,
  `apt_archive_cache_dir`, `apt_archive_cache`) are skipped. The enforce step
  accepts that skip only with a named source run, and writes it to the job
  summary (amends §59: the CI-CLASS lean branch is no longer the only skip it
  accepts).
- **Key (amends §64):** `Write the Analyze receipt` (and its byte-identical
  mirror in `nightly-full-suite.yml`, whose scheduled keys bind no pull
  request and are never a source) also writes
  `l9-core-reuse-key.json` (`l9.core-reuse-key/v1`) into the receipt artifact.
  The receipt schema (`l9.core-analyze-receipt/v4`) is unchanged. A job that
  reused evidence records `reused_from` and is never a source. A key that
  cannot be written only warns.
- **Canary:** `tools/promotion_canary.py` rewrites the step's event condition
  to `canary-does-not-reuse`, so a leg always verifies.
- **Activation:** live with this change. The new step and the tool run from
  `github.workflow_sha`, not from a `CORE_ACTIONS_PIN` action, so no §16 pin
  advance is needed.

Tests: `tests/tools/test_receipt_reuse.py`,
`tests/workflows/test_org_ci_receipt_reuse.py`; the read-only permission pins
in `tests/workflows/test_org_ci_apt_archive_cache.py`,
`test_org_ci_base_retarget.py`, `test_org_ci_event_resolution.py` and
`test_org_ci_toolchain_steps.py` now name `actions: read`.

## 77. RECEIPT-REUSE R2: scope a changed tree to the change since its proven tree (2026-12-17) — amends §76

Operator ruling (2026-12-17, "Plan r2", plan approved): when §76 finds no
exact match, the newest earlier pass of the same pull request that matches
every key element but the tree becomes a delta base. Verification runs the
smaller of today's selection and the change since that tree. Details:
`docs/receipt-reuse.md` § R2.

- `tools/receipt_reuse.py` records the optional `delta` block in
  `l9.core-receipt-reuse/v1` (additive) and outputs `delta-revision`; the
  `org-ci.yml` reuse step fetches it with a masked header.
- `run-repository-verification` `plan_test_scope` acts only in scope mode
  `on`; `shadow` reports, `off` never reads. Every unprovable delta keeps
  today's selection. A job that used the delta records `reused_from`
  `rule: delta_scope` and is never a source.
- `tools/pr_test_scope.py --tree-diff` diffs two trees (`base..head`); its
  default is unchanged.
- The selection needs the operator-reserved pin advance (§16, §34).

Tests: `tests/tools/test_receipt_reuse.py` (`DeltaTests`),
`tests/tools/test_pr_test_scope.py` (`TreeDiffTests`),
`tests/actions/test_repository_verification_reuse_delta.py`,
`tests/workflows/test_org_ci_receipt_reuse.py`.

**Amendment 2026-12-19 (CI-TEST-SCOPE; supersedes §76 "on `pull_request` and
`merge_group`" and this section wherever it lets a merge group be narrowed).**
Founder policy: a pull request runs the tests mapped to its changed paths;
the merge queue and the nightly run the complete required suite; receipt
reuse may not skip a merge group's tests and a delta may not narrow them.

- A merge group never reuses: `receipt_reuse.py` `REUSE_EVENTS` holds no
  merge group (a pull request, and Core's own default-branch push, §78). The
  reuse step still runs on a merge group and the tool answers "never reused"
  for it, so verification is never skipped.
- `plan_test_scope` returns `full` for a merge group before the delta is
  considered; `read_reuse_delta` does not open the decision file for a merge
  group, for scope `off`, under the kill switch, or with an unreadable policy.
- The delta-used marker is written again after every phase from what the
  action decided (`_seal_delta_used`), so a consumer recipe cannot unmark a
  delta job.
- The expense judge step exports the pinned action's scope policy
  (`L9_PINNED_SCOPE_POLICY`), the evidence `pr_expense_guard` requires before
  it accepts a Core-selected phase (`docs/pr-test-scope.md`).
- R2 on a `pull_request` is unchanged.
## 78. RECEIPT-REUSE push: Core's default-branch push reuses its merged pull request's run (2026-12-17) — amends §76

Operator ruling (2026-12-17, reuse steps 1–4 plan, step 1 "Core-only push
reuse"): the `receipt_reuse` step also runs for Core's push caller
(`inputs.event: push` on a native `push`). `tools/receipt_reuse.py` binds the
push to the one merged pull request GitHub names for the pushed revision and
reuses that pull request's `pull_request` run of `.github/workflows/org-ci.yml`
on the identical tree. Core is compared by tree, since a push's `workflow_sha`
is the pushed commit. Details: `docs/receipt-reuse.md` § Push.

- No consumer is affected: the ruleset never runs `org-ci.yml` on a push.
- `tools/promotion_canary.py` rewrites the push branch of the condition so a
  leg never reuses.
- Step 4 of that plan (a canary leg as a consumer's delta base) is recorded as
  not possible while Core has no merge queue.

Tests: `tests/tools/test_receipt_reuse.py` (`PushTests`),
`tests/workflows/test_org_ci_receipt_reuse.py`,
`tests/workflows/test_promotion_canary.py`.

> **2026-12-22 amendment (additive).** In practice no push reuses its merged
> pull request's run; every push verifies again. Two checks each refuse it:
>
> 1. `source_runs` needs the source run's `pull_requests` to name the pull
>    request, and GitHub empties that list once the pull request is merged. The
>    log says `no successful earlier run of this pull request`.
> 2. `check_pass` needs the receipt's verdict to be `pass`. Since §85 a pull
>    request runs no test phase, so its receipt reads `incomplete`.
>
> Both fail closed and stay as they are. Making push reuse work is an activation
> decision for the founder, not a repair. Evidence:
> `docs/campaigns/ci-selective-reuse-01/lanes/P2-LD-SCENARIOS.md`.

## 79. RECEIPT-REUSE base proof: record whether the scope base passed (2026-12-17) — record only

Operator ruling (2026-12-17, reuse steps 1–4 plan, step 3 "Record only
first"): `tools/receipt_reuse.py` `prove_base` records in the reuse decision
whether this job's scope base (computed as run.py `scope_base` does) was passed
by a `merge_group` run of the same workflow, on the tree GitHub's git database
records for it. `run.py` copies the record into `test-scope.json`. No selection,
skip or verdict depends on it. Details: `docs/receipt-reuse.md` § Proven scope
base.

Tests: `tests/tools/test_receipt_reuse.py` (`BaseProofTests`),
`tests/actions/test_repository_verification_reuse_delta.py`
(`BaseProofRecordTests`).

## 80. RECEIPT-REUSE nightly: a leg skips on an unchanged consumer revision and Core tree (2026-12-17)

Operator ruling (2026-12-17, reuse steps 1–4 plan, step 2): each
`nightly-full-suite.yml` leg runs `tools/receipt_reuse.py nightly` before any
consumer code. It skips repository verification when a nightly run of the last
7 days passed the same consumer revision, tree, matrix leg and runner image
under a Core revision with the same tree. A skipped leg records `reused_from`
(rule `nightly_same_tree`) and is never a source, so each leg runs in full at
least weekly. The suite job gains `actions: read`. A reused leg does not
re-observe inputs outside the key (unlocked dependency resolution, mutable
refs, advisory databases, external services, the clock) until its next full
run, and a manual dispatch reuses too unless it sets `force_full` (§81).
Details: `docs/receipt-reuse.md` § Nightly.

Tests: `tests/tools/test_receipt_reuse.py` (`NightlyTests`),
`tests/workflows/test_nightly_full_suite.py` (`NightlyReuseStepTests`).

## 81. NIGHTLY-SKIP-SAFE: a nightly skip never hides advisory or external drift (2026-12-18) — amends §80

Founder direction (2026-12-18), answering a review finding on #685: the §80
key does not change when advisory databases, floating references or unlocked
dependency resolution do. `tools/receipt_reuse.py nightly` now refuses to skip
unless all of the following hold, and each guard fails closed:

- the leg's class (`REUSE_LEG_CLASS`) is `test` or `build`. A security,
  advisory, scanner, dependency-audit, CodeQL, secret-scan or SBOM leg never
  skips, and neither does a matrix id that names a scanner;
- every external input is resolved and equal to the source leg's key `drift`:
  declared tool and image digests and advisory database versions
  (`REUSE_DRIFT_INPUTS`), the commit of each floating reference the
  verification action reads (`Quantum-L9/.github@refs/heads/main`, the
  registry snapshot), a lockfile for each root dependency manifest, and no
  scanner tool named in the consumer's make surface. An unknown input means no
  skip, and a source key with no `drift` (every key written before this
  section) never matches;
- the run was not dispatched with `force_full` (new boolean
  `workflow_dispatch` input, default false), which disables every skip. The
  leg's reuse key records `force_full`, `leg_class` and `drift`.

Details: `docs/receipt-reuse.md` § Nightly, "Drift and the 7-day bound".
Tests: `tests/tools/test_receipt_reuse.py` (`NightlySkipSafeTests`),
`tests/workflows/test_nightly_full_suite.py`.

## 82. RECEIPT-REUSE qualification bounds: scope and age on every path (2026-12-19) — amends §76, §78, §80

Founder policy (2026-12-19): reuse a proven qualification wherever the
equivalence is provable, and never let a narrower qualification satisfy a
stronger obligation. `tools/receipt_reuse.py` now holds two bounds on the
pull-request re-run (§76), on Core's push (§78) and on the nightly (§80). Each
fails closed and names its refusal in the decision.

- **Scope.** A source whose test phase ran a selection (its own hash-bound
  `test-scope.json`: `scoped` or `none`) never proves a push or a nightly leg,
  which owe the whole suite. It proves a pull request only from the same scope
  base. Every reuse key records `scope_base`; a scoped source whose key names
  no full revision there is refused. A source that ran the whole suite proves
  any of them. R2's delta base (§77) is unchanged.
- **Age.** A source run created more than seven days ago, or with no readable
  creation time, is refused before its artifact is read, on every path. This
  is the organization's evidence age limit (`Quantum-L9/.github`
  `receipt_catalog.yaml` `reuse_rule`; `ORG_INVARIANTS.yaml`
  `evidence_freshness.default_maximum_age: P7D`).
- **Not added.** A pull-request re-run and Core's push carry no drift key
  (Founder decision, 2026-12-19). The nightly's drift key (§81) is unchanged.

Details: `docs/receipt-reuse.md` § Qualification bounds.
Tests: `tests/tools/test_receipt_reuse.py` (`ScopeTests`, `SourceAgeTests`,
`PushTests`, `NightlyTests`).

## 83. The whole suite runs nightly for a repository that says so; Cursor-Governance first (2026-12-20)

Founder decisions of 2026-12-20 (CI-SELECTIVE-REUSE-01, D6 and the 48-hour
waiver): `.l9/pr-test-scope.json` entries may carry `relaxed: on` (the shadow
record's relaxed selection becomes the decision on a pull request) and
`full_suite: nightly` (the merge group is scoped like a pull request; the
whole suite runs in `nightly-full-suite.yml`). This amends the 2026-12-18
amendment of section 77 for those repositories only. Cursor-Governance sets
both. Both settings reach a consumer only after the Core action pins advance
past them (section 16). Records: `docs/pr-test-scope.md` (amendment
2026-12-20), `docs/pr-test-scope-docs-data.md`,
`docs/campaigns/ci-selective-reuse-01/lanes/L1-SELECTION.md`.

## 84. Core's own pins advance through the binding engine (2026-12-20) — amends §16, §34 — CI-SELECTIVE-REUSE-01 L3

Founder directive (2026-12-20): "STOP manually advancing pins. The binding
convergence engine exists specifically to automate pin advancement. Use it.
[…] Preserve the existing qualification authority, promotion canary,
regression protection and merge controls. Automate qualification; do not
bypass it." Two hand advances (#704's pins and #705) were the evidence.

**What moves them.** Core declares a `core-self` binding in `.l9/bindings.yaml`
(`tools/l9_bindings`, class `core-self`, version source `core-candidate`). It
is not a core-ref binding: a core-ref target is the qualified revision, read
from the very `org-ci.yml` pins it would move, so it could never drift.

- **Detect.** `core_ref.self_candidate` compares the revision `org-ci.yml`
  pins (`current`) with the checked-out Core `main` (`candidate`, which must
  descend from every pin). It drifts when any runtime path differs between
  them with Core self-pin SHAs masked, or when a self-pinned workflow
  disagrees with `org-ci.yml`. Runtime is every path except `docs/**`,
  `tests/**`, `*.md` and workflows no Core pin references, because a pinned
  action reads Core files outside its directory (`tools/`, `.l9/`,
  `requirements-ci.txt`). An unreferenced workflow that declares (or declared)
  `on: workflow_call` is runtime too: a consumer calls it at the qualified
  revision through its core-ref binding (`release-runner.yml`; #724 never
  reached the release because it moved nothing). The self-generated
  `nightly-sink.yml` and `promotion-canary.yml` stay excluded, since the
  advance itself re-renders them. Masking makes the advance commit itself a no-op: a
  merged advance never triggers another one.
- **Advance.** One commit: every hand-written self-pin moves to the candidate
  with `tools/advance_core_action_pins.py` `rewrite`, and `nightly-sink.yml`
  and `promotion-canary.yml` are re-rendered by their own tools from the
  checkout (`origin/main` fetched, so the canary embeds the base pins). The
  tree may change those files only, every hand-written pin must equal the
  candidate, and `promotion_canary.py render --check` must pass. Tests read the
  pinned SHA from `org-ci.yml` (`tests/core_pin.py`), so an advance changes
  workflows only.
- **Qualify.** Always a pull request (`l9/binding/core-self/<sha>`), whatever
  `.l9/binding-defaults.yaml` `delivery` says (it cannot name the class). The
  binding requires proof `.github/workflows/promotion-canary.yml`: the engine's
  MC-A545 gate merges only when the canary run on the live head is green, the
  required `Analyze (central Core)` check is green and the branch is current.
  A red canary leaves the proposal open and Core on its last qualified
  revision. The canary itself is unchanged.
- **One candidate at a time.** Proposing a newer candidate closes the engine's
  older open core-self proposals (bot-opened, engine branch shape); anything
  else is never touched. A behind proposal is updated and re-qualified.
- **Converge.** `binding-converge.yml` runs Core's leg alone first
  (`converge-core`, settle-wait as for every leg), and the consumer matrix
  waits for it, so a merged advance reaches every consumer's core-ref binding
  in the same run. The daily schedule remains the recovery path.

**§16 as amended.** Activation is still a pin advance, but the engine makes it.
`tools/advance_core_action_pins.py` remains the one rewriter and the `--check`
verifier; a hand-authored pin-advance pull request is now a defect signal of a
blocked core-self binding, not the procedure. §34's ancestry rule is enforced
by the binding as well (forward only).

**Not changed.** The promotion canary is still not a ruleset-required check;
the engine requires it through `requires_proof`. Making it required is an
organization-admin ruleset change, not taken here.

Records: `docs/CONVERGENCE.md` § Core's own pins, and
`docs/campaigns/ci-selective-reuse-01/lanes/L3-CORE-SELF-PROMOTION.md`.
Tests: `tests/bindings/test_core_self.py`,
`tests/workflows/test_binding_converge_core_first.py`.

## 85. TEST-NIGHTLY: no test phase on pull requests, the merge queue or push; one rule for every repository (2026-12-21) — narrows §83

Founder decision 2026-12-21 (CI-SELECTIVE-REUSE-01). `.l9/pr-test-scope.json`
carries `"test_phase": "nightly"`. On `pull_request`, `pull_request_target`,
`merge_group` and `push`, repository verification runs `setup validate check`
only, under make-v1 and make-v2, for every repository. The test phase runs in
the nightly full suite. `Analyze (central Core)` stays the one required
check. The expense judge waives the make test phase only when both its own
policy and the pinned action's say `nightly` (F-690-3). **Amended 2026-12-26
(operator decision):** none of those events runs `make validate` either, in any
repository; the nightly does. The receipt records
`selected_suite.action: nightly` and never reports the test obligations as
passed. An unreadable or invalid field keeps the test phase. Record:
`docs/test-phase-nightly.md`. Tests:
`tests/actions/test_repository_verification_test_phase_nightly.py`.

## 86. Every eligible pin is the engine's: census, report and the `v2` tag (2026-12-22) — amends §12, §16, §84 — CI-SELECTIVE-REUSE-01 L3 part 2

Founder decisions (2026-12-21):

- trigger: "Stay daily";
- `v2`: "Engine moves the tag";
- admission: "Admit https://github.com/Quantum-L9/LLM-Router and the 2 l9
  repos", and admit consumer-facing Core action pins outside any admission
  ("Admit them"). The other unadmitted analysis callers stay unadmitted;
- feed: "Core only for now";
- retire nothing.

Operating rule: every eligible Quantum-L9 dependency pin is moved by the binding
engine. A manual advance is a defect: an unenrolled reference, a failed
automation, or an explicitly authorized emergency. Agents do not dispatch the
scheduler or merge a Core pin advance by hand to get ahead of it. The daily run
does it, Core's leg first, and the next consumers follow in the same run.

- **Census** (`tools/l9_bindings/census.py`, `plan` job, every run):
  - **Scope:** every `uses:` reference to a Quantum-L9 producer in every
    organization workflow.
  - **Classes:** `managed`, `excepted`, `obsolete`, `broken`, `unexplained`;
    a non-Core edge no binding admits is `untracked`.
  - **Exceptions:** `.l9/binding-defaults.yaml` `exceptions` lists them by
    repository (and optionally file), with kind (`unadmitted` or `frozen`),
    reason and date.
  - **`broken`:** a Core surface the qualified revision lacks. The consumer
    must change it. It is reported, never moved.
- **Report** (`tools/l9_bindings/report.py`, `report` job): one
  `l9.binding-convergence/v1` artifact per run: census, every leg's verdicts,
  drift age, outcome counts, and manual Core pin advances since 2026-12-22.
  - **Measures:** coverage, unexplained count and manual-advance count.
  - **Gate:** the job fails only on an unexplained Core reference, after
    convergence, never blocking a move.
- **`v2`** (amends §12): the engine is the tag's routine writer
  (`.l9/release-plane.yaml` `release_writers` `routine_writer`).
  - **When:** once Core's `core-self` binding is converged or merged.
  - **How:** Core's leg moves `refs/tags/v2` forward to the qualified revision
    (Git refs API, `force: false`). The current tag must be an ancestor of it,
    and no `@v2` reference in that run's census may lose its surface. No
    census, no move.
  - **Safeguard:** `canary_qualified_core_self_before_retag`.
  - **Emergency writer:** `tools/publish_consumer_ci_tag.sh` stays, unwired.
  - **Proof:** `tests/bindings/test_core_self_tag.py` proves the engine is the
    only REST writer of a tag ref.
- **Admissions** (`.l9/release-plane.yaml` channel consumers), each with
  exactly the surfaces it pinned on 2026-12-21:
  - LLM-Router, l9-pr-repair and l9-dependency-template `l9-analysis.yml`;
  - Cognitive.Engine.Graphs `sonar.yml` and `deep-plan.yml`;
  - Enrichment.Inference.Engine `ci.yml` and `pr-pipeline.yml`.

  DeckhouseOdoo, igorbot and infisical-config are `unadmitted` exceptions.
- **Engine callers are pull-only** (`converge._pull_only`): a direct commit
  carries `[skip ci]`, which would suppress the scheduler's rerun on its own
  new engine pin.
- **New repositories inherit coverage:** `discover` and the organization
  defaults bind them, and the census reports any Core reference no admission
  covers as unexplained until it is admitted or excepted.

Records: `docs/CONVERGENCE.md` § Census, report and the `v2` tag, and
`docs/campaigns/ci-selective-reuse-01/lanes/L3-CORE-SELF-PROMOTION.md`.

Tests: `tests/bindings/test_census.py`, `tests/bindings/test_report.py`,
`tests/bindings/test_core_self_tag.py`, `tests/bindings/test_direct_delivery.py`
(`PullOnlyTests`), `tests/bindings/test_core_ref.py`,
`tests/workflows/test_release_plane.py`.

## 87. Core's check is to be required again on every repository; decided 2026-12-22, not live — amends §85 — CI-SELECTIVE-REUSE-01 P2 L-K

Founder decision, 2026-12-22: Core's check, as it runs today (scanners, CodeQL
on changed lines, `make setup`, `make validate`, `make check`; no test phase),
is to be required again on every repository. This reverses decision FO-11
("will not restore it"). It is a decision, not the live state.

- **Correction to §85.** §85 says the check "stays the one required check". That
  stopped being true on the live organization ruleset (21895545) later the same
  day, 2026-12-21, when the operator removed the required workflow and the check.
- **Record.** `Quantum-L9/.github` `rulesets/l9-canonical-ci-required.json`
  carries the approved state once Quantum-L9/.github#441 merges. On 2026-12-22
  that pull request is open, and the file on `.github` main is the old record:
  it excludes `.github` and has neither the pull-request rule nor the
  administrator bypass. Do not apply it before #441 merges; that would drop
  both from the live ruleset.
- **Live state.** Until the operator applies the merged record, the ruleset
  runs the check on no consumer pull request. No agent edits the live ruleset.
- **Not changed.** TEST-NIGHTLY: no test phase on a pull request, a merge group
  or a push, and the nightly stays the test authority.

Preflight per repository and the operator's steps:
`docs/campaigns/ci-selective-reuse-01/lanes/P2-LK-REQUIRE-CORE-CHECK.md`.

## 88. Core runs its own checks once per head (2026-12-22) — amends §11, §15, §29, §46, §49 — CI-SELECTIVE-REUSE-01 P2 L-A

The organization's check runs on Core too, so Core's own workflows no longer
repeat it on the same head. Each correction names the text it supersedes.

- **ruff, ruff format, mypy, the toolchain check, `make validate`:** only
  `org-ci.yml` `analyze` runs them in CI, through `make validate` and
  `make check`. `self-ci.yml` has no lint job (`Lint and Type Check`).
  Superseded: §11's sentence that names "`self-ci.yml`'s lint job" beside
  `commands.check`, and §29's "the lint job's" Python pin (`Unit tests` pins its
  own).
- **`Repository contract`** runs `make setup` and `make test`, the self-pin
  ancestry check and the SDK mirror check. Superseded: §29's "`make setup`,
  `make validate`, `make check`, `make test`".
- **gitleaks and pip-audit** on a pull request or merge group are `org-ci.yml`
  `scanners`' alone. Bandit (advisory) stays in `self-security.yml`.
- **The whole Git history** is scanned by `self-security.yml` job `history` on
  every push to `main`. It calls `security.yml`, and a finding fails it. It is the
  one automatic scan that finds a secret committed and later deleted: `scanners`
  reads an event's own commits, and the nightly sink the current files. Do not
  remove it, narrow it or make it advisory without an operator decision. §15
  and §49 still hold: `security.yml` is kept for `self-security.yml`, now on
  pushes only.
- **The ruleset payload** (`docs/release/rulesets/core-main-protection.json`)
  no longer requires `Lint and Type Check` or `Security scan / security`.
  Superseded: §29's list of required contexts. It must not be applied before the
  organization ruleset requires Core's check again (§87;
  `docs/release/rulesets/README.md` § Apply).
- **`Core toolchain audit`** starts on a pull request only when a file its scope
  step watches changes; a merge group always reports. Superseded: §46's "reports
  on every pull request and merge group".

Record: `docs/campaigns/ci-selective-reuse-01/lanes/P2-LA-SELF-DUPLICATION.md`.
Tests: `tests/workflows/test_compatibility_inputs.py` (`CoreHistoryScanTests`),
`tests/workflows/test_self_ci_gating.py`,
`tests/workflows/test_self_toolchain_audit.py`,
`tests/workflows/test_workflow_toolchain_pins.py`.

## 89. One generated list of Core's pull-request test modules (2026-12-22) — amends §11, §14 — CI-SELECTIVE-REUSE-01 P2 L-A

`tests/pr-modules.mk` names every `tests/**/test_*.py` file once, in one of two
lists. `Repo.mk` includes it. Each list has one make target:

- `make test` (`repo-test`) runs `REPO_TEST_MODULES`: self-ci.yml's
  `Repository contract` job.
- `make test-unit` runs `UNIT_TEST_MODULES`: self-ci.yml's `Unit tests` job. It is
  a Core-local target, like `test-deep`, outside the portable ABI.

After adding or deleting a test file, run `python3 tools/render_test_modules.py`
and commit the manifest. A new file joins `UNIT_TEST_MODULES`. To move a module,
move its line and render. The tool refuses (exit 2) a manifest with a conflict
marker or a broken list and leaves the file unchanged: resolve it first.
`make test` alone is not every pull-request test; run both targets, or
`make test-deep` for the full discover.

Tests: `tests/tools/test_render_test_modules.py`,
`tests/repo_execution/test_core_self_hosting.py`,
`tests/workflows/test_self_ci_gating.py`.

## 90. Core lints changed Python in its own check (2026-12-22) — amends §88 and AGENTS-ADDENDUM.md — founder decision, CI-SELECTIVE-REUSE-01 N-5

`.github/workflows/org-python-lint.yml`, check `Python lint (central Core)`, runs
`ruff check` and `ruff format --check` on the Python a pull request or merge group
changes. Record: `docs/python-lint-check.md`.

- **It is not active.** Only the organization ruleset brings it to another
  repository, and that is the founder's to change. Before it does, the promotion
  canary learns this check, so that a later change to it is tried on the canary
  repositories first. That condition was set in review, not by the founder, who can
  lift it (the record, "Before activation").
- **§88:** "only `org-ci.yml` `analyze` runs them in CI" no longer holds for ruff
  and ruff format on Core's own changed files. The repeat is deliberate: it is the
  only place the check runs before activation, and the ruleset will require it of
  Core as of every repository. `make check` keeps the whole tree.
- **Version:** a repository's own Ruff pin decides, at a sha256 recorded in
  `run-python-lint/ruff-hashes.json` or in its `uv.lock`; the toolchain lock's
  `ruff` applies where there is none. This is the one exception to the addendum's
  "One version authority".

Tests: `tests/actions/test_run_python_lint.py`.

## 91. A nightly failure opens an issue, and a green night closes it (2026-12-24) — amends §47, §64 — founder decision, Nightly Failure-to-Remediation Convergence

`tools/remediation_items.py` publishes one GitHub issue per actionable nightly
failure. Record: `docs/remediation-items.md`.

- **Run failures:** `nightly-remediation-items.yml` reads each completed
  scheduled Core run and opens one issue per job that did not succeed. A full
  suite leg's issue opens in the repository the leg ran for and is judged by its
  Analyze receipt. The next run in which the job succeeds closes it.
- **Security findings:** the sink's report step opens one issue per scanner and
  rule over the counted findings. Advisory and waived findings make none. The
  rolling issue of §47 is unchanged.
- **One publisher.** Another repository runs the same tool from a pinned Core
  commit for its own runs. Do not add a second issue publisher, here or in a consumer.
- **`nightly-full-suite.yml` stays read-only.** The listener holds the App
  token, with `issues: write` and nothing else.
- **No test may reach GitHub.** `tests/tools/test_remediation_items.py` uses an
  in-memory fake.

Tests: `tests/tools/test_remediation_items.py`,
`tests/workflows/test_nightly_remediation_items.py`.

## 92. A Core release is cut by a dispatched workflow (2026-12-24) — amends §7 — founder decision

`.github/workflows/release-tag.yml` runs `docs/release/tag-and-release.sh` on a
GitHub runner. Before it, a release needed a person's clone, because automated
sessions cannot push `refs/tags/*`. Record: `docs/release/README.md`.

- **Still one writer.** The script is the only surface that creates or pushes
  `vX.Y.Z`. The workflow names no ref mutation and must not grow one.
- **Manual dispatch on `main` only**, for one exact version and one full commit
  that is already on `main`. `dry-run` defaults to true and writes nothing.
- **`contents: write` is in the release job alone**, and `actions: write` in the
  job that dispatches `release-validation.yml`, which a tag pushed with
  `GITHUB_TOKEN` does not start by itself.
- **The validation suite gets no token.** The script unsets `GH_TOKEN` and
  `GITHUB_TOKEN` for it.

Tests: `tests/workflows/test_release_tag_workflow.py`.

## 93. A standard release workflow is admitted without an entry (2026-12-24) — amends §86 — founder order

Every new service needed its own release-plane entry for the same file and the
same two surfaces, and each binding run ended red until someone wrote it.
`.l9/release-plane.yaml` `standard_release_workflow` now admits that shape for
every organization repository.

- **The shape:** `.github/workflows/l9-release.yml` whose every Core pin is a full
  SHA of `analyze-semgrep.yml` or `container-release`, and at least one is there.
- **Still a decision:** any other file, any other Core surface, a floating pin.
  The census reports those pins as `unexplained`.
- **What wins over it:** an `exceptions` entry, and a listed entry for the same
  file. Do not add a listed entry for a workflow the rule already covers.
- **One definition.** Discovery, `derive`, `narrowing` and the census all read
  `tools/l9_bindings/standard_release.py`. Do not restate the shape elsewhere.
- **Unchanged:** Core selects the revision, pins only move forward, and delivery
  is `.l9/binding-defaults.yaml` `delivery`, today a direct commit. A new service
  therefore receives engine commits without a decision that names it.

Record: `docs/CONVERGENCE.md`. Tests: `tests/bindings/test_standard_release.py`.

## 94. Copied source follows its owner: the `vendored` class (2026-12-24) — amends §86 and PIN-DIRECT — operator decision

Website-Bot and SEO-Bot commit the same packages and had drifted to two
contracts, each green in its own CI. No binding class saw it: there is no pin.

- **One owner.** `vendored` in `.l9/binding-defaults.yaml` names, per edge, the
  repository that owns the files and the one that copies them. Change the files
  in the owner. Only that policy declares the class, never a consumer.
- **Never overwrite.** A copy that matches no state of the owner's branch is
  somebody's work: it blocks and is reported.
- **Always a pull request.** It changes source code, so the consumer's CI runs.
  This is the one exception to PIN-DIRECT; do not add `vendored` to `delivery`.
- **The schedule stays daily.** A change that needs both repositories at once is
  merged as a pair: the owner first, the consumer directly after it.

Record: `docs/CONVERGENCE.md` § Copied source. Tests:
`tests/bindings/test_vendored.py`.

## 95. Four repositories run scoped tests on their pull requests (2026-12-24) — amends §59, §69, §83, §85, §89 — founder direction, CI-SELECTIVE-ACTIVATION-01

Record and evidence: `docs/campaigns/ci-selective-activation-01/QUALIFICATION.md`.

- **Core's own test jobs are scoped.** `self-ci.yml` runs each lane of `tests/pr-modules.mk`
  with the modules `tools/render_test_modules.py --select` prints. A merge group, a push and any
  doubt run the whole lane. A module whose text lists files always runs
  (`LISTS_FILES` in that tool): it may judge a file it never names. `MAKEOVERRIDES :=` in `Repo.mk` keeps the selection out of the
  makes that tests start; do not remove it.
- **Cursor-Governance, l9-ci-sdk and l9-semantic-compiler-engine** carry `test_phase:
  pull_request` in `.l9/pr-test-scope.json`: Core's check runs their affected tests, for at most
  120 s. An unclear change runs `test-fast`, and the rest is the nightly's. §85 holds for every
  other repository and event.
- **It operates there only when Core's check runs there** (§87). Do not call Core from their own
  workflows instead: the runtime contract prohibits it.
- **Classes (§59):** the SDK and the compiler join `shadow`. None is `on`: no receipt
  `tools/pr_class_promotion.py` accepts can be produced yet.

Tests: `tests/tools/test_render_test_modules.py`, `tests/workflows/test_self_ci_gating.py`,
`tests/actions/test_repository_verification_test_scope.py` (`PullRequestTestPhaseTests`).

## 91. The engine merges its own updates in Cursor-Governance (2026-12-24) — amends MC-A545 — founder decision

The founder asked that the automatic pinner keep Cursor-Governance aligned with every
release, and answered "Yes to all" to a question that included "the pinner merging its
own updates in Cursor-Governance once all tests pass" and "connecting State to the
pinner through a change in Core".

- **Merging.** Cursor-Governance leaves `HELD_REPOSITORIES`. The gate is unchanged:
  the engine's own proposal, current with its base, GitHub's verdict `clean`, and the
  proof green where one is required. `.github` stays held.
- **Pull requests only.** The organization delivers pins by direct commit, which runs no
  CI. `PULL_REQUEST_REPOSITORIES` keeps Cursor-Governance off that path.
- **Contracts.** A `contract` binding may declare `auto_merge: true`. The default stays
  false, and a contract always requires its proof.
- **Private producers.** `private_producers` in `.l9/binding-defaults.yaml` names the
  private repositories a consumer's bindings may read. Core admits the pair; a consumer
  file cannot.

Tests: `tests/bindings/test_auto_merge.py`, `tests/bindings/test_direct_delivery.py`,
`tests/bindings/test_private_producer.py`.

## 96. Change classes are on for four repositories (2026-12-25) — amends §59 and §95 — founder decision, CI-SELECTIVE-ACTIVATION-01

Core, Cursor-Governance, l9-ci-sdk and l9-semantic-compiler-engine are `on` in
`.l9/pr-classes.json`. Record: `docs/campaigns/ci-selective-activation-01/QUALIFICATION.md`.

- **The Founder lifted the count of clean documentation-only pull requests** a repository
  needed to leave `shadow` (`EXIT_DOCS`, `EXIT_HOURS` in `tools/shadow_mismatch.py`). A recorded
  mismatch or unknown, stale evidence or a missing receipt still refuses `on`.
- **A new check that reads a document** must declare it in `code_docs` and
  `.l9/pr-class-readers.json`, or a change to that document skips the check on a pull request.
- **It acts outside Core only when Core's check runs there** (§87).

Tests: `tests/tools/test_pr_class_promotion.py` (`LiftedThresholdTests`),
`tests/workflows/test_pr_class.py`.

## 97. Live control plane on 2026-12-26: a second ruleset requires the check on three repositories — amends §87 — L9-CI-CORE-SDK-OPERATIONAL-CONSUMPTION-01

A record of what was read, not a decision. Rulesets stay the operator's.

- **§87's "Live state" is no longer complete.** Organization ruleset 30479387
  (created 2026-12-25) requires `org-ci.yml` at `refs/heads/main` and the
  required check, not strict, on the default branch of l9-ci-sdk,
  l9-semantic-compiler-engine and Cursor-Governance. So §95 and §96 act there.
- **Ruleset 21895545 is as §87 describes,** and Core `main` is bound by
  neither ruleset. The control-plane attestation fails until one binds it.
- **§87's "Record" changed in review.** The record merged with
  `"bypass_actors": []`. Applying it removes the live administrator bypass
  unless `Quantum-L9/.github`#453 is decided first.

Detail and the operator's steps:
`docs/campaigns/ci-selective-reuse-01/lanes/P2-LK-REQUIRE-CORE-CHECK.md`
("Reconciliation, 2026-12-26"). Campaign register:
`docs/campaigns/ci-operational-consumption-01/LEDGER.md`.

## 98. The bounded catalog under Core's ceiling runs without coverage (2026-12-26) — amends §95 — L9-CI-CORE-SDK-OPERATIONAL-CONSUMPTION-01

A repository whose pull requests test under Core's 120 s ceiling runs its catalog when a
change is unclear. That run gets `--no-cov`, as a scoped run already does. Measuring took most
of the ceiling before the first test, and a stopped run reports no coverage.

- **Unchanged:** the ceiling, the catalog, what fails a run, the merge group, the nightly, and
  every repository that is not under the ceiling.
- **Given up:** a catalog that finishes inside the ceiling no longer applies the repository's
  `--cov-fail-under` on the pull request. None of the 29 runs read finished.
- A catalog that refuses `--no-cov` runs again without it, inside the same ceiling.

Record: `docs/pr-test-scope.md`. Tests:
`tests/actions/test_repository_verification_test_scope.py`, `tests/tools/test_pr_test_scope.py`.

## 99. A merge group reuses its pull request's run on the same tree and base (2026-12-26) — amends §76, §77, §82, §83 — founder decision

Founder, 2026-12-26, verbatim: "run ONE time - use receipt to not run again after
enqued". This supersedes the 2026-12-19 amendment of §77 where it says a merge
group never reuses. Evidence: Quantum-L9/.github#470 ran 23.8 minutes on its pull
request and again in the queue on the identical tree.

- **Merge group.** `tools/receipt_reuse.py` binds it to the one pull request its
  queue ref names and reuses that run only on the same tree, from the same base,
  Core revision, matrix leg and runner image, within seven days, from a source
  that did not narrow its tests. Anything else verifies in full. It never takes
  an R2 delta.
- **Tests left to the nightly.** On a pull request or merge group, a receipt that
  is `incomplete` only because §85 left `tests_passed` to the nightly is a pass
  for reuse. This also restores §76's pull-request re-run, which no receipt had
  satisfied since §85. Core's push (§78) and the nightly (§80) are unchanged.

Details: `docs/receipt-reuse.md` § Merge group. Tests:
`tests/tools/test_receipt_reuse.py` (`MergeGroupTests`, `DeferredTestPhaseTests`).

## 100. A pull request's tests are bounded before they run (2026-12-27) — amends §95 — founder direction

Founder, 2026-12-27: "An ordinary PR must never expand into full-repository validation or
testing because classification, selection, dependency resolution or evidence retrieval
becomes uncertain."

- **Bound.** Under the pull-request ceiling the selector gets `--max-files`
  (`PR_TEST_FILE_LIMIT` in `run-repository-verification/run.py`). A wider or unresolvable
  selection keeps the tests one step from the change and leaves the rest to the nightly.
- **The 120 s stop stays**, as the last resort only.
- **Say what did not run.** The record's `bounded.deferred` and `whole_suite: nightly` are
  the only claim about the other tests. Never report them as passed.

Details and measured misses: `docs/pr-test-scope.md`, amendment 2026-12-27. Tests:
`tests/tools/test_pr_test_scope.py` (`BoundTests`) and
`tests/actions/test_repository_verification_test_scope.py`.

*(2026-12-27, addendum to §100: a test the root conftest's `collect_ignore` excludes is a
candidate when a Make file lists the path it is under, because pytest then runs it anyway.
`docs/pr-test-scope.md`, addendum 2026-12-27.)*

## 101. `make validate` runs on a judged event again, for 60 seconds (2026-12-29) — amends §85 — operator decision

Operator, 2026-12-29, verbatim: "If it is under a minute we can add it back I removed it due
to taking too long". This amends the 2026-12-26 amendment of §85.

- **What.** On a pull request, the merge queue and a push, repository verification runs
  `setup validate check` and the test phase §85 and §95 leave it, under make-v1 and make-v2.
  `validate` has a 60 s ceiling (`VALIDATE_CEILING_SECONDS` in
  `run-repository-verification/run.py`), enforced by the test ceiling's own budget mechanism.
- **Outcomes.** Within 60 s it passes or fails the check as any phase. At 60 s it is stopped
  and left to the nightly, with a notice that names the phase and the ceiling; the later
  phases still run. A stop is never a failure and never a pass.
- **Why.** l9-semantic-compiler-engine's `validate` takes 0.5 to 0.8 s and had not run on a
  pull request since 2026-12-26. `Quantum-L9/.github`'s takes 23 to 31 minutes, which is what
  that amendment removed; it is now stopped at 60 s.
- **Evidence.** A stopped `validate` makes the receipt `incomplete`, and such a run is never
  reused: §99 admits the deferred test phase alone. A merge group in `Quantum-L9/.github`
  therefore verifies again, for about a minute of `validate`.
- **Unchanged.** The nightly and a dispatch run `validate` whole, with no ceiling.
  `nightly-deep.yml` keeps Core's. A `docs` change still skips verification.

Record: `docs/test-phase-nightly.md`, amendment 2026-12-29. Tests:
`tests/actions/test_repository_verification_test_phase_nightly.py` (`ValidateCeilingTests`),
`tests/repo_execution/test_facade.py`, `tests/workflows/test_signal_law_failures.py`.

## 102. pytest-xdist is a Core-owned consumer tool; no repository is switched to it (2026-12-29) — amends §26

- **What.** `toolchain-lock.json` pins `pytest-xdist` 3.9.0, `core-owned-tools.json` names
  it, and `install-consumer-ci` installs it beside `pytest` (it requires pytest 7.0.0 or
  later and Python 3.10 or later; `execnet` comes with it, unpinned, as pytest's own
  dependencies do). The stamped `requirements-ci.txt` carries the line.
- **No run changes.** Core passes `-n` nowhere and no stamped config does. A repository
  opts in from its own `Repo.mk`.
- **Why.** l9-semantic-compiler-engine's suite is serial: its nightly leg takes 27 to 61
  minutes, and all nine of its pull-request runs from 2026-12-25 to 2026-12-29 stopped at
  the 120 s ceiling after 76 to 975 of about 7,300 tests.
- **Consumers that declare it.** Cursor-Governance, Cognitive.Engine.Graphs,
  Enrichment.Inference.Engine and l9-assurance each lock 3.9.0. Alignment is advisory
  (§26) and reports a match or an admitting range. A stamped file behind Core only warns.

Record: `docs/consumer-lint-test.md` § pytest-xdist. Tests:
`tests/actions/test_install_consumer_ci.py`, `tests/tools/test_tool_ownership.py`,
`tests/repo_execution/test_stamp.py`, `tests/workflows/test_workflow_toolchain_pins.py`,
`tests/tools/test_audit_core_toolchain.py`.

## 103. Failed pull-request runs are harvested and recorded; nothing is forwarded (2026-12-29) — operator decision

Operator, 2026-12-29, verbatim: "one week of harvested events compared against the failures
I classified by hand here, before anything is forwarded. go-ahead -> touch the intelligence
repository's own campaign enabling and improving the intelligence loop".

- **What.** `pr-failure-harvest.yml` runs daily at 13:23 UTC and by dispatch. For each
  repository of the nightly set it lists the last 24 hours' runs of event `pull_request`
  or `merge_group` that completed with `failure`, and calls the Resolver's
  `resolver-feedback.yml` for each with `publish: false`. `tools/pr_failure_harvest.py`
  joins the Resolver's reduced records into one nightly record, kept 30 days.
- **Record only.** The call neither drains nor publishes. `publish: false` is a literal
  and a test refuses an expression there. `.l9/pr-failure-harvest.json` admits `off` and
  `record`; the loader refuses `forward`.
- **Outside every verdict.** `schedule` and `workflow_dispatch` only. No workflow listens
  for it, it opens no remediation item (§91) and it is not a required check.
- **A failed leg.** A job that calls a reusable workflow takes neither `continue-on-error`
  nor `timeout-minutes`, so a run whose logs cannot be acquired makes the harvest run
  red. The other legs and the record still run, and the record names the reason.
- **Never a zero.** A repository that cannot be listed is `not_harvested` with the reason.
  Caps are 25 runs per repository and 100 in all; each dropped run is named.
- **Privacy.** Core is public. The record holds event ids, fingerprints, closed-vocabulary
  names and counts, and `owner/name` of the nightly set. No log text, path or branch name.
- **Binding.** The call is Core's second onto that workflow. `.l9/bindings.yaml`
  `resolver-feedback-harvest` (class workflow-ref) and its `workflow_refs` admission move
  the `uses:` ref and `resolver_revision` together (§84, §86). First declared at resolver
  `4d895991`, the first revision with `publish`.
- **Known.** One failure seen on a pull request and again at night is two corpus records
  today. `compare` lists each fingerprint with more than one event id.

Record: `docs/pr-failure-harvest.md`. Tests: `tests/tools/test_pr_failure_harvest.py`,
`tests/bindings/test_workflow_ref_resolver.py`, `tests/bindings/test_workflow_ref_mesh.py`,
`tests/bindings/test_core_nightly_bindings.py`, `tests/workflows/test_phase_scope.py`.

## 104. Three more repositories run scoped tests on their pull requests (2026-12-29) — amends §95 — operator widened ruleset 30479387

Operator, 2026-12-29, verbatim: "i added  repo's to ruleset 30479387". Core's check is now
required on `main` of l9-ci-debt-resolver, l9-ci-debt-intelligence and l9-deploy, whose own
workflows run no test on a pull request into `main`.

- **Entry.** Each carries `mode: on`, `full_suite: nightly` and `test_phase: pull_request` in
  `.l9/pr-test-scope.json`: affected tests, at most 40 files and 120 s, `test-fast` when the
  change is unclear, the whole suite nightly (§95, §100).
- **Not `relaxed`.** That needs the repository's own shadow records. Do not add it without them.
- **Classes stay `off`** for the three in `.l9/pr-classes.json`; the selector does not read them.
- **It operates after the binding engine advances Core's action pin** (§84).
- **Known.** l9-ci-debt-resolver's `test-fast` takes about 126 s, so an unclear change there is
  stopped at the ceiling and left to the nightly. The fix is in that repository's `Repo.mk`.
- **l9-repo-template (2027-01-01)** has the same entry.

Record and evidence: `docs/pr-test-scope.md`, amendment 2026-12-29. Tests:
`tests/actions/test_repository_verification_test_phase_nightly.py` and
`tests/actions/test_repository_verification_test_scope.py` (`ShippedPolicyTests`).

## 105. The binding engine closes a proposal `main` already carries, and names one nothing can prove (2026-12-29) — amends MC-A545

- **Already on `main`.** An open engine proposal whose target `main` already carries for every
  member is closed, with a comment that names the `main` commit the run read. Before, only a
  conflict closed it. The rest of the out-of-date pass is unchanged: only the engine's own
  branch, never a person's or a fork's pull request, and nothing is deleted.
- **`unproven`.** Where the default branch requires no check and no workflow ran on a head that
  is 2,700 s old (`converge.NO_RUN_HEAD_AGE`, the longest settle wait), the proposal is reported
  `unproven` at once. Before, every run waited its whole settle wait for it. A younger head is
  still waited on. It is never merged and does not fail the run. The remedy is the consumer's:
  a required check, or a workflow that runs on the proposal.
- **The merge rule is unchanged.** No run is still never proof (CC-11, `_runs_refusal`).
- **Known.** A head that is current with `main` but older than a newly required check is still
  waited on in every run until `main` moves: the engine updates a branch only when it is behind.

Record: `docs/CONVERGENCE.md` § Auto-merge and § Settle one proposal. Tests:
`tests/bindings/test_outdated_proposals.py`, `tests/bindings/test_settle_final.py`.

## 106. The expense judge names a script of another repository's checkout (2026-12-29)

`tools/pr_expense_guard.py` refused every pull request of Cognitive.Engine.Graphs as
`UNKNOWN_SCRIPT`: one of its pull-request workflows checks Constellation.Gate out and runs
Gate's own harness script, which is not a file of the judged revision.

- **`EXTERNAL_CHECKOUT`.** A workflow step's script that lies under an `actions/checkout` of
  another repository, made earlier in the same job, is reported with that repository's name.
  It is not read and does not fail. It is never a test selection, so it cannot turn
  `ZERO_TESTS` into a pass. A reusable workflow of another repository already stood this way.
- **This repository's own checkout.** A script under a checkout of this repository, at the
  revision under judgement, is judged as that file.
- **Proof, or `UNKNOWN_SCRIPT`.** The checkout is unconditional and its `repository:` and
  `path:` are literal; the innermost checkout holding the path decides; the step's
  `working-directory` is literal and its script does not change directory. A missing file of
  this repository's own checkout, a `..` path and a script no checkout explains are refused as
  before. Do not widen the proof to an expression: the judge cannot say whose file it is.
- **Not covered.** Work the other repository's script does on this repository's files is not
  measured. `pytest`, `make`, pre-commit hooks and the required make phase see no checkouts.
- **Unchanged.** The judge reads every workflow with a pull-request trigger and does not
  evaluate `paths:`, so the verdict does not depend on what the pull request changes.
- **Reach.** `org-ci.yml` runs the judge from its own workflow revision
  (`github.workflow_sha`), so a merge to `main` is live for consumers with no pin to advance.

Record: `docs/repository-execution-runtime.md`. Tests:
`tests/workflows/test_pr_expense_guard.py` (`ExternalCheckoutTests`).

## 107. A workflow-ref binding may omit the input and follow only the called file; one Governance caller pilot (2026-12-29) — amends the delivery table for one source

- **Optional input.** `call.input` may be absent: the call passes no revision, and only the
  `uses:` SHA moves. A job that passes its pinned SHA in an undeclared `with:` value blocks.
- **`version_source.kind: callee-last-change`** (with `branch`). The target is the newest
  first-parent commit of the producer's branch that changed the called workflow file, not the
  branch head. A pin at a commit of the branch where that file is the same git object is
  `converged`. A callee the branch does not have is `blocked`, never a move.
- **Always a pull request** for that source, whatever `delivery` says (`converge._pull_only`), so
  the binding's `proof` runs on the proposal's head before the unchanged merge gate merges it.
  `producer-head` bindings are delivered as before.
- **Admission names the source.** A `workflow_refs` entry may carry `version_source`; without it
  the edge is admitted for `producer-head` only.
- **One edge admitted:** l9-ci-debt-intelligence `governance.yml` job `pr`, calling `.github`'s
  `governance-pr.yml`. `.github` is held as a consumer (the engine never merges into it); that
  does not stop it being a producer.
- **Not covered:** other consumers, the `issue` job, callers pinned to a tag. While the pilot's
  binding is active, `.github`'s hand-dispatched re-pin of that repository would move its pin
  backward.

Record: `docs/CONVERGENCE.md` § Following the called file only. Tests:
`tests/bindings/test_workflow_ref_callee.py`, `tests/bindings/test_workflow_ref_mesh.py`.

## 108. `make validate` has 120 seconds on a judged event (2026-12-29) — amends §101 — owner decision

The owner accepts up to two minutes for this phase. `VALIDATE_CEILING_SECONDS`
(`run-repository-verification/run.py`) is 120, one value for every repository. The rest of §101
stands: a `validate` that ends in time passes or fails the check, and one that reaches the
ceiling is stopped, left to the nightly, and is neither a failure nor a pass.

- **Why.** At 60 s, `Quantum-L9/.github` was stopped in 22 of 22 runs read that day.
- **What to expect there.** Without its projection-admission suite the phase needs 86 to 126 s,
  about 110 s in the middle: most runs finish, with about 10 s to spare. With the suite, which
  runs when the change touches `ops/admission-suite-paths.txt` (11 of 15 pull requests), it needs
  152 to 219 s and is still stopped. Do not read this change as "it now always finishes".
- **Reuse.** A finished `validate` restores merge-group receipt reuse (§99). A stopped one is
  still never reused.
- **Elsewhere.** No cost: the other 26 repositories of nightly 52499109446 took 0.1 to 14.1 s.
- **Text.** Only the number in the stopped sentence changed. A reader must not pin the number.
- **Reach.** Through Core's action pin in `org-ci.yml`, which the binding engine advances.

Record: `docs/test-phase-nightly.md`, last amendment. Tests:
`tests/actions/test_repository_verification_test_phase_nightly.py` (`ValidateCeilingTests`),
`tests/repo_execution/test_facade.py`.

## 109. `run-sonar` scans a pull request Core did not measure, without coverage and saying so (2026-12-29) — amends §36, follows §85

- **Defect.** §85 left most repositories' pull requests with no coverage artifact, and
  `run-sonar` failed on its download before any scan: red for a reason outside the diff.
- **Rule.** On a `pull_request` whose artifact is absent, `run-sonar/coverage_handoff.py` reads
  the same Analyze job's receipt (or, for a job that reused a run, that run's). When it records
  `nightly`, `scoped` or `none`, the scan runs with `sonar.coverage.exclusions=**/*`, and the job
  summary and a notice say coverage was not measured. Any other absence, and every other event,
  still fails with no scan.
- **Do not** drop the exclusion: a scan with no report reads as 0% on new code and fails the
  quality gate. Do not skip the scan instead: a skipped check counts as passing in merge tooling.
- **Do not** infer "not measured" from the absence, or from Core's policy at the action's own
  pin. The receipt is what that run did.
- **Reach.** The binding engine's advance of the consumer's `run-sonar` pin. Today that is
  Cognitive.Engine.Graphs `sonar.yml` alone.

Record: `docs/campaigns/cg-drain-12-16/lanes/CORE-COV.md`, amendment 2026-12-29. Tests:
`tests/actions/test_run_sonar.py` (`CoverageHandoffTests`).

## 110. One workflow-ref binding may move several jobs of one file (2026-12-29) — amends §107 and the one-call rule of `workflow-ref`

- **Defect.** Meta's `release.yml` pins two jobs to the same Topology commit. They were two
  bindings, so the engine moved them in two pull requests, and between the two merges the pins
  differed and Meta could not publish.
- **`also`.** An optional list of further calls, each `{job, workflow, input?}` with the rules of
  `call`. All calls are of the binding's one `file` and one `producer`, and move to one revision
  in one write, one commit and one pull request. The verdict and the pull request name every job.
- **The calls may differ when it runs.** That is the half-moved state, and the binding repairs it.
  It is `converged` only when every call is at the observed head. A pin that is behind and is not
  an ancestor of that head blocks the whole binding; no pin moves backward. Within one call,
  `uses:` and its input must still agree.
- **Admission.** Every call needs its own `workflow_refs` entry in `.l9/binding-defaults.yaml`; one
  that is missing blocks the binding before the producer is read. Only `producer-head` is
  accepted: `callee-last-change` names one revision per called file.
- **One owner per job.** The same job twice in one binding is refused. The same job in two bindings
  makes both `invalid`, and neither moves. An undeclared job that calls one of the same producer
  workflows still blocks.
- **Unchanged.** A binding without `also`, its messages, and the branch name (by binding id).

What a consumer writes (Meta):

```yaml
  - id: topology-acceptance
    ...
    class: workflow-ref
    file: .github/workflows/release.yml
    call:
      job: topology-acceptance
      workflow: .github/workflows/accept-fed-packets.yml
      input: topology_revision
    also:
      - job: topology-publication
        workflow: .github/workflows/compile.yml
        input: topology_revision
```

Meta's second job passes its pinned SHA as `topology_revision` too, so its entry names the input;
without it the binding blocks (§107).

The consumer removes its separate binding for the second job in the same change. It may declare
`also` only once the engine runs at a Core commit that contains this section: an older engine
refuses the unknown key, and the binding is then `invalid` and moves nothing.

Record: `docs/CONVERGENCE.md` § Several calls of one file, together. Tests:
`tests/bindings/test_workflow_ref_grouped.py`, `tests/bindings/test_direct_delivery.py`.

## 111. Core's public workflows run public targets only (2026-12-30) — amends §27, §40, §71, §80, §91 and §103 — owner decision

Owner's rule, verbatim: "Do not publish private State information or client identities into public
repositories without explicit authorization." Core is public, so the job names, logs, step
summaries, annotations and artifacts of its runs are public. Its nightly legs ran for private
repositories too, so their test ids, paths, findings and source excerpts were readable by anyone.

- **The rule.** On a public host only a target proven public runs: GitHub's live
  `GET /repos/{owner}/{repo}` answers 200 for that name with `private: false`. Private, unreadable,
  renamed or a missing field all count as private. The `private` flag of
  `.l9/promotion-canary.json` is never proof; an entry declared `private: true` is left out whatever
  GitHub says. A private host runs every target. A host that cannot be read counts as public.
- **One owner.** `tools/target_visibility.py`. The reads carry the job's own `github.token`.
- **Four places.** (1) `nightly_sink.py plan`, `promotion_canary.py plan` and
  `pr_failure_harvest.py plan` pass their targets through `select` before they resolve or name one.
  (2) The first step of every leg refuses the target again, before any checkout or secret, and no
  later step runs after a refusal; the harvest's legs call a reusable workflow, so a job ahead of
  them refuses the matrix. (3) The last job of both nightlies reads the run back and fails when a
  job or artifact names a repository not proven public. (4) `nightly-remediation-items.yml` and
  `core-nightly-feedback.yml` read a run only after the same check.
- **Counts, never names.** What is left out is printed as a number.
- **No silent gap.** A target declared public that GitHub does not confirm fails the nightly through
  its `unresolved` job, and refuses the canary's plan, so the verdict fails.
- **The declaration.** `.l9/promotion-canary.json` declares no private repository: the file is
  public. Eight entries left it, and two flags that called public repositories private were
  corrected. It plans 20 nightly legs (28 before) and 6 canary legs (unchanged).
- **Known, temporary loss.** The private repositories will run in a private host, which is not wired
  yet. Until it is, their nightly full suite, findings sink, nightly remediation items and
  pull-request failure harvest **do not run**: no nightly test, scanner or dependency-audit result
  exists for them, their open nightly issues are neither updated nor closed, and no new nightly
  receipt can be reused. Their pull-request required check is unaffected, but it runs no test phase
  unless scoped tests are on for the repository (§85, §95, §104): for the others Core runs their
  tests nowhere until then.
- **Do not** add a private repository to that file, or its name to a workflow, test, fixture or
  document here. A new workflow that reads targets with `L9_GITHUB_READ_TOKEN` or `matrix.private`
  must plan through `select` and put `LEG_STEP` first; `tests/tools/test_target_visibility.py`
  fails otherwise.
- **Not changed.** Runs and artifacts published before this section, and tracked files that already
  name private repositories.

Tests: `tests/tools/test_target_visibility.py`, `tests/tools/test_nightly_sink.py`,
`tests/workflows/test_promotion_canary.py`, `tests/tools/test_pr_failure_harvest.py`.

### The declared external checkout (2026-12-31) — amends §27 and this section

The rule above judges the target. A target can also declare one more repository in `.l9/external-checkout.json`,
and Core fetched that one with an organization token whoever could read the run. A public target
declared a private repository, so a failing test in Core's public nightly could have printed its source.

- **The rule.** In a public repository, or one that cannot be read, `checkout-external/checkout.py`
  fetches the declared repository only when `tools/target_visibility.py` proves it public. The check
  comes before the first git command and reads with the job's own `github.token`. A private repository
  fetches what it declares, as before. There is no second rule and no list of exceptions.
- **Every caller.** Repository verification (`org-ci.yml`, the promotion canary, the nightly full suite,
  a repository's own night) and the `checkout-external` action. A new step that runs `checkout.py` passes
  `L9_VISIBILITY_TOKEN`.
- **Never named.** The run says that the declared checkout was withheld, not which one it was.
- **Never a full pass.** Repository verification still runs its phases and its outputs are the same, but
  it prints INCOMPLETE, a warning and a summary line, and records `external-checkout.json` for the
  Analyze receipt. The receipt keeps `tests_passed` unknown, so it never reads `pass`, and it is no
  source for reuse.
- **Which check turns red.** The required check does not: on its events the phases are the verdict. The
  nightly full suite leg does ("Enforce the Analyze receipt"), and so does a workflow that calls the
  action and requires the checkout. The target repairs that: it moves the tests that need the private
  source to a private repository, or drops the declaration. Do not add an exclusion here to hide it.
- **When it applies.** Core's nightly runs the action from its own commit, so at the merge.
  `org-ci.yml`, the canary and consumers run it at a pinned revision, so once the binding engine
  moves the pin (§84, §86). Do not move it by hand.

Tests: `tests/provisioning/test_external_checkout.py`, `tests/workflows/test_nightly_full_suite.py`,
`tests/tools/test_receipt_reuse.py`.

## 112. A repository that holds only a generated site is validated as one (2026-12-30) — amends §13 — owner decision

Owner, 2026-12-30, verbatim: "For website CI, adopt proportionate validation using existing Core
machinery. No artificial tests merely to satisfy a gate."

- **What.** A repository with the site generator's `.l9/generated-manifest.json` and no execution
  contract is judged as a generated site. The judge says `GENERATED_SITE` where it said
  `ZERO_TESTS`. `run-repository-verification` runs `npm ci --ignore-scripts`, `npm run check` and
  `npm run build`, and records `generated_site`, never `pass`.
- **Proven, not declared.** `tools/generated_site.py` reads the committed tree: the published files
  match `sourceDigest`, nothing unlisted can change the build, all code is generator output, and
  `package.json` is a private Astro site. A claim the tree does not support fails the check.
- **Tests end the class.** A site with a test file or a runner is judged as any repository.
- **§13 amended.** The manifest selects no mode and lowers none. A generated site has no contract to
  give, so a verified one satisfies `required` with its own named status. A contract that exists is
  always judged, and a change that deletes one fails. Do not add an input, a field or a list that
  admits a repository to the class.
- **Never widen the evidence for one repository.** A site the rules refuse is republished by its
  generator, or declares a contract.
- **Reach.** The judge and the enforcement step are live at merge. The action follows its pin (§84).
  Between the two, a site in `migration` mode reads `not_applicable` and one in `required` mode
  still fails.
- **Private names.** Core is public. No client or site repository is named in code, tests or docs.

Record: `docs/generated-site.md`. Tests: `tests/tools/test_generated_site.py`.

## 113. A repository runs Core's nightlies on itself (2026-12-30) — amends §40, §80, §91, §93, §103 and §111 — owner decision

Owner's decision, verbatim: "Centralized CI ownership, distributed private execution, consolidated
privacy-safe intelligence." §111 stopped Core's public nightlies for private repositories. Each one
now runs them on itself, in its own run, and Core still holds every step. There is no host for others.

- **One call.** `self-nightly.yml` (`workflow_call` only) runs the findings sink, the full suite and
  the failure harvest on the calling repository, then publishes its remediation items and feedback.
  The repository adds one file, `.github/workflows/l9-nightly.yml`: a schedule and that call
  (`docs/self-nightly.md`). `suite`, `findings` and `harvest` turn a part off; a repository whose own
  qualified nightly runs its whole suite passes `suite: false` and keeps it.
- **One target.** The caller at the run's own commit, on its default branch only
  (`target_visibility.own_target`). It passes no list and reads no other repository's data. Core's own
  nightlies, their list and §111's rule are unchanged.
- **Its own token writes.** `github.token`, with what the caller grants: `issues: write` and
  `security-events: write` for the sink, `issues: write` for the items, nothing for the job that runs
  the repository's code. The nightly App's key is not a secret of the call and must never be copied to
  a consumer. A caller that grants less does not start.
- **Nothing starts over.** The own night goes on with the rolling issue and the items Core's App
  opened (`--inherited-creator`), and a leg's item keeps its key (`remediation_items.run_key`).
- **Core's commit is `job.workflow_sha`,** and its ref `job.workflow_ref`. In a called workflow
  `github.sha`, `github.workflow_sha` and `github.workflow_ref` are the caller's: do not use them for
  Core's code in these files, and give every `actions/checkout` a `repository`.
- **Receipts are revision-bound.** An own run is evidence for `receipt_reuse.py` and the release's
  `suite_receipt.py` only when GitHub's `referenced_workflows` names Core's nightly at the receipt's
  Core revision. `release-runner.yml` mints a read-only token for the target's own runs.
- **The pin moves by itself.** `.l9/release-plane.yaml` `self_nightly_workflow` admits that one file
  for that one Core surface in every organization repository, as §93 does for releases. Never name the
  repository here.
- **Not enforcement.** `.l9/org-runtime-contract.yaml` `consumer_owns` now lists the schedule of a
  repository's own night. Its `prohibited` list is unchanged: no copied step, no required check, and
  no revision the consumer chooses.
- **Side effect.** A `workflow_call` file is fleet runtime (`core_ref.self_candidate`), so a change to
  one of these files, a moved shadow pin included, now starts a core-self advance through the canary.
- **Below the root.** `project-dir` tells the dependency audit where a Python project is when it is
  not the root. Unset, as in Core's own run, only the root is looked at.

Record: `docs/self-nightly.md`. Tests: `tests/workflows/test_self_nightly.py` and the modules the record lists.

## 114. The fleet nightly dispatches private repositories without naming them (2026-12-30) — amends §111 and the admission file — owner decision

Owner's rules, verbatim: "Close private repository disclosure through Core's public dispatcher,
declarations, summaries, logs and artifacts." "Preserve existing qualified nightly execution."

§111 left out `org-nightly-dispatch.yml`. It ran no private repository here, but its admission file,
its plan, its token step's log and its apply result named them.

- **Admitted by id.** `.github/nightly/deep-entrypoints.json` lists a private repository under
  `private_entrypoints` as GitHub's numeric `repository_id` and its `workflow` file. The loader refuses
  a name or a contract there. The id is also the key its result row carries. It is not derived from
  the name, so unlike a digest it cannot be tested against a list of guesses.
- **Dispatched as before.** Same evidence, change gate, key and request. `tools/nightly_apply.py`
  mints a token for that one id with the App key, because `create-github-app-token` logs every name it
  is given. That action now gets only names proven public (`nightly_apply.py scope`).
- **Live rule, §111's.** `tools/target_visibility.py` decides. An entry declared by name that is not
  proven public is dispatched unnamed and fails the run, so the name leaves the file.
- **The contract comes from the entry point,** which must state exactly one: the contract's name would
  say which repository it is.
- **Counts for the rest.** The plan names members proven public and counts the others.
- **Checked before and after.** Both summary steps run `target_visibility.py text` on the file before
  they publish it. The last job of `org-nightly-dispatch.yml` and `nightly-deep.yml` is §111's
  `public_targets`, which reads the run's job and artifact names back. No job reads the logs back:
  they are kept clean at the source, and the tests assert on everything the tools print.
- **Tests print too.** `nightly-deep.yml` and the pull-request jobs publish what a test prints.
  `tests/actions/test_trusted_checkout.py` printed a private repository's name every night; it uses a
  placeholder now. A fixture that reaches a log uses one too.
- **Do not** pass a private name through a step's `env`, `with`, output or summary, masked or not. The
  runner prints the first two, a configuration variable is printed unmasked, and GitHub does not
  guarantee redaction.
- **Not changed.** Git history, runs already published, the registry projection, `contract-policy.json`
  and other tracked files that name private repositories.

Record: `docs/nightly-deep-consumer-contract.md`, "Private repositories". Tests:
`tests/workflows/test_nightly_apply.py`, `tests/workflows/test_org_nightly_dispatch.py`,
`tests/tools/test_target_visibility.py`.

## 115. `self-nightly.yml` proves the Core commit it runs (2026-12-31) — amends §113

CodeQL alert #1032 (`actions/untrusted-checkout/medium`) failed Core's ratchet the night after §113
landed. The checkout it named was `Quantum-L9/l9-ci-core` at `job.workflow_sha`: a literal and the
commit GitHub resolved the caller's own pin to. No pull request, input or event chooses it.

- **Why only that file.** Nothing in Core calls `self-nightly.yml`, so CodeQL finds no event for it and
  then takes every expression in the file for untrusted. The nightlies it calls have a schedule of
  their own, and the same `ref` there is no alert.
- **Rule.** In a workflow that is only called, and by nothing in Core, fetch a revision that an
  expression names with `trusted-checkout`, never with `actions/checkout`. It proves the commit is on
  the default branch before git fetches it. Do not dismiss the alert or raise the baseline.
- **Effect.** The `items` job, which writes issues, now refuses a Core commit that never reached
  `main`. The pin is a self-pin like the others: the binding engine moves it (§84).

Tests: `tests/workflows/test_self_nightly.py`.

## 116. Quick pull-request tests for three repositories, prepared and off (2027-01-01) — amends §95, §100 and §104

The operator approved targeted tests under 60 seconds on pull requests for exactly three
repositories: Cognitive.Engine.Graphs, l9-state and l9-command-center. Every other repository
keeps §85.

- **Off.** Each has an entry in `.l9/pr-test-scope.json` with `mode: off`. Switch one on with its
  own one-line change, on the word of its owner, never two in one pull request.
- **Limits.** `test_ceiling_seconds` lowers the 120 s for one repository, `test_file_limit` the
  40 files of §100. Neither can raise it.
- **Always-run tests** are named by the repository in its own `.l9/pr-always-run.json`, never in
  Core: Core is public. Core reads the list from the base commit. A run that ends green
  without a test of a listed file is red; no declared exclusion excuses one.
- **Excluded folders** (`test_exclusions`) are no longer selected on a pull request, and a scoped
  run does not owe a test that only a declared exclusion explains.
- **Do not** add a fourth repository or a second mechanism without an operator decision.

Record: `docs/pr-test-scope.md`, amendment 2027-01-01. Tests: `tests/actions/test_pr_always_run.py`.

## 117. A binding proposal without any workflow run holds a run for 10 minutes, not 45 (2027-01-01) — amends the `unproven` rule

`converge.NO_RUN_HEAD_AGE` is 600 s. It was 2,700 s, and one proposal in a repository that requires no
check and runs no workflow held the daily converge run for 45 minutes.

- **Only the wait is shorter.** `unproven` is never merged, at any age. A run that appears later is
  judged by the next converge run, and only a green one merges.
- **Do not** read missing checks as passed ones, and do not merge an `unproven` proposal by rule. The
  remedy is the consumer's: require a check on `main`, or run a workflow on the proposal.

Record: `docs/CONVERGENCE.md`, `unproven`. Tests: `tests/bindings/test_settle_final.py`.

## 118. A pull request's own tests run first, and a stopped run proves nothing (2027-01-01) — amends §76, §95, §99 and §100

For every repository that tests on its pull requests:

- **First.** The test files the change touches run right after the always-run ones.
- **A cut one is red.** One that the limit stopped before its end fails the check, which names it and
  says how long it needs. A stop that cut only other tests stays green and the nightly's.
- **Never reused.** A receipt whose test phase was stopped is no source for another run, on a pull
  request or in a merge group. Reuse needs a test phase that finished, or none by declaration.
- **The words.** `passed this exact tree` is printed only for a run whose tests ran to their end.
  Otherwise the log says `verified this exact tree without its tests, which the nightly runs`.
- **Do not** raise the limit for a cut file. Its owner splits it or makes it faster.

Records: `docs/pr-test-scope.md` and `docs/test-phase-nightly.md`, amendments 2027-01-01. Tests:
`tests/actions/test_pr_changed_tests_first.py`, `tests/tools/test_receipt_reuse.py`.

# Activating L9 CI in a Quantum-L9 repository

Nothing is copied into a repository to put it under organization CI. The
GitHub organization ruleset **L9 canonical CI required** already binds the
default branch of every non-archived repository in `Quantum-L9` to
`Quantum-L9/l9-ci-core` / `main` / `.github/workflows/org-ci.yml` and requires
the check named in `.l9/org-runtime-contract.yaml`
(`entrypoint.required_check.name`). A new repository is governed the moment it
exists; a merge to Core `main` is production for its next evaluation
(`.l9/release-plane.yaml`).

> **Not the live state since 2026-12-21.** That ruleset (21895545) has required
> no workflow and no check since the operator removed them. The Founder decided
> on 2026-12-22 to require Core's check again; the operator has not applied the
> record yet. Since 2026-12-25 a second ruleset (30479387) requires it on
> l9-ci-sdk, l9-semantic-compiler-engine and Cursor-Governance only. A new
> repository is therefore not governed on creation today. Record and operator
> steps: `AGENTS.md` §87 and §97,
> `docs/campaigns/ci-selective-reuse-01/lanes/P2-LK-REQUIRE-CORE-CHECK.md`.

What the organization workflow does to a repository, in order:

| Step | Owner | What it checks | Blocks? |
|---|---|---|---|
| toolchain alignment | Core | consumer tool pins vs `toolchain-lock.json`, annotated `file:line` | advisory |
| consumer metadata | Core | optional `.l9/ci.json` (`owner`, `repo_class`, `waiver_refs` only) | fatal if invalid |
| Biome | Core | its own check, `Biome`: `biome ci` on the files a pull request or merge group changes (the whole tree nightly) against the root `biome.json` / `biome.jsonc`; no configuration or no changed file in scope is a success that says so ([decision](biome-check.md)) | yes (blocking); required once the ruleset lists `Biome` |
| gitleaks | Core | its own check, `gitleaks`: the commits a pull request, merge group or push adds, Core preset plus `.gitleaks.toml`; findings named by file, line, rule and commit, never by value; nightly, the whole tree to code scanning ([decision](security-checks.md)) | yes (blocking); required once the ruleset lists `gitleaks` |
| pip-audit | Core | its own check, `pip-audit`: the full resolved lock when a dependency manifest or lock changes; otherwise "dependencies unchanged"; no Python project is "not applicable" | yes (blocking); required once the ruleset lists `pip-audit` |
| npm-audit | Core | its own check, `npm-audit`: opt-in (off), so it reports "not applicable"; when enabled, `npm audit --audit-level=high` when `package.json` / `package-lock.json` change | opt-in; blocking when enabled |
| CodeQL | Core | its own check, `CodeQL`: the languages a repository contains (always `actions`), build-mode none, `security-extended`, at the revision and at the event's base; only results the base does not have are judged; nightly, the whole tree to code scanning ([decision](codeql-check.md)) | yes (blocking at error / high); required once the ruleset lists `CodeQL` |
| actionlint | Core | its own check, `actionlint`: the workflow files a change touches (every workflow when an action definition changes, or nightly); the repository's `.github/actionlint.yaml` applies ([decision](actionlint-check.md)) | yes (blocking); required once the ruleset lists `actionlint` |
| no-bytecode | Core | its own check: no tracked Python bytecode among the files a change brings in ([decision](hygiene-checks.md)) | yes (blocking); required once the ruleset lists it |
| sha-pins | Core | its own check: every `uses:` in a changed workflow or action file pinned by full SHA (docker by digest; frozen Core tags `@v1`/`@v2`/`@v2.0.0`) | yes (blocking); required once the ruleset lists it |
| bandit | Core | nightly only (`nightly-sink.yml`), the whole default branch; SARIF to code scanning and the full JSON report as an artifact | no (advisory, never a pull-request check) |
| repository verification | Core | `.l9/repo-workflow.json` → `make setup → validate → check → test` | yes (every profile; a contract or infrastructure failure is fatal) |
| Core stamp | Core | stamped Core-owned files byte-identical to Core (`.l9/core-stamp.json`) | yes in `required` mode, warning in `migration` |
| Semgrep | SDK | not on pull requests: `central-semgrep.yml` scans the default branch every night, every planned instance, findings to code scanning and the "Nightly findings" issue ([decision](semgrep-runs-nightly.md)) | no merge verdict; the nightly ratchet fails the night when open findings rise |

## 1. Stamp every Core-owned file (one command)

Every file Core owns in a repository is written by one non-interactive
command from a Core checkout, and proven by a second (`AGENTS.md` §24):

```bash
CONSUMER="$(pwd)"                      # your repository root
git clone https://github.com/Quantum-L9/l9-ci-core.git /tmp/l9-ci-core
git -C /tmp/l9-ci-core checkout <the revision org-ci.yml pins>
cd /tmp/l9-ci-core                     # the module is importable only from the Core checkout
python3 -m tools.l9_repo --workspace "$CONSUMER" stamp --profile python     # or typescript, python+typescript
python3 -m tools.l9_repo --workspace "$CONSUMER" validate
cd "$CONSUMER"
```

| Profile | Files written |
|---|---|
| all | `.l9/repo-workflow.json` (exact V2 contract), `Makefile` (`make-v1` facade), `.l9/core-stamp.json` (stamp record) |
| `python` | + `requirements-ci.txt` (rendered from `toolchain-lock.json`), `ruff.toml`, `mypy.ini` (strict), `pytest.ini` |
| `typescript` | + `biome.json`, `.biomeignore`, `.editorconfig` |
| `python+typescript` | the union |

These files are Core-owned: never edit them; re-stamp from a newer Core
revision instead. `stamp` never writes `Repo.mk`, `pyproject.toml`,
`package.json` or source. Stamp from the revision `org-ci.yml` pins:
organization CI compares the bytes with that revision, so a stamp taken from
a newer, not-yet-pinned Core revision reports drift until the pins advance.

`.l9/core-stamp.json` (`l9.core-stamp/v1`) records the Core repository and
40-character revision, the profile, and the sha256 of each stamped file.
`validate` re-renders every listed file from the Core checkout it runs from
and fails on any byte that differs, a missing file, or a record digest that
does not match.

A repository may inherit tool configuration instead of carrying it
(`AGENTS.md` §32). `stamp --profile <profile> --inherit all` (or
`--inherit <path>`, repeatable) writes an `l9.core-stamp/v2` record whose
`inherited` list names those paths and writes no copy of them. Core resolves
their bytes at runtime from the revision that evaluates the repository and
prints one configuration digest; a Core preset change is then not drift in
that repository. `.l9/repo-workflow.json`, `Makefile`, `biome.json`,
`.biomeignore` and `.editorconfig` are never inheritable: the last three are
read by the central Biome check before the bridge runs. Re-stamping with
`--inherit` removes the Core-owned copy at each inherited path and refuses a
path whose content has been edited. A local file at an inherited path that
differs from Core's bytes is refused with both digests. To run the tools locally, write the inherited
files with `python3 -m tools.l9_repo --workspace <consumer> materialize` and
keep them out of version control.

The `make-v1` facade routes `setup`, `validate`, `check` and `test` to leaves
in `Repo.mk`, which stays repository-owned and hand-maintained. It must
declare the four leaves, each `.PHONY`, each with an unconditional recipe or
prerequisite, and must not redefine `setup`, `validate`, `check`, `test`, or
`help`:

```make
# <repo> repository-owned Make implementation (Repository Execution V2).
PYTHON ?= python3

.PHONY: repo-setup repo-validate repo-check repo-test

repo-setup: ## Install the pinned toolchain and the project
	@$(PYTHON) -m pip install -e . -r requirements-ci.txt

repo-validate: ## Contract and structural validation (no mutation)
	@$(PYTHON) -c "import importlib; importlib.import_module('<package>')"

repo-check: ## Static checks: ruff check, ruff format --check, mypy
	@$(PYTHON) -m ruff check .
	@$(PYTHON) -m ruff format --check .
	@$(PYTHON) -m mypy src tests

repo-test: ## The repository test suite
	@$(PYTHON) -m pytest -q
```

A leaf that does nothing (`@true`) passes structurally and proves nothing;
make every leaf run the real command. `python3 -m tools.l9_repo --workspace
"$CONSUMER" reconcile` still regenerates only the `Makefile`, and
`bash presets/typescript/stamp.sh` still stamps the Biome trio keep-if-absent
for a repository that does not use the full stamp.

Enforcement mode is decided by Core, never by the repository
(`.github/actions/run-repository-verification`):

- `required` — the repository is listed in `contract-policy.json`
  `required_repositories` (the projection of the L9 registry, `AGENTS.md` §17),
  **or** the live `Quantum-L9/.github` `semantics/repository_registry.yaml`
  names it with `lifecycle: current`. An absent, invalid, or failing contract
  fails the required check, and stamp drift blocks.
- `migration` (default for non-members) — an absent contract is
  `not_applicable` and passes; a present contract must pass; stamp drift is a
  warning annotation.

A newly born repository therefore becomes `required` the moment its registry
entry with `lifecycle: current` lands on `.github` `main`: no Core PR and no
pin advance are needed for the mode. If the registry cannot be read, the run
fails as infrastructure rather than guessing a mode. Nothing in the
repository can lower its mode.

## 2. Biome only (JavaScript / TypeScript, without the full stamp)

```bash
bash /tmp/l9-ci-core/presets/typescript/stamp.sh "$(pwd)"
```

Do not hand-author `biome.json`; see `presets/typescript/README.md`.

## 3. Optional ownership pointer

`.l9/ci.json` (`l9.ci-consumer/v1`) may carry only `owner`, `repo_class`
(`auto`, `python`, `typescript`), centrally issued `waiver_refs`, and
`product_kind` (`node`, `dependency`, `website` or `service`, the
Quantum-L9/.github ProductKinds).
A Constellation node behind Constellation.Gate declares `"product_kind":
"node"`; only declared nodes are held to the Gate routing rules
(`AGENTS.md` §21). It cannot
select a workflow, a Core or SDK revision, a provider, a mode, a tool version,
a permission, or a required check; unknown fields fail closed (`AGENTS.md` §3).

## What not to do

- Do not add `.github/workflows/l9-analysis.yml`, `.github/governance/`, or
  any `uses: Quantum-L9/l9-ci-core/.github/workflows/...` caller for
  organization CI. The ruleset already requires `org-ci.yml`; a copied caller
  is a second, ungoverned evaluation (`.l9/architecture.yaml`
  `prohibited_architecture`).
- Do not pin `@main`. The only consumer-facing moving tag is
  `install-consumer-ci@v2`. The binding engine moves it forward to the
  revision Core's own pins have qualified.
- Do not expect `Quantum-L9/.github` to seed CI; it distributes no L9
  workflow or governance pack.

## Core's own suites

`make test` is `repo-test`: `python -m unittest --verbose` of the 17
frozen-census modules. A missing listed path or a collection of zero fails
the target. It is not `unittest discover`.

The `Unit tests` job keeps that name and runs `python -m unittest` on the
other 79 modules, with the same fail-closed checks. It does not run
`make test` and it does not discover.

`make test-deep` is the only full discover:

```bash
python -m unittest discover --start-directory tests --pattern 'test_*.py' --verbose
```

`.github/workflows/nightly-deep.yml` uses cron `17 7 * * *`, allows
`workflow_dispatch`, sets `permissions: contents: read`, and runs
`make test-deep` only when the ref is `Quantum-L9/l9-ci-core` default branch
`main`. It is not a required pull-request check. The retired stem `nightly`
stays retired. `.github/workflows/org-nightly-dispatch.yml` uses the same
cron for a fleet pass: its plan job checks out no consumer and holds no
credential, and its apply job (opened 2026-11-20, docs/nightly-deep-consumer-contract.md "Opening apply") dispatches
each changed consumer's admitted deep entrypoint with an App-minted token, never
a PAT. A plan is not a live schedule receipt. `nightly-deep.yml` keeps its cron until an apply path is observed.

The portable phases stay `setup`, `validate`, `check`, and `test`. Consumer
activation is unchanged. Organization CI still requires
the required check named in `.l9/org-runtime-contract.yaml` (`entrypoint.required_check.name`) and the consumer's own `make setup` → `validate` →
`check` → `test`.

On the pre-split push `44071155232a3d5232258a1f1a44f5a45c126f1c`, self-ci run
44208286762 spent 31s in `make test` and 29s in `Run Phase 1 validation`. No
per-test durations were read. After the split, manual dispatch
[44214710432](https://github.com/Quantum-L9/l9-ci-core/actions/runs/44214710432)
succeeded on `34f715627d9521cef997f7a31f0f2562b8ece01f`, and the schedule event
[44347968938](https://github.com/Quantum-L9/l9-ci-core/actions/runs/44347968938)
succeeded on `027e86543701740c4a238e593bd33c03f59eda00`. That schedule run was
created at 16:30 UTC, so the 07:17 UTC timing is not proven.

## Verifying a repository is governed

```bash
gh api repos/Quantum-L9/<repo>/rules/branches/<default-branch> \
  --jq '.[] | select(.type=="workflows" or .type=="required_status_checks")'
```

The `workflows` rule must name `.github/workflows/org-ci.yml` at
`refs/heads/main` of repository id `1285564308` (`Quantum-L9/l9-ci-core`), and
the `required_status_checks` rule must list the required check named in `.l9/org-runtime-contract.yaml` (`entrypoint.required_check.name`). Core's
`make attest-control-plane` reads the same state against
`.l9/release-plane.yaml` and reports `PASS`, `FAIL`, or `UNKNOWN`.

## Activate the pull-request service tier (Quantum-L9/l9-ci-core#377)

The capability is dormant (AGENTS.md §54): `.github/actions/resolve-service-tier`
exists and no workflow references it. Activation is one operator PR, after
the capability's merge, in this order. Every step is an operator decision.

1. **Pin advance.** `python3 tools/advance_core_action_pins.py <merge sha>`,
   then `--check` (§16). The new action is reachable only at a pin that
   contains it.
2. **The promotion canary skips service jobs.** `tools/promotion_canary.py`
   `step_jobs` inlines a step job's steps only, so a job with `services:`
   would run in every canary leg without its containers. Make `step_jobs`
   skip a job that declares `services:`, have the leg record state
   `not canaried: needs service containers` for it, regenerate
   `promotion-canary.yml`, and extend `tests/workflows/test_promotion_canary.py`.
   Accepted on #377 (option a), deliberately outside the capability PR.
3. **Add the two jobs to `org-ci.yml`.** Same ref gate, `runs-on: ubuntu-24.04`
   and `contents: read` as the other checks:
   - a resolver job: check out the event revision and its base (the Biome
     job's checkout and scope steps are the pattern: base from
     `github.event.pull_request.base.sha`, `merge_group.base_sha` or
     `before`), name the changed files the same way, run
     `resolve-service-tier` with `mode: resolve` and `base-sha:`, and output
     `admitted`, whether an enrolled path changed, and the per-service values;
   - `Services (central Core)`, `needs:` the resolver, `if:` admitted and an
     enrolled path changed, with fixed service ids `neo4j` and `postgres`
     whose `image`, `ports`, `options` and `env` are
     `fromJSON(needs.<resolver>.outputs.<id>-…)` (a whole-map `fromJSON` is
     not documented, so the ids stay fixed). Steps: checkout,
     `resolve-service-tier` `mode: check-leaf`, `checkout-external` with
     `secrets.L9_EXTERNAL_READ_TOKEN`, `make setup`, then
     `make repo-test-services` with the resolved `env`.
   Replace `DormancyTests` in `tests/actions/test_resolve_service_tier.py`
   with workflow tests for the two jobs (no admitted repository → skipped;
   admitted → the entry point's services and env).
4. **Enrol a repository.** Admission is already `deep-entrypoints.json`; a
   repository runs the tier once it declares `repo-test-services` and its
   enrolled paths. For Cognitive.Engine.Graphs: the leaf runs
   `CEG_REQUIRE_INTEGRATION=1 pytest -m "integration or performance"
   tests/integration tests/performance -p no:xdist --timeout=300`; the paths
   are `engine/**`, `tests/integration/**`, `tests/fixtures/design_packs/**`,
   `tests/conftest.py`, `pyproject.toml`, `uv.lock`. Where the enrolled paths
   live is decided in this PR.
5. **Fork pull requests (open decision).** A fork PR gets no secrets but a
   read-only `GITHUB_TOKEN`, so the pinned Odoo mapper cannot be checked out
   there, and CEG's `require_unmodified_odoo_mapper` fails the proof. Proposal:
   decide fork vs same repository from the event payload
   (`pull_request.head.repo.full_name != pull_request.base.repo.full_name`),
   never from an empty token; on a fork export `L9_EXTERNAL_CHECKOUT=not_run`
   and `L9_EXTERNAL_CHECKOUT_REASON=no credential on fork PRs`, with the
   matching CEG fixture change to skip on that signal; on a same-repository
   PR a missing `L9_EXTERNAL_READ_TOKEN` still fails. This is a new
   Core→consumer contract; no fork PR is expected.
6. **Requiredness.** `Services (central Core)` stays advisory. Adding it to
   ruleset 21895545 is a later decision, once it has reported.
7. **Neo4j version.** The tier runs what the entry point pins (CEG
   `5.18-enterprise`); production runs `5.15-enterprise`. Open, and not a
   blocker for activation.

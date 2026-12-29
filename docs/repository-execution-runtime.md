# Repository Execution Runtime

This document describes Repository Execution V2 as implemented in
`tools/l9_repo/`: the portable consumer contract, the versioned `make-v1`
facade, the repository-owned `Repo.mk`, and Core's own local policy layer. It
is a repository-execution layer inside `l9-ci-core`; it does not own SDK
analysis semantics, canonical findings, Assurance decisions, repair planning,
or learning.

**It does not own Git publication.** Branch publication policy, protected-branch
publication denial, push semantics, pull-request creation and reuse, publication
single-flight and overlap policy, and publication remediation belong to
Cursor-Governance. Nothing in the generated facade, `Repo.mk`, or
`tools/l9_repo` implements or proxies them.

## The consumer contract

`.l9/repo-workflow.json` is exactly this, for every consumer including Core:

```json
{
  "schema": "l9.repo-execution/v2",
  "facade": "make-v1",
  "required_phases": ["setup", "validate", "check", "test"]
}
```

It carries no commands, no policy, and no metadata. Validation is standard
library only and fails closed on any additional field, another `schema`, a
facade that is not a released one, or a `required_phases` list that is not
exactly `setup, validate, check, test` in that order. There is one
implementation of that rule, `tools/l9_repo/contract.py`; the organization
admission bridge (`.github/actions/run-repository-verification/run.py`)
validates through it rather than keeping its own copy.

## The Make ownership model

```text
Core-owned generated Makefile (released facade make-v1)
    setup    -> repo-setup
    validate -> repo-validate
    check    -> repo-check
    test     -> repo-test
                    │
                    ▼
repository-owned Repo.mk
    repo-setup, repo-validate, repo-check, repo-test  (required, .PHONY)
    ... any repository-local targets
```

- **`Makefile`** is generated: the bytes of the released facade named by the
  contract, reproduced byte-for-byte. It declares exactly `help` plus the four
  phases, includes `Repo.mk` by ordinary composition, and contains no
  publication or Governance target and no dispatcher variable. In Core,
  regenerate it with `python3 -m tools.l9_repo reconcile`; that command is
  one-directional (facade specification to `Makefile`), idempotent, and never
  writes `Repo.mk`. `reconcile --facade <facade>` is the one exception to
  "`Makefile` only": it also rewrites the Core-owned contract, because moving a
  repository onto another released facade (§make-v2) is a Core operation and
  never a hand edit. It refuses unless `Repo.mk` already implements the target
  facade's leaves, so a refused migration writes nothing. A consumer receives
  the facade from the Factory install; Core never writes into a consumer, it
  only verifies the bytes at admission.
- **`Repo.mk`** is repository-owned: hand-maintained, never generated, never
  carrying generated provenance, never requiring an extension file. It must
  declare the four `repo-*` leaves unconditionally (a leaf only inside a
  conditional or `define` block counts as missing), each `.PHONY` so a same-named file can never
  suppress a phase, each with an unconditional recipe or prerequisite (a bare
  `repo-test:` with neither does nothing and is rejected; a recipe hidden
  inside a conditional does not count, so vary a variable, not the recipe;
  a variable-only prerequisite counts only when `Repo.mk` assigns it a
  literal target above the rule, because GNU make expands prerequisites as
  it reads the rule and `repo-test: $(UNDEFINED)` does nothing),
  and may not redefine a facade verb. Everything else in it
  is the repository's business. Core does not parse GNU Make; it proves only
  those structural properties, and it never judges what a recipe does.
- **`make-v1` is a real version.** `tools/l9_repo/facades/make-v1.mk` is mapped
  explicitly by `FACADE_TEMPLATES` in `tools/l9_repo/contract.py`. Once
  released, its behavior is immutable; an incompatible facade change is a new
  entry, `make-v2`, never a silent mutation.

The former capability-plan compiler (`tools/l9_make`), its generated `Repo.mk`,
the `Repo.local.mk` extension layer, and the `Makefile.template` projection are
retired. There is one Make authority.

## Core's own Repo.mk

Core implements `setup`, `validate`, and `check` with the commands the retired
V1 command matrices ran, in the same order. `repo-test` is the explicit PR
unittest subset. `test-deep` is the full discover.

| Phase | Commands |
|---|---|
| `setup` | `pip install -r requirements-ci.txt`, `pip install -r requirements-repo-runtime.txt` |
| `validate` | `tools.l9_repo validate`, `tools.l9_repo core-validate`, `tools/check_workflow_integrity.py` |
| `check` | `tools/check_toolchain_versions.py`, `ruff check .`, `ruff format --check .`, `mypy` |
| `test` | explicit `python -m unittest --verbose` of `REPO_TEST_MODULES` (`tests/pr-modules.mk`) |
| `test-unit` | the same of `UNIT_TEST_MODULES`: the other pull-request modules (`self-ci.yml`'s `Unit tests`) |
| `test-deep` | `python -m unittest discover --start-directory tests --pattern 'test_*.py' --verbose` |

`repo-test` does not use `unittest discover`. It fails if any listed path is
missing or if collection is zero, and so does `test-unit`. `test-deep` is the only
full discover.

`tests/pr-modules.mk` names every `tests/**/test_*.py` file once, in one of the
two lists. After adding or deleting a test file, run
`python3 tools/render_test_modules.py`; a new file joins `UNIT_TEST_MODULES`. The
tool refuses (exit 2) a manifest with conflict markers or a broken list, and
leaves it unchanged.

Every command runs through `$(PYTHON)`; see "The check gate resolves its
toolchain, then proves it" below. Core-local targets outside the portable ABI
also live in `Repo.mk`: `test-unit`, `test-deep`, `lint` (alias of `repo-check`), `doctor`,
`clean`, `status`, `change-policy`, `agent-check`, `core-validate`,
`reconcile`, `attest-control-plane`, and `check-release-writers`.

## Core-local policy

`.l9/core-repo-policy.json` (`l9.core-repository-policy/v1`) holds what is
Core's and not a consumer's: the comparison ref, clean paths, the reconcile
lock, targeted change gates and companion rules, agent-contract wiring,
evidence reporting, and authority paths. Gate and companion commands are
consumed **argv-only and allowlisted**: `argv[0]` must be `@python` (the
interpreter running the tool) or one of the pinned toolchain `ruff`, `mypy`,
`uv`. Arguments are passed literally and never evaluated by a shell.

## Commands

- `make setup`: install Core's pinned gate toolchain.
- `make validate`: `validate` (contract, facade drift, `Repo.mk` ABI), then
  `core-validate` (agent-contract wiring, authority paths; the checksum
  manifest only when `L9_MANIFEST_CHECK=1`), then the workflow-integrity
  checker.
- `make check`: toolchain preflight, `ruff check`, `ruff format --check`,
  `mypy`.
- `make test`: `repo-test`, the explicit PR unittest subset.
- `make test-unit`: the other pull-request test modules.
- `make test-deep`: the full `unittest discover` over `tests/`.
- `make doctor`: verify the local execution toolchain (`git`, `make`) and the
  contract. GitHub reachability and credential state are publication concerns
  and are neither required nor probed.
- `make clean`: remove the configured disposable outputs.
- `make change-policy`: display changed files, selected targeted gates, and
  companion obligations.
- `make agent-check`: run `core-validate`, the targeted gates, then
  `make validate`, `make check`, and `make test` with captured output; prove
  non-mutation of HEAD, policy, and worktree; emit JSON and Markdown evidence
  under `artifacts/` (untracked).
- `make status`: report branch, sha, worktree state, comparison ref,
  ahead/behind, and remote freshness. No pull-request state: that lives on the
  publication plane.
- `make reconcile`: regenerate `Makefile` from the released facade under the
  single-flight lock. Never touches `Repo.mk`. `python3 -m tools.l9_repo
  --workspace <consumer> reconcile --facade <facade>` also moves the contract
  to that released facade (§make-v2), after proving `Repo.mk` implements it.
- `python3 -m tools.l9_repo --workspace <consumer> stamp --profile
  <python|typescript|python+typescript>`: write every Core-owned consumer file
  for the profile plus the stamp record `.l9/core-stamp.json`
  (`l9.core-stamp/v1`), recording this Core checkout's `HEAD`; refuses a Core
  checkout whose stamp sources differ from `HEAD`. `validate` on a stamped
  consumer then proves every Core-owned file byte-identical to the Core
  checkout it runs from (`AGENTS.md` §24, `docs/ACTIVATION.md`). The Python
  profiles also stamp `.python-version` and a lock-bound
  `.pre-commit-config.yaml` (`AGENTS.md` §25), plus `uv.toml` pinning uv's
  `required-version`; every profile also stamps `.gitleaks.toml`
  (`AGENTS.md` §26).
- **Format exclude (`.l9/format-exclude.json`, l9-ci-core#442).** A
  repository may declare paths that the formatting hooks of its stamped
  `.pre-commit-config.yaml` must not rewrite. Typical cases are byte-exact
  archives and raw logs. The file is repository-owned: `stamp` reads it and
  never writes it.

  ```json
  {"schema": "l9.format-exclude/v1",
   "exclude": ["^docs/.*/archive/", "\\.log$"]}
  ```

  Each entry is a pre-commit `exclude` pattern: a Python regular expression
  matched with `re.search` against a repository-relative path. The stamp
  renders their alternation as one `exclude:` line on the `ruff-check` and
  `ruff-format` hooks only.

  The declaration never reaches any of these, which stay byte-identical with
  or without it:
  - `mypy`;
  - `ruff.toml`, so the central Ruff lint gate still sees every file;
  - `.gitleaks.toml`;
  - every centrally run scanner (gitleaks, Semgrep, CodeQL).

  It is not a scanner allowlist. Without the file, the stamped bytes are
  exactly those of a repository that never declared one.

  A present declaration must meet all of the following, or `stamp`,
  `validate`, inherited resolution and the admission bridge (a `contract`
  failure) refuse it with an error naming the problem, and nothing is written:
  - exactly `schema` and `exclude`;
  - 1 to 32 distinct patterns;
  - each pattern at most 200 characters, with no control characters;
  - each pattern valid on its own and inside the combined alternation;
  - no pattern that matches the empty string, which would exclude every path;
  - no pattern, and no combination of the patterns, that matches every path
    of a fixed set of representative repository paths (`.+`, `^.`), which
    would exclude every path too.

  Changing the declaration after a stamp makes `.pre-commit-config.yaml`
  drift: re-stamp.
- `python3 tools/render_tool_ownership.py [--check]`: render or check
  `.github/actions/install-consumer-ci/tool-ownership.json`
  (`l9.tool-ownership/v1`), the derived per-tool version / config / profile /
  workflow-step view of Core tool ownership (`AGENTS.md` §26).
- `make core-validate`: Core-local structural validation only.
- `make check-release-writers`: run `tools/check_release_writers.py`, which
  proves exactly one authorized executable surface can mutate the exact
  `vX.Y.Z` Core release namespace and one the transitional `v2` installer tag.
- `make attest-control-plane`: run `tools/verify_control_plane.py`, a
  read-only comparison of live GitHub state against `.l9/release-plane.yaml`.
  It issues only `GET` requests, reads a credential from
  `L9_CONTROL_PLANE_TOKEN`, `GH_TOKEN`, or `GITHUB_TOKEN`, and exits non-zero
  unless every check is `PASS`; a state it cannot determine is `UNKNOWN`.

## The V1 compatibility path

`RepositoryWorkflow` in `tools/l9_repo/__main__.py` exists for one caller: the
admission bridge, which delegates a repository still declaring
`schema_version: 1` to it in `migration` mode. The bridge pinned in
`org-ci.yml` imports its own checkout's `RepositoryWorkflow`, so this bounded
executor reaches V1 consumers only once that pin advances to a revision of
this tree. It runs that contract's `commands` matrices for
`setup`, `validate`, `check`, and `test` argv-only under the same executable
allowlist, and nothing more. The superseded V1 structural validation
(JSON schema, capability plan, generated-adapter parity) is retired with the
compiler it depended on. Core itself is a V2 consumer.

## The check gate resolves its toolchain, then proves it

`repo-check` runs ruff and mypy as `$(PYTHON) -m <tool>`, not as bare names.
That is deliberate. A bare name is resolved by `PATH`, and `PATH` is not the
repository's to control: a contributor with a `uv`- or `pipx`-installed ruff
gets that one, silently, because the pin describes what was *installed* and
`PATH` decides what *executes*.

The failure mode is not always loud. A shadowing mypy of the wrong major
reports missing stubs and someone investigates; a shadowing ruff of a nearby
minor passes cleanly while checking a different file set — this repository
measured 83 files under a shadowed `ruff 0.15.8` against 122 under the pinned
`0.16.1`, both reporting success.

**`make setup` does not fix this.** It installs the pinned versions correctly;
they simply land later on `PATH` than the shadow. Provisioning and resolution
are different problems, and only resolution decides what runs. Routing through
the interpreter settles it: the interpreter, not `PATH`, selects the code.

Two residues remain, and `tools/check_toolchain_versions.py` — the first
recipe line of `repo-check`, which the organization's check of Core runs — closes
both. The interpreter itself may have been provisioned from something other
than the pin files, so the check compares `importlib.metadata.version()` for
ruff and mypy against `.github/actions/install-consumer-ci/toolchain-lock.json`.
Metadata alone is not enough, because it proves what is *installed* rather
than what `-m` will *import*: `-m` puts the working directory at the front of
`sys.path`, so a plain `ruff/` package at the repository root would win for
the gate while metadata still reported the pinned version. The check therefore
also resolves each module under the gate's own search path and confirms it
belongs to the pinned distribution.

The same contract applies in CI: the organization's check runs
`make check` on Core too, so the preflight runs first there and then
`python -m ruff` / `python -m mypy`. The lock is the
canonical owner of tool versions; `tests/actions/test_install_consumer_ci.py`
binds every other copy (installer pins, `requirements-repo-runtime.txt`, the
pre-commit `rev`, the Biome schema, inline workflow `pytest` literals) back to
it, and `tests/workflows/test_workflow_toolchain_pins.py` asserts the
`repo-check` leaf keeps resolving through the interpreter.

## SDK trust bootstrap and runtime closure

`provision-sdk` reads `.l9/sdk-compatibility.yaml` with a bounded standard-library
parser. It does not install PyYAML, or any other package, before Core has selected
an allowlisted full SDK revision. Each supported entry records the SHA-256 of the
selected checkout's `requirements.txt` and one or more Core-owned platform lock
names. Provisioning verifies those checkout bytes, but **never installs that
file**. It creates the action-owned runtime and installs only the selected lock
with pip's `--require-hashes --only-binary :all:` controls.

The generated `l9-ci` launcher re-enters the action-owned venv in Python isolated
mode (`-I`). It does not trust the caller's current directory, `PYTHONPATH`, user
site, or Python environment variables. The verified SDK checkout is exposed by a
data-only `.pth` file inside that venv, so a consumer repository containing its
own `l9_ci/` package cannot shadow the selected immutable SDK. The launcher still
inherits `PATH`; that is intentional because Core's separately hash-locked
Semgrep executable must remain the provider selected by `l9-ci semgrep run`.

The current platform contract is CPython 3.12.14 on Linux x86_64. The composite
action selects that interpreter by a full-SHA `actions/setup-python` edge before
the Python adapter runs. The complete closure is
`.github/actions/provision-sdk/locks/cpython-3.12.14-linux-x86_64.txt`.
Regenerate it deliberately with the Core-owned operator tool:

```bash
python3 .github/actions/provision-sdk/lock_runtime.py \
  --revision <allowlisted-full-sdk-sha>
```

The generator fetches the exact SDK requirements bytes, resolves only wheels for
the declared platform, verifies the selected wheel bytes against PyPI metadata,
and reports the requirements digest to copy into the compatibility entry. A
promotion is two-commit activation: first land the lock, digest binding, and
tests; only a successor commit may change workflow pins to select the new
primitive. The first commit must therefore be inert for already pinned callers.

## Organization admission of repository contracts

`run-repository-verification`, pinned by full SHA in `org-ci.yml`, is the only
organization admission point for `.l9/repo-workflow.json`. It loads every
decision from its own Core checkout, never from the consumer:

- **Generation.** A document carrying `schema` is judged as Repository
  Execution V2 only (`tools/l9_repo/contract.py`): exactly `schema`,
  `facade: make-v1`, and `required_phases: [setup, validate, check, test]`.
  It never falls through to the V1 parser. `schema_version: 1` (an integer,
  not a boolean) runs the V1 runtime. Anything else is an invalid contract.
- **V2 admission.** Before any phase runs, the consumer's root `Makefile` must
  equal the Core-owned `tools/l9_repo/facades/make-v1.mk` byte-for-byte, and
  `Repo.mk` must declare `repo-setup`, `repo-validate`, `repo-check`, and
  `repo-test` unconditionally and `.PHONY`, each with an unconditional recipe
  or prerequisite, without redefining a facade verb.
  GNU make treats a `.PHONY` target with no rule as satisfied, so a leaf that
  exists only inside a conditional or `define` block counts as missing, and a
  leaf declared with neither recipe nor prerequisite (or whose only recipe sits
  inside a conditional) is rejected as doing nothing. So is a leaf whose only
  prerequisites are variables that `Repo.mk` does not prove non-empty above
  the rule: undefined, assigned after the rule, emptied, or set by `?=`, `!=`,
  `define`, a function call, or outside `Repo.mk`. Admission still proves
  structure only: a recipe that runs and exits zero without testing anything
  passes this check, which is why actual-work evidence is a separate,
  Core-owned enforcement concern. The
  phases then run as `make <phase>`, argv-only, stopping at the first failure.
- **Enforcement mode is Core policy.** `contract-policy.json`, shipped with the
  pinned action, resolves `migration` (default) or `required` from the
  runner-supplied `github.repository`. No action input, consumer metadata, or
  contract field selects it. `migration` tolerates an absent contract and
  admits V1 and V2; `required` fails an absent contract and refuses V1.
  A repository the policy does not list is still `required` when the live
  `Quantum-L9/.github` `semantics/repository_registry.yaml` (read over Git at
  `refs/heads/main`) names it with `lifecycle: current`; the registry only
  raises the mode, and an unreadable registry fails the run as
  `infrastructure` (`AGENTS.md` §24).
- **Inherited configuration.** A stamp record of schema `l9.core-stamp/v2`
  lists profile paths the repository does not carry. After admission the
  bridge prints the configuration digest Core resolved for them, and before
  the first phase it writes the absent files into the workspace. A local copy
  that differs from Core's bytes is a `contract` failure in every mode
  (`AGENTS.md` §32).
- **Core stamp.** A V2 consumer carrying `.l9/core-stamp.json` has every
  Core-owned file compared byte-for-byte with this Core checkout after
  admission and before any phase: drift or a malformed record is a `contract`
  failure in every mode, and a profile file the record predates is drift
  (re-stamp). A repository without a record is not stamp-checked, so the
  unstamped fleet is unaffected (`AGENTS.md` §25).
- **Typed outputs.** `present`, `status` (`pass`, `not_applicable`, `fail`),
  `contract-mode`, `contract-version` (`absent`, `v1`, `v2`, `invalid`), and
  `failure-kind` (`none`, `contract`, `command`, `infrastructure`). The
  blocking-profile enforcement step in `org-ci.yml` accepts
  `migration:pass`, `migration:not_applicable`, and `required:pass` only; an
  empty or unresolved mode fails closed.

`tools/check_workflow_integrity.py` recursively scans both
`.github/workflows/**/*.{yml,yaml}` and `.github/actions/**/*.{yml,yaml}`. Every
remote `uses:` edge must be a full lowercase 40-character SHA. Composite actions
must be local leaf adapters and may not nest a remote
`Quantum-L9/l9-ci-core/.github/actions/...` edge; `validate-bundle` is the model
and invokes the verified SDK executable directly through its bundled adapter.

## Admission through the organization workflow

`.github/workflows/org-ci.yml` invokes `run-repository-verification` at an
immutable Core SHA; its classification, V2 admission (facade bytes and
`Repo.mk` ABI before any phase), policy-owned enforcement mode, and typed
outputs are described in "Organization admission of repository contracts"
above. Adopting V2 in Core changed nothing in that action, its pin, or its
outputs; Core is verified through its V2 branch, and
`tests/workflows/test_repository_execution_v2_bridge.py` proves Core's own
tree passes that admission.

## Invariants

- The portable ABI is exactly `setup`, `validate`, `check`, `test`; `help` is
  informational. Nothing else is part of `make-v1`.
- The generated facade holds no Git publication logic, no GitHub API logic,
  no Governance target, and no dispatcher variable.
- `Repo.mk` is never generated and never rewritten by Core tooling.
- Exit `0` is success, `1` is a blocking repository finding, and `2` is invalid
  configuration, infrastructure, comparison context, or repository state.
- Targeted gates add evidence and never replace the full configured suite.
- Validation must preserve the initial subject, policy digest, index, tracked
  worktree, and untracked-file set.
- Shell-string command execution and hidden bypasses are prohibited.
- Single-flight locking guards `reconcile`, the one mutating target.
- `MANIFEST.sha256` is no longer tracked (retired 2026-10-20). Every
  concurrent pull request rewrote adjacent lines of the digest ledger, and the
  merge conflicts it caused outweighed what it added on top of SHA-pinned
  actions and the hash-locked toolchain. Verification is opt-in:
  `L9_MANIFEST_CHECK=1` makes `core-validate` and
  `tests/tools/test_manifest_integrity.py` verify a locally generated manifest
  during a salvage or bisect. No CI job and no companion rule requires one.
- The Repository Execution V2 suite is `tests/repo_execution/`, and the
  `repository-execution` change gate runs it whenever `tools/l9_repo/`,
  `tests/repo_execution/`, `.l9/repo-workflow.json`,
  `.l9/core-repo-policy.json`, `Makefile`, or `Repo.mk` changes.

## make-v2: a declared bounded test phase (2026-11-22)

Operator decision, 2026-11-22: the fix for whole-tree suites on pull requests
is upstream. make-v1 has a single test phase, and the required check runs it on
every pull request, so the pull-request expense judge blocked any whole-tree
suite with no way to declare a bounded one. make-v1 is released and stays
byte-for-byte unchanged, so the new phase is a new facade, `make-v2`
(`tools/l9_repo/facades/make-v2.mk`).

| | make-v1 | make-v2 |
|---|---|---|
| `required_phases` | `setup validate check test` | `setup validate check test-fast test` |
| `Repo.mk` leaves | `repo-setup repo-validate repo-check repo-test` | adds `repo-test-fast` |
| Required check on `pull_request`, `pull_request_target`, `merge_group`, `push` | `setup check test` | `setup check test-fast` |
| Required check on any other event | `setup validate check test` | `setup validate check test` |
| What the expense judge reads | `test` | `test-fast` |

`test-fast` is blocking from the start; there is no advisory period. The judge
holds it to a bounded, nonempty, literal selection: `pytest tests/ -m unit` is
`REPO_TEST_FULL`, `pytest tests/unit -m unit` is bounded. A make-v2 facade
without `test-fast`, or a contract the judge cannot read, is `UNKNOWN_SCRIPT`.
`test` remains the whole suite under make-v2 and is not run by the required
check on a judged event.

A make-v1 consumer whose `repo-test` is a whole-tree suite adopts make-v2 in
three steps, in this order, because each step is what the next one proves:

1. add `repo-test-fast` (and the selection it runs) to `Repo.mk`;
2. `python3 -m tools.l9_repo --workspace <repo> reconcile --facade make-v2`,
   which rewrites the contract and `Makefile` together and refuses — writing
   nothing — when `Repo.mk` does not yet implement the target facade;
3. `python3 -m tools.l9_repo --workspace <repo> validate`, then a judged
   `pull_request` run, which now reads `test-fast`.

A stamped repository may use `stamp --profile <profile> --facade make-v2`
instead of step 2 when it is re-stamping anyway; a later re-stamp keeps the
declared facade. `reconcile --facade` refreshes the stamp record's digests for
the two files it rewrote, so the migration is not reported as a consumer edit.
The phase selection lives in `run-repository-verification`, so it takes effect
for consumers at the §16 pin advance.

## Node / TypeScript test commands in the expense judge (2026-11-29)

The judge's question is language-neutral: on a judged event, is the test
command a bounded nonempty selection or the whole suite? A JavaScript or
TypeScript repository is answered from Node evidence only, by its own
classifier in `tools/pr_expense_guard.py` (dispatched on the command word
`vitest`, `node`, `tsx`, `npx`, `npm`, `pnpm`, `yarn`). No pytest/unittest
selection, marker, coverage switch or `tests/` root heuristic decides a Node
command.

| Evidence | How it is read |
|---|---|
| vitest | the suite is the files vitest's config `include`/`exclude` select (literal string arrays only; else vitest's defaults); positional filters keep files whose path contains them; `--dir` scans one directory; `-t` narrows test names, not files |
| `node --test` / `tsx --test` | Node's default discovery (`*.test.*`, `*-test.*`, `*_test.*`, `test-*.*`, `test.*`, scripts under `test/`); arguments are literal files, directories or `*`/`**`/`?` globs matched in the revision |
| `npm test`, `npm run <name>`, `pnpm <name>`, `yarn <name>` | the literal `package.json` script, judged as shell |
| `npx`, `npm exec`, `pnpm exec` | the binary they run |
| `node <script>`, `tsx <script>` | the script decides its selection when it runs; the judge does not evaluate JavaScript |

| Selection | Verdict |
|---|---|
| every file of the discovered suite | `REPO_TEST_FULL` through make, `FULL_NODE_SUITE` elsewhere |
| a strict nonempty subset | bounded |
| no test file | `ZERO_TESTS` |
| a `$` selection, `--changed`, `--project`, `related`, an unknown option, a config the judge cannot read, a missing or recursive package script, `node <script>` in the required make test phase | `UNKNOWN_SCRIPT` |
| `node <script>` or `node -e` anywhere else, `npm ci` / `install` | not a test command |

SEO-Bot `main@2cb3838` (`$(BIN)/vitest run`, and `vitest run` plus the Gate 5
`--config vitest.live.config.ts` run in its `ci.yml`) is judged the whole
suite. Website-Bot `main@0f580c2`
(`node scripts/run-site-factory-tests.mjs --scope=local`) is `UNKNOWN_SCRIPT`.
Both verdicts are the policy. The consumer remedy is the make-v2
`repo-test-fast` above, with a selection written as runner arguments the
judge can read.

## Scripts of another repository's checkout in the expense judge (2026-12-29)

A pull-request workflow may check a second repository out beside, or instead
of, this one and run that repository's script. The file is not in the revision
the judge reads, so the judge used to call it a missing script and refuse
every pull request of a repository that has such a workflow. The script is not
unknown: the job names whose it is.

| The path a workflow step runs | Verdict |
|---|---|
| under an `actions/checkout` of another repository, made earlier in the same job | `EXTERNAL_CHECKOUT`, naming that repository. Not read, not a failure, and not a test selection: a repository with nothing else is still `ZERO_TESTS` |
| under an `actions/checkout` of this repository at the revision under judgement | the revision's own file, judged as if it were run from its own path |
| anything else missing | `UNKNOWN_SCRIPT`, as before |

It is the standing a reusable workflow of another repository already has
(`_other_repository_workflow`): that tree's tests are judged there, never as
this repository's pull-request expense.

**What counts as proof** (`_Checkouts` in `tools/pr_expense_guard.py`):

- The checkout comes before the step, in the same job, with no `if:` other than
  `always()`, `success()` or `true`.
- `repository:` is a literal `owner/name` other than `GITHUB_REPOSITORY`. Without
  `GITHUB_REPOSITORY` no name is known to be another repository.
- `path:` is literal and holds the script. No `path:` is the workspace root. The
  innermost checkout decides, so this repository checked out inside another one
  keeps its own files.
- No checkout that may hold this repository sits at a path the judge cannot read.
- The step's `working-directory` is literal, and its script neither changes
  directory (`cd`, `pushd`, `-C`, `--chdir`, `--directory`) nor has sourced another.
- The path does not contain `..` and does not start with `/`, `~` or a variable.

**Limits.** The judge does not read the other repository's script, so work it
does on this repository's files is not measured here. It does not track a step
that copies this repository's files into the other checkout. A file of this
revision at the same path is judged even when the other checkout is the one at
the root. `pytest` and `make` commands, pre-commit hooks and the required make
phase see no checkouts and keep their verdict.

The judge reads every workflow with a pull-request trigger, whatever the change
touches: `paths:` filters are not evaluated, so the verdict does not depend on
the diff.

## The optional repo-test-services leaf (2026-11-30, dormant)

A repository may declare a `Repo.mk` target `repo-test-services`: the bounded
service-backed test selection for pull requests (Quantum-L9/l9-ci-core#377).
It is not a facade phase and not a required leaf of `make-v1` or `make-v2`, so
declaring it, or not, leaves admission unchanged byte-for-byte; organization
verification never runs it. Nothing runs it until the service tier is
activated (`docs/ACTIVATION.md`). Then the `Services (central Core)` job runs
`make repo-test-services` directly, through the included `Repo.mk`, after
`.github/actions/resolve-service-tier` (`--check-leaf`) proves it with the same
`implemented_leaves` admission uses: declared, `.PHONY`, and an unconditional
recipe or prerequisite, or the job fails as a contract failure.

The services and env the leaf runs against are never declared beside it. They
are the admitted deep entry point's (`.github/nightly/deep-entrypoints.json`),
read at the pull request's base revision; see AGENTS.md §54.

## Budgeted full suite (2026-12-01)

Operator decision D1 (campaign `ci-core-analyze-01`): a repository whose whole
suite is cheap passes the pull-request expense judge by declaring a measured
budget, not by splitting its suite. Amends "make-v2: a declared bounded test
phase" above. make-v2 stays valid and unchanged; the budget is a second way to
satisfy the judge, open to make-v1 and make-v2 alike. Decision record:
`docs/campaigns/ci-core-analyze-01/DECISIONS.md` (D1, D2).

**Declaration.** `.l9/repo-workflow.json` may carry one optional key after the
three required ones:

```json
{
  "schema": "l9.repo-execution/v2",
  "facade": "make-v1",
  "required_phases": ["setup", "validate", "check", "test"],
  "pr_test_budget_seconds": 60
}
```

The value is an integer (not a bool, float or string) from 1 to
`PR_TEST_BUDGET_CEILING_SECONDS` = 120, defined once in
`tools/l9_repo/contract.py`. Any other value fails contract validation naming
it. Every other unknown key still fails; the three required keys are unchanged.
The contract is Core-owned bytes, so the budget is part of them: `stamp`,
`reconcile --facade` and the stamp check render the contract with the declared
budget (last key, canonical form), and a budget changed after a stamp is
reported as stamp drift until the repository re-stamps. A writer never erases
a declaration: `stamp` and `reconcile --facade` refuse an invalid declared
budget, naming it, and write nothing. Only an `l9.repo-execution/v2` contract
declares a budget; the key in a V1 or any other document is ignored by the
judge, because nothing would enforce it.

**Judge status.** Under a valid budget the findings the required make phase
produces (`test`; `test-fast` under make-v2) are replaced by one passing
`BUDGETED_FULL` naming the phase and the budget, with
`selected_suite=budgeted:<phase>:<seconds>s`. Nothing else changes:

| Finding | With a budget |
|---|---|
| a workflow step runs a full suite or an unresolved script | keeps its verdict and wins |
| a pre-commit hook runs a full suite | keeps its verdict (`PRE_COMMIT_PYTEST`) |
| the phase runs code the judge cannot place in the revision (a relative path or symlink that leaves it, a node script or vitest config not found in it, a makefile included from outside it) | keeps its verdict (`UNKNOWN_SCRIPT`) |
| the phase's recipes, or the shell scripts they run, run or load code from outside the revision provably (a literal `..` past it, an absolute path, or a path rooted at `~`/`$HOME`, used by `cd`, `make -C`/`-f`, `source`/`.` or execution; `git clone`; a download piped or substituted into an interpreter). A path rooted at any other variable is undecidable and is accepted as phase content | keeps its verdict (`UNKNOWN_SCRIPT … escapes the revision`) |
| the Makefile or the contract cannot be read | `UNKNOWN_SCRIPT` |
| make-v2 does not define `test-fast` | `UNKNOWN_SCRIPT` |
| the budget is not an integer from 1 to 120 | `UNKNOWN_SCRIPT` naming the value |
| no field | the judge's output is byte-identical to before |

A budget bounds time, never provenance. Every failing status ranks ahead of `BUDGETED_FULL`. A budget is not a bounded
selection: it does not excuse a skipped required job or a zero-test selection
elsewhere. The passing statuses are exactly `BOUNDED_FAST`, `NOT_APPLICABLE`
and `BUDGETED_FULL`.

**Enforcement.** `run-repository-verification` runs the budgeted phase (`test`
under make-v1 and `test-fast` under make-v2, on a judged event; since 2026-12-27 the
whole suite a nightly or a dispatch runs is never budget-bound under either facade) with the budget as its
timeout, in its own process group. Past the budget the whole group is stopped
and the run fails as a `command` failure with exit 124 naming the phase, the
budget and the measured seconds (L9-SIGNAL-001); the same sentence is the last
line of the output tail the workflow's enforcement step prints. The measured
duration is printed and added to the step summary whether the phase passed or
failed. Without a budget every phase runs exactly as before.

The timer covers exactly one subprocess: the required test phase's
`make <phase>` invocation (`make test` under make-v1, `make test-fast` on a
judged event under make-v2), including any make prerequisites that invocation
re-runs. The `setup`, `validate` and `check` phases are separate invocations
and run exactly as before, without a timeout, whether or not a budget is
declared; in particular `repo-setup`'s dependency installation is never on the
budget.

**Activation.** The judge is reached at Core `main` on a consumer's next run,
so `BUDGETED_FULL` is live at merge. The contract validator and the
enforcement are reached at the `CORE_ACTIONS_PIN` revision, so they activate at
the §16 pin advance. Until then the pinned validator rejects the key as
unsupported, so no consumer can hold a budget the workflow does not enforce.

## Receipt-reuse test modules in repo-test (2026-12-17)

`repo-test` lists `tests/actions/test_repository_verification_reuse_delta.py`
right after `tests/workflows/test_org_ci_receipt_reuse.py`. It covers the R2
delta selection in `.github/actions/run-repository-verification/run.py`
(`docs/receipt-reuse.md`). The same position in
`tests/repo_execution/test_core_self_hosting.py` keeps the phase parity check.

## TEST-NIGHTLY (2026-12-21) — narrows §"make-v2" and §"Budgeted full suite"

When Core's `.l9/pr-test-scope.json` says `"test_phase": "nightly"` (it does,
for every repository), a judged event (`pull_request`, `pull_request_target`,
`merge_group`, `push`) runs `setup check` under either facade. No
`test` or `test-fast` phase runs there, so no budget binds one. `test-fast`
stays a required make-v2 leaf and is still the selection the expense judge
holds bounded wherever the rule is off. The nightly full suite runs `test`.
Record: `docs/test-phase-nightly.md`.

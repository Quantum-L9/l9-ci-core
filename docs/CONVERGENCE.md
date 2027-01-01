# Binding convergence (`.l9/bindings.yaml`)

A consumer declares each dependency on a released producer as a **binding** in
`.l9/bindings.yaml` (`l9.bindings/v1`, schema
[`.l9/bindings.schema.json`](../.l9/bindings.schema.json)). Core's engine
([`tools/l9_bindings`](../tools/l9_bindings)) reads that file, resolves the
release each binding must pin, and reports drift (`plan`) or opens the pull
request drift requires (`converge`). The workflow
[`binding-converge.yml`](../.github/workflows/binding-converge.yml) supplies the
trigger and the credential; it holds no logic of its own.

`discover --org` lists the repositories a scheduled run converges. Any
organization page that is not a repository list (a 404, or a body of another
shape) fails the run (exit 2) instead of ending the walk early: a consumer the
listing misses is never evaluated, and an empty list would run no converge job
at all, which reads exactly like "everything converged".

## Classes

| Class | What moves | Gate |
|---|---|---|
| `library` | the lock, via the declared `refresh` (must name `{package}`), after the engine moves the consumer's own `pyproject.toml` pin on the package to the release (a direct-reference or `[tool.uv.sources]` commit to the release commit, a non-channel tag to the release tag, an exact `==` to the version; ranges, channel tags and branches are left to the refresh); the engine reads the lock back and blocks unless it pins the target | the consumer's required checks; auto-merged by default through the [MC-A545 gate](#auto-merge-mc-a545) |
| `contract` | the named `fields` of a JSON document (`file`), plus optionally a coupled `lock`/`package`/`refresh` triple moved first in the same commit | the `proof` workflow; auto-merged through the [MC-A545 gate](#auto-merge-mc-a545) only when the binding declares `auto_merge: true` |
| `deployed` | nothing in the consumer: the engine dispatches `l9.release.requested.v2` to l9-deploy (`converge --dispatch`) | l9-deploy |
| `core-ref` | every `Quantum-L9/l9-ci-core` `uses:` pin in one consumer workflow (`file`), to the revision Core main qualified ([Core pins](#core-pins-core-ref)) | the consumer's required checks; auto-merged by default through the [MC-A545 gate](#auto-merge-mc-a545), all of the consumer's core-ref pins together |
| `workflow-env` | every declared workflow `env:` key (`env`), to the release commit or tag (`form`), all in one pull request ([Workflow env pins](#workflow-env-pins-workflow-env)) | the consumer's required checks; auto-merged by default through the [MC-A545 gate](#auto-merge-mc-a545) |
| `workflow-ref` | one non-Core reusable-workflow `uses:` pin in one job (`file`, `call`) and the same-revision input it passes, if any, to the producer branch head observed at converge time, or to the commit that last changed the called file ([Non-Core workflow pins](#non-core-workflow-pins-workflow-ref)) | the consumer's required checks; auto-merges through the [MC-A545 gate](#auto-merge-mc-a545) only when the binding declares `auto_merge: true` |
| `vendored` | source files the consumer commits as a copy of the producer's, all paths in one pull request ([Copied source](#copied-source-vendored)); declared by Core's policy only | the consumer's checks; auto-merged by default through the [MC-A545 gate](#auto-merge-mc-a545) |

A drifted `library`, `contract` or `core-ref` binding becomes one branch
`l9/binding/<id>/<version>` and one pull request. The exception is a consumer
with several drifted `core-ref` bindings moving to the same qualified revision:
they move together, in one commit on `l9/binding/core-ref/<revision>` and one
pull request, because a consumer may require its Core pins equal across
workflows (Constellation.Gate's release-scan proof must pin what
`l9-release.yml` pins, so proposing them apart failed both pull requests).

### Auto-merge (MC-A545)

Founder ruling 2026-12-16, verbatim: "Repo specific: false / Org wide: true /
Reduce friction: true / Close autonomous dependency updating loop: true". Every
binding bump the engine opens merges on its own once its required CI is green:
producer moves, consumer pull request, green CI, merged. No per-repository
allowlist, no audit and no human step. Mechanical safeguards replace review:

- **Default on, opt-out per binding.** `auto_merge` defaults to true for every
  class that opens a pull request (`library`, `core-ref`, `workflow-env`). A
  binding keeps its proposal for review with an explicit `auto_merge: false`.
  A `contract` binding auto-merges only with an explicit `auto_merge: true`,
  and always needs its proof green: its pin may carry prose a field rewrite
  cannot regenerate, so its consumer decides (`AGENTS.md` §91).
- **Live head, current base.** The engine merges only its own open proposal,
  on a later run, when the base branch's rules require at least one status
  check, the pull request is current with its base, and GitHub reports it
  `mergeable_state: clean` on the head it reads at that moment. Clean is
  GitHub's own verdict that the head passes every status and the base's rules
  (a failing or pending required check reads `blocked`); the engine relies on
  it because its App holds no `checks` permission and cannot read check runs
  (MC-A557, run 49890715009). Any other state, or any read that fails (a 403
  included), refuses the merge and logs why.
- **A base that requires no check (CC-11).** The founder retired the
  organization's required check (decision FO-11), so a base may name none.
  (2026-12-22: the founder reversed FO-11 that day; the check is to be required
  again, but no ruleset requires it until the operator applies the record,
  `AGENTS.md` §87.)
  "No required check" is never proof: the engine then reads every GitHub
  Actions run on exactly the proposal's head (`actions:read`, which its token
  already holds), the newest per workflow file, and merges only when at least
  one succeeded, none is still running, every other one succeeded or was
  skipped by its own condition, and GitHub still reports the pull request
  `clean` (`_runs_refusal`). No run, a pending, failing or cancelled run, or
  only skipped runs refuse. A binding that `requires_proof` still needs its
  proof workflow green. The merge is
  `PUT /pulls/{n}/merge` with that head's `sha`, so a head that moved is
  refused. A proposal that is behind is brought current
  (`PUT /pulls/{n}/update-branch`, a merge, never a rebase) and merges on a
  later run. The engine never enables GitHub auto-merge and never merges with
  `--admin` (`converge._merge_ready`, `_settle`).
- **Proof.** A binding with `requires_proof` merges only when its proof
  workflow ran green on that head (read from the Actions runs API; a read the
  App is refused leaves it unmerged).
- **Core pins together.** A consumer with more than one core-ref binding
  moves them all to the same revision in one pull request. The run refuses
  (blocks) a move that would leave them split or unequal: a sibling that is
  blocked or opens no proposal, targets that differ, or a pin that is not the
  target on the proposal's tree. The pull request carries the consistency
  proof (every Core pin and paired `core-ref:` literal at that revision).
- **Held repository.** Quantum-L9/.github is never merged by the engine,
  whatever a binding says: its merges are reserved to the Founder, so a proposal
  there stops at green and waits.
- **Pull requests only.** Quantum-L9/Cursor-Governance was held too until the
  founder's decision of 2026-12-24. The engine now merges its own proposal there
  by the rules above. It never delivers there directly, whatever `delivery`
  says: a direct commit runs no CI, and the decision was for updates whose tests
  passed (`model.PULL_REQUEST_REPOSITORIES`).

A merged proposal is reported as `merged`. One that is not merged is `proposed`,
with what it waits on, or `unproven`.

**`unproven` (2026-12-29).** The base requires no check and no workflow ever ran
on the proposal's head, so nothing will prove it. Runs take a moment to appear, so
such a head is waited on until it is 600 s old (`converge.NO_RUN_HEAD_AGE`). Until
2027-01-01 it was 2,700 s, the longest settle wait, and one such proposal held the
whole converge run for 45 minutes. GitHub lists a run as soon as it is queued, so the
600 s cover a late event, not a slow workflow. The age counts from the later of the pull request's opening and the head's
commit, so a reused branch and an updated one start afresh. After that every run
says at once, in its summary and in the convergence report:
`unproven: no workflow runs on this head and the default branch requires no check`.
It is not merged, whatever the age, and it does not fail the run. Should a workflow
run appear later, the next converge run judges the proposal by it. The remedy is the consumer's:
require a check on `main`, or run a workflow on the proposal. An age that cannot be
read, or a mergeability GitHub has not worked out yet, keeps the wait. A proposal
that conflicts is reported as the conflict, because GitHub starts no pull request
workflow on one.

A proposal whose own diff touches one of the consumer's append-only root files
carries the consumer's protected-root stamp at the top of its body (MC-A552,
`tools/l9_bindings/root_files.py`). The paths and the stamp come from the
consumer's `ops/config/root-file-protection.json` (`protected_files` entries
with `rule: additive_only`, and `pr_template.stamp`, e.g.
`<!-- L9_PROTECTED_ROOT_PR -->`). Cursor-Governance's memory pin refresh
appends pin records to `AGENTS.md` and `CANONICAL_LAW.md`, and without the
stamp its required "Root-file append-only gate" fails every such proposal. A
consumer with no such file, or a proposal touching no such path, gets no
stamp; the consumer's gate still judges the body.

A later run against the same drift finds that branch on `origin` first. When
its pull request is still open (held for review, or waiting on a gate), the
binding is `proposed` with "already proposes" and nothing is written: no
commit, no push, no pull-request call; an auto-merging proposal is offered to
the gate above, which merges it or says what it waits on. When the branch exists with no open
pull request, the engine reads its commits (`converge._engine_owned`). A
branch holding nothing `main` lacks is fast-forwarded by the new proposal (a
plain push). A branch holding exactly one commit that the engine made (author
and committer `core <core@invalid>`, subject `chore(binding): `) is the
engine's own, also after GitHub's "Update branch" merged `main` into it: when
that commit sits on the run's base with the same tree, the pull request is
opened from it as pushed, writing nothing; otherwise it is replaced with
`--force-with-lease` on the tip just read, so a branch that moved meanwhile
refuses. Any other branch (a foreign or second commit, a merge that was resolved
by hand or changes something of its own, or one that cannot be read) is
`blocked` and named: the engine never overwrites work it did not make. The
workflow checks the consumer out at depth 1, so the engine first completes the
history it compares with.

Before either check, the engine re-reads live `main`. When `origin`'s main has
moved since the run checked out, the binding is evaluated again on live main
(a detached scratch worktree, removed afterwards); if main already pins the
target there, the binding is `converged` with "nothing proposed" and nothing is
written. This closes the race where a proposal merges while a run is planning
(template #131 merged, then the same run opened #132 for the same pin). A main
that has not moved is not evaluated twice; one that cannot be read changes
nothing, since the push needs the same remote and fails closed.

An open proposal that nobody should or can merge any more is closed, with a
comment that says why (`converge._close_outdated`):

- its binding has another target by now, and that target is on `main` or has its
  own proposal. One that was opened after the run began stays: another run made
  it, possibly from a newer reading;
- it conflicts with `main`. If `main` still lacks the pin, the next run proposes
  it afresh on the same branch and replaces the old commit there;
- `main` already carries its target, for example from another pull request
  (2026-12-29). This run's own verdict says so (`converged` or `delivered` at the
  proposal's version), for a grouped core-ref proposal for every member, read from
  the files it changes. The comment names the `main` commit the run read. One that
  was opened after the run began stays until the next run.

Left open, it would conflict with the branches made from `main`, and
Cursor-Governance's publish check refuses each of those that changes the same file
(#2286 there, after the newer proposal #2295 was merged). A proposal is closed only
when its branch is the engine's own by the rule above. To keep one, push a commit
of your own to its branch, then reopen it.

Each proposal branches from the commit the run checked out, in a tree holding
only that commit: one binding's commit or a failed refresh's leftovers never
reach another binding's pull request. A workspace that already had
uncommitted changes when the first write began blocks every write and is left
untouched.

## Private producers

A binding reads its producer's release with the token of its consumer, which
reaches public repositories and no other private one. For a private producer, Core
names the pair in `.l9/binding-defaults.yaml` `private_producers`. The workflow
then adds that producer to the read-only producer token (`contents: read`), and
the engine reads it with that token alone. A pair Core does not name gets no
token, whatever the consumer declares. The token is removed from the environment
before any consumer's `refresh` command runs.

## Release evidence: `evidence`

A contract pin often carries a `release_evidence` block beside the version,
revision and digest the `fields` move: the artifact's file name, the sdist and
its digest, the annotated tag object, the publish run, the build recipe at the
release commit. Left to a person, those values go stale on every bump while
the fields beside them move, and the consumer's proof then fails on the half
the engine did not write (Cursor-Governance #2174:
`release_evidence.artifact` still named the 3.4.8 wheel on a 3.4.10 pin). A
contract binding declares each such value under `evidence`, keyed by its
dotted path in `file`, with the release fact it is read from
(`tools/l9_bindings/evidence.py`):

| `source` | Value | Read from |
|---|---|---|
| `file.name` | the one published file `match` selects (default: the binding's `artifact`) | `SHA256SUMS` or `l9-release.json` `files`; the file must also be a release asset, and its GitHub digest, when GitHub reports one, must equal the listed one |
| `file.digest` | that file's sha256 | the same |
| `tag.object` | the annotated tag object the release tag names | `git ls-remote`; a lightweight tag has none and blocks |
| `run.id` | the one successful run of `workflow` at the release commit (runs on the release tag preferred), written as a JSON integer | the producer's Actions history; zero runs, or more than one, blocks |
| `template` | a string framing release tokens (`{tag}`, `{commit}`, `{object}`, `{version}`, `{channel}`); a template with no token is refused, because a constant moves with no release | the release identity |

```yaml
    evidence:
      release_evidence.artifact: {source: file.name}
      release_evidence.sdist: {source: file.name, match: "*.tar.gz"}
      release_evidence.sdist_sha256: {source: file.digest, match: "*.tar.gz"}
      release_evidence.memory_tag_object_sha: {source: tag.object}
      release_evidence.publish_run: {source: run.id, workflow: .github/workflows/publish.yml}
```

Every value is derived from the target release before the binding is judged,
and all of them or none: one value the release cannot establish blocks the
binding with its path and reason, so no proposal carries evidence for two
releases. Each destination must already exist in the document (nothing is
invented), a path has one source (a path a field writes is refused), and only
a `contract` binding takes the key. A pin whose fields name the release but
whose evidence does not is `drifted`, so the next run writes the evidence. A
binding without `evidence` behaves exactly as before and makes no extra call.
Prose that no release fact derives (a `description`, a `ref_note`) stays the
consumer's human statement.

## Target version: `version_source`

By default a binding's target is the **newest release in its channel** (the
highest `vMAJOR.MINOR.PATCH` tag whose major is the channel).

`version_source` replaces that with the version the producer reports as
**deployed**:

```yaml
schema: l9.bindings/v1
consumer: Quantum-L9/Cursor-Governance
bindings:
  - id: memory
    producer: Quantum-L9/l9-graphiti-memory
    channel: v3
    class: contract
    file: ops/config/memory-binding.json
    artifact: "*.whl"
    fields:
      version: [expected_package_version, release_evidence.package_version]
      revision: source.ref
      digest: release_evidence.artifact_sha256
    lock: uv.lock
    package: l9-graphite-memory
    refresh: uv lock --upgrade-package {package}=={version}
    proof: .github/workflows/memory-cross-repo.yml
    version_source:
      kind: deployed-readiness
      url: https://memory.quantumaipartners.com/readyz
      field: package_version
      environment: c1        # optional
```

With Memory's readiness reporting `{"package_version": "3.4.7", ...}` while
`v3.4.8` is already published, this binding targets **3.4.7**: the release that
is running, not the newest one.

| Key | Meaning |
|---|---|
| `kind` | `deployed-readiness` (the only kind). Deliberately not `deployed`: that is a binding *class* that requests a deployment; a version source *follows* one. |
| `url` | HTTPS readiness endpoint answering JSON without authentication. No credentials in the URL; no token is ever sent to it. |
| `field` | Dotted path of the `MAJOR.MINOR.PATCH` version string in that JSON. |
| `environment` | Optional. The deployment the endpoint reports; an `l9.deployed.v1` event for another environment does not select the binding. |

Resolution, in `tools/l9_bindings/converge.py` `_target`:

1. Read the endpoint (`tools/l9_bindings/readiness.py`): HTTPS only, a redirect
   off HTTPS is refused, 10 s timeout, 1 MiB body cap.
2. Resolve the version to exactly the producer's tag `v<version>` in the
   channel and its peeled commit (`remote.release_at`).
3. Run the unchanged path: drift check against the fields and lock, refresh,
   coupled lock read-back, field rewrite, pull request.

It **fails closed**. An unreachable endpoint, a missing or non-version field,
or a version the channel holds no release for is a `blocked` verdict with the
reason, and no pull request. It never falls back to the channel head.

`version_source` is allowed on `library` and `contract` bindings and refused on
`deployed` ones. `core-qualified` belongs to `core-ref` (next section) and to a
`workflow-env` binding on Core itself.

## Core pins: `core-ref`

A few consumer release workflows call Core directly by full SHA: a reusable
workflow and an action. Constellation.Gate's `.github/workflows/l9-release.yml`
is the worked case:

```yaml
schema: l9.bindings/v1
consumer: Quantum-L9/Constellation.Gate
bindings:
  - id: core
    producer: Quantum-L9/l9-ci-core
    channel: v2
    class: core-ref
    file: .github/workflows/l9-release.yml
    version_source:
      kind: core-qualified
```

- **Only listed consumers and surfaces.** Core's
  [`.l9/release-plane.yaml`](../.l9/release-plane.yaml)
  `core_release.optional_integration_channel` names each consumer, the one
  workflow that may carry Core pins, and the Core surfaces it may reference
  (`permitted_surfaces`). The channel must be that channel's `tag` (`v2`). A
  consumer that is not listed, another file, or a pin to any other Core surface
  is `blocked`, and Core is not read. The list comes from the engine's own
  checkout, so a run obeys the list reviewed into the Core revision it runs.
  `consumer_release_engine.engine_callers` lists the engines' own callers the
  same way. These are the factory workflows (l9-repo-template
  `binding-schedule.yml` and `release-schedule.yml`) that pin Core's binding
  and release engines, each a (repository, workflow) pair with its one
  permitted engine surface (CICV-Q3, MC-A268). MC-A487 adds the factory's
  settings-engine caller (`settings-apply.yml`, `settings-runner.yml` only)
  and the two engines' release workflows (Cognitive.Engine.Graphs and
  Enrichment.Inference.Engine `l9-release.yml`, `analyze-semgrep.yml` and
  `container-release` only).
- **The standard release workflow needs no entry** (founder order 2026-12-24).
  `standard_release_workflow` in the same channel admits one shape for every
  organization repository: `.github/workflows/l9-release.yml` whose every Core
  pin is a full SHA of `analyze-semgrep.yml` or `container-release`. Discovery,
  the derived binding, the narrowing and the census read the one rule
  (`tools/l9_bindings/standard_release.py`), so a pin is never reported as
  managed without a binding that moves it. Another file, or that file with any
  other Core pin or a floating one, is still `unexplained` and turns the report
  red. An `exceptions` entry in `.l9/binding-defaults.yaml` wins over the rule,
  and so does a listed entry for the same file. Archived repositories get no leg.
  `self_nightly_workflow` beside it is the same rule for one more file: in any
  organization repository `.github/workflows/l9-nightly.yml` may pin exactly Core's
  `self-nightly.yml` (AGENTS.md §113). Neither rule names a repository.
- **Core selects the revision.** `core-qualified` is the one full SHA that
  every Core pin in Core main's `.github/workflows/org-ci.yml` names. That is
  the revision Core main already runs the fleet on, and it is proven an
  ancestor of main. Core is public and is read anonymously: a treeless bare
  clone of `main`, the workflow read at that exact commit, and
  `git merge-base --is-ancestor`. Pins that disagree, a floating pin, no pin,
  or an unreachable Core block the binding. The engine never falls back to a
  channel head or to `main` itself. Consumers still select nothing
  (`production.consumer.core_revision_selection_allowed: false`).
- **Never a downgrade.** Every pin a workflow carries must be the qualified
  revision or an ancestor of it (`git merge-base --is-ancestor current
  target`); a pin that sits ahead of it, or is unknown, blocks ("would go
  backward"). An engine caller also needs the engine-caller capability: the
  qualified revision's own `.l9/release-plane.yaml` must list that (repository,
  workflow) in `consumer_release_engine.engine_callers`. The marker is read at
  the candidate revision on every run, never hard-coded, so a qualified
  revision that predates the enrollment (2a461f9a predates #625) blocks
  ("engine-caller capability missing") until Core qualifies one that carries it
  (MC-A321).
- **One SHA per file, one file per proposal.** Every Core pin in the workflow
  moves to that SHA (`tools/advance_core_action_pins.py` `rewrite`, which
  matches Core actions and Core reusable workflows). Every other byte stays as
  it was, line endings included. A rewrite that changes any other path blocks.
  A `core-ref:` input moves with the `uses:` pin of its job, because the engine
  it calls refuses a checkout that differs from it. That happens only when it
  is the same full SHA as that pin. A `core-ref:` with no Core pin above it, a
  different SHA, a short SHA or an expression blocks, and nothing is written.
- **Auto-merged through the gate.** By default (MC-A545) the proposal merges
  once the [auto-merge gate](#auto-merge-mc-a545) holds, with every core-ref
  pin of the consumer equal; `auto_merge: false` keeps it for review.

The trigger is unchanged: the template's `binding-schedule.yml` (daily cron,
and `repository_dispatch` `l9.deployed.v1`) runs the engine. A `core-ref`
binding has no readiness source, so a deploy event never selects it. It moves
on the schedule. A replay finds the open proposal and writes nothing.

## Core's own pins: `core-self`

Core's workflows pin Core's own actions and reusable workflows by full SHA,
and `org-ci.yml`'s pin is the qualified revision every core-ref binding
follows. The `core-self` binding (Core only, AGENTS.md section 84) moves them:

- **Target.** `core-candidate`: the Core `main` commit checked out. It drifts
  only when a runtime path differs from the pinned revision with self-pin SHAs
  masked (`core_ref.self_candidate`; `docs/**`, `tests/**`, `*.md` and
  workflows no Core pin references do not count), or when a self-pinned
  workflow disagrees with `org-ci.yml`. A backward, unknown or incoherent pin
  blocks.
- **Change.** Every hand-written self-pin moves in one commit; `nightly-sink.yml`
  and `promotion-canary.yml` are re-rendered by `tools/nightly_sink.py render`
  and `tools/promotion_canary.py render`; the tree may change nothing else;
  `render --check` must pass.
- **Qualification.** Always a pull request, never `direct`. Its proof is the
  promotion canary, so the auto-merge gate merges only once the canary is green
  on the live head, with every required check green and the branch current.
- **Supersede.** A newer candidate closes the engine's older open core-self
  proposal.
- **Order.** `binding-converge.yml` converges Core first (`converge-core`); the
  consumer matrix runs after it, so consumers follow a revision qualified in
  the same run.

## Census, report and the `v2` tag (AGENTS.md section 86)

- **Census** (`census --org Quantum-L9`, `tools/l9_bindings/census.py`):
  - **Scope:** every `uses:` reference to a Quantum-L9 producer in every
    organization workflow, read at the default branch.
  - **Classes:** `managed`, `excepted` (`.l9/binding-defaults.yaml`
    `exceptions`, with kind, reason and date), `obsolete` (archived repository
    or placeholder), `broken`, `unexplained` or `untracked`.
  - **`broken`:** a Core surface the qualified revision lacks, so no forward
    move exists and the consumer must change it.
  - **`untracked`:** a non-Core edge no `workflow_refs` entry admits. It is
    reported, not gated.
  - **When it runs:** in the `plan` job of every run.
- **Report** (`report`, `tools/l9_bindings/report.py`): the census plus every
  leg's verdicts (`converge --report`), merged into one
  `l9.binding-convergence/v1` artifact.
  - **Contents:** per-binding state, target and drift age; outcome counts;
    coverage; repositories the census could not read; manual Core pin advances
    since 2026-12-22.
  - **Gate:** the report job fails only on an unexplained Core reference. It
    runs after convergence and never blocks a move.
  - **Topology's change impact (advisory, 2026-12-25):** `tools/l9_bindings/impact.py`
    reads the newest `l9.change-impact/v1` document of each published Topology unit and
    compares it with the engine's verdict on every commit pin.

    | `judged` | Meaning |
    |---|---|
    | `agrees`, `differs` | both describe the same producer commit. A pin this run moved agrees with a document from before its merge or after it |
    | `other_revision` | the document is about another producer commit or pin |
    | `undetermined` | Topology or the engine cannot tell |
    | `not_observed` | no document covers the pin. This is never "unaffected" |

    Nothing reads the result: no pin, gate or exit code. Relying on it, for a pin or for
    skipping a check, is a separate decision to take on these counts.
- **`v2`:** once Core's `core-self` binding is converged or merged, Core's leg
  moves `refs/tags/v2` to the qualified revision (Git refs API, `force: false`).
  - **Forward only:** the current tag must be an ancestor of the qualified
    revision.
  - **Breakage guard:** never while the census could not read a repository, or
    while an `@v2` reference in it would lose its surface. A reference in an
    archived repository does not count: nothing runs there.
  - **No census:** the tag does not move.
- **Engine callers are pull-only.** A direct commit carries `[skip ci]`, which
  would suppress the scheduler's own rerun on its new engine pin.

## Workflow env pins: `workflow-env`

Some workflows check a producer out at a pin held in an `env:` value: Core's
`nightly-sink.yml` and `nightly-full-suite.yml` (`L9_ASSURANCE_RELEASE`,
`L9_HARNESS_PIN`, moved by hand in #635), l9-state's `state-conformance.yml`
(`L9_SCE_RELEASE`). A `workflow-env` binding names them
(`tools/l9_bindings/workflow_env.py`):

```yaml
- id: assurance
  producer: Quantum-L9/l9-assurance
  channel: v2
  class: workflow-env
  form: commit            # or tag
  env:
    - {file: .github/workflows/nightly-sink.yml, key: L9_ASSURANCE_RELEASE, job: shadow}
    - {file: .github/workflows/nightly-full-suite.yml, key: L9_ASSURANCE_RELEASE, job: shadow}
```

`job` absent is the workflow-level `env:`. Every key of one binding moves to the
same value in one commit on `l9/binding/<id>/<version>` and one pull request,
and only the listed files may change. The value is the release's full commit
(`form: commit`) or its tag (`form: tag`). The source is the channel head,
`deployed-readiness`, or, for Core as producer, `core-qualified` (then
required, with `form: commit`). It auto-merges by default through the
[MC-A545 gate](#auto-merge-mc-a545); `auto_merge: false` opts out.

It **fails closed** without reading the producer when a declared key is
missing, a value is not in the declared form, the key is also set at a scope
the binding does not declare (another job, the workflow level, a step) or twice
in one mapping, or the declared keys disagree. It blocks too when the current
value names no release of the channel, when it is newer than a channel-head
target (never backward), or when the source resolves nothing. A converged
binding writes nothing; main is re-read before proposing (live re-check), and a
replay finds the open proposal. No organization default derives this class: a
consumer declares it.

## Non-Core workflow pins: `workflow-ref`

Founder ruling 2026-12-16: no more hand pinning. `core-ref` moves Core's own
pins only, so a consumer job that calls another producer's reusable workflow
at a full SHA was moved by hand. l9-meta-injector's `release.yml` job
`topology-acceptance` is the first case: it calls Topology's
`accept-fed-packets.yml` and passes the same SHA as `topology_revision`
(Meta ADR-116; `tools/l9_bindings/workflow_ref.py`):

```yaml
- id: topology-acceptance
  producer: Quantum-L9/l9-constellation-topology
  channel: v0
  class: workflow-ref
  file: .github/workflows/release.yml
  call:
    job: topology-acceptance
    workflow: .github/workflows/accept-fed-packets.yml
    input: topology_revision
  version_source:
    kind: producer-head
    branch: main
  proof: .github/workflows/release.yml
  policy:
    auto_merge: true
    requires_proof: true
```

- **Core admits the edge.** Only a (consumer, file, job, producer, workflow)
  entry in Core's [`.l9/binding-defaults.yaml`](../.l9/binding-defaults.yaml)
  `workflow_refs` may move, read from the engine's own checkout. Any other edge
  blocks ("not admitted") before the producer is read. The producer may not be
  Core. No organization default derives this class.
- **The revision is observed.** `producer-head` is the full SHA
  `git ls-remote` reports for `refs/heads/<branch>` when the run evaluates the
  binding. The verdict says `<producer> refs/heads/<branch> observed at <sha>`,
  and the pull request records it as the release (`producer-head` identity).
  The current pin must be an ancestor of that head (a treeless bare clone and
  `git merge-base --is-ancestor`), so a pin never moves backward or off its
  branch. A producer with no single commit at the branch blocks. `channel` is
  recorded only. A qualified-release source can be added as another kind.
  The other kind, `callee-last-change`, is
  [below](#following-the-called-file-only-callee-last-change).
- **The pair moves together.** The job's `uses:` must be exactly
  `<producer>/<workflow>@<40-hex>` and `with.<input>` the same SHA. Both move
  in one write, byte-exactly; nothing else in the file changes, and a rewrite
  that changes another path blocks. A missing or doubled job, `uses:`, `with:`
  or input, a floating or short ref, a pair that disagrees, or another job
  calling the same producer workflow blocks, and nothing is written.
- **The input is optional.** A call that passes no revision leaves `call.input`
  out, and only the `uses:` SHA moves. If the job does pass its pinned SHA in
  some `with:` value, the binding blocks: moving `uses:` alone would split them.
- **Idempotent.** An unchanged head is `converged` and writes nothing; a replay
  finds the open proposal (`l9/binding/<id>/<sha>`) and writes nothing.
- **Auto-merge only by declaration.** The class is not an auto-merge default;
  `policy.auto_merge: true` puts the proposal through the
  [MC-A545 gate](#auto-merge-mc-a545) unchanged.
- **A proof on the proposal's head.** `proof` names the consumer workflow that
  exercises the proposed SHA, and `policy.requires_proof: true` makes the gate
  merge only when that workflow's newest run on the pull request's live head is
  completed and green (`converge._proof_refusal`). A run on another head, a red
  or pending run, or no run holds the merge. A workflow-ref binding declares
  `proof` and `requires_proof` together or neither. Reading those runs is why
  the consumer token carries `actions: read`.
- **A producer read token, producers only.** The producer may be private
  (l9-constellation-topology is), and the consumer token is scoped to the
  consumer alone. So `binding-converge.yml` lists the producers of the
  consumer's Core-admitted workflow-ref bindings (`l9-bindings producers`)
  and mints a second App token with `permission-contents: read` and
  `repositories:` exactly those producers. It reaches the engine as
  `L9_PRODUCER_READ_TOKEN` (or `--producer-token`) and is used only for the
  producer's `git ls-remote` and bare clone, through the credential helper's
  environment, never a URL, argument or log line. The consumer token is
  never offered to the producer. With no admitted workflow-ref binding no
  producer token is minted; without one the producer is read anonymously,
  which reaches a public producer and blocks on a private one. A failed mint
  fails the job with the action's error. The repo-birth App installation must
  cover each producer for the mint to succeed.

**Admission scope.** `workflow-ref` follows a producer's `main` head only for
the entries `.l9/binding-defaults.yaml` `workflow_refs` lists. Each entry is a
Core change reviewed on its own; no producer is admitted by generalization.
Ten are admitted (as of 2026-12-29), and the exact set is pinned by
`tests/bindings/test_workflow_ref_mesh.py`:

| # | Consumer (file, job) | Producer workflow | Admitted by |
|---|---|---|---|
| 1 | l9-meta-injector (`release.yml`, `topology-acceptance`) | l9-constellation-topology `accept-fed-packets.yml` | Master CTO, 2026-12-16 |
| 2 | Enrichment.Inference.Engine (`l9-release.yml`, `gate-acceptance`) | Constellation.Gate `accept-node-seam.yml` | NODE-MESH, Founder 2026-12-17 |
| 3 | Cognitive.Engine.Graphs (`l9-release.yml`, `eie-acceptance`) | Enrichment.Inference.Engine `accept-eie-ceg.yml` | NODE-MESH |
| 4 | Cognitive.Engine.Graphs (`node-seam-acceptance.yml`, `gate-seam-acceptance`) | Constellation.Gate `accept-node-seam.yml` | NODE-MESH |
| 5 | Constellation.Gate (`l9-release.yml`, `eie-acceptance`) | Enrichment.Inference.Engine `accept-gate-seam.yml` | NODE-MESH |
| 6 | l9-ci-debt-intelligence (`resolver-feedback-listener.yml`, `feedback`) | l9-ci-debt-resolver `resolver-feedback.yml` | CI-MESH, Founder 2026-12-17 |
| 7 | l9-ci-core (`core-nightly-feedback.yml`, `feedback`) | l9-ci-debt-resolver `resolver-feedback.yml` | CI-MESH |
| 8 | l9-meta-injector (`release.yml`, `topology-publication`) | l9-constellation-topology `compile.yml` | Founder, 2026-12-21 |
| 9 | l9-ci-core (`pr-failure-harvest.yml`, `harvest`) | l9-ci-debt-resolver `resolver-feedback.yml` | `AGENTS.md` §103 |
| 10 | l9-ci-debt-intelligence (`governance.yml`, `pr`) | .github `governance-pr.yml`, `callee-last-change` | `AGENTS.md` §107 |

Two NODE-MESH edges are withheld (ruling of 2026-12-18): EIE -> CEG
`accept-eie-ceg.yml` and Gate -> CEG `accept-gate-seam.yml`. CEG `main` holds
neither producer workflow. They are re-added, naming CEG as producer, only
when it does.

**Producer authority.** Every admitted edge but the tenth follows its producer's
observed `main` head: none of these producers publishes a qualified release channel
for the called workflow. The producer repository is the authority for what
the workflow is; Core's policy is the authority for which consumer may follow
it. An unqualified producer head is acceptable for exactly the listed
entries and no other.

**The paired revision.** The two resolver edges call
`resolver-feedback.yml`, which takes the called revision as its
`resolver_revision` input. The engine moves the `uses:` reference and that
input together, to the same commit, or moves neither; a caller whose pin has
lost its input is refused and left unchanged. Nothing else in the file
changes, including the caller's named secrets.

**Delivery on a protected default branch (F-686-1).** The organization policy
delivers `workflow-ref` directly: one `[skip ci]` commit on the default
branch. A default branch whose ruleset has no bypass for the engine (Core's
and Intelligence's `main`) refuses that commit and does not move. The engine
then delivers the same confined change through the pull path: a proposal on
`l9/binding/<id>/<version>` under the binding's own policy, merged by the
[MC-A545 gate](#auto-merge-mc-a545) once its proof workflow ran green on the
proposal's head. Protection is never bypassed and the direct commit is never
forced. A binding with `auto_pr: false` stays `BLOCKED` with GitHub's reason.

**Auto-merge for the first use.** Meta's binding declares
`proof: .github/workflows/release.yml` with `policy.auto_merge: true` and
`policy.requires_proof: true` in its own `.l9/bindings.yaml`. Its proposals go
through the unchanged [MC-A545 gate](#auto-merge-mc-a545), which merges only
once `release.yml` ran green on the proposal's head. That run is the evidence
the proposed SHA was accepted only when `release.yml` runs on the pull request
and its `topology-acceptance` job calls `accept-fed-packets.yml` at the pinned
SHA. Until Meta's workflow does, no run on a proposal's head exists and the
proposal waits; it is never merged on evidence for another revision. The class
stays out of the auto-merge defaults.

### Several calls of one file, together: `also`

Meta's `release.yml` calls two Topology workflows, and Meta can publish only when
both are pinned to one commit. Two bindings moved them in two pull requests, and
between the two merges nothing could be published. One binding can own both
(`AGENTS.md` §110): `call` stays the first call, `also` lists the others.

```yaml
- id: topology-acceptance
  producer: Quantum-L9/l9-constellation-topology
  channel: v0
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
  version_source:
    kind: producer-head
    branch: main
  proof: .github/workflows/release.yml
  policy:
    auto_merge: true
    requires_proof: true
```

- **One write.** Every call and its input move in one commit, on one branch, in one
  pull request. The verdict and the pull request name every job.
- **Each call is its own edge.** Core's `workflow_refs` must admit every one; one
  that is not admitted blocks the binding before the producer is read.
- **The calls may differ today.** A call moved alone earlier is repaired: the
  binding is `converged` only when every call is at the observed head. Every pin
  behind it must be its ancestor, or the binding blocks and nothing is written.
  One call's own `uses:` and input must still agree. `current` in the verdict is
  the first revision that is behind; the detail gives each job's own.
- **`producer-head` only.** `callee-last-change` names one revision per called
  file, so such calls share none; the binding blocks.
- **One binding per job.** A job named twice in one binding is refused. A job named
  by two bindings makes both `invalid`: the engine does not choose between them.
  An undeclared job calling one of the same producer workflows still blocks.

### Following the called file only: `callee-last-change`

`Quantum-L9/.github` merges several times a day, and few of those merges touch the
workflow a consumer calls. Under `producer-head` each one would move the
consumer's pin. With `version_source.kind: callee-last-change` the target is the
newest first-parent commit of the producer's `branch` that changed the called
file (`call.workflow`), read from the branch's own history
(`workflow_ref.last_change`; the same clone as `vendored`):

```yaml
- id: governance-pr
  producer: Quantum-L9/.github
  channel: v0
  class: workflow-ref
  file: .github/workflows/governance.yml
  call:
    job: pr
    workflow: .github/workflows/governance-pr.yml
  version_source:
    kind: callee-last-change
    branch: main
  proof: .github/workflows/governance.yml
  policy:
    auto_merge: true
    requires_proof: true
```

| The pin | Verdict |
|---|---|
| is the target, or a commit of the branch where the file is the same git object | `converged`: no proposal |
| is an ancestor of the target and holds another version of the file | `drifted`: one pull request |
| is not on the branch, or not an ancestor of the target and holds another version | `blocked`: never backward, never off the branch |
| any, and the producer's branch has no such file (deleted, renamed or never there) | `blocked`: `<producer> <branch> has no <file>` |

- **Core names the source.** The `workflow_refs` entry carries
  `version_source: callee-last-change`, and the binding must declare exactly
  that. An entry without the key admits `producer-head` only.
- **Always a pull request.** Whatever `delivery` says (`converge._pull_only`):
  every target is a changed callee, and a direct `[skip ci]` commit would be
  tried by nothing. `producer-head` bindings are delivered as before, including
  those that declare a proof.
- **Only the called file counts.** A callee that calls other files of its own
  repository (`uses: ./...`) can change behaviour without changing itself;
  such a change is not a target. `governance-pr.yml` calls none.

**The self-proof, and its limit.** The proposal edits `governance.yml`, and
GitHub runs a `pull_request` workflow from the proposal's merge ref, so that
run calls `governance-pr.yml` at the proposed SHA. The merge gate accepts only
that workflow's newest run on the live head, completed with `success`; no run, a
running, failed, cancelled or `skipped` one, or one GitHub could not start holds
the merge. A green run shows that the callee loads at that SHA and that the
caller's permissions, inputs and secrets satisfy it, and that job `pr` starts
and finishes on this pull request. It does not show that:

- the callee's checks are right: they are advisory by default, and the engine's
  own pull request exercises one path through them;
- job `issue` works: it runs on `issues` events only and is skipped here.

**Deliberately not covered** (2026-12-29):

- Every other consumer's Governance caller. Each needs its own entry here and
  its own binding.
- The `issue` job. Its `governance-issue.yml` pin stays where it is, so the two
  pins of the pilot's file differ once the first proposal merges.
- A caller pinned to a tag: only a full 40-hex SHA moves, a tag blocks.
- The producer's own re-pin. `.github`'s hand-dispatched "Manual Update"
  (`continuous-sync.yml`) writes the SHA in its `policies/governance-caller.yml`
  into consumers. That SHA is older than the callee's last change whenever it
  was not raised with it, so an Apply that includes the pilot repository while
  this binding is active moves the pin backward; the next engine run proposes
  the newer one again.

Still open for Core's maintainers: which non-Core producers are admissible in
general (per edge in Core policy, or a producer-side declaration), and whether
an unqualified branch head is an acceptable source beyond this first use.

## Copied source: `vendored`

Some packages have no release to pin: the consumer commits the producer's files
and installs them with `file:`. Website-Bot and SEO-Bot both carry
`packages/bot-interop` this way. Each repository's own checks compare its copy
with its own manifest, so both pass while the copies differ. That happened on
2026-12-24.

`vendored` in `.l9/binding-defaults.yaml` lists each such edge
(`tools/l9_bindings/vendored.py`). A consumer file cannot declare the class; it
can only decline an edge by id (`defaults.opt_out`).

Each path is compared by its git object id (names, bytes and modes) with what
the producer's branch held after each merge (`--first-parent`):

| The consumer's copy | Verdict |
|---|---|
| equals the producer's head | `converged` |
| equals an earlier state, or is missing | `drifted`: every path is replaced by the producer's, `refresh` updates `lock`, and one pull request proposes it |
| equals no state of the producer | `blocked`: edited in the consumer, or ahead of the producer. It is named and never overwritten; the change belongs in the producer first |

- **Target:** the producer commit that last changed any of the paths, so an
  unrelated producer commit is not drift.
- **Delivery:** always a pull request, whatever `delivery` says. A direct commit
  carries `[skip ci]`, and this changes source code.
- **Checked before the commit:** the paths, as git will commit them, equal the
  producer's objects, and nothing changed outside the paths and `lock`.
- **Token:** the producer is read with the producer read token or anonymously,
  never with the consumer's write token.

A consumer keeps itself from getting ahead with a check of its own: SEO-Bot runs
`scripts/validate-shared-packages.mjs` on every pull request.

## Organization defaults (MC-A414)

A consumer no longer needs `.l9/bindings.yaml`. Core's policy
[`.l9/binding-defaults.yaml`](../.l9/binding-defaults.yaml)
(`l9.binding-defaults/v1`, read by `tools/l9_bindings/defaults.py` from the
engine's own checkout) derives each consumer's bindings from its checkout:

- **core-ref:** one binding, id `core-<workflow stem>`, for every
  (repository, workflow) pair the release plane admits, when that workflow
  exists. It is core-qualified, auto-merged by default (MC-A545), and `narrowing` still
  checks every surface.
- **library:** one binding per policy library (Gate_SDK
  `constellation-node-sdk` on v1, l9-graphiti-memory `l9-graphite-memory` on
  v3) whose package the consumer's root `uv.lock` resolves. A producer never
  binds to itself. A derived library binding is auto-merged by default (MC-A545).
- **contract:** one binding per policy contract whose JSON pin file the
  consumer carries (MC-A431: l9-semantic-compiler-engine in Website-Bot's
  `config/semantic-compiler.json`, channel v0). It is proof-gated by the
  consumer's own verifier and never auto-merged by default. The `artifact` glob selects
  the digest from the release's published files or from a top-level
  `l9-release.json` field whose value is `sha256:<hex>` (MC-A434: the
  compiler's `package_digest`, over `src/l9_semantic_compiler` at the release
  commit). A `digest` field may frame it with a template that names `{digest}`
  alone, for example `sha256:{digest}`. A drifted binding whose release
  attests no matching digest blocks; nothing is proposed. A present digest
  moves with `sha` and `version` in the same pull request.

- **vendored:** one binding per policy edge, for the consumer the entry names
  ([Copied source](#copied-source-vendored)).

A declared binding wins over a derived one with the same id or the same edge
(the same core-ref workflow, or the same producer and package, whatever the
declared class: a contract coupled to `lock`/`package` owns that package).
`defaults: {opt_out: [<id>, ...]}` declines a derived binding, and a file may
hold only that. Declaring and opting out of the same id is invalid.

Discovery lists every repository that declares the file, that the release
plane or a vendored edge names, or whose `uv.lock` resolves a default package. The converge job
passes `--consumer <owner/name>`, so a repository without the file is
converged from the defaults alone.

Failure stays closed: an unreadable or malformed policy fails discovery and the
run, and a lock the policy must read but cannot parse blocks that consumer.
Every derived binding passes the same closed model as a declared one, and goes
through the same proposal path: one branch and one PR per binding move, the
qualified revision only, and an idempotent replay. Census and coverage
evidence:
[`MC-A414-CORE-PIN-CENSUS.md`](campaigns/ci-convergence-2026-12-13/evidence/MC-A414-CORE-PIN-CENSUS.md).

## Deployed event: `l9.deployed.v1`

l9-deploy announces a completed deploy (after its post-deploy readiness check
passes) with a `repository_dispatch` of type `l9.deployed.v1`. Contract:
[`.l9/deployed-event.schema.json`](../.l9/deployed-event.schema.json).

```json
{
  "event_type": "l9.deployed.v1",
  "client_payload": {
    "source_kind": "deployed",
    "repository": "Quantum-L9/l9-graphiti-memory",
    "version": "3.4.7",
    "tag": "v3.4.7",
    "image_digest": "sha256:<64 hex>",
    "environment": "c1"
  }
}
```

`plan --event` and `converge --event` read that body from standard input (at
most 1 MiB), or the webhook a receiver gets (`action` in place of
`event_type`), so a workflow runs
`python3 -m tools.l9_bindings converge --event < "$GITHUB_EVENT_PATH"`. The CLI
never opens a path it is handed. The engine then acts on exactly the
bindings whose `deployed-readiness` source follows that repository (and, when
declared, that environment), and each must find the event's version at its own
readiness endpoint; a disagreement is `blocked`. An event that selects no
binding prints so and exits 0. An invalid event exits 1.

The event is a notification, not an authority. The scheduled run is the
fallback and uses the same resolver, so a lost event changes only when a
consumer converges, not what it converges to.

`binding-converge.yml` takes the event as its `event` input (the JSON body;
empty by default, which runs every binding). Discover still lists every
consumer, and each consumer's job writes the event to a file and runs
`converge --event` with that file as standard input, so only bindings that
follow the deployed repository move. A duplicate delivery finds the proposal
the first one opened and writes nothing (see the rerun rule above).

## Settle one proposal: `settle --pr N`

The [auto-merge gate](#auto-merge-mc-a545) also runs alone, for one consumer
and one pull request, with no planning and no proposals (CI-CONVERGENCE N):
`python3 -m tools.l9_bindings --workspace <consumer checkout> --consumer
<owner/name> --token <token> settle --pr <n>`. It accepts only the shape
`converge` gives a proposal: a head branch in the consumer itself (never a
fork) named `l9/binding/<id>/<version>` or `l9/binding/core-ref/<version>`,
targeting `main`, opened by a bot. Its members are read from the consumer's
own declaration on its default branch (a core-ref proposal's members are the
core-ref bindings whose files it changes), so a pull request cannot opt itself
in. Anything else is `ignored` and untouched. A proposal is then put through
exactly the gate (`_settle`): `merged`, or `proposed` with what it waits on (a
behind one is brought current). It exists so a proposal can merge when its CI
completes rather than at the next scheduled run; the schedule stays the
recovery path.

**Merge when CI completes (`converge --settle-wait SECONDS`, MC-A558).** No
CI-completion event reaches the engine's App identity without a new credential
(a consumer's `workflow_run`/`check_suite` fires only in that consumer), so the
run that opens or finds an auto-merge proposal waits for it instead: every 30
seconds it calls the settle entry point above until the proposal merges or
`SECONDS` pass (`converge._await_settle`). A proposal still not clean at the
deadline (pending, behind, unreadable) stays `proposed` with the gate's
last reason and is left for the next run. Held repositories and proposals that
do not auto-merge are never waited on. `binding-converge.yml` passes its
`settle-wait` input (default 1500, at most 2700, inside the one-hour App token)
on every run that is not a dry run.

**A proposal that cannot turn green is not waited on (2026-12-29).** Three
refusals cannot change while the proposal's head stays where it is, so the wait
drops the proposal as soon as the gate gives one, with the verdict it would get
at the deadline (`proposed`, "left for the next run", and the seconds actually
waited):

- every workflow run on the live head has completed and at least one is not
  green (failed or cancelled). Where the base requires checks, GitHub's
  `blocked` and `unstable` do not tell failing from pending, so the gate reads
  the Actions runs on the head to tell them apart;
- the proposal conflicts with its base: GitHub reports it `dirty`, or
  `update-branch` answers HTTP 422 with a merge conflict;
- the base requires no check and the head is 600 s old without one workflow run.
  This one is `unproven`, not `proposed` (see [Auto-merge](#auto-merge-mc-a545)).

Everything else is waited on as before: a run that is queued or in progress, no
run yet on a younger head (right after a push or an update-branch), a red run beside one still
running, runs that cannot be read, and any other unclean state. The gate itself
is unchanged: nothing merges that did not merge before, and the wait closes
nothing. Measured reason: over 2026-12-22 to 2026-12-29, 51 of the 803 converge
jobs the schedule started ran about 2,740 s each (about 140,000 of 198,000
job-seconds), silent inside the 2,700 s wait on such proposals (LLM-Router
#154, l9-dependency-template #33, l9-ci-core #794, and
Enrichment.Inference.Engine #641, whose update-branch conflict was asked for 45
minutes). A conflicting proposal for the current target is then closed by the
same run's out-of-date pass, which runs after the wait (`_close_outdated`).

## One invalid binding fails only itself (BINDING-ISOLATE)

The schema stays closed: an unknown key, or any other error inside one entry of
`bindings`, is never ignored. What changed is the blast radius. On Dec 18 the
scheduler still ran engine 478fcc4, which predates the `call` key (#664) and
the `evidence` key (#668); every consumer that used one (Meta,
l9-ci-debt-intelligence, Cursor-Governance) failed whole with `bindings[0]:
names unknown key(s) [...]`, so its other bindings stopped converging too,
debt-intelligence's ci-sdk pin among them, which uses no new key.

Now a per-binding schema error **rejects that binding only**
(`model.parse(..., isolate=True)`, used by `model.load` for the consumer's own
file):

- It is reported by name with state `invalid` and the exact reason (for
  example `bindings[gate-sdk]: names unknown key(s) ['call']`) in the text
  output, in `--json` (an entry with `"state": "invalid"`), and on standard
  error. Nothing in it is acted on.
- The other, valid bindings in the same file are evaluated and converge as
  usual in the same run.
- The run then exits `2`, after every valid binding has converged.
  `binding-converge.yml` passes only `0` and `3`, so the consumer's job fails
  with `::error::binding-converge failed`: the error stays visible and is
  never read as success or as drift. `validate` exits `1` when any binding is
  rejected.
- An organization default the rejected entry may have been written to
  override (the same id, or the same producer, because the entry's edge cannot
  be read from what the schema refused) is **held** and reported `invalid` too,
  never converged in its place.

File-level errors stay fatal and nothing converges (exit `1`): unreadable YAML,
a document that is not a mapping, an unknown top-level key, the wrong `schema`,
a malformed `consumer` or one that is not the converging repository, a
malformed `defaults`, no binding, an id declared twice (rejected entries
count, so a refused entry cannot hide a duplicate), and an id both declared
and opted out. Core's own organization defaults are parsed strictly: a default
Core derives wrongly fails the run, it is never isolated.

## A short GitHub failure

A GitHub REST read is asked at most three times (`remote.send`). It is repeated
after a lost connection, a timeout or a 5xx (2 s, then 4 s), and after a rate
limit (403 or 429) once the time GitHub names has passed, or 60 s when it names
none. A limit that lasts longer than 60 s fails the read at once, so one read
never waits more than 120 s between its tries. Each repeat is one line in the log.

- Any other answer is final: 401, a 403 that is no rate limit, 404 and 422.
- A write (POST, PATCH, PUT, DELETE) is sent once. A lost answer does not prove
  that the write did not happen.
- When no try succeeds, the read fails as before: the binding is blocked or the
  run ends with exit `2`, and discovery reports no list rather than a shorter one.

`git` reads (`ls-remote`, `clone`, `fetch`) are not repeated.

## Exit codes

`0` converged, proposed, unproven, merged, or (for `settle`) not a binding proposal,
`3` drift remains (for `settle`, a proposal still waiting on its gate), `2`
blocked or remote failure, or a declared binding rejected by the schema while
the rest converged, `1` invalid bindings file (or, for `validate`, any
rejected binding) or event.

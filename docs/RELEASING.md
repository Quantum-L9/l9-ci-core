# Releasing a Quantum-L9 repository

One release engine, owned by Core, for every Quantum-L9 repository. No
repository owns a release workflow. A repository opts in by declaring
`.l9/release.json`. After that, merging a version bump to the default branch is
all a repository does: Core's release runner releases it when the factory's
release workflow is dispatched (§4). There is no scheduled run (founder ruling
MC-A68: the release runner must not run nightly).

> Scope: this is how **consumer repositories** release. Core itself is not a
> consumer of the engine. It releases only through
> `docs/release/tag-and-release.sh` (see `docs/release/README.md` and
> `.l9/release-plane.yaml` `release_writers`). The engine refuses
> `Quantum-L9/l9-ci-core` in code and in contract
> (`.l9/release-plane.yaml` `consumer_release_engine`).

| Piece | Path |
|---|---|
| Engine (stdlib only) | `tools/l9_release/` (`python3 -m tools.l9_release`) |
| Declaration schema | `tools/l9_release/release.schema.json` (`l9.release/v1`) |
| Runner workflow | `.github/workflows/release-runner.yml` (reusable, `workflow_call`; scheduled by `Quantum-L9/l9-repo-template`) |
| Runner discovery | `tools/l9_release/runner.py` |
| Contract | `.l9/release-plane.yaml` → `consumer_release_engine` |
| Examples | `docs/release/examples/*.release.json` |
| Tests | `tests/release_engine/` |

The engine is a sibling of `tools/l9_repo`, not part of it. The
repository-execution runtime exposes no publication command (AGENTS.md §11 and
§14; `tests/repo_execution/test_boundary.py`).

## 1. The declaration — `.l9/release.json` (`l9.release/v1`)

```json
{
  "schema": "l9.release/v1",
  "adapter": "python-uv",
  "version_authority": "pyproject.toml",
  "changelog": "CHANGELOG.md",
  "major_tag": false
}
```

| Field | Meaning |
|---|---|
| `adapter` | `python-uv` or `node-npm`: Core's build adapter |
| `version_authority` | Must be the adapter's one version source: `pyproject.toml` (`[project].version`, static) or `package.json` (`version`). A consistency assertion, not a choice. |
| `changelog` | Repository-relative path to the CHANGELOG. Each release needs a dated `## X.Y.Z - YYYY-MM-DD` section; `## [X.Y.Z] - …` is also accepted. |
| `major_tag` | `true` maintains `vMAJOR`, moving it forward only |
| `package_digest_path` | Optional. A repository-relative package source directory (for example `src/l9_semantic_compiler`) whose digest the release attests. The build adds the asset `<name>-<version>.package-tree`: one `path NUL sha256 NUL bytes LF` line per regular file under that directory at the release commit, `__pycache__` and `*.pyc` excluded, paths in UTF-8 byte order. It is named in `SHA256SUMS` like every asset, and `l9-release.json` carries `package_digest: "sha256:<that asset's digest>"`, the digest a consumer recomputes over the installed package. A symlink or submodule in the tree is refused. Absent, the release is byte-identical to one without it. |

The document is closed: every required field must be present, and an unknown field, another
schema, or a mismatched authority fails closed. It never carries a token, a
command, a tool version, a workflow, or a Core revision.

Versions are the strict SemVer core: `MAJOR.MINOR.PATCH`, no leading zeros, no
prerelease or build metadata (the grammar of l9-meta-injector's ADR-075). The
exact tag is `vX.Y.Z`; the major tag is `vX`.

## 2. Stages

```text
plan     read-only: derive identity, observe remote, decide pending work
build    two clean rounds from the exact commit; byte-identical or fail
publish  re-plan, then only the pending side effects, then verify
verify   re-download every asset; sha256 -c; exact tag peels to the commit
```

**plan** generalises l9-meta-injector's `release-state.js`. Publication has
four independent side effects, and each is decided separately, so a rerun after
a partial publication finishes only what is missing:

| Side effect | Pending when |
|---|---|
| exact tag `vX.Y.Z` | absent remotely |
| GitHub Release | absent for the exact tag |
| assets | no Release, or the Release has no `SHA256SUMS` yet. `SHA256SUMS` is uploaded last, so it marks the assets complete. The empty asset a failed upload can leave does not count. |
| major tag `vX` (opt-in) | absent (`create`), or at an older version (`advance`). At the same version it is `hold`; ahead of this version the release is refused. |

The plan also has these outcomes:

- If the exact tag already exists **at another commit**, this push is not a
  release (an ordinary non-bump push to main): there is nothing to do and no
  error. The plan reads that version's GitHub Release to tell this case from the
  next one.
- If that earlier publication **never finished**, it is finished now. That is the
  case when a run stopped after pushing the tag (no Release, or a Release with no
  `SHA256SUMS`) and main has moved on since. The plan is then for the tagged
  commit: its `commit` output names it, and the runner builds and publishes
  exactly that commit, under the declaration it carries. The tag never moves.
  This applies only to a tag this engine wrote (its message names the repository,
  version, CHANGELOG date and commit), on a commit in this branch's history, for
  the version main still declares, with no later version tagged. Any other
  unfinished tag stays a no-op, and the plan's `reason` says why.
- If the exact tag is absent and the head's message would keep GitHub from starting the
  tag's workflow, the plan is for the commit before it (§4).
- If the Release is complete and only the declared major tag is not at its commit,
  the plan's `reason` says so and nothing is moved: a run that stopped just before
  moving it looks the same as a major tag moved back on purpose. The next release
  moves it, and so does a run at the tagged commit itself.
- The version main declares is the one that gets released, so deleting its GitHub
  Release, or turning it back into a draft, does not withdraw it: the next run
  publishes it again, and a later build may produce other bytes. To withdraw a
  version, release a later one, or remove `.l9/release.json`.
- If the exact tag is absent, the version must be strictly greater than every
  existing `vX.Y.Z` tag. Otherwise the release is refused.
- Whenever work is pending, the dated CHANGELOG section must exist at the
  commit.

**build** refuses a dirty working tree. It sets `SOURCE_DATE_EPOCH` to the
commit time, clones the exact commit twice into fresh directories, and builds
in each clone:

- `python-uv`: `uv build --sdist --wheel`. setuptools ignores
  `SOURCE_DATE_EPOCH` for sdist members, so the engine normalises only the
  sdist **archive envelope**: members sorted, mtime set to the epoch, uid/gid
  0, empty uname/gname, PAX headers dropped, gzip mtime 0 with no stored
  filename. It then proves every member's name, type, mode, link target and
  content digest unchanged. Wheels are untouched.
- `node-npm`: `npm pack --ignore-scripts`. The published package content must
  be committed, because lifecycle scripts do not run at release.

The two rounds must be byte-identical. The build then writes the artifacts,
`SHA256SUMS`, and `build-record.json` (`l9.release-build/v1`, provenance only,
not an asset).

**make-v1 phases are a precondition.** `build --phases run` executes `setup
validate check test` in a clean clone first (§4 says when a nightly receipt
stands in for `test`). `build --phases verified-upstream` runs none of them and
builds the artifacts only: `publish` refuses such a build, because it carries no
test proof. There is no default.

**publish**:

1. Creates an annotated exact tag. It is create-only, and the remote's
   refusal to update an existing ref is the proof.
2. Creates the GitHub Release, with notes from the dated CHANGELOG section and
   a provenance block: repository, commit, version source, epoch, adapter,
   engine revision, workflow run (linked in the repository that ran it),
   `SHA256SUMS`.
3. Uploads the missing assets, after removing the empty one a failed upload can
   leave. A published asset is never replaced: when this build did not produce
   its exact bytes, `publish` refuses before it adds anything, and the next
   version has to be released instead. The provenance block in the notes is
   rewritten when it carries another build's `SHA256SUMS`; text a person added
   stays.
4. Verifies the Release.
5. If declared, advances `vX` with `--force-with-lease` bound to what the
   monotonicity proof read, so a racing writer loses. It comes last, so `vX`
   never names a Release that did not verify.

No registry is published to (npm and PyPI are out of scope).

**verify** downloads `SHA256SUMS` and every asset and checks each digest, the
`sha256sum -c` equivalent. Any asset missing from, or extra to, `SHA256SUMS`
fails. It also checks that the exact tag peels to the commit, and that a
declared `vX` is not behind this version.

Exit codes: `0` done, `1` refused by a precondition, `2` tool, transport or
contract failure.

## 3. Running it

Locally, or from Cursor-Governance's future `make release` front door (dry
run / manual):

```bash
python3 -m tools.l9_release --workspace <repo> --repository <owner/name> plan
python3 -m tools.l9_release --workspace <repo> build --out dist --scratch .tmp/release --phases run
GH_TOKEN=… python3 -m tools.l9_release --workspace <repo> --repository <owner/name> publish --dist dist
```

`build` and `publish` must name the commit the plan names. That is `HEAD`, except
when the plan resumes an unfinished release (§2) or passes over a head whose tag would
start no workflow (§4): then pass its `commit` to both, as `--commit <commit>` before
the stage.

In CI the engine is run only by Core's release runner (§4), from the Core
checkout at the workflow's own revision.

## 4. The Core-owned release runner — `.github/workflows/release-runner.yml`

**Decision (operator, 2026-11-15).** `org-ci.yml` runs in consumer
repositories **only on `pull_request`**: topology PR #66 merged with no `push`
run, and the template repository behaves the same. GitHub documents ruleset
workflows as `pull_request`, `pull_request_target` and `merge_group` only. So a
release cannot run from inside the required workflow, and `org-ci.yml` gets no
release job (`tests/workflows/test_release_runner_workflow.py` asserts this).
Releases are run by a workflow that lives in Core.

**Decision (operator, 2026-11-15, second).** No new App, secret or
environment is created for releases. The repo-birth App credential exists only
in `Quantum-L9/l9-repo-template`, environment `repo-birth` (main only). So
`release-runner.yml` is a **reusable workflow** (`on: workflow_call` only), and
the factory hosts the schedule: its thin caller
`.github/workflows/release-schedule.yml` runs it on a dispatch or on the
`l9.release-prep.v1` event, never on a schedule, pinned to an exact Core
commit. The engine and every line of release logic stay in
Core; the factory contributes only the trigger and its existing credential.

| Aspect | Behaviour |
|---|---|
| Triggers | `workflow_call` only, with inputs `core-ref` (required: the 40-hex Core commit the caller pins in `uses:`), `repository` (optional: release one repository now), `environment` (default `repo-birth`) and `discovery` (`registry`, the default, or `organization`; any other value fails the run). The factory caller runs it on `workflow_dispatch` and on the `l9.release-prep.v1` `repository_dispatch` (no schedule). No push, PR or merge-group trigger. |
| Core revision | Both jobs check out `Quantum-L9/l9-ci-core` at `core-ref` and refuse unless `git rev-parse HEAD` equals it. `L9_RELEASE_ENGINE_REVISION` is `core-ref`. The `github` context is the caller's, so `github.sha` is never read. |
| Credential | Each credentialed job names `environment: ${{ inputs.environment }}` and reads that **caller** environment's existing `vars.BIRTH_APP_ID` and `secrets.BIRTH_APP_PRIVATE_KEY`. The workflow declares that one secret and the caller passes it by name (`BIRTH_APP_PRIVATE_KEY: ${{ secrets.BIRTH_APP_PRIVATE_KEY }}`), never `secrets: inherit`. |
| Candidates (`registry` mode, default) | Every `lifecycle: current` member of the canonical L9 repository registry (`Quantum-L9/.github` `semantics/repository_registry.yaml`), read by Core's one registry reader (`run-repository-verification`, AGENTS.md §24). Core itself is excluded. A dispatched name must be a current member. |
| Candidates (`organization` mode, REL-REGISTRY-FREE) | Registry-free enrolment, after l9-deploy ADR-0008: the repository's own `.l9/release.json` enrols it, and no change in Core, the factory or Foundation is needed. Candidates are the `Quantum-L9` repositories the existing repo-birth App installation reads (`GET /installation/repositories`), less those that are archived, disabled, refused (`REFUSED_REPOSITORIES`, i.e. Core), or classified `superseded` or `retired` by the registry. The registry is read **only to exclude**: it stays the lifecycle authority and never enrols, and an unlisted repository is eligible (ADR-040's completeness check owns that violation). An unreadable registry or installation listing fails the run. A dispatched name failing any of these is refused with the reason. |
| Discovery | `registry` mode mints a **read-only** App token for exactly the candidate list. `organization` mode mints the same read-only token (`contents: read`, `metadata: read`) across the existing installation; its safety is the refusal list, the lifecycle exclusion and declaration validation. Both keep each repository that is not archived or disabled and has a `.l9/release.json` on its own default branch that **validates as `l9.release/v1`**. An absent declaration is skipped; an invalid one is a discovery error (strict on dispatch). |
| Release | One matrix job per target (`fail-fast: false`, `max-parallel: 4`): <ol><li>mint a token for **that one repository** with `contents: write`</li><li>fetch its default-branch head</li><li>`plan`, which names the commit to release: the head, the tagged commit of an unfinished release (§2), or the commit before a head whose tag would start no workflow (below)</li><li>only if work is pending: `build --phases run` (make-v1 `setup validate check test` in a clean clone, then two reproducible rounds)</li><li>`publish` (which verifies)</li></ol> |
| Toolchain | The release job installs Python and uv at exactly `toolchain-lock.json`'s `python` and `uv` keys (bound by `tests/workflows/test_workflow_toolchain_pins.py`, which also refuses a `setup-uv` step with no explicit `version`). The phases run under the target's own Make, so a target reads Core's uv pin the one way Core offers consumers: the stamped `uv.toml` (`required-version = "==<lock>"`, AGENTS.md "uv is Core-owned"). A target must not pin a different uv in its Make; one that did (topology `UV_VERSION ?= 0.10.0`) failed `repo-setup` against the runner's uv. |
| Isolation | Concurrency group `l9-release-<owner/name>`, never cancelled. One repository's failure never blocks another. |
| Result | The `report` job fails the run if discovery errored, a discovery probe failed for any repository, or any release job failed. Nothing is silently skipped. A one-repository run is strict: an undeclared or unreadable target fails it. |
| `GITHUB_TOKEN` | `contents: read` (it only reads public Core). The `report` job has no permissions. |

**What "released commit" means.** The runner releases the default-branch head
**at run time**. If commits land after a version bump and before the dispatched
run, the tag goes on that later head, at the same version. Dispatch the
repository right after merging the bump to tag the bump commit itself. A
version already released from another commit is a no-op, and one that was tagged
but never finished is finished at its tag (§2).

**A head that would start no workflow is passed over.** The binding engine moves pins
with commits marked `[skip ci]` on the default branch
([CONVERGENCE.md](CONVERGENCE.md)). GitHub starts no `on: push` workflow for a commit
whose message says that ("Skipping workflow runs" in its docs lists the spellings), and
the workflow of an exact tag is one. A release tagged there would look complete, and the
tag workflow that publishes and deploys the repository would never start. So when the
version is not tagged yet, `plan` names the newest commit before them that carries no such
mark, if that commit already has this version and its dated CHANGELOG section. Every marked
commit after it, whatever it changes, waits for the next release. When the commit before
them cannot be released, for example because the bump itself is marked, the head is
released and the plan's `reason` says that its tag starts no workflow.

**make-v1 phases.** org-CI never evaluates the default-branch commit itself
(it runs only on PRs), so the runner cannot reuse a green result at that SHA.
It runs `build --phases run`: the phases execute in a clean clone of the exact
commit before anything is built.

**A red nightly leg is never test proof** (founder decision 2026-12-22: a red
leg blocks that repository's releases, while merges stay report-only). As
enforced here, a release needs test proof for its exact commit, and only two
things are proof:

- a qualifying nightly receipt, as the next paragraphs define it; or
- the release's own passing `test` phase, which the build runs whenever no
  receipt qualifies.

A leg that failed, was cancelled, or is incomplete with any undeclared missing
test is never proof. If the tests then fail in the release's own run too, the
build stops and nothing is tagged. `publish` reads the build record and refuses
a build that carries neither proof.

The two proofs are not equally strong. A receipt is measured for completeness:
every expected test ran or is declared. The release's own run is judged by the
exit code of `make test` alone, and nothing compares the tests that ran with the
expected ones. So **a leg that is red only because undeclared tests are missing
does not block a release whose own `make test` exits 0**, and neither does a red
leg at an earlier commit. Such a leg only costs the release its reuse.

**The test phase may be proven by main's own CI.** Core's nightly full suite
does evaluate default-branch commits. Before the build, the runner's
`qualify-tests` stage (`tools/l9_release/suite_receipt.py`) looks for that
suite's leg receipt for the target at the exact release commit: a completed
`schedule` or `workflow_dispatch` run of `nightly-full-suite.yml` on Core's
default branch, at most 7 days old. The receipt must validate and name this
repository, run, attempt and leg. Its repository verification must be `pass`,
and its verdict `pass`, or `incomplete` with every missing test under a declared
exclusion. Every raw report must match its sha256. The reuse key
beside it must name the release commit and its tree as git computes it here,
and must have reused nothing. The test phase must have run the full suite.
Only then does `build --phases run --test-receipt FILE` skip the `test` phase.
`setup`, `validate` and `check` always run. The build record's `test_phase`
and the release notes' provenance name the receipt relied on: run, attempt,
leg, commit, tree, verdict and the receipt's sha256. Every doubt fails closed
to running the phase, including a read failure, a stale or skipped leg, an
undeclared shortfall and another commit or tree. `qualify-tests` records any
refusal and exits 0, so the step needs no `continue-on-error` (which workflow
integrity forbids). Core is public, so the job token reads its receipts. A repository that
runs Core's nightly on itself keeps the receipt in its own `l9-nightly.yml` runs
([self-nightly.md](self-nightly.md)); the stage looks there after Core, with a read-only
token of the same App for that one repository. That run must be at the release commit, and
GitHub's record of it must name Core's nightly at the receipt's Core revision.

### Credential resolution (recorded evidence)

GitHub documentation, read 2026-11-15:

- Reusable workflows reference: "the `github` context is always associated
  with the caller workflow."
- Reusing workflows how-to: "To use an environment secret in a reusable
  workflow, set `environment` on the job in the reusable workflow." "The job
  that calls the reusable workflow can't use the `environment` keyword." "The
  caller workflow must still pass the secret." "Use `secrets: inherit` or pass
  the secret by name." "You can pass a secret by name even if it only exists
  in the environment."
- Variables reference: "For reusable workflows, the variables from the caller
  workflow's repository are used."

The run therefore belongs to the caller repository, and the environment named
by a job in this reusable workflow resolves there: the factory's `repo-birth`
environment, under its main-only deployment policy. Core holds no release
credential and needs no operator setup. The repo-birth App (id `4831302`) is
used through the deprecated-but-supported `app-id` input of
`actions/create-github-app-token`, because the credential that exists is the
App id (`vars.BIRTH_APP_ID`), as in the factory's birth jobs.

Confirm that the App's installation on `Quantum-L9` covers the repositories
that will release; the App already has `contents: write`. Dry run: in the
factory, Actions → the release schedule → *Run workflow* with `repository` set
to a repository with no pending release.

### Superseded

The first 2026-11-15 design ran this workflow on its own `schedule` in Core
with a `release-runner` environment holding `L9_RELEASE_APP_CLIENT_ID` and
`L9_RELEASE_APP_PRIVATE_KEY`. That environment was never created and will not
be; the design is superseded by the caller model above. An earlier interim
answer, `GITHUB_TOKEN` with `contents: write` on an org-ci release job, was
superseded because org-ci never runs on push in consumers.

## 5. Reproducibility evidence — l9-constellation-topology @ `89150bd`

`89150bdef6057913f1037aff4d973033de72c224`, version `3.0.0`,
`SOURCE_DATE_EPOCH=1794678803`, uv 0.11.32:

| Artifact | Build A | Build B |
|---|---|---|
| raw sdist (`uv build`) | `0e7b1e7d…` | `d40f865f…` (differs) |
| engine-normalised sdist | `4555bcd2d9b601f52f61f61c1049e82af4836fdd66c2094996fcc781404b0e89` | identical |
| wheel | `c6f4eea0e9a1ce46caa7f310da28032a0d3b4be0ee9b6483bee26e1dd08b8028` | identical |

Normalising both raw sdists gives the same `4555bcd2…`. All 256 members (name,
type, mode, link target, content sha256) are equal across the raw builds and
the normalised archive. The engine's own `build` stage (two clean clones)
produced the same digests.

## 6. Release l9-constellation-topology v3.0.0

`main` is at `89150bd`, version `3.0.0`, with a dated `## 3.0.0 - 2026-11-14`
CHANGELOG section, and no `v3.0.0` tag exists.

1. No release-specific setup: the factory's existing `repo-birth` credential
   is used (§4).
2. Open a PR in `Quantum-L9/l9-constellation-topology` adding
   `.l9/release.json` with the contents of
   `docs/release/examples/l9-constellation-topology.release.json`
   (`python-uv`, no major tag). Merge it once org CI is green.
3. Release it: in
   `Quantum-L9/l9-repo-template` run Actions → *Release schedule* → *Run
   workflow* with `repo: l9-constellation-topology` (or `l9 release`
   `DISPATCH=1` from Cursor-Governance). The runner then:
   - plans: `v3.0.0` is absent, `3.0.0` is ahead of `v2.0.0`, and the
     CHANGELOG section exists;
   - runs the make-v1 phases;
   - builds twice. The wheel is `c6f4eea0…`. The sdist digest is recomputed at
     the merge commit, because its epoch is that commit's time.
   - creates the annotated `v3.0.0` at the default-branch head;
   - creates the Release with the 3.0.0 notes;
   - uploads the wheel, the sdist and `SHA256SUMS`, then verifies them.

   A rerun is a no-op.

Note: the tag lands on the commit that carries `.l9/release.json`, not on
`89150bd`, because the declaration must be present in the released tree. Their
source trees differ only by that file.

## 7. Migrating l9-meta-injector off its own `release.yml`

The injector's `.github/workflows/release.yml` is the model the engine
generalises (same side effects, same create-only exact tag, same forward-only
major CAS). Once the runner secrets are in place (§4), migrate in one injector PR:

1. Add `.l9/release.json` from
   `docs/release/examples/l9-meta-injector.release.json` (`node-npm`,
   `major_tag: true`).
2. Delete `.github/workflows/release.yml`.
3. Keep `scripts/release-identity-cli.js` only while other scripts consume it.
   The engine derives identity itself.

Behaviour that does not carry over:

- The injector's consumer-acceptance job (`uses: ./`, inventory mode) has no
  engine equivalent. Its repository verification (`make setup validate check
  test`) is the gate, so move that acceptance into `make test` or `Repo.mk`
  before deleting the workflow.
- Release notes come from the CHANGELOG section instead of
  `--generate-notes`.
- The `npm pack` tarball and `SHA256SUMS` are attached. This is the binary
  that was a manual follow-up for v4.4.0.

Do not edit those repositories from Core.

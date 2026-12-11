# REL-REGISTRY-FREE — registry-free release discovery (consumer-owned `.l9/release.json`)

Brief-SHA256: UNKNOWN (brief delivered inline; its exact bytes are not available to this lane)

Founder directive "CENTRALIZED RELEASE AND DEPLOYMENT ACTIVATION" §1. Lane
repositories: `Quantum-L9/l9-ci-core` (base `main` @ `840f94d`, release code
identical to the agreed engine revision `c11817bc`); `Quantum-L9/l9-repo-template`
(schedule caller; pin move after T88, template#88). Read-only: `Quantum-L9/l9-deploy`
ADR-0008, `Quantum-L9/.github`. Authority: `l9.projection/coding-agent-execution@1`,
bundle `acbd296b0714`, `Quantum-L9/.github` @ `8dfbd788` (ADMITTED_AND_CURRENT).

## Step A — where the registry gates enrolment (Core `840f94d`)

| Site | Role |
|---|---|
| `tools/l9_release/runner.py:139-158` `current_members` | candidates = `lifecycle: current` registry members (the gate) |
| `tools/l9_release/runner.py:161-184` `candidates` | dispatch refused when not a current member (:182) |
| `.github/workflows/release-runner.yml:100-105` | `members` step runs the registry reader |
| `.github/workflows/release-runner.yml:106-115` | discovery token minted for exactly the member list |
| `tools/l9_release/runner.py:187-220` `discover` | archived/disabled + declaration **existence** only; `l9.release/v1` validated only in the release job (`config.py:179`) |

The template's `release-schedule.yml` reads no membership (its :28-29 is
description text). ADR-0008's model: the candidate's own contract enrols it and
the platform keeps no list of candidates.

## Step B — Foundation

No change. `semantics/repository_registry.yaml` (purpose, :12-26) owns identity,
lifecycle classification and class only; nothing in `.github` defines release
enrolment. Registry-gated enrolment was Core's own choice. CTO confirmed
(CTO ANSWER 2026-12-11).

## Step C — decisions (CTO ANSWER 2026-12-11)

1. New discovery mode `organization`; `registry` stays the default until the
   organization path is qualified (dual path, one input `discovery`).
2. Candidates: `GET /installation/repositories` (paged, `total_count` must be
   met) of the existing repo-birth App installation, owner constrained to
   `Quantum-L9`.
3. Exclusions: archived, disabled, `REFUSED_REPOSITORIES`, and registry
   lifecycle `superseded` / `retired` (option a). The registry is read only to
   exclude, never to enrol; an unlisted repository is eligible (ADR-040's
   completeness check owns that violation). Unreadable registry or listing
   fails closed (L9-UNKNOWN-001).
4. Declaration validated against `l9.release/v1` at discovery (both modes):
   absent → skipped (strict dispatch refuses); invalid → reported error
   (strict dispatch refuses).
5. Token: the existing installation, read-only (`contents`, `metadata`),
   installation-wide in `organization` mode only. `actions/create-github-app-token`:
   "`owner` without `repositories` creates a token for all repositories in the
   owner's installation"; a permission the installation lacks errors — none is
   requested beyond today's. No App or installation change.

## Acceptance

- Negative controls (`tests/release_engine/test_runner.py`): superseded,
  retired, archived, disabled, refused, not in the installation, other owner,
  missing declaration, invalid declaration (bad adapter), unreadable JSON,
  non-file declaration path; each also as a dispatched repository; listing
  pagination, short listing and listing failure; unreadable registry.
- Positive control: an unlisted repository with a valid declaration enrols with
  no Core, template or Foundation change.
- Current path: registry-mode tests unchanged in intent and green.
- One PR per repository; template pin move after template#88.

## Outcome

- Core #544 merged as `56e9c493` (head `d0bc322`): `organization` discovery,
  declaration validation at discovery, non-string `adapter` guard (Codex P2),
  `--registry-file` confinement (Sonar S8707).
- l9-repo-template #99 merged as `9d7d955a` (head `a439837`): `release-schedule.yml`
  pins Core `56e9c493`; `discovery` dispatch input (`registry` default,
  `organization` by dispatch until qualified).
- Acceptance evidence (`tests/release_engine/test_runner.py` at `56e9c493`):
  unauthorized → `test_dispatch_refusals` (not readable by the installation),
  `test_other_owners_in_the_listing_never_enrol`; archived and disabled →
  `test_dispatch_refusals`, `test_schedule_candidates_exclude_every_ineligible_repository`;
  invalid declaration → `test_schedule_reports_invalid_and_skips_undeclared`,
  `test_dispatch_is_strict_on_every_declaration_failure`,
  `test_unhashable_field_values_are_isolated_not_fatal`; positive →
  `test_an_unlisted_repository_enrols_without_any_registry_change`,
  `test_organization_command_writes_candidates`. 15 passed.

## Follow-up — stale `work_pending` from `plan` (cosmetic; not implemented)

Report (State+SCE CTO, 2026-12-11): after l9-conformance v0.3.0 was published
(run 48754038847; tag object `06ec400f` → `6478f850`), a read-only `l9 release`
plan at `6478f850` through Core `c11817bc` reported the exact tag, Release and
assets all outstanding.

How `plan` observes (unchanged at `56e9c493`):

- tag: `git ls-remote --tags <remote>`, peeled (`tools/l9_release/plan.py:189`,
  `tools/l9_release/gitops.py:83-98`); local tags are never read, so a shallow
  or tagless local clone cannot cause stale state;
- Release: `GET /repos/{slug}/releases/tags/{tag}`, 404 → none
  (`plan.py:201-202`, `github.py:174-181`);
- assets: `SHA256SUMS` among the Release's asset names (`plan.py:121`);
- remote defaults to `origin` (`__main__.py:40`); the Cursor-Governance
  wrapper takes the slug from that workspace's `origin`.

Evidence: `plan.decide()` at `c11817bc` on the live state (ls-remote peels
`v0.3.0` to `6478f850`; Release published 09:32 with `l9-release.json`, wheel,
sdist and `SHA256SUMS`) returns `work_pending: false`, "the release is already
complete at this commit". Only a tagless ls-remote plus a 404 Release
reproduces "tag, Release, assets outstanding": the plan observed a remote
without `v0.3.0` (a workspace `origin` pointing at a fork or mirror, or a run
before publication). Origin URL and timing requested from the State+SCE CTO.

Severity: cosmetic plan output. No double publication is possible: `publish`
re-plans from the live remote (`publish.py:136`), re-reads the Release before
creating one (`:174`), never replaces an existing asset (`:193-195`), and exact
tags are create-only pushes the remote rejects when the ref exists
(`gitops.py:4-7`).

Fix design (about 10 lines, not authorized yet): `plan` prints and emits what
it observed (the listed remote URL, the exact-tag SHA seen or none, the
Release lookup status), so a plan against the wrong repository or before
publication is visible at once; optionally the Cursor-Governance wrapper
passes `--remote https://github.com/<slug>` explicitly. Test: a fake remote
with no tag and a 404 Release prints all three observations.

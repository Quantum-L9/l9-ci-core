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

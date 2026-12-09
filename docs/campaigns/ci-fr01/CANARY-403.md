# CI-FR01 B1 — Promotion canary 403

Brief-SHA256: 7d0967036f9b05e34aea01f0d56b977ab799eecda4989350721b9a89f4e18184

(The SHA-256 covers the lane brief as delivered, from `Brief-Kind: builder`
through the end of its `## PUBLISH` section, LF line endings, trailing newline.)

## The failing call

| | |
|---|---|
| Job | `Plan promotion canary`, step `Plan the canary legs` (`.github/workflows/promotion-canary.yml`) |
| Code | `tools/promotion_canary.py` `resolve()` → `_get()` (as of `39b03ba`) |
| Call | `GET https://api.github.com/repos/Quantum-L9/l9-ci-sdk/commits/main` |
| Credential | `L9_CANARY_PRIVATE_TOKEN` = `secrets.L9_GITHUB_READ_TOKEN`. That is the organization's read token, a fine-grained personal access token (`.github/actions/checkout-external/checkout.py`). `l9-ci-sdk` is the one declared repository marked `private: true`. The five public ones use `github.token` and never failed. |
| Response | `HTTP Error 403: Forbidden`. That is everything `urllib` kept: `_get()` threw away the body and the `x-ratelimit-*` / `retry-after` headers, so the body for these runs is **UNKNOWN** and cannot be recovered from the logs. |

`Promotion canary (Core)` is the verdict job. It fails with `FAIL the canary
plan did not succeed (failure)` whenever the plan fails, so it is downstream of
the same call.

## Evidence (runs)

| PR | Run / job | Plan result |
|---|---|---|
| #463 | [48156521254 / 147797269175](https://github.com/Quantum-L9/l9-ci-core/actions/runs/48156521254/job/147797269175) (2026-12-08T20:40Z) | `cannot resolve Quantum-L9/l9-ci-sdk@main: HTTP Error 403: Forbidden` |
| #471 | [48164157866 / 147824366938](https://github.com/Quantum-L9/l9-ci-core/actions/runs/48164157866/job/147824366938) (21:21Z) | the same 403, plus a stale base leg (below) |
| — | runs 48154878298, 48155117175, 48155423159 (20:32–20:35Z) | the same 403 |
| #470 | [48161881870 / 147816296207](https://github.com/Quantum-L9/l9-ci-core/actions/runs/48161881870/job/147816296207) (21:09Z) | **resolved** `l9-ci-sdk@342f80b5…` with the same token |
| #451 | [48030993382 / 147355637880](https://github.com/Quantum-L9/l9-ci-core/actions/runs/48030993382/job/147355637880) (09:35Z) | **resolved** `l9-ci-sdk@342f80b5…` |
| #454 | [48159903562](https://github.com/Quantum-L9/l9-ci-core/actions/runs/48159903562) (20:58Z) | plan and verdict green |

Across the 100 most recent canary runs (2026-12-07 → 12-08), the 403s fall in
two windows, 20:32–20:41Z and 21:21Z. Runs minutes either side succeed, with
the same actor (`cryptoxdog`), event (`pull_request`), token and code.

## Cause

The failure is in the environment, not in a permission. A missing permission or
repository grant would fail every run. Here, identical runs pass minutes apart.
GitHub returns `403` (or `429`) when the REST rate limit is spent:

- for the primary limit, with `x-ratelimit-remaining: 0`, until `x-ratelimit-reset`;
- for a secondary limit, with a message and `retry-after`.

(GitHub REST docs, *Rate limits for the REST API*; Context7
`/websites/github_en_rest`.) A personal token's REST budget belongs to its
user, and every token that user holds draws on it. `L9_GITHUB_READ_TOKEN` is
used across the whole organization's CI, so other consumers spend the budget
the canary needs. This matches an earlier CTO ruling about this token's
rate-limit failure (Cursor-Governance
`docs/roadmap/end-session-briefs/session_01X2K62HQm161oxvQHXctmSb/03-cto-protocol-brief.md:35`).

The Claude GitHub App's `checks:write` has no part in this. The failing request
is a read with the org token.

Primary and secondary limits cannot be told apart, because the headers were
discarded. Both are REST rate limits, and the fix removes the dependency on
either one.

### Other reds on the listed PRs (not this 403)

These failures are on the PR branches themselves. Their owners fix them by
re-rendering (this lane does not edit those branches):

- **#470**: `FAIL … its embedded base leg is not the base tip's`.
- **#471**: the same as #470, in addition to the 403.
- **#451**: `FAIL the canary's inlined org-ci jobs are not what org-ci.yml pins`.

The fix for all three is `python3 tools/promotion_canary.py render [--base origin/main]`.

## Fix (shared owner: `tools/promotion_canary.py`)

`resolve()` now reads the branch head with `git ls-remote --exit-code
https://github.com/<repo>.git refs/heads/<branch>` instead of the REST commits
endpoint. It keeps everything else the same:

- the same credential;
- the same `contents: read` scope;
- the same token choice (`L9_CANARY_PRIVATE_TOKEN` for a private entry,
  `L9_CANARY_TOKEN` otherwise).

The change has three effects:

- Git's smart-HTTP transport does not draw on the REST API budget. Of the 100
  most recent l9-ci-core runs created 20:15–21:30Z, no failed job other than
  the canary plan reports a 403. That includes the jobs that read with this
  token over git (checkout-external, provision-sdk). The scan is partial: one
  page, l9-ci-core only.
- The token reaches git only as `http.https://github.com/.extraheader` through
  `GIT_CONFIG_*`, never in argv or a URL. That is checkout-external's pattern.
- On a failure, the error names the git exit code and git's own stderr, with
  the token redacted. So a future 403 is reported with its real response line,
  not a bare `Forbidden`.

No workflow permission, secret or token scope changes.
`tools/nightly_sink.py` resolves through the same `resolve()`, so the nightly
plans move to git transport too.

## Regression tests

`tests/workflows/test_promotion_canary.py::ResolveTransportTests` checks five
things:

- the module makes no REST call (no `api.github.com`, no `urllib`);
- the private repository is read over git with the private token, carried only
  as an extraheader, and with both canary token variables stripped from git's
  environment;
- the public repository is read with the job token;
- a refusal is reported with the token, and its basic-auth encoding, redacted;
- only the exact ref counts, and a branch with option or revision syntax is
  refused.

A further test runs a real `git ls-remote` with github.com mapped to a local
repository, so no network is needed.

## Witness

The fix merged as eededd3a (#474).

- **Exercised witness:** on #474 at 63974a17 (the same code as main), `Plan
  promotion canary` changed `tools/promotion_canary.py` and so applied. It
  resolved every declared head over git, including the private
  `Quantum-L9/l9-ci-sdk@342f80b5`, with `L9_GITHUB_READ_TOKEN`. Plan run:
  [48204210155 / 147963870514](https://github.com/Quantum-L9/l9-ci-core/actions/runs/48204210155/job/147963870514).
  `Promotion canary (Core)` passed in the same run:
  [job 147973811374](https://github.com/Quantum-L9/l9-ci-core/actions/runs/48204210155/job/147973811374).
- **Post-merge pull request on main (this PR):** this PR changes only this
  document, which is not a canary path. Its plan therefore stops at "No canary
  path changed; the canary does not apply." and never calls `resolve()`. Its two
  canary checks show that the workflow runs on main's code. They do not exercise
  the 403 path.
- **Non-vacuous post-merge witness:** a `workflow_dispatch` of
  `promotion-canary.yml` on main runs `plan --force`, which resolves every leg.
  It has **NOT RUN**.

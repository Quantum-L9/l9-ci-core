# NIGHTLY-SINK-PRIVATE — the nightly sink cannot plan once Cursor-Governance is private (campaign cic-convergence-12-10)

Brief-SHA256: 8f3c8efc127fe39b54104ccc31e5c026f7d911a7d99be86b4618e118644ad7e9
(sha256 of the brief's text from `Brief-Kind: builder` through its STAND-DOWN
section, as dispatched to this lane.)

Lane repository: `Quantum-L9/l9-ci-core`, base `main` @ `56e9c493`.
Authority: `l9.projection/coding-agent-execution@1`, bundle `acbd296b0714`,
`Quantum-L9/.github` @ `8dfbd788` (ADMITTED_AND_CURRENT).

## Write paths (named before editing)

- `.l9/promotion-canary.json`: the declaration. `Quantum-L9/Cursor-Governance`
  goes from `"private": false` to `"private": true`.
- `tests/workflows/test_promotion_canary.py`: that declaration's tests.
- This file.

No tool or generated workflow changes. `private` is read at run time
(`tools/promotion_canary.py` `resolve`, and the `matrix.private` expression in
the rendered workflows), so nothing needs to be re-rendered.

## Failure

Run 48748686132 (schedule 2026-12-11T08:51Z), job "Plan the nightly sink",
step "Resolve each repository's main head":

```
2026-12-11T08:51:58.6277119Z ##[error]nightly sink: cannot resolve Quantum-L9/Cursor-Governance@main: git ls-remote exited 128: remote: Repository not found.
```

The 12-10 08:53Z schedule's plan (run 48508904847, job 149021787447) resolved
the same entry with the same token: `Quantum-L9/Cursor-Governance@fc8c0d2340a7…`.

## Mechanism (Core `main` @ `56e9c493`)

1. `.l9/promotion-canary.json:5-7` declares Cursor-Governance `"private": false`.
2. `nightly-sink.yml:61-62` gives the plan step two tokens:
   `L9_CANARY_TOKEN: github.token` and `L9_CANARY_PRIVATE_TOKEN:
   secrets.L9_GITHUB_READ_TOKEN`.
3. `tools/nightly_sink.py:2377-2402` `plan_matrix` calls
   `promotion_canary.resolve` for every entry with `nightly` true.
4. `tools/promotion_canary.py:1648-1657` `resolve` chooses
   `L9_CANARY_PRIVATE_TOKEN` only when `entry["private"]` is true, otherwise
   `L9_CANARY_TOKEN`. `ls_remote` (`:1606-1645`) runs `git ls-remote` with that
   token.
5. A workflow's `github.token` reads its own repository. Core is public. A
   public repository can be read with any token, and a private one other than
   Core cannot be read with Core's `github.token`. Git answers "Repository not
   found" for a private repository the token cannot see.

Cursor-Governance is now private (REST `GET /repos/Quantum-L9/Cursor-Governance`:
`private: true`, `visibility: private`, `updated_at: 2026-12-11T06:57:14Z`).
The 12-10 08:53Z resolution with `github.token` means the repository was
readable by that token then. Its `updated_at` moved at 06:57:14Z on 12-11
without a push, between the last good plan and the first failed one. Whether
that change was the visibility flip itself is not readable from REST. It is the
consistent explanation.

## Consumers of the entry

Every reader of `entry["private"]` for Cursor-Governance:

| Consumer | Where | What `private: false` did for Cursor-Governance |
|---|---|---|
| Nightly sink, plan | `nightly-sink.yml:57-66` → `nightly_sink.py:2398` → `promotion_canary.py:1654-1656` | resolved with `github.token`, fails now (run 48748686132) |
| Nightly sink, leg checkout | `nightly-sink.yml:162` (`matrix.private && secrets.L9_GITHUB_READ_TOKEN \|\| github.token`) | would check out with `github.token` |
| Nightly sink, Biome scope | `nightly-sink.yml:876` (same expression) | same |
| Nightly full suite, plan and legs | `nightly-full-suite.yml:46-54` (`nightly_sink.py plan`), `:94` | same plan path. The next schedule fails at plan too. |
| Promotion canary, plan | `promotion-canary.yml:69` → `promotion_canary.py:1743` | latent. A Core pull request that changes the required check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`) would fail its plan on this entry. Text-only pull requests skip the plan, so it has not fired yet (e.g. run 48747909850: plan `skipped`). |
| Promotion canary, legs | `promotion-canary.yml:102,584,1015,1204,1452,1741,2157,2474,2495,3120,3970` | same expression as the sink legs |

The sink's App token is unaffected by the flag: `nightly-sink.yml:2489-2500`
mints `actions/create-github-app-token` for `repositories: matrix.name`
whatever `private` says.

## What `private: true` needs (operator checks, not probed here)

No secret or token was read, printed or tested in this lane.

1. `L9_GITHUB_READ_TOKEN` (organization secret, a fine-grained personal token)
   must have Contents: read on `Quantum-L9/Cursor-Governance`. Check: the token
   owner's GitHub Settings → Developer settings → Personal access tokens →
   Fine-grained tokens → this token → Repository access. Also check that the
   organization secret is available to `l9-ci-core`: Organization Settings →
   Secrets and variables → Actions → `L9_GITHUB_READ_TOKEN` → Repository access.
2. The `l9-nightly-dispatch` App installation (`vars.L9_NIGHTLY_APP_ID`) must
   include Cursor-Governance. It did on 12-10 (that night's Cursor-Governance leg
   uploaded every category). Check: Organization Settings → GitHub Apps →
   `l9-nightly-dispatch` → Configure → Repository access.

## Other declared repositories

| Repository | Declared | Observed | Agrees |
|---|---|---|---|
| Cursor-Governance | false (fixed to true) | private (REST) | fixed here |
| Cognitive.Engine.Graphs | false | public (session git proxy: anonymous read) | yes |
| Enrichment.Inference.Engine | false | public (session git proxy) | yes |
| l9-ci-sdk | true | public per the session git proxy; private per AGENTS.md §27. REST not readable from this session. | UNKNOWN. A public repository declared `true` still resolves, so this direction does not break the night. Not changed. |
| l9-ci-core | false | public (REST) | yes |
| .github | false, `nightly: false` | not readable over REST from this session | UNKNOWN |

## Regression test, and why no existing check fired

`load_declaration` (`promotion_canary.py:1469-1503`) validates only shape and
types. `DeclarationTests.test_the_committed_declaration` pinned the private set
to `{l9-ci-sdk}`, so it checked the file against itself and could not see a
visibility change. No Core check compares a declaration with live visibility.
A plan-time REST visibility read with `github.token` cannot tell a private
repository from a missing one (both are 404).

Added in `tests/workflows/test_promotion_canary.py`:

- `DeclarationTests.KNOWN_PRIVATE`: repositories observed private, with the
  date and evidence. `test_a_known_private_repository_is_declared_private`
  fails when any of them is declared `private: false`. Only that direction is
  pinned, because it is the one that breaks.
- `test_the_committed_declaration` now expects
  `{Cursor-Governance, l9-ci-sdk}`.
- `PlanTests.test_the_private_repository_is_resolved_with_the_private_token`
  also asserts Cursor-Governance resolves with `L9_CANARY_PRIVATE_TOKEN`.

At base `56e9c493` the three fail. With the declaration fixed, both
`tests/workflows/test_promotion_canary.py` and `tests/tools/test_nightly_sink.py`
pass (261 passed, 1 skipped: no bandit executable on PATH, unrelated).

## Separate nightly failures (not fixed here)

- 12-09 and 12-10 legs: `l9-ci-core` and `l9-ci-sdk` "Upload SARIF" (CodeQL
  default setup enabled), and Cognitive.Engine.Graphs and Cursor-Governance
  ratchet rises. Root causes and owners are in `L1-CORE-SINK.md` (#527, merged
  2026-12-10 18:52Z).
- 12-10 19:47Z dispatches 48632258299 (`l9-ci-sdk`) and 48632251921
  (`l9-ci-core`): plan succeeded (single-repository plans never resolve
  Cursor-Governance). Both legs failed at "Upload SARIF" with the post-#527
  message, "code scanning refused the CodeQL upload(s) codeql-actions … default
  setup is enabled". This is the operator step (c) in `docs/codeql-check.md`,
  and it is unrelated to this lane.

## Proof after merge

The CTO asks for a `nightly-sink` dispatch with
`repository=Quantum-L9/Cursor-Governance`. Acceptance: the plan job resolves
Cursor-Governance (record the run id). If the plan job instead fails with
"Repository not found" using the private token, the token's repository access
(operator check 1) is the gap.

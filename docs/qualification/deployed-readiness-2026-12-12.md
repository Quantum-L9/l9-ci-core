# Qualification: deployed-readiness bindings and `l9.deployed.v1` (2026-12-12)

Lane `CIA-DEPLOYED-READINESS-QUALIFICATION` (campaign `ci-autonomy-12-11`, master M-ASN-CI-179).
Operator: "Fully test: Consumer bindings can now follow what is actually deployed. Core #552
introduces deployed-readiness version resolution and an l9.deployed.v1 event contract. Before I
authorize org wide rollout."

This is a qualification report, not a rollout: no consumer's `.l9/bindings.yaml` was changed, nothing
was pushed to any consumer, and no pull request was opened outside this one.

**Verdict: NOT READY** for org-wide rollout today. The engine (Core `main` at `39f4fd5`, #552–#554)
qualifies on every case that could be run here. The wiring around it is not live: conditions C1–C4
(§6) block a rollout. Once they are met it becomes READY-WITH-CONDITIONS C5–C8.

Evidence: the transcripts are beside this file in `deployed-readiness-2026-12-12/evidence/00–05`
(verbatim; `$QUAL` stands for the session scratch directory). The harness that produced them is test
tooling, kept with the tests: `tests/bindings/qualification/qualify.py`, `negatives.sh` and
`variants.sh`. Every claim below cites a transcript.

## 0. How it was run, and what this environment cannot do

* Engine: Core `39f4fd5` (main, includes #552, #553, #554) plus this lane's two fixes (§4).
* Consumer: a fresh clone of `Quantum-L9/Cursor-Governance` `main` `b04578e`, read-only.
* `qualify.py` runs the engine's own code (`tools.l9_bindings`). It replaces only `converge._pr` and
  `converge._auto_merge` with recorders, so it never opens a PR. With `--transport curl` it also
  replaces the readiness *byte transfer*, for the reason below.
* **This sandbox reaches the internet only through an HTTPS proxy on `127.0.0.1`.** The engine's
  readiness read checks the *connected* peer address (rebinding defence, #553). Through a proxy that
  peer is the proxy, so the native read is refused here (evidence/04, and finding F3).
  `--transport curl` keeps the engine's pre-connect address check (`readiness.check_host`, real DNS),
  its HTTPS-only rule, its 200-only rule, its deadline and its body cap, and moves the bytes with curl
  through the proxy. Everything after the bytes is the engine's own code.
* **This session's GitHub gateway refuses REST for repositories not attached to it**, and attaching
  `l9-graphiti-memory` for REST needs push credentials. That was raised to the CTO and not granted
  before this report closed. `fetch_identity` (the release-identity read over
  `api.github.com/.../releases/tags/v<version>`) therefore returns HTTP 403 here (evidence/00, last
  block). Every step **before** release identity ran live. The live steps **from** release identity on
  (drift against the pin, refresh, PR path) are **NOT RUN** live (§1.3). The same code path is
  exercised end to end against a fixture by `FollowDeployedConvergeTests` (evidence/05).

## 1. Live end to end on one existing consumer (Cursor-Governance)

### 1.1 Facts, verified rather than assumed (evidence/00-facts.txt)

| Claim in the brief | Verified | Evidence |
|---|---|---|
| CG #2020 (MEM-FOLLOW-DEPLOYED) declared a deployed-readiness binding for Memory | Yes. Merged (`5fd26a14d`). CG main's `.l9/bindings.yaml` binding `memory` carries `version_source: {kind: deployed-readiness, url: https://memory.quantumaipartners.com/readyz, field: package_version, environment: production}` | 00 |
| Memory's C1 `/readyz` returns `package_version` | Yes. `{"package_version":"3.4.8","status":"complete","checked_at":"2026-12-12T02:23:20Z"}` | 00 |
| CG pins 3.4.8 | Yes. `memory-binding.json` `expected_package_version` 3.4.8, `source.ref` `493cd290…`, `memory_tag` v3.4.8; `uv.lock` specifier `==3.4.8` (both pins) | 00 |
| v3.4.8 is a published release | Tag yes: `refs/tags/v3.4.8` peels to `493cd2903fc1567eb93fe136523cde82ffd19245`, which equals CG's `source.ref`. Release object: not readable here (403, §0) | 00 |

### 1.2 The engine's plan, run for real (evidence/01, 03, 04)

`qualify.py --transport curl plan <CG main>` (02:19:30Z):

* readiness read live → `3.4.8` (the field parsed and validated by the engine);
* resolved to tag `v3.4.8` in channel `v3` by `git ls-remote` (live);
* then `blocked: GET https://api.github.com/repos/Quantum-L9/l9-graphiti-memory/releases/tags/v3.4.8 failed with HTTP 403`
  (the session gateway, §0), exit 2.

So the live resolved version is **3.4.8 = CG's pin**. Deployed equals pinned, so the expected verdict on
a runner that can read the release is **converged, no PR**. That last step is the NOT RUN part
(§1.3). With the native transport the same run stops one step earlier, at the proxy (evidence/04;
F3 and D1).

### 1.3 The PR path against live readiness: NOT RUN live

The brief asks for a controlled real converge of a consumer one version behind while it reads the live
readiness. The fixture is ready. CG main with its three pin carriers taken from `5873b10` (the parent of
CG #2017, which pinned 3.4.7: `memory-binding.json` 3.4.7 / `f7e3df4f…`, `pyproject.toml`
`==3.4.7`, `uv.lock` 3.4.7 from PyPI). The harness runs it with `qualify.py --transport curl converge
<fixture>`, against a local bare `origin` with recorded PRs. It could not complete here because
release identity is unreadable (§0). The verdict therefore does not rest on it. Instead:

* The code path (drift → refresh → lock read-back → field rewrite → branch → commit → push → PR
  body, `auto_merge` not called) is exercised end to end against a git fixture by
  `FollowDeployedConvergeTests.test_the_existing_coupled_path_moves_every_carrier_to_the_deployed_release`
  and its siblings (evidence/05, all OK).
* Run it live on any runner with GitHub API access (a GitHub-hosted runner has no proxy, so the
  native transport also works there):
  `python3 tests/bindings/qualification/qualify.py converge <fixture>`.

### 1.4 The `l9.deployed.v1` event path

* **Producer.** `l9-deploy` `main` (`a172518`) contains no `l9.deployed` anywhere (`matches=0`,
  evidence/00). Lane L-D is open as **l9-deploy #119** (`1d6ac80f`, not merged). It vendors Core's schema
  byte for byte, sends after the post-deploy readiness check, takes `environment` from the deploy
  receipt (`production` / `staging`), and dispatches to `Quantum-L9/l9-repo-template`. **Producer half
  pending L-D (#119).**
* **Receiver.** Nothing receives it today. `l9-repo-template` `binding-schedule.yml` triggers only on
  `schedule` and `workflow_dispatch` (no `repository_dispatch`), and Core's reusable
  `binding-converge.yml` has no event input (`grep -c event` → 0). The engine's `--event` exists only
  on the CLI (gap G2, condition C3).
* **Consumer side, exercised** (evidence/03): `plan --event` fed on stdin:

| Event | Verdict text | Exit |
|---|---|---|
| valid, `production`, 3.4.8 (= live) | selected, readiness agreed, then the §0 release-identity 403 | 2 |
| version 3.4.7 ≠ live | `the l9.deployed.v1 event says 3.4.7 is deployed, but https://memory.quantumaipartners.com/readyz package_version reports a different version` | 2 |
| environment `c1` (CG declares `production`) | `[]`, nothing selected, silent | 0 |
| tag ≠ v<version>, unknown key, wrong type, bad digest (webhook form) | `client_payload.tag is 'v3.4.7', not 'v3.4.8'` / `unknown key(s) ['signature']` / `event type is 'l9.release.requested.v2', not 'l9.deployed.v1'` / `client_payload.image_digest is 'sha256:abc'` | 1 |

## 2. Negative and edge cases, run for real

Transport column: *engine* = the engine's own code with real DNS (no mocks); *curl* = §0 transport
against a real endpoint; *unit* = the engine with a stubbed socket (evidence/05). The stub is used only
where a real endpoint for the case could not be reached from here.

| # | Case | How | Observed verdict text | Pass |
|---|---|---|---|---|
| 1 | readiness unreachable (NXDOMAIN) | engine | `https://readyz.does-not-exist.invalid/readyz: readyz.does-not-exist.invalid does not resolve ([Errno -2] Name or service not known)` | ✅ |
| 2 | overall deadline | engine, live host, `--deadline 0.001` | `GET https://memory.quantumaipartners.com/readyz did not complete within 0.001 s` | ✅ |
| 2b | overall deadline vs a body that trickles | unit `test_one_deadline_bounds_the_whole_request` | `did not complete within 0.2 s`, returns < 2 s | ✅ |
| 3 | non-200 | curl, live host `/does-not-exist` | `GET … ended with HTTP 404, not 200` | ✅ |
| 3b | 2xx other than 200 | unit `test_a_non_200_final_status_is_refused` (201/204/206) | `HTTP 204, not 200` | ✅ |
| 4 | malformed JSON | curl, `https://www.example.com/` (HTML) | `https://www.example.com/ did not return JSON` | ✅ |
| 5 | field missing | curl, live readyz, field `no_such_field` | `… reports no no_such_field` | ✅ |
| 6 | field not a version | curl, live readyz, field `status` (`complete`) | `… status is not a MAJOR.MINOR.PATCH version` | ✅ |
| 7 | field not a string | curl, live readyz, field `store.healthy` (`true`) | `… store.healthy is not a string` | ✅ |
| 8 | event fails schema | engine, stdin | see §1.4 table, exit 1 | ✅ |
| 9 | event version ≠ live readiness | engine + live readiness | `… reports a different version` | ✅ |
| 10 | deployed version not a published release | curl, live readyz, field `schema_version` (`2.2.0`) | `Quantum-L9/l9-graphiti-memory channel v3 holds no release for the version https://memory.quantumaipartners.com/readyz reports in schema_version` | ✅ |
| 11 | deployed OLDER than the pin (rollback) | unit `test_a_rollback_on_the_deployment_is_followed_down` (fixture: pin 3.4.7, readiness 3.4.6) | `proposed`, current 3.4.7 → target 3.4.6, PR `chore(binding): memory -> 3.4.6`, lock 3.4.6. Allowed and reported, as the operator ruled | ✅ (live: NOT RUN, §0) |
| 12 | SSRF first URL: 127.0.0.1, 10.0.0.1, 169.254.169.254, 100.64.0.1, [64:ff9b::a00:1], [::1], [fe80::1], [fc00::1], [fd12:3456::1], 224.0.0.1, [ff02::1], [::ffff:127.0.0.1], 0.0.0.0, `localhost` | engine | e.g. `https://169.254.169.254/readyz: 169.254.169.254 resolves to 169.254.169.254, which is a link-local address`; `localhost resolves to 127.0.0.1, which is a loopback address` (all 14 refused, evidence/02) | ✅ |
| 13 | SSRF redirect target, each class above + `localhost` | engine (`_HttpsOnlyRedirect`, real resolution) | e.g. `the redirect target of https://memory.quantumaipartners.com/readyz resolves to an address that is a NAT64 address`. Target never echoed (all 11 refused) | ✅ |
| 14 | `http://` URL / redirect to `http://` | engine | `http://… is not an https:// URL` / `https://… redirected off HTTPS` | ✅ |
| 14b | control: redirect to a public https host | engine | `FOLLOWED` | ✅ |
| 15 | readiness value or body echoed in verdicts | unit `test_errors_name_the_field_never_its_value_or_the_body`, `test_a_blocked_verdict_never_echoes_the_readiness_value` | neither echoed | ✅ |
| 16 | stale or replayed event | engine: a replayed 3.4.5 event | blocked by the live-readiness cross-check (`reports a different version`). **No staleness check exists**: finding F5 | finding |
| 17 | unsigned event | analysis | finding F6 | finding |

## 3. Contract: `l9.deployed.v1`

The exact contract the sender (L-D, l9-deploy #119) must meet. The consumer reads nothing else.

| Item | Value |
|---|---|
| Transport | `POST /repos/{receiver}/dispatches` (`repository_dispatch`) |
| Receiver | `Quantum-L9/l9-repo-template`, the repository that runs binding convergence with the repo-birth App. It does not yet receive (C3) |
| `event_type` | `l9.deployed.v1` (exact) |
| `client_payload` | exactly these six keys, no others: `source_kind` = `"deployed"`; `repository` = `owner/name` of the deployed producer; `version` = `MAJOR.MINOR.PATCH` that **the producer's readiness endpoint reported** after the deploy; `tag` = `"v" + version`; `image_digest` = `sha256:<64 lowercase hex>`; `environment` = the l9-deploy target name exactly as consumers declare it in `version_source.environment` (today `production` or `staging`) |
| Schema | `.l9/deployed-event.schema.json` (closed; `additionalProperties: false` at both levels) |
| Consumer | `tools/l9_bindings/event.py` `parse` also accepts the delivered webhook form (`action` instead of `event_type`, and other top-level webhook keys ignored), so a receiver passes `< "$GITHUB_EVENT_PATH"` unchanged |

Verified (evidence/05, `DeployedEventTests`): the schema validates the contract sample; the parser's
key set equals the schema's `properties` and `required` sets; `additionalProperties` is false; and on
nine sender-shaped samples (production, staging, `c1` label, another producer, major bump, uppercase
digest, prerelease, numeric version, empty environment) schema and parser give the same verdict.

Contract defect (G4): the schema's `environment` description says "e.g. c1 or c1-staging". l9-deploy's
targets are `production` and `staging`, and CG declares `production`. A sender that followed the
description would be silently ignored (§1.4, row `c1`). It should be corrected together with #119's
vendored copy and pin (C4). It is not changed in this lane because #119 pins those bytes.

## 4. Defects fixed in this lane (with tests)

| | Defect | Fix | Test |
|---|---|---|---|
| D1 | Through an HTTPS proxy the refusal named the proxy as the readiness host: `127.0.0.1 connected to 127.0.0.1, which is a loopback address` (evidence/04, first run) | `_PublicHTTPSConnection.connect` detects the tunnel and says so: `memory.quantumaipartners.com was reached through an HTTPS proxy at 127.0.0.1, which is a loopback address; a readiness read through a proxy cannot verify the host's address and is refused`. Still fail-closed | `test_a_read_through_a_proxy_names_the_proxy_not_the_host` |
| D2 | `is a unspecified address` | article chosen by the reason | `test_reasons_read_as_english` |

Plus two contract tests (§3): `test_the_parser_and_the_schema_name_the_same_payload_fields` and
`test_sample_producer_payloads_agree_with_the_parser`.

## 5. Findings (design gaps; recommendations, not code)

| | Finding | Severity | Recommendation |
|---|---|---|---|
| F1 | **The production scheduler cannot read CG's binding.** `l9-repo-template` `binding-schedule.yml` pins Core `00762ed` (#547), which predates #552. Run against CG main, that engine exits 1: `bindings[0]: names unknown key(s) ['version_source']` (evidence/00). No scheduled or dispatched run has happened since #552 merged (last run 2026-12-11T19:48Z), so this has not fired yet. It will at the next 06:41Z run, and CG's memory binding will stop converging entirely | **blocking** | Advance the template's `uses:`/`core-ref` pin to a Core commit containing #552–#554 (today `39f4fd5` or this PR's merge). That is the template's lane |
| F2 | No producer emits `l9.deployed.v1` on `main` | blocking for the event path only | Land L-D (l9-deploy #119) |
| F3 | The engine refuses every readiness read made through an HTTPS proxy (the connected peer is the proxy) | condition | GitHub-hosted runners have no proxy, so production convergence is unaffected. If a self-hosted or proxied runner must converge, decide explicitly: keep fail-closed (D1 now says why), or trust the pre-connect DNS check alone when tunnelling. Do not weaken it silently |
| F4 | An event that selects no binding (wrong environment label, a producer nobody follows) exits 0 with `[]` (or one stdout line) | low | Have the receiver log a warning naming the event's repository and environment, so a sender mislabel is visible |
| F5 | **No staleness or replay check.** The event carries no timestamp or nonce, and the engine checks no age | condition | Impact is bounded today: every event is re-verified against live readiness, so a replayed event can only re-run a converge toward the version that is deployed *now* (an older replay is blocked: row 16). Proposed fix: add `deployed_at` (RFC 3339) to the payload; the engine refuses an event older than N minutes, or older than the readiness `checked_at` minus a skew bound; plus an idempotency key (`deploy run id`) the receiver dedupes |
| F6 | **Unsigned event.** Nothing in the payload authenticates the sender. Today authenticity is only that `repository_dispatch` needs a token with `contents: write` on the receiver | condition | Adequate for *integrity of the outcome*: the event can only select bindings and ask "re-check now". The version comes from live readiness, and the release from the producer's tag and release identity, so a forged event cannot move a pin to an undeployed or unpublished version. Not adequate for *who may trigger*: anyone holding such a token can trigger converge runs. Proposed fix: the receiver accepts the dispatch only when `github.event.sender` is the l9-deploy App identity, or an HMAC over the payload with a shared secret verified in the receiver before the engine runs |
| F7 | The live run needs release-identity REST access the qualifying session did not have | process | Re-run §1.3 on a GitHub-hosted runner as part of C1 sign-off |

## 6. Verdict

**NOT READY** for org-wide rollout. The engine is ready; the rollout path is not.

Blocking conditions (all must hold before rollout):

* **C1** The binding scheduler runs a Core commit with #552–#554 (F1); verified by a `binding-schedule`
  run whose CG plan reports `memory converged 3.4.8 -> 3.4.8`.
* **C2** §1.3 run live on a GitHub-hosted runner: the CG fixture one version behind produces a branch
  `l9/binding/memory/3.4.8` whose diff moves `memory-binding.json`, `pyproject.toml` and `uv.lock`
  together, with `auto_merge` off (F7).
* **C3** A receiver exists: `l9-repo-template` accepts `repository_dispatch: [l9.deployed.v1]`, and
  Core's `binding-converge.yml` passes the event to `converge --event` (G2). Until then the scheduled
  poll is the only path, which is acceptable for a poll-only rollout.
* **C4** The schema's `environment` description names l9-deploy's real targets (G4), changed together
  with l9-deploy #119's vendored copy and pin.

Conditions that make it READY-WITH-CONDITIONS once C1–C4 hold:

* **C5** L-D (l9-deploy #119) merged and one real producer → receiver → consumer run recorded (F2).
* **C6** A sender-authentication decision (F6) and a staleness/idempotency decision (F5) recorded.
  Both are bounded today by the live-readiness cross-check; neither may be skipped silently.
* **C7** The proxy policy decided (F3).
* **C8** A receiver warning for events that select nothing (F4).

Downgrade-on-rollback is intended and qualified (row 11).

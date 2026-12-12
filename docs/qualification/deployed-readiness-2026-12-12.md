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
(verbatim; `$QUAL` stands for the session scratch directory). The harness that produced them
(`qualify.py`, `negatives.sh`, `variants.sh`, run as `tests/bindings/qualification/…`) is reproduced
verbatim in Appendix A. Every claim below cites a transcript.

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
  `python3 tests/bindings/qualification/qualify.py converge <fixture>` (harness: Appendix A).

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

## Appendix A. The harness, verbatim

The commands above ran these three files from a Core checkout as `tests/bindings/qualification/` (run from the checkout root; `qualify.py` imports `tools.l9_bindings` from there). They are kept here rather than in the tree, because they are one-off qualification tooling, not product code or a recurring test. To re-run: save each block under that path in a Core checkout.

### A.1 `qualify.py`

```python
"""Qualification harness for deployed-readiness bindings (CIA-DEPLOYED-READINESS-QUALIFICATION).

Runs the real engine (``tools.l9_bindings``) against real inputs and prints what it
decides. It changes nothing outside the directories it is given: it opens no pull
request (``converge._pr`` and ``converge._auto_merge`` are replaced by recorders) and
pushes only to a local bare ``origin`` it creates itself.

Transport. The readiness read is the one thing the harness may replace, and only with
``--transport curl``: the engine's HTTPS read verifies the *connected* address, and a
sandbox that reaches the internet only through a local HTTPS proxy connects to that
proxy (127.0.0.1), which the engine refuses (see the report, finding F3). The curl
transport keeps the engine's own pre-connect address check (``readiness.check_host``,
real DNS), its 200-only rule, its deadline and its body cap, and moves the bytes with
curl through the sandbox proxy. Every other step (version parsing, release lookup by
``git ls-remote``, release identity over the GitHub REST API, drift, refresh, lock
read-back, field rewrite, branch, commit, push) is the engine's own code.

Usage (from the Core checkout root):

  python3 tests/bindings/qualification/qualify.py \
      [--transport engine|curl] plan <consumer> [--event <file>]
  python3 tests/bindings/qualification/qualify.py \
      [--transport engine|curl] converge <consumer>
  python3 tests/bindings/qualification/qualify.py \
      readiness <url> [--deadline S]
  python3 tests/bindings/qualification/qualify.py \
      redirect <from-url> <to-url>
"""

from __future__ import annotations

import argparse
import io
import json
import pathlib
import subprocess
import sys
import tempfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.l9_bindings import converge, readiness  # noqa: E402


def curl_fetch(url: str, deadline: float = readiness.TIMEOUT_SECONDS) -> bytes:
    """The engine's read, with curl moving the bytes through the sandbox proxy."""
    if not url.startswith("https://"):
        raise readiness.ReadinessError(f"{url} is not an https:// URL")
    readiness.check_host(url)
    with tempfile.NamedTemporaryFile() as body:
        result = subprocess.run(
            [
                "curl",
                "-sS",
                "--proto",
                "=https",
                "--max-time",
                f"{deadline:g}",
                "--max-filesize",
                str(readiness.MAX_BYTES),
                "-o",
                body.name,
                "-w",
                "%{http_code}",
                "-H",
                "Accept: application/json",
                url,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise readiness.ReadinessError(
                f"GET {url} failed: curl exit {result.returncode}"
            )
        status = result.stdout.strip()
        if status != "200":
            raise readiness.ReadinessError(
                f"GET {url} ended with HTTP {status}, not 200"
            )
        return pathlib.Path(body.name).read_bytes()


def _git(cwd: pathlib.Path, *arguments: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=qualify",
            "-c",
            "user.email=qualify@invalid",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _run_main(argv: list[str], stdin_text: str) -> int:
    with mock.patch.object(sys, "stdin", io.StringIO(stdin_text)):
        return converge.main(argv)


def plan(consumer: pathlib.Path, event: pathlib.Path | None) -> int:
    argv = ["--workspace", str(consumer), "--token", "placeholder", "plan", "--json"]
    stdin_text = ""
    if event is not None:
        argv.append("--event")
        stdin_text = event.read_text(encoding="utf-8")
    code = _run_main(argv, stdin_text)
    print(f"exit={code}")
    return code


def converge_fixture(consumer: pathlib.Path) -> int:
    """Converge a consumer for real against a local bare origin; no PR is opened."""
    origin = consumer.parent / f"{consumer.name}-origin.git"
    _git(
        consumer.parent,
        "init",
        "--quiet",
        "--bare",
        "--initial-branch=main",
        str(origin),
    )
    _git(consumer, "remote", "remove", "origin")
    _git(consumer, "remote", "add", "origin", str(origin))
    _git(consumer, "push", "--quiet", "origin", "HEAD:refs/heads/main")
    pulls: list[dict[str, object]] = []

    def record_pr(repository, token, branch, base, title, body):  # type: ignore[no-untyped-def]
        pulls.append(
            {
                "repository": repository,
                "branch": branch,
                "base": base,
                "title": title,
                "body": body,
            }
        )
        return {"number": 0, "node_id": "RECORDED-NOT-OPENED"}

    merges: list[str] = []
    with (
        mock.patch.object(converge, "_pr", record_pr),
        mock.patch.object(converge, "_auto_merge", lambda *a: merges.append("called")),
    ):
        code = _run_main(
            [
                "--workspace",
                str(consumer),
                "--token",
                "placeholder",
                "converge",
                "--json",
            ],
            "",
        )
    print(f"exit={code}")
    print(
        f"pull_requests_recorded={len(pulls)} (none opened) auto_merge_calls={len(merges)}"
    )
    for pull in pulls:
        print(json.dumps({k: v for k, v in pull.items() if k != "body"}))
        print("--- PR body ---")
        print(pull["body"])
    branches = _git(origin, "for-each-ref", "--format=%(refname)").split()
    print(f"origin refs: {branches}")
    for ref in branches:
        if ref.startswith("refs/heads/l9/binding/"):
            name = ref.removeprefix("refs/heads/")
            print(f"--- diff main..{name} (stat) ---")
            print(_git(consumer, "diff", "--stat", f"main..{name}"))
            print(f"--- diff main..{name} (pins) ---")
            print(
                _git(
                    consumer,
                    "diff",
                    "-U0",
                    f"main..{name}",
                    "--",
                    "ops/config/memory-binding.json",
                    "pyproject.toml",
                )
            )
            lock = _git(consumer, "diff", "-U2", f"main..{name}", "--", "uv.lock")
            print("--- uv.lock hunk for l9-graphite-memory ---")
            keep = False
            for line in lock.splitlines():
                if 'name = "l9-graphite-memory"' in line:
                    keep = True
                if keep:
                    print(line)
                    if line.startswith(("+wheels", " wheels", "+sdist", " sdist")):
                        keep = False
    return code


def read(url: str, deadline: float) -> int:
    try:
        body = readiness.fetch(url, deadline=deadline)
    except readiness.ReadinessError as error:
        print(f"REFUSED: {error}")
        return 2
    print(f"OK: {len(body)} bytes")
    return 0


def redirect(source: str, target: str) -> int:
    handler = readiness._HttpsOnlyRedirect()
    try:
        handler.redirect_request(
            readiness.urllib.request.Request(source), None, 302, "Found", {}, target
        )
    except readiness.ReadinessError as error:
        print(f"REFUSED: {error}")
        return 2
    print("FOLLOWED")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=("engine", "curl"), default="engine")
    stages = parser.add_subparsers(dest="stage", required=True)
    p = stages.add_parser("plan")
    p.add_argument("consumer", type=pathlib.Path)
    p.add_argument("--event", type=pathlib.Path, default=None)
    c = stages.add_parser("converge")
    c.add_argument("consumer", type=pathlib.Path)
    r = stages.add_parser("readiness")
    r.add_argument("url")
    r.add_argument("--deadline", type=float, default=readiness.TIMEOUT_SECONDS)
    d = stages.add_parser("redirect")
    d.add_argument("source")
    d.add_argument("target")
    arguments = parser.parse_args()
    patch = (
        mock.patch.object(readiness, "fetch", curl_fetch)
        if arguments.transport == "curl"
        else mock.patch.object(readiness, "fetch", readiness.fetch)
    )
    with patch:
        if arguments.stage == "plan":
            return plan(arguments.consumer, arguments.event)
        if arguments.stage == "converge":
            return converge_fixture(arguments.consumer)
        if arguments.stage == "readiness":
            return read(arguments.url, arguments.deadline)
        return redirect(arguments.source, arguments.target)


if __name__ == "__main__":
    sys.exit(main())
```

### A.2 `negatives.sh`

```bash
#!/usr/bin/env bash
# Negative and SSRF cases, run for real against the engine (no mocks).
# Usage: negatives.sh <core-checkout> <python>
set -u
CORE="$1"; PY="$2"; Q="$CORE/tests/bindings/qualification/qualify.py"
run() { # label, args...
  local label="$1"; shift
  printf '### %s\n$ qualify.py %s\n' "$label" "$*"
  ( cd "$CORE" && "$PY" "$Q" "$@" 2>&1 ); echo "exit=$?"; echo
}
echo "date: $(date -u +%FT%TZ)"; echo
# Unreachable / deadline
run "unreachable host (NXDOMAIN)" readiness https://readyz.does-not-exist.invalid/readyz
run "overall deadline (0.001 s) on the live endpoint" readiness https://memory.quantumaipartners.com/readyz --deadline 0.001
run "plain http URL" readiness http://memory.quantumaipartners.com/readyz
# SSRF: first URL, real DNS / literal resolution through readiness.check_host
for host in 127.0.0.1 10.0.0.1 169.254.169.254 100.64.0.1 "[64:ff9b::a00:1]" "[::1]" "[fe80::1]" "[fc00::1]" "[fd12:3456::1]" 224.0.0.1 "[ff02::1]" "[::ffff:127.0.0.1]" 0.0.0.0 localhost; do
  run "SSRF first URL https://$host/readyz" readiness "https://$host/readyz"
done
# SSRF: redirect target (Location) for each class, plus a downgrade to http
for host in 127.0.0.1 10.0.0.1 169.254.169.254 100.64.0.1 "[64:ff9b::a00:1]" "[::1]" "[fe80::1]" "[fc00::1]" 224.0.0.1 "[ff02::1]" localhost; do
  run "SSRF redirect to https://$host/x" redirect https://memory.quantumaipartners.com/readyz "https://$host/x"
done
run "redirect downgrade to http" redirect https://memory.quantumaipartners.com/readyz http://memory.quantumaipartners.com/readyz
run "redirect to a public https host (control: followed)" redirect https://memory.quantumaipartners.com/readyz https://memory.quantumaipartners.com/readyz
```

### A.3 `variants.sh`

```bash
#!/usr/bin/env bash
# Readiness-stage and event cases: real `plan` runs of the engine on copies of
# Cursor-Governance main whose version_source url/field point at real endpoints.
# Usage: variants.sh <core-checkout> <python> <cg-main> <workdir>
set -u
CORE="$1"; PY="$2"; CG="$3"; W="$4"
Q="$CORE/tests/bindings/qualification/qualify.py"
mkdir -p "$W"
variant() { # name url field
  local d="$W/$1"; rm -rf "$d"; mkdir -p "$d/.l9" "$d/ops/config"
  cp "$CG/ops/config/memory-binding.json" "$d/ops/config/"; cp "$CG/uv.lock" "$d/"
  sed -e "s#url: https://memory.quantumaipartners.com/readyz#url: $2#" \
      -e "s#field: package_version#field: $3#" "$CG/.l9/bindings.yaml" > "$d/.l9/bindings.yaml"
  grep -E "^      (url|field):" "$d/.l9/bindings.yaml" | sed 's/^ */    /'
}
plan() { # label dir [event-file]
  local label="$1" dir="$2"; shift 2
  printf '### %s\n' "$label"
  if [ $# -gt 0 ]; then
    printf '$ qualify.py --transport curl plan %s --event %s\n' "$dir" "$1"
    printf 'event: %s\n' "$(tr -d '\n' < "$1")"
    ( cd "$CORE" && "$PY" "$Q" --transport curl plan "$dir" --event "$1" 2>&1 )
  else
    printf '$ qualify.py --transport curl plan %s\n' "$dir"
    ( cd "$CORE" && "$PY" "$Q" --transport curl plan "$dir" 2>&1 )
  fi
  echo
}
echo "date: $(date -u +%FT%TZ)"; echo
echo "live readyz: $(curl -sS -m 10 https://memory.quantumaipartners.com/readyz | head -c 120)"; echo
variant non200 https://memory.quantumaipartners.com/does-not-exist package_version
plan "non-200 final status (404 from the live host)" "$W/non200"
variant notjson https://www.example.com/ package_version
plan "malformed JSON (HTML page)" "$W/notjson"
variant missing https://memory.quantumaipartners.com/readyz no_such_field
plan "field missing from the live readyz" "$W/missing"
variant notversion https://memory.quantumaipartners.com/readyz status
plan "field present but not a version (live status=complete)" "$W/notversion"
variant notstring https://memory.quantumaipartners.com/readyz store.healthy
plan "field present but not a string (live store.healthy=true)" "$W/notstring"
variant notag https://memory.quantumaipartners.com/readyz schema_version
plan "a version with no published release in channel v3 (live schema_version=2.2.0)" "$W/notag"
# Events, on CG main as declared (environment: production)
E="$W/events"; mkdir -p "$E"
ev() { # file version tag env [extra-json]
  printf '{"event_type":"l9.deployed.v1","client_payload":{"source_kind":"deployed","repository":"Quantum-L9/l9-graphiti-memory","version":"%s","tag":"%s","image_digest":"sha256:%s","environment":"%s"%s}}\n' \
    "$2" "$3" "$(printf 'e%.0s' $(seq 64))" "$4" "${5:-}" > "$E/$1"
}
ev valid.json 3.4.8 v3.4.8 production
ev mismatch.json 3.4.7 v3.4.7 production
ev replay-old.json 3.4.5 v3.4.5 production
ev env-c1.json 3.4.8 v3.4.8 c1
ev bad-tag.json 3.4.8 v3.4.7 production
ev extra-key.json 3.4.8 v3.4.8 production ',"signature":"x"'
printf '{"event_type":"l9.release.requested.v2","client_payload":{}}\n' > "$E/wrong-type.json"
printf '{"action":"l9.deployed.v1","client_payload":{"source_kind":"deployed","repository":"Quantum-L9/l9-graphiti-memory","version":"3.4.8","tag":"v3.4.8","image_digest":"sha256:abc","environment":"production"}}\n' > "$E/bad-digest-webhook.json"
plan "event: valid, matches live readiness (production)" "$CG" "$E/valid.json"
plan "event: version != live readiness (mismatch)" "$CG" "$E/mismatch.json"
plan "event: stale/replayed (an older deploy, 3.4.5)" "$CG" "$E/replay-old.json"
plan "event: environment c1 (CG declares production)" "$CG" "$E/env-c1.json"
plan "event: schema-invalid, tag != v<version>" "$CG" "$E/bad-tag.json"
plan "event: schema-invalid, unknown key" "$CG" "$E/extra-key.json"
plan "event: schema-invalid, wrong event type" "$CG" "$E/wrong-type.json"
plan "event: schema-invalid digest, webhook form" "$CG" "$E/bad-digest-webhook.json"
```

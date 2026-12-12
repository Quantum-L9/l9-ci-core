# Qualification: deployed-readiness bindings and `l9.deployed.v1` (2026-12-12)

Lane `CIA-DEPLOYED-READINESS-QUALIFICATION` (campaign `ci-autonomy-12-11`, master M-ASN-CI-179;
re-run under P0-C, M-ASN-CI-211). Operator: "Fully test: Consumer bindings can now follow what is
actually deployed. Core #552 introduces deployed-readiness version resolution and an l9.deployed.v1
event contract. Before I authorize org wide rollout."

This is a qualification report, not a rollout. No consumer's `.l9/bindings.yaml` was changed and
nothing was pushed to any consumer. The only GitHub actions taken outside Core were one **dry-run**
(plan-only) dispatch of the production binding scheduler for Cursor-Governance (§1.2).

**Verdict: READY-WITH-CONDITIONS.** Poll-based rollout is ready once **R1** holds (#558 merged and
the scheduler pin moved past it). Event-driven convergence additionally needs **R2–R4**. The
conditions are listed in §6. The first run of this report (02:27Z) said NOT READY. The scheduler pin
(F1) and the missing producer and receiver (F2, G2) have since been fixed; this re-run found and fixed
D3.

Evidence: verbatim transcripts beside this file in `deployed-readiness-2026-12-12/evidence/00–05`
and, for the P0-C re-run, Appendix B (B.6–B.8). `$QUAL` stands for the session scratch directory.
The harness that produced them (`qualify.py`, `negatives.sh`, `variants.sh`, run as
`tests/bindings/qualification/…`) is reproduced verbatim in Appendix A. Every claim cites a transcript
or a run id.

## 0. How it was run

* **Engines.** Core `6d5e866`, the production scheduler's pin (contains #552 `5158319`, #553
  `2b1cc51` and #554 `39f4fd5`), for the witness and for the before-D3 converge. This lane's tree
  (D1, D2 here; D3 in #558) for the after-D3 converge and the negative cases.
* **Consumer.** `Quantum-L9/Cursor-Governance` `main` `01d67a5` (fresh clones, read-only).
* **Sandbox limits, and how they were handled.**
  1. Egress is only through an HTTPS proxy on `127.0.0.1`. The engine verifies the connected peer, so
     its native readiness read is refused here (evidence/04; F3, D1). `qualify.py --transport curl`
     keeps the engine's pre-connect address check (real DNS), its HTTPS-only and 200-only rules, its
     deadline and its body cap, and moves the bytes with curl.
  2. The session gateway refuses GitHub REST for `l9-graphiti-memory` without push credentials, and
     push access to Memory is not granted (CTO answer: read-only only). The engine's release-identity
     read therefore returns 403 here (evidence/00). Two things answer that:
     * a **GitHub-hosted witness** with the engine's own transport and identity read (§1.2, B.6);
     * for the local PR path, `qualify.py --identity pypi:l9-graphite-memory`. It keeps the live tag and
       peeled commit (`git ls-remote`) and takes the artifact digests from PyPI's live JSON for exactly
       that version. That is the only stand-in, and it is disclosed in every transcript that uses it.

## 1. Live end to end on Cursor-Governance

### 1.1 Facts, verified rather than assumed (evidence/00)

| Claim in the brief | Verified |
|---|---|
| CG #2020 declared a deployed-readiness binding for Memory | Yes. Merged (`5fd26a14d`). Binding `memory`: `version_source: {kind: deployed-readiness, url: https://memory.quantumaipartners.com/readyz, field: package_version, environment: production}` |
| Memory's C1 `/readyz` returns `package_version` | Yes. `{"package_version":"3.4.8","status":"complete",…}` (02:16Z and 02:23Z) |
| CG pins 3.4.8 | Yes. `memory-binding.json` 3.4.8 at `493cd290…`; `uv.lock` `==3.4.8` (both pins) |
| v3.4.8 is a published release | Tag `v3.4.8` peels to `493cd2903fc1567eb93fe136523cde82ffd19245` = CG's `source.ref`. PyPI publishes the wheel `139069…`, which equals CG's `artifact_sha256` (B.8) |

### 1.2 Live witness on the production engine: converged, no PR (B.6)

`l9-repo-template` `binding-schedule.yml`, `workflow_dispatch`, `consumer=Quantum-L9/Cursor-Governance`,
`dry_run=true`, on a GitHub-hosted runner:
[run 48920916582](https://github.com/Quantum-L9/l9-repo-template/actions/runs/48920916582)
(success). It ran Core `core-ref: 6d5e866…` with the engine's own transport and release-identity read,
and reported:

```text
memory       converged  3.4.8        -> 3.4.8        ops/config/memory-binding.json pins 3.4.8 at 493cd2903fc1567eb93fe136523cde82ffd19245
```

Deployed equals pinned, so the honest outcome is **converged, no PR**, and that is what it reported.

### 1.3 The PR path: a fixture one version behind the live deploy (B.7, B.8)

Fixture: CG `main` `01d67a5` with its three pin carriers from `5873b10` (the parent of CG #2017, pinned
3.4.7). Run: `qualify.py --transport curl --identity pypi:l9-graphite-memory converge <fixture>`
against a local bare `origin`. PRs are recorded, not opened. Readiness is live (3.4.8), the tag is live,
the release identity comes from PyPI digests (live leg pending: REST GET of `Quantum-L9/l9-graphiti-memory`
`releases/tags/v3.4.8` and its assets, refused to this session; the hosted witness §1.2 ran that read),
and CG's real refresh `ops/scripts/memory_pin_refresh.py` runs `uv lock` against PyPI.

| | Production engine `6d5e866` (B.7) | With D3 (#558) (B.8) |
|---|---|---|
| plan | `drifted`, current 3.4.7 → target 3.4.8 (`v3.4.8`, `493cd290…`), exit 3 | same |
| converge | `proposed`, branch `l9/binding/memory/3.4.8`, PR `chore(binding): memory -> 3.4.8`, `auto_merge` calls 0 | same |
| `memory-binding.json` diff | 52 changed lines: the pins **plus a whole-file re-serialization** (compact arrays expanded, `—` turned into `—`) | **6 changed lines**: `expected_package_version`, `source.ref`, `memory_sha`, `memory_tag`, `package_version`, `artifact_sha256` |
| `pyproject.toml` | `==3.4.7` → `==3.4.8` (both pins) | same |
| `uv.lock` | `version 3.4.8`, sdist and wheel `hash = sha256:139069…` (= the JSON digest) | same |
| CG's Biome 2.5.8 on the rewritten JSON | `× Formatter would have printed the following content`, exit 1 (original: exit 0) | `No fixes applied`, exit 0 |

Before D3, every real converge PR to Cursor-Governance would have failed its own format check: **D3,
fixed in #558**. The PR body lists before and after for every field, the release, the policy
(`auto_merge=false, requires_proof=true`) and the proof workflow.

### 1.4 The `l9.deployed.v1` event path

* **Producer, merged:** l9-deploy #119 (`5ff37cd`, 02:34Z). After the post-deploy readyz passes,
  `scripts/emit-deployed-event.sh` dispatches to `Quantum-L9/l9-repo-template` with `secrets.GH_TOKEN`.
  `environment` comes from the deploy receipt (`production` / `staging`). A failed dispatch is a
  warning, never a failed deploy. It has **not run yet**: no deploy since it merged (last
  `deploy-dispatch` run 2026-12-11T21:28Z).
* **Receiver, merged:** l9-repo-template #107 (`13ad0e4`). `binding-schedule.yml` adds
  `repository_dispatch: types: [l9.deployed.v1]` and pins Core `6d5e866`. On the event it converges
  **every consumer, non-dry-run**, and does **not** pass the payload to the engine. Its own comment says
  "Core's reusable workflow takes no event input yet". So the event's schema, version, repository and
  environment are not checked, and the event works as a trigger only. The live readiness read still
  decides every target, so what moves is unchanged; only *when* changes (G2, R4).
* **Sender credential, unverified:** `POST /repos/{owner}/{repo}/dispatches` needs `repo` scope (classic
  token) or Contents read-and-write on the target (fine-grained), per GitHub's REST docs. Nothing shows
  that `secrets.GH_TOKEN` (also used for GHCR pulls) has that on `l9-repo-template`, and the secrets API
  is not readable from here. Because a failure is only a warning, it would pass silently (R2).
  **Live leg pending: `secrets.GH_TOKEN` in `Quantum-L9/l9-deploy` granted Contents read-and-write (or
  classic `repo`) on `Quantum-L9/l9-repo-template`, then one real deploy to observe the dispatch.** The
  consumer half was run against stdin events instead (below).
* **Consumer side, exercised** (evidence/03): `plan --event` fed on stdin, unchanged from the first run:

| Event | Verdict text | Exit |
|---|---|---|
| valid, `production`, 3.4.8 (= live) | selected, readiness agreed, then the sandbox's release-identity 403 (the hosted witness covers that step). Live leg pending: REST GET of `Quantum-L9/l9-graphiti-memory` `releases/tags/v3.4.8` and its assets from this runner | 2 |
| version 3.4.7 ≠ live | `the l9.deployed.v1 event says 3.4.7 is deployed, but https://memory.quantumaipartners.com/readyz package_version reports a different version` | 2 |
| environment `c1` (CG declares `production`) | `[]`, nothing selected, silent | 0 |
| tag ≠ v<version>, unknown key, wrong type, bad digest (webhook form) | `client_payload.tag is 'v3.4.7', not 'v3.4.8'` / `unknown key(s) ['signature']` / `event type is 'l9.release.requested.v2', not 'l9.deployed.v1'` / `client_payload.image_digest is 'sha256:abc'` | 1 |

## 2. Negative and edge cases, run for real

*engine* = the engine's own code with real DNS (no mocks); *curl* = §0 transport against a real
endpoint; *unit* = the engine with a stubbed socket (evidence/05), used only where no real endpoint for
the case was reachable.

| # | Case | How | Observed verdict text | Pass |
|---|---|---|---|---|
| 1 | readiness unreachable (NXDOMAIN) | engine | `https://readyz.does-not-exist.invalid/readyz: readyz.does-not-exist.invalid does not resolve ([Errno -2] Name or service not known)` | ✅ |
| 2 | overall deadline | engine, live host, `--deadline 0.001` | `GET https://memory.quantumaipartners.com/readyz did not complete within 0.001 s` | ✅ |
| 2b | deadline vs a trickling body | unit `test_one_deadline_bounds_the_whole_request` | `did not complete within 0.2 s`, returns < 2 s | ✅ |
| 3 | non-200 | curl, live host `/does-not-exist` | `GET … ended with HTTP 404, not 200` | ✅ |
| 3b | 2xx other than 200 | unit (201/204/206) | `HTTP 204, not 200` | ✅ |
| 4 | malformed JSON | curl, `https://www.example.com/` | `https://www.example.com/ did not return JSON` | ✅ |
| 5 | field missing | curl, live readyz, `no_such_field` | `… reports no no_such_field` | ✅ |
| 6 | field not a version | curl, live readyz, `status` | `… status is not a MAJOR.MINOR.PATCH version` | ✅ |
| 7 | field not a string | curl, live readyz, `store.healthy` | `… store.healthy is not a string` | ✅ |
| 8 | event fails schema | engine, stdin | §1.4 table, exit 1 | ✅ |
| 9 | event version ≠ live readiness | engine + live readiness | `… reports a different version` | ✅ |
| 10 | deployed version not a published release | curl, live readyz, `schema_version` (2.2.0) | `Quantum-L9/l9-graphiti-memory channel v3 holds no release for the version https://memory.quantumaipartners.com/readyz reports in schema_version` | ✅ |
| 11 | deployed OLDER than the pin (rollback) | unit `test_a_rollback_on_the_deployment_is_followed_down` (pin 3.4.7, readiness 3.4.6) | `proposed`, 3.4.7 → 3.4.6, PR `chore(binding): memory -> 3.4.6`, lock 3.4.6. Allowed and reported, as the operator ruled. Live leg pending: a real older release on the live deploy plus REST GET of `Quantum-L9/l9-graphiti-memory` `releases/tags/v<version>` | ✅ (unit) |
| 12 | SSRF first URL: 127.0.0.1, 10.0.0.1, 169.254.169.254, 100.64.0.1, [64:ff9b::a00:1], [::1], [fe80::1], [fc00::1], [fd12:3456::1], 224.0.0.1, [ff02::1], [::ffff:127.0.0.1], 0.0.0.0, `localhost` | engine | e.g. `https://169.254.169.254/readyz: 169.254.169.254 resolves to 169.254.169.254, which is a link-local address` (all 14 refused, evidence/02) | ✅ |
| 13 | SSRF redirect target, each class + `localhost` | engine (`_HttpsOnlyRedirect`, real resolution) | e.g. `the redirect target of https://memory.quantumaipartners.com/readyz resolves to an address that is a NAT64 address`. Target never echoed (all 11 refused) | ✅ |
| 14 | `http://` URL / redirect to `http://` | engine | `http://… is not an https:// URL` / `https://… redirected off HTTPS` | ✅ |
| 14b | control: redirect to a public https host | engine | `FOLLOWED` | ✅ |
| 15 | readiness value or body echoed | unit | neither echoed | ✅ |
| 16 | stale or replayed event | engine: replayed 3.4.5 event | blocked by the live-readiness cross-check. **No staleness check exists**: F5 | finding |
| 17 | unsigned event | analysis | F6 | finding |

## 3. Contract: `l9.deployed.v1`

| Item | Value |
|---|---|
| Transport | `POST /repos/Quantum-L9/l9-repo-template/dispatches` (`repository_dispatch`) |
| Receiver | `Quantum-L9/l9-repo-template` `binding-schedule.yml` (#107) |
| `event_type` | `l9.deployed.v1` (exact) |
| `client_payload` | exactly six keys: `source_kind` = `"deployed"`; `repository` = deployed producer `owner/name`; `version` = `MAJOR.MINOR.PATCH` that the producer's readiness endpoint reported after the deploy; `tag` = `"v" + version`; `image_digest` = `sha256:<64 lowercase hex>`; `environment` = the l9-deploy target exactly as consumers declare it in `version_source.environment` (`production` / `staging`) |
| Schema | `.l9/deployed-event.schema.json` (closed at both levels); l9-deploy vendors it byte for byte with a pin (#119) |
| Consumer | `tools/l9_bindings/event.py` `parse` (dispatch body or webhook form, stdin) |

Verified (evidence/05): the parser's key set equals the schema's `properties` and `required`;
`additionalProperties` is false; on nine sender-shaped samples, schema and parser give the same verdict.
G4: the schema's `environment` description says "e.g. c1 or c1-staging", which neither the sender nor CG
uses. A `c1` event is silently ignored (§1.4). Fix it together with l9-deploy's vendored copy and pin (R3).

## 4. Defects fixed (with tests)

| | Defect | Fix | Where |
|---|---|---|---|
| D1 | Through an HTTPS proxy the refusal named the proxy as the readiness host (`127.0.0.1 connected to 127.0.0.1…`, evidence/04) | Names the host and the proxy; still refused | this PR, `readiness.py`; `test_a_read_through_a_proxy_names_the_proxy_not_the_host` |
| D2 | `is a unspecified address` | Article chosen by the reason | this PR; `test_reasons_read_as_english` |
| D3 | A contract rewrite re-serialized the whole JSON document, so CG's Biome refused every converge PR (§1.3, B.7) | Only the changed values' bytes are replaced, and the edit must parse back to the intended document or it is refused | **#558** (`apply.py`, five `ApplyTests`); the same converge then passes Biome (B.8) |

Plus contract tests `test_the_parser_and_the_schema_name_the_same_payload_fields` and
`test_sample_producer_payloads_agree_with_the_parser` (this PR).

## 5. Findings

| | Finding | Status / severity | Recommendation |
|---|---|---|---|
| F1 | The scheduler pinned Core `00762ed` (pre-#552), which rejects CG's `version_source` (exit 1) | **resolved** by l9-repo-template #107 (pin `6d5e866`, validates CG main, exit 0; witnessed B.6) | — |
| F2 | No `l9.deployed.v1` producer | **resolved** by l9-deploy #119; not yet exercised by a real deploy | Record the first real producer → receiver run |
| G2 | The receiver converges every consumer on any event and ignores the payload | condition | Give Core's `binding-converge.yml` an event input and run `converge --event`, so the event is schema-checked, cross-checked against readiness, and narrowed to the bindings that follow that producer |
| F3 | Reads through an HTTPS proxy are refused (peer = proxy) | condition | Hosted runners are unaffected. Decide the policy explicitly before any proxied runner converges |
| F4 | An event that selects nothing is silent (exit 0) | low | Receiver warning naming repository and environment |
| F5 | No staleness or replay check | condition | Bounded: readiness decides every target. Add `deployed_at` plus a deploy run id; refuse events older than a bound and dedupe on the id |
| F6 | Unsigned event; authenticity is only the dispatch token. With G2, any holder of a token with Contents write on `l9-repo-template` can trigger an org-wide, non-dry-run converge | condition (raised by G2) | Accept the dispatch only from the l9-deploy App identity (`github.event.sender`), or verify an HMAC before converging |
| F7 | Release-identity REST unreachable from this session | **resolved** for the witness (hosted run B.6) | — |

## 6. Verdict

**READY-WITH-CONDITIONS.** The engine qualifies on every case. The production scheduler runs it today
(witness B.6, converged 3.4.8). The producer and the receiver exist.

Before any rollout:

* **R1** #558 (D3) merged, and the scheduler pin in `l9-repo-template` moved to a Core commit that
  contains it. Without it the first real drift PR to Cursor-Governance fails CG's own format check.
  That fails closed (red PR, never merged), but it does not converge.

Before relying on event-driven convergence (poll-based convergence does not need these):

* **R2** Confirm that l9-deploy's `secrets.GH_TOKEN` can create a `repository_dispatch` on
  `Quantum-L9/l9-repo-template`, or replace it with an App installation token scoped to that
  repository. This is a human action; no token was minted.
* **R3** Correct the schema's `environment` description (G4) together with l9-deploy's vendored copy and
  pin.
* **R4** The receiver passes the event to `converge --event` (G2), and a sender-authentication decision
  (F6) is recorded.

Recorded but not blocking: F3 (proxy policy), F4 (no-match warning), F5 (staleness and dedupe).
Downgrade-on-rollback is intended and qualified (row 11).

## Appendix A. The harness, verbatim

One-off qualification tooling, kept here rather than in the tree. Run from a Core checkout root (`qualify.py` imports `tools.l9_bindings` from the current directory); the shell scripts expect it at `tests/bindings/qualification/qualify.py` in that checkout. `--identity pypi:<package>` was added for the P0-C re-run (§0).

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

ROOT = pathlib.Path.cwd()  # run from a Core checkout root
sys.path.insert(0, str(ROOT))

from tools.l9_bindings import converge, readiness, remote  # noqa: E402


def pypi_identity(package: str):  # type: ignore[no-untyped-def]
    """Release identity from the live tag plus the live PyPI digests of that version.

    Replaces only the GitHub release-document read (``remote.fetch_identity``), which a
    session without REST access to the producer cannot make. The tag and its peeled
    commit are the engine's own (``git ls-remote``); the artifact digests are read live
    from PyPI's JSON API for exactly that version.
    """

    def fetch(repository, head, token=None):  # type: ignore[no-untyped-def]
        result = subprocess.run(
            ["curl", "-sS", "--fail", "--max-time", "30",
             f"https://pypi.org/pypi/{package}/{head.version}/json"],
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            raise remote.RemoteError(f"PyPI has no {package} {head.version}")
        urls = json.loads(result.stdout).get("urls") or []
        files = {u["filename"]: u["digests"]["sha256"] for u in urls}
        if not files:
            raise remote.RemoteError(f"PyPI {package} {head.version} names no file")
        return remote.ReleaseIdentity(
            repository=repository, channel=head.channel, tag=head.tag,
            version=head.version, commit=head.commit, files=files,
            source=f"pypi:{package} (qualification stand-in)", release_url=None,
        )

    return fetch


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
    parser.add_argument(
        "--identity", default="github",
        help="github (the engine's own read) or pypi:<package> (stand-in, disclosed)",
    )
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
    identity = (
        mock.patch.object(
            converge, "fetch_identity",
            pypi_identity(arguments.identity.removeprefix("pypi:")),
        )
        if arguments.identity.startswith("pypi:")
        else mock.patch.object(converge, "fetch_identity", converge.fetch_identity)
    )
    with patch, identity:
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

## Appendix B. P0-C re-run transcripts (verbatim)

### B.6 GitHub-hosted witness (production engine, dry-run)

```text
# GitHub-hosted witness: Quantum-L9/l9-repo-template binding-schedule.yml, workflow_dispatch consumer=Quantum-L9/Cursor-Governance dry_run=true
# run https://github.com/Quantum-L9/l9-repo-template/actions/runs/48920916582 (success), job 150459700976 'converge / converge (Quantum-L9/Cursor-Governance)'
# Core core-ref and CG checkout as below; lines excerpted verbatim from the job log (timestamps kept)
37:2026-12-12T02:44:00.2993775Z   core-ref: 6d5e866f089486830fe02807b999adb3737e8a03
340:2026-12-12T02:44:17.0754355Z ##[group]Run args=(--workspace "$WORKSPACE" --token "$TOKEN" converge)
374:2026-12-12T02:44:17.0797681Z   WORKSPACE: /home/runner/work/l9-repo-template/l9-repo-template/consumer
378:2026-12-12T02:44:17.0798917Z   DRY_RUN: true
380:2026-12-12T02:44:19.1100152Z memory       converged  3.4.8        -> 3.4.8        ops/config/memory-binding.json pins 3.4.8 at 493cd2903fc1567eb93fe136523cde82ffd19245
66:2026-12-12T02:44:01.3024277Z   repository: Quantum-L9/Cursor-Governance
81:2026-12-12T02:44:01.3837438Z Syncing repository: Quantum-L9/Cursor-Governance
133:2026-12-12T02:44:03.4767234Z ##[group]Checking out the ref
206:2026-12-12T02:44:04.9881807Z ##[group]Checking out the ref
225:2026-12-12T02:44:05.0518146Z HEAD is now at 6d5e866 chore(sdk): admit SDK v2.1.1 (0ce94d7d), default unchanged (CIA-CORE-SDK-PIN-2.1.1 step one) (#555)

```

### B.7 Fixture converge on the production engine 6d5e866 (before D3)

```text
engine: Core 6d5e866 (the scheduler pin), before D3
$ qualify.py --transport curl --identity pypi:l9-graphite-memory converge <fixture: CG main 01d67a5 with the 3.4.7 pin carriers of 5873b10>
2026-12-12T02:46:16Z
[
  {
    "id": "memory",
    "producer": "Quantum-L9/l9-graphiti-memory",
    "channel": "v3",
    "class": "contract",
    "state": "proposed",
    "current": "3.4.7",
    "target": "3.4.8",
    "tag": "v3.4.8",
    "commit": "493cd2903fc1567eb93fe136523cde82ffd19245",
    "environment": null,
    "request_id": null,
    "detail": "opened #0 for 3.4.8"
  }
]
exit=0
pull_requests_recorded=1 (none opened) auto_merge_calls=0
{"repository": "Quantum-L9/Cursor-Governance", "branch": "l9/binding/memory/3.4.8", "base": "main", "title": "chore(binding): memory -> 3.4.8"}
--- PR body ---
`memory` is declared in `.l9/bindings.yaml` as a **contract** binding on `Quantum-L9/l9-graphiti-memory` channel `v3`.

| | before | after |
|---|---|---|
| `digest` | `411a7769a22c269817d04cbe0c47e602f17d4a9019d7cb00b0029fa5bc22c5b1` | `139069165c0f0065f9e4a9dac74e78c1e111d576110865838ba03d6b209c5c1d` |
| `lock` | `3.4.7` | `l9-graphite-memory==3.4.8` |
| `revision` | `f7e3df4fdf0b1b02b550d07cfec3fa0eac9b0347` | `493cd2903fc1567eb93fe136523cde82ffd19245` |
| `revision_note` | `v3.4.7` | `v3.4.8` |
| `version` | `3.4.7` | `3.4.8` |

- Release: `v3.4.8` at `493cd2903fc1567eb93fe136523cde82ffd19245` (pypi:l9-graphite-memory (qualification stand-in) identity)
- Release URL: not published as a release
- Policy: auto_merge=false, requires_proof=true
- Proof: `.github/workflows/memory-cross-repo.yml` must be green before merge

```text
139069165c0f0065f9e4a9dac74e78c1e111d576110865838ba03d6b209c5c1d  l9_graphite_memory-3.4.8-py3-none-any.whl
47fa81f9387d3ebe41f8ee55293fe91a20ebada4a7fbf7f5bd76be8259ff9c3d  l9_graphite_memory-3.4.8.tar.gz
```

_Opened by `tools/l9_bindings` (binding-converge). Every field above is derived from the release, not typed._
origin refs: ['refs/heads/l9/binding/memory/3.4.8', 'refs/heads/main']
--- diff main..l9/binding/memory/3.4.8 (stat) ---
 ops/config/memory-binding.json |  52 ++++++++++++++++++++++++++++-------------
 pyproject.toml                 |   4 ++--
 uv.lock                        | Bin 451959 -> 451959 bytes
 3 files changed, 38 insertions(+), 18 deletions(-)

--- diff main..l9/binding/memory/3.4.8 (pins) ---
diff --git a/ops/config/memory-binding.json b/ops/config/memory-binding.json
index 5e3820f..7609c23 100644
--- a/ops/config/memory-binding.json
+++ b/ops/config/memory-binding.json
@@ -7 +7 @@
-  "expected_package_version": "3.4.7",
+  "expected_package_version": "3.4.8",
@@ -27,2 +27,8 @@
-      "positional": ["path"],
-      "options": ["--group-id", "--repository", "--dry-run"],
+      "positional": [
+        "path"
+      ],
+      "options": [
+        "--group-id",
+        "--repository",
+        "--dry-run"
+      ],
@@ -36 +42 @@
-    "ref": "f7e3df4fdf0b1b02b550d07cfec3fa0eac9b0347",
+    "ref": "493cd2903fc1567eb93fe136523cde82ffd19245",
@@ -68,2 +74,2 @@
-    "memory_sha": "f7e3df4fdf0b1b02b550d07cfec3fa0eac9b0347",
-    "memory_tag": "v3.4.7",
+    "memory_sha": "493cd2903fc1567eb93fe136523cde82ffd19245",
+    "memory_tag": "v3.4.8",
@@ -71 +77 @@
-    "package_version": "3.4.7",
+    "package_version": "3.4.8",
@@ -73 +79 @@
-    "artifact_sha256": "411a7769a22c269817d04cbe0c47e602f17d4a9019d7cb00b0029fa5bc22c5b1",
+    "artifact_sha256": "139069165c0f0065f9e4a9dac74e78c1e111d576110865838ba03d6b209c5c1d",
@@ -88 +94 @@
-    "installed_record_digest_note": "RETRACTED as an exactness proof, on evidence. FOUR installs of the byte-identical wheel (artifact_sha256 re-verified by rebuild each time) produced four different installed-RECORD digests: fbe247ae..., 7c875776..., be59801c... on GitHub runners and 52b6df58... in a Claude Code container \u2014 the last three under identical normalisation. The installed RECORD is therefore not a deterministic function of the wheel, and a pin would flap the binding between exact and unbound on an unchanged release. runtime_binding still verifies a RECORD digest when one is pinned; nothing pins one until it is shown stable across machines."
+    "installed_record_digest_note": "RETRACTED as an exactness proof, on evidence. FOUR installs of the byte-identical wheel (artifact_sha256 re-verified by rebuild each time) produced four different installed-RECORD digests: fbe247ae..., 7c875776..., be59801c... on GitHub runners and 52b6df58... in a Claude Code container — the last three under identical normalisation. The installed RECORD is therefore not a deterministic function of the wheel, and a pin would flap the binding between exact and unbound on an unchanged release. runtime_binding still verifies a RECORD digest when one is pinned; nothing pins one until it is shown stable across machines."
@@ -92,7 +98,21 @@
-    "HealthReceipt": ["HealthReport"],
-    "HydrationReceipt": ["HydrationResult"],
-    "CapabilitiesReceipt": ["ControlPlaneCapabilities"],
-    "ConflictsReceipt": ["ConflictReport"],
-    "CandidateReceipt": ["MemoryCandidateIngestionResult"],
-    "PhaseLockVerificationReceipt": ["PhaseLockVerification"],
-    "ResolveReceipt": ["GroupResolution"],
+    "HealthReceipt": [
+      "HealthReport"
+    ],
+    "HydrationReceipt": [
+      "HydrationResult"
+    ],
+    "CapabilitiesReceipt": [
+      "ControlPlaneCapabilities"
+    ],
+    "ConflictsReceipt": [
+      "ConflictReport"
+    ],
+    "CandidateReceipt": [
+      "MemoryCandidateIngestionResult"
+    ],
+    "PhaseLockVerificationReceipt": [
+      "PhaseLockVerification"
+    ],
+    "ResolveReceipt": [
+      "GroupResolution"
+    ],
diff --git a/pyproject.toml b/pyproject.toml
index 5d86dd4..024b863 100644
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -32 +32 @@ dependencies = [
-    "l9-graphite-memory==3.4.7",
+    "l9-graphite-memory==3.4.8",
@@ -36 +36 @@ dependencies = [
-    "l9-graphite-memory[postgres]==3.4.7",
+    "l9-graphite-memory[postgres]==3.4.8",

--- uv.lock hunk for l9-graphite-memory ---

--- CG Biome 2.5.8 on this rewrite ---
$ npx @biomejs/biome@2.5.8 format ops/config/memory-binding.json   (in a copy of CG main biome.json + .gitignore)
  × Formatter would have printed the following content:
Checked 1 file in 3ms. No fixes applied.
Found 1 error.
exit=1
(same command on CG original file: exit 0 — Checked 1 file in 3ms. No fixes applied.)

```

### B.8 Fixture converge with D3 (#558)

```text
date: 2026-12-12T02:48:21Z  engine: Core 6d5e866 + this lane's working tree (D1-D3)
$ qualify.py --transport curl --identity pypi:l9-graphite-memory converge <fixture: CG main 01d67a5 with the 3.4.7 pin carriers of 5873b10>
[
  {
    "id": "memory",
    "producer": "Quantum-L9/l9-graphiti-memory",
    "channel": "v3",
    "class": "contract",
    "state": "proposed",
    "current": "3.4.7",
    "target": "3.4.8",
    "tag": "v3.4.8",
    "commit": "493cd2903fc1567eb93fe136523cde82ffd19245",
    "environment": null,
    "request_id": null,
    "detail": "opened #0 for 3.4.8"
  }
]
exit=0
pull_requests_recorded=1 (none opened) auto_merge_calls=0
{"repository": "Quantum-L9/Cursor-Governance", "branch": "l9/binding/memory/3.4.8", "base": "main", "title": "chore(binding): memory -> 3.4.8"}
--- PR body ---
`memory` is declared in `.l9/bindings.yaml` as a **contract** binding on `Quantum-L9/l9-graphiti-memory` channel `v3`.

| | before | after |
|---|---|---|
| `digest` | `411a7769a22c269817d04cbe0c47e602f17d4a9019d7cb00b0029fa5bc22c5b1` | `139069165c0f0065f9e4a9dac74e78c1e111d576110865838ba03d6b209c5c1d` |
| `lock` | `3.4.7` | `l9-graphite-memory==3.4.8` |
| `revision` | `f7e3df4fdf0b1b02b550d07cfec3fa0eac9b0347` | `493cd2903fc1567eb93fe136523cde82ffd19245` |
| `revision_note` | `v3.4.7` | `v3.4.8` |
| `version` | `3.4.7` | `3.4.8` |

- Release: `v3.4.8` at `493cd2903fc1567eb93fe136523cde82ffd19245` (pypi:l9-graphite-memory (qualification stand-in) identity)
- Release URL: not published as a release
- Policy: auto_merge=false, requires_proof=true
- Proof: `.github/workflows/memory-cross-repo.yml` must be green before merge

```text
139069165c0f0065f9e4a9dac74e78c1e111d576110865838ba03d6b209c5c1d  l9_graphite_memory-3.4.8-py3-none-any.whl
47fa81f9387d3ebe41f8ee55293fe91a20ebada4a7fbf7f5bd76be8259ff9c3d  l9_graphite_memory-3.4.8.tar.gz
```

_Opened by `tools/l9_bindings` (binding-converge). Every field above is derived from the release, not typed._
origin refs: ['refs/heads/l9/binding/memory/3.4.8', 'refs/heads/main']
--- diff main..l9/binding/memory/3.4.8 (stat) ---
 ops/config/memory-binding.json |  12 ++++++------
 pyproject.toml                 |   4 ++--
 uv.lock                        | Bin 451959 -> 451959 bytes
 3 files changed, 8 insertions(+), 8 deletions(-)

--- diff main..l9/binding/memory/3.4.8 (pins) ---
diff --git a/ops/config/memory-binding.json b/ops/config/memory-binding.json
index 5e3820f..8f7acb1 100644
--- a/ops/config/memory-binding.json
+++ b/ops/config/memory-binding.json
@@ -7 +7 @@
-  "expected_package_version": "3.4.7",
+  "expected_package_version": "3.4.8",
@@ -36 +36 @@
-    "ref": "f7e3df4fdf0b1b02b550d07cfec3fa0eac9b0347",
+    "ref": "493cd2903fc1567eb93fe136523cde82ffd19245",
@@ -68,2 +68,2 @@
-    "memory_sha": "f7e3df4fdf0b1b02b550d07cfec3fa0eac9b0347",
-    "memory_tag": "v3.4.7",
+    "memory_sha": "493cd2903fc1567eb93fe136523cde82ffd19245",
+    "memory_tag": "v3.4.8",
@@ -71 +71 @@
-    "package_version": "3.4.7",
+    "package_version": "3.4.8",
@@ -73 +73 @@
-    "artifact_sha256": "411a7769a22c269817d04cbe0c47e602f17d4a9019d7cb00b0029fa5bc22c5b1",
+    "artifact_sha256": "139069165c0f0065f9e4a9dac74e78c1e111d576110865838ba03d6b209c5c1d",
diff --git a/pyproject.toml b/pyproject.toml
index 5d86dd4..024b863 100644
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -32 +32 @@ dependencies = [
-    "l9-graphite-memory==3.4.7",
+    "l9-graphite-memory==3.4.8",
@@ -36 +36 @@ dependencies = [
-    "l9-graphite-memory[postgres]==3.4.7",
+    "l9-graphite-memory[postgres]==3.4.8",

--- uv.lock hunk for l9-graphite-memory ---

--- uv.lock (git diff --text) l9-graphite-memory package entry ---
1:diff --git a/uv.lock b/uv.lock
2:index a9c27f4..4655072 100644
3:--- a/uv.lock
4:+++ b/uv.lock
5:@@ -537,4 +537,4 @@ requires-dist = [
6:     { name = "jsonschema", specifier = ">=4.22,<5" },
7:-    { name = "l9-graphite-memory", specifier = "==3.4.7" },
8:-    { name = "l9-graphite-memory", extras = ["postgres"], specifier = "==3.4.7" },
9:+    { name = "l9-graphite-memory", specifier = "==3.4.8" },
10:+    { name = "l9-graphite-memory", extras = ["postgres"], specifier = "==3.4.8" },
11:     { name = "langgraph", specifier = ">=0.2" },
12:@@ -847,3 +847,3 @@ wheels = [
13: name = "l9-graphite-memory"
14:-version = "3.4.7"
15:+version = "3.4.8"
16: source = { registry = "https://pypi.org/simple" }
17:@@ -853,5 +853,5 @@ dependencies = [
18: ]
19:-sdist = { url = "https://files.pythonhosted.org/packages/39/49/f92857e24eb03804169a2e7cbf5e46bac80d0068d8223111aebf920bab37/l9_graphite_memory-3.4.7.tar.gz", hash = "sha256:823baae28f93d1787be58221e1a2dd285306e0a81e9b74ecb95ccf856161000b", size = 2043136, upload-time = "2026-12-10T15:18:15.839Z" }
20:+sdist = { url = "https://files.pythonhosted.org/packages/fd/a7/20cc85bc064a0ba8d9cd70d0fce303d96a9931353feae9599dcda4cce240/l9_graphite_memory-3.4.8.tar.gz", hash = "sha256:47fa81f9387d3ebe41f8ee55293fe91a20ebada4a7fbf7f5bd76be8259ff9c3d", size = 2075381, upload-time = "2026-12-11T20:16:50.309Z" }
21: wheels = [
22:-    { url = "https://files.pythonhosted.org/packages/32/29/dd29f5f7b298c5a187967ca25cd8d72753d92e901c9dbe13293b88d525c2/l9_graphite_memory-3.4.7-py3-none-any.whl", hash = "sha256:411a7769a22c269817d04cbe0c47e602f17d4a9019d7cb00b0029fa5bc22c5b1", size = 577056, upload-time = "2026-12-10T15:18:14.126Z" },
23:+    { url = "https://files.pythonhosted.org/packages/ec/92/d99496408c25dbf0632bf5818fb2e50733ed84071a8f12f72bfc03ded86f/l9_graphite_memory-3.4.8-py3-none-any.whl", hash = "sha256:139069165c0f0065f9e4a9dac74e78c1e111d576110865838ba03d6b209c5c1d", size = 577954, upload-time = "2026-12-11T20:16:48.714Z" },
24: ]

--- CG Biome 2.5.8 (CG main biome.json) on the rewritten memory-binding.json ---
$ npx @biomejs/biome@2.5.8 format ops/config/memory-binding.json
Checked 1 file in 2ms. No fixes applied.
(before D3, the same command on the json.dumps(indent=2) rewrite: '× Formatter would have printed the following content', exit 1; on CG's original file: exit 0)

```

# L8 — l9-ci-sdk: narrow the routing/transport rules that misfire on in-process test ingress (M3)

**State: released (operator M3 = SDK, relayed by the master 2026-12-01T16:37Z).**
Repository: `Quantum-L9/l9-ci-sdk`, which joins the repository set for this
lane only. Tests first, written by the auditor; the builder implements; the
auditor audits the exact head. No SDK tag or release without a master GATE.

## Problem (CEG triage, read-only)

Source:
[`Cognitive.Engine.Graphs` `docs/campaigns/last-mile-11-30-26/semgrep-triage-2026-11-30.md`](https://github.com/Quantum-L9/Cognitive.Engine.Graphs/blob/main/docs/campaigns/last-mile-11-30-26/semgrep-triage-2026-11-30.md),
CEG main `d10d88b`. Core's central `semgrep run --required` reports 91
pre-existing findings on CEG's tests, and all 91 are false positives. 59 come
from four rules whose target is runtime/orchestrator dispatch:

| Rule (native id) | File | Hits | Shape that misfires |
|---|---|---|---|
| `l9.routing.gateclient-bypass-execute` | `l9_ci/rulesets/semgrep/python/l9-routing.yml` | 45 | in-process `TestClient(app)` / ASGI client posting to the node's own `/v1/execute` ingress (auth, tenant, forged-claim probes) |
| `l9.routing.httpx-direct-node-dispatch` | same | 6 | `httpx.AsyncClient(transport=ASGITransport(app=…))` against the app under test |
| `l9.transport.raw-execute-dict-contract` | `l9_ci/rulesets/semgrep/python/l9-transport.yml` | 5 | deliberately malformed bodies (`{"bad": "data"}`) posted by a test client to prove ingress rejects them |
| `l9.routing.hardcoded-peer-node-url` | `l9-routing.yml` | 3 of 5 | `monkeypatch.setenv("GATE_URL", "http://…:8000")` in tests |

The other 32 hits are 30 baseline-rule hits plus 2 peer-URL hits:
`tests/unit/test_shell_scripts_parse.py:112`, an asserted stdout string, and
`tests/e2e/constellation_odoo/scripts/odoo_driver.py:551`, a deliberate
bypass probe. They are **not** in this lane. They are held under L6 until this
lane merges and real remaining counts exist.

## Objective

Narrow by **code shape**, never by path. Tests stay in required scope: SDK
`scan-scope.yaml` v1.1.0 and the 2026-11-20 CTO decision. A `tests/` path
exclusion is forbidden here, and so is any `paths:` exclude.

1. `gateclient-bypass-execute`, `httpx-direct-node-dispatch` and
   `raw-execute-dict-contract` do not report a request whose client is an
   in-process ASGI/WSGI client bound to an application object:
   - `fastapi.testclient.TestClient(<app>)` / `starlette.testclient.TestClient(<app>)`;
   - `httpx.Client` / `httpx.AsyncClient` built with
     `transport=httpx.ASGITransport(app=…)` or `WSGITransport(app=…)`.

   Such a client can reach only the app it was given, so no network dispatch
   happens.
2. `hardcoded-peer-node-url` does not report a URL literal that is the value
   argument of `monkeypatch.setenv(...)` / `monkeypatch.setattr(...)`.
3. Real dispatch keeps firing. That covers `requests` / `httpx` module
   calls, `httpx.Client()` / `AsyncClient()` without an app transport, and a
   `TestClient` whose base URL names a peer host. Covered too: a literal
   peer URL anywhere outside a monkeypatch value, and a raw dict sent to a
   node/peer/Gate destination.
4. Rule ids, `canonical_rule_id` (AST-ROUTING-003/004, AST-TRANSPORT-004),
   severity, `mode` and messages are unchanged. Only the match logic and its
   history comment change (AGENTS.md: native ids preserved, no
   severity-derived identity).

## Exclusive write paths (l9-ci-sdk)

- `l9_ci/rulesets/semgrep/python/l9-routing.yml`: the three rules named above
  only.
- `l9_ci/rulesets/semgrep/python/l9-transport.yml`:
  `raw-execute-dict-contract` only.
- `tests/fixtures/semgrep/rules/python/l9-routing.py`,
  `tests/fixtures/semgrep/rules/python/l9-transport.py` (rule fixtures,
  `ruleid:` / `ok:` annotations).
- `tests/rulesets/`, and new test files there.
- One ADR or ADR-ledger line, only if the repository's ADR rule says a rule
  narrowing changes architectural semantics (`docs/adr/README.md`). If it
  does, that is a CTO-QUESTION before writing.

Generated evidence, manifests or bundles are not hand-edited. If a generator
owns a file, the PR names the regenerated file.

## Acceptance criteria (failing tests first, by the auditor)

1. **Negative fixtures:** one `ok:` case per CEG false-positive shape above,
   redacted from the real CEG test lines named in the triage. Variable names
   stay; tenant ids and secrets are replaced. Today each fails as a
   false positive.
2. **Positive fixtures kept:** every existing `ruleid:` case stays and still
   fires. New `ruleid:` cases cover a non-ASGI `httpx.AsyncClient()` posting
   to `http://peer:8000/v1/execute`, a `TestClient` with
   `base_url="http://gate.internal"`, and a peer URL literal assigned to a
   module constant in a test file.
3. Native ids and `canonical_rule_id` are byte-identical to `main`. A test
   reads both YAML files and compares.
4. On CEG `d10d88b` the central run's routing/transport count drops by
   exactly the 59 shapes, no more. The builder states the before/after count
   per rule from a real run (`l9-ci semgrep run`) in the PR. If the run cannot
   be made in-session, it is NOT_RUN, never estimated.
5. The repository checks are green: `ruff check .`, `ruff format --check .`,
   `mypy l9_ci`, `pytest -q`. In the summary, say which self-CI jobs are
   advisory and which block.

## How consumers pick up the change (stated in the ready line)

Core runs the SDK at `.l9/sdk-compatibility.yaml` `default.revision`, now
`4a887396`. Merging L8 changes nothing for any consumer. Consumers pick it up
only through a **separate Core SDK pin advance**: a new `default` entry at
L8's merge commit, with the previous default kept as the tested rollback, plus
the promotion canary. That advance is its own Core lane and needs its own
master GATE.

Whether the advance also needs a §16 Core action-pin advance to reach
`org-ci.yml` consumers is UNKNOWN. The CTO settles it from
`provision-sdk/action.yml` before writing that lane.

## Non-goals

No baseline or waiver change (L6, held), no change to any other rule, no
change to `scan-scope.yaml`, no consumer edit (CEG tests stay as they are), no
SDK tag or release.

# L9 — Core SDK pin advance to L8a (build for evidence, M5)

**State: specified; dispatched after L8a (l9-ci-sdk#149) merges.** Build for
evidence, as with L2 (D4 precedent). There is **no ready line**: the canary
table and the rollback order go to the master for the operator.

## How a consumer picks up an SDK change (fact, settles the L8 UNKNOWN)

`provision-sdk` reads the SDK allowlist from **the Core checkout of the action
itself**, at `Path(__file__).parents[3] / ".l9/sdk-compatibility.yaml"`
(`.github/actions/provision-sdk/provision.py:27-30`). `org-ci.yml` runs that
action at the §16 Core action pin, `626a744` since #384. A new SDK `default`
on Core `main` therefore reaches no consumer until the Core action pins
advance to a Core commit that contains it. That makes two steps:

| Step | Change | Effect on consumers |
|---|---|---|
| L9a | `.l9/sdk-compatibility.yaml`: new `default` = L8a's merge commit; the previous default `4a887396` stays as the tested rollback entry; the runtime lock is unchanged when `requirements.txt` is byte-identical | none until L9b |
| L9b | §16 pin advance (`tools/advance_core_action_pins.py <L9a merge>`) | every consumer's central Semgrep now runs the L8a rules |

## Evidence required (per consumer of the required check)

Use the promotion canary on L9b, plus the "admitted SDK" legs on L9a. For
each consumer, record the required-check verdict (`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`) and the **Semgrep
finding counts per rule before and after**.

The four narrowed rules are expected to fall on CEG (59 → 0). Any other
consumer whose counts change is listed by rule and file. A **rise** anywhere
is a CTO-BLOCKER. A consumer outside the canary matrix is UNKNOWN.

## Rollback order

1. Pin rollback: `tools/advance_core_action_pins.py 626a7440d465ef5b04667b366049f5d437ca05fa`
   in one PR (consumers return to SDK `4a887396`).
2. Only then revert L9a's default to `4a887396`.

L8b (below) must be reverted first if it has merged; otherwise its three
fixtures turn red again under the old rules.

## Exclusive write paths

- L9a (amended 2026-12-01T19:07Z by the spec owner on the #324 precedent, accepted by the master): the manifest, plus the SDK-revision mirrors that #324 advanced together: `provision-sdk` (`action.yml` default, `provision.py` `EXPECTED_REVISION`, `lock_runtime.py` docstring), `sdk-contract-check.yml`, `analyze-semgrep.yml`, `.l9/architecture.yaml`, `.l9/artifact-protocol.yaml`, and the test constants. Excluded: `org-ci.yml`, every §16 `uses:` pin, `promotion-canary.yml`'s matrix, and the scan's SDK fallback literals in `central-semgrep.yml` / `nightly-sink.yml` (moving those in L9a broke six nightly-scan legs). Those belong to L9b. L9a = #395.
- L9b: the pin lines that `tools/advance_core_action_pins.py` rewrites, the pin-constant tests, and one dated AGENTS.md section (as in L2).

## Linked lane: L8b (opened at the same time as L9a)

l9-ci-sdk: the auditor restores the three raw-dict `ok:` cases verbatim from
its blobs at `fbc5ca7` / `9eb58fd`. The PR is expected **red** until L9b
merges, and that is the open finding F9 below. Owner: the auditor. Merge
trigger: L9b merged, the central check green.

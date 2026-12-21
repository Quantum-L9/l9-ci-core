# L3 — Core self-promotion: the engine advances Core's own pins

Lane of CI-SELECTIVE-REUSE-01. Founder directive 2026-12-20: "STOP manually
advancing pins … Fix the mechanism once rather than repeatedly performing the
work it was built to eliminate." Law: AGENTS.md section 84.

## Gap

Consumers' Core pins converge through `core-ref` bindings, whose target is the
revision Core's own `org-ci.yml` pins. Those self-pins were advanced by hand
(#704's pins, #705). Adding Core as a core-ref consumer would be circular.

## Mechanism (reused, not new)

| Step | Owner reused |
|---|---|
| Detect | `tools/l9_bindings` binding engine (`core-self`, `core_ref.self_candidate`) |
| Rewrite | `tools/advance_core_action_pins.py` `rewrite` |
| Generated files | `tools/nightly_sink.py render`, `tools/promotion_canary.py render` |
| Qualify | promotion canary as the binding's `requires_proof` proof (MC-A545 gate) |
| Merge | engine `_settle` / `_merge` (same gate as every binding) |
| Deliver | `binding-converge.yml`, Core leg first, then the consumer matrix |

No new workflow, credential, schedule, receipt or release system.

## Evidence (this session)

- Oracle: engine run at `a86d0a3` (pins `958e91d6`) reported drift on 7 runtime
  paths and produced the nine workflow files of hand advance #705 byte for byte.
- No recursion: at `d9cc566` (after #705) the engine reports converged.
- Tests: `tests/bindings/test_core_self.py` (23),
  `tests/workflows/test_binding_converge_core_first.py`; scoped bindings and
  workflows groups green. Full suite NOT RUN locally (CI owns it).

## Activation

1. This change merges (its own pull request; Core's checks and canary).
2. Bootstrap, once (founder choice "engine-run bootstrap"): the new engine,
   run from Core `main` in the agent session, opens the first core-self
   proposal itself; the canary qualifies it and the gate merges it.
3. The next scheduled `binding-schedule` run converges the scheduler's own
   engine pin to that revision (core-ref engine caller); every run after it
   runs the new engine, and Core's pins advance with no human or agent step.

Run IDs and the autonomy witness are recorded below as they occur.

## Record

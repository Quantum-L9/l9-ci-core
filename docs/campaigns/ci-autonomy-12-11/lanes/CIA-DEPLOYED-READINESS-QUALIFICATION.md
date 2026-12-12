# CIA-DEPLOYED-READINESS-QUALIFICATION

Campaign `ci-autonomy-12-11`, lane `CIA-DEPLOYED-READINESS-QUALIFICATION`, master M-ASN-CI-179 (refined by M-ANS-CI-181).
Operator: "Fully test: Consumer bindings can now follow what is actually deployed. Core #552 introduces
deployed-readiness version resolution and an l9.deployed.v1 event contract. Before I authorize org wide rollout."

## SPEC

Deliverable: a qualification report, not a rollout. No new enrollment, no `bindings.yaml` change in any consumer.
Output: `docs/qualification/deployed-readiness-2026-12-12.md` plus any tests added. Every claim backed by a
command plus output or a run id.

1. LIVE end to end on one existing consumer: verify CG #2020's binding, Memory's live `/readyz`, CG's pin; run the
   engine's plan read-only against the live readiness URL; if deployed == pinned, prove the PR path with a
   controlled run that changes nothing live (fixture one version behind, live readiness); confirm l9-deploy main
   emits no `l9.deployed.v1` and report the gap; exercise `plan|converge --event` with a schema-valid event on stdin.
2. Negative and edge cases run for real, each failing closed with its reason (unreachable, timeout, non-200,
   malformed JSON, missing/invalid field, schema-invalid event, payload ≠ live readiness, no matching tag,
   deployed older than the pin, SSRF classes and redirects, http://, stale/replayed event, unsigned event).
3. Contract: the schema validates sample producer payloads; the consumer accepts exactly the schema's fields;
   producer and consumer agree; state the contract the sender must meet.
4. Fix real defects in lane with a test; design gaps (staleness, signing, missing sender) are recommendations.
   End with a verdict: READY / READY-WITH-CONDITIONS / NOT READY.

## Outcome

First run (02:27Z): **NOT READY** (scheduler pin predated #552; no producer or receiver).
P0-C re-run (M-ASN-CI-211, after l9-repo-template #107 and l9-deploy #119 merged): **READY-WITH-CONDITIONS**.
R1 (D3 #558 merged and the scheduler pin moved past it) gates any rollout; R2–R4 gate event-driven convergence.
Live witness: l9-repo-template run 48920916582, `memory converged 3.4.8 -> 3.4.8` on Core 6d5e866.
Defects fixed: D1 and D2 (this PR), D3 (#558, the contract writer re-serialized whole documents, which
Cursor-Governance's Biome refused).

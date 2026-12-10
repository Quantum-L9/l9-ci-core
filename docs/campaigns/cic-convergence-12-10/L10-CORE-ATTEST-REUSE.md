# L10-CORE-ATTEST-REUSE — reuse an existing org secret for control-plane attestation

Campaign `cic-convergence-12-10`, lane L10-CORE-ATTEST-REUSE (CTO ASSIGN,
inline). Repository `Quantum-L9/l9-ci-core`, base `main` at `5e0bc0f`.

Brief-SHA256: UNKNOWN (inline ASSIGN; no brief file was provided).

Governing projection: `l9.projection/coding-agent-execution@1`,
`ADMITTED_AND_CURRENT`, bundle `acbd296b0714`. Applied: L9-AUTH-001 (no new
credential is created and no secret value is copied); L9-UNKNOWN-001 (a token
that cannot read immutable releases still yields UNKNOWN, never PASS).

## Defect

Core runs 48472314577 (schedule, `e7626fc`) and 48545717702 (push, `7a5f8e8`)
of `control-plane-attestation.yml` report:

```
UNKNOWN immutable releases
  reason: L9_CONTROL_PLANE_TOKEN is not set, and the fallback token cannot hold
  repository Administration:read … (HTTP 403 …)
```

The workflow read the admin credential only from an Environment secret that
was never provisioned. Operator, via the master: "you're asking for a secret
when an existing secret can serve this purpose and should."

## Change

- `.github/workflows/control-plane-attestation.yml`: the verifier step's
  `L9_CONTROL_PLANE_TOKEN` is now
  `${{ secrets.L9_CONTROL_PLANE_TOKEN || secrets.L9_GITHUB_READ_TOKEN }}`.
  The Environment secret still wins when present. Otherwise the verifier uses
  `L9_GITHUB_READ_TOKEN`, the organization read credential Core already uses
  (`analyze-semgrep.yml:245`, `central-semgrep.yml:254`, and the
  run-repository-verification and checkout-external actions). The operator
  directed this ("check which one core already uses and use the same one"),
  superseding the ASSIGN's earlier `GH_TOKEN`. The header comment states it.
- `tests/release/test_control_plane_attestation.py`
  (`test_environment_secret_is_scoped_only_to_the_verifier_step`): this test
  pins the exact secret expression, so it follows the directed contract
  change. It keeps every scoping assertion: the credential is exposed to the
  verifier step only, never at job scope, and appears exactly once. It adds
  one assertion: `secrets.L9_GITHUB_READ_TOKEN` appears exactly once. This file is
  outside the ASSIGN's listed write paths. I edited it because the ASSIGN's
  change cannot pass CI without it.

Nothing else changes. The trust guard (job runs only on Core main), the
least-privilege permissions, the fail-closed verifier and the evidence
artifact all stay as they were.

## Evidence

- `L9_GITHUB_READ_TOKEN` lacks Administration: read (proven). After #533
  merged, push run 48638073901 at `5e30dc3` (job 149479784011) passed the
  token to the verifier (`L9_CONTROL_PLANE_TOKEN: ***`) and logged:
  `UNKNOWN immutable releases … reason: cannot read the immutable-releases
  setting (HTTP 403: {"message":"Resource not accessible by personal access
  token", …}); the credential likely lacks repository administration:read`.
- Follow-up (this change, per CTO directive): the fallback chain is now
  `${{ secrets.L9_CONTROL_PLANE_TOKEN || secrets.GH_TOKEN || secrets.L9_GITHUB_READ_TOKEN }}`.
  `GH_TOKEN`'s scope is UNVERIFIED, and the next main push run proves it. If
  it also answers 403, the exact response is reported, and a scoped token
  becomes an operator item (CIC13). The separate freshness FAIL (org ruleset
  21895545, CNV-10) is operator-only and this lane does not touch it.
- Ruleset 21895545 `strict_required_status_checks_policy=False` (verified via
  REST) still fails the fourth check. That is separate operator item CNV-10;
  this lane does not change it.

## Proof

The `attest` job runs only on `refs/heads/main`
(`test_every_trigger_is_confined_to_trusted_core_main`), so a lane-branch
dispatch cannot exercise it. The proof is the first `main` push run after this
merges: its immutable-releases line must be a real result (PASS, or FAIL as
"disabled"), not UNKNOWN/403. That run id is cited in the lane transcript.

## Validation

- `uv run --frozen pytest -q tests/release/test_control_plane_attestation.py tests/workflows/test_release_plane.py tests/workflows/test_phase_scope.py`
  → 101 passed, 27 subtests passed.
- Full suite: NOT RUN (gate).

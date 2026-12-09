# Re-audit lane spec: l9-ci-core#463

Brief-SHA256: e47262f82b0cfbd02455581c20174182a05ecf90dc9b7b2d9b4edbe2054e2994
Brief: B10-REAUDIT-SPECS (CI-FR01, FACTORY-RELIABILITY-01 / W7 CI Convergence). The digest is the sha256 of the brief text as dispatched to the builder, from `Brief-Kind: docs` through its last PUBLISH bullet, UTF-8, LF line endings, one trailing newline.
Written: 2026-12-09, at the head named below. Facts are those observed at that head; anything not observed is UNKNOWN.

- PR: Quantum-L9/l9-ci-core#463, "fix(policy): classify the location-independent SDK rule id alongside the checkout-path one [M-124]"
- Head at writing: `55fa7ebac4720b53873fc51e343860a1078c590c`
- Base: `main`

## Intended change

The central SDK finding policy (`.github/actions/resolve-governance/semgrep-policy.yaml`) keys the L9-owned SDK broad-except rule only by Semgrep's checkout-path check_id (`l9.runtime.sdk.source.l9_ci.rulesets.semgrep.python.l9.baseline.python.broad-except`). Once SDK-156R (l9-ci-sdk#165) makes `provider_rule_id` location-independent, the SDK's exact-match lookup with a blocking default would block that advisory hygiene rule. The PR adds the location-independent mirror key `l9_ci.rulesets.semgrep.python.l9.baseline.python.broad-except` with the identical `policy_key` (`hygiene.python.broad-except`) and `mode` (`advisory`), and extends the policy note to say both forms are kept until the SDK pin advances. It also adds `tests/governance/test_semgrep_policy_sdk_key_mirror.py` and lists it in `Repo.mk` `REPO_TEST_MODULES`. The PR body states that it must land before SDK-156R.

## Facts observed at the head

- Diff: 3 files: `.github/actions/resolve-governance/semgrep-policy.yaml` (+5 -1: one new rule entry and the extended note), `Repo.mk` (+2 -1), and the new `tests/governance/test_semgrep_policy_sdk_key_mirror.py` (+127).
- The checkout-path key is unchanged. The new key carries the same `policy_key` and `mode`.
- Every test module under `tests/` that references `semgrep-policy` (9 modules, including the new mirror test) at the head: 75 tests, OK.
- `python3 -m unittest tests.workflows.test_self_ci_gating` at the head: 21 tests, OK.
- Check runs at the head: 26 success, 47 skipped, 2 failure (`Plan promotion canary` and `Promotion canary (Core)`), 0 pending. mergeable_state: clean.
- The `Plan promotion canary` job log (run 48156521254) fails with `cannot resolve Quantum-L9/l9-ci-sdk@main: HTTP Error 403: Forbidden`. `Promotion canary (Core)` then fails with `FAIL the canary plan did not succeed (failure)`. The brief assigns that red to lane B1, core#474 ("fix(canary): resolve repository heads over git, not the rate-limited REST API").

## Acceptance criteria

1. `semgrep-policy.yaml` classifies the location-independent SDK rule id `l9_ci.rulesets.semgrep.python.l9.baseline.python.broad-except` with the same `policy_key` and `mode` as the checkout-path id `l9.runtime.sdk.source.l9_ci.rulesets.semgrep.python.l9.baseline.python.broad-except`, which stays in place. No other classification, default mode or metadata version changes.
2. The existing semgrep policy tests pass at the head, and so does the new mirror test.
3. Every check run at the head is green (success, skipped or neutral). The two promotion-canary failures are owned by lane B1 (core#474). This criterion holds only once they are green at this PR's head; they are red at the head named here.

## UNKNOWN

- Whether the canary failures clear at this head once core#474 lands is UNKNOWN at writing.

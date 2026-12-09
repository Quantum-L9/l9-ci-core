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

## l9-ci-sdk#165 (paired with core#463)

This section is the re-audit lane spec for Quantum-L9/l9-ci-sdk#165. It carries the same Brief-SHA256 as this file (above). core#463 and sdk#165 are two halves of one SDK semgrep rule-id fix: core#463 classifies the location-independent id in the central policy, and sdk#165 makes `provider_rule_id` location-independent.

- PR: Quantum-L9/l9-ci-sdk#165, "[ci-core-pec-2026-12-sdk-156] Semgrep provider_rule_id must not embed the absolute checkout path (l9-ci-sdk#156)" (SDK-156R)
- Head at writing: `955e21f49b15f645f644fea166b1c8068d7d5efe`
- Base: `main` (Quantum-L9/l9-ci-sdk)
- Spec location: this spec lives in Quantum-L9/l9-ci-core (CTO ANSWERs M-CI-016 and M-CI-025: it is a section of the core#463 spec, its paired change), so that l9-ci-sdk's tracked MANIFEST.md is not touched. Every path, job and test named below is in Quantum-L9/l9-ci-sdk at the head named above, unless it says otherwise.
- Paired Core change: l9-ci-core#463 (the section above), which classifies the location-independent id in the central semgrep policy. Its PR body says it must land before this PR.

### Intended change

`l9-ci semgrep run` passes the packaged SDK ruleset directory as an absolute `--config` path, so Semgrep renders each packaged rule's `check_id` with the checkout location as a dotted prefix, and the SDK reported that string as `provider_rule_id`. The same rule therefore had a different id at every checkout path. The PR adds `_normalize_provider_rule_id()` to `l9_ci/providers/semgrep/provider.py`. The function cuts everything before the last occurrence of the marker `l9_ci.rulesets.semgrep.` and returns any `check_id` without that marker unchanged. `normalize()` applies it where `provider_rule_id` is derived from `check_id`. The PR body states that canonical_rule_id, identity resolution and every other output field stay unchanged. The PR also adds four tests to `tests/providers/semgrep/test_provider.py` and a lane report at `docs/campaigns/ci-core-pec-2026-12/SDK-156/REPORT.md`.

### Facts observed at the head

- Diff: 3 files: `l9_ci/providers/semgrep/provider.py` (+26 -1), `tests/providers/semgrep/test_provider.py` (+89 -0) and `docs/campaigns/ci-core-pec-2026-12/SDK-156/REPORT.md` (added, +63).
- `provider_rule_id` is assigned from `check_id` in one place (`provider.py:378`), through `_normalize_provider_rule_id`. Every later use passes that variable through.
- New tests: `test_provider_rule_id_is_path_independent`, `test_provider_rule_id_without_path_prefix_is_unchanged`, `test_provider_rule_id_prefix_preserves_canonical_identity` and `test_provider_rule_id_identity_map_resolution_is_unchanged`.
- `PYTHONPATH=. python3 -m pytest -q tests/providers/semgrep` at the head: 63 passed.
- Check runs at the head: 27 success, 1 skipped, 4 failure, 0 pending. mergeable_state: blocked. The failures are:
  - `Lint, type-check, test, coverage` (jobs 147777518891 and 147777460268): `Gate failed: tracked manifest must be current`.
  - `Reconcile repository derived state` (job 147777520307): `MANIFEST.md or the uv.lock root version does not match tracked truth.`
  - The required central check (the name at l9-ci-core `.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`; job 147777523259): `make validate` exited 2 at `Repo.mk:192: manifest-check`, because `MANIFEST.md` is stale. The added `docs/campaigns/ci-core-pec-2026-12/SDK-156/REPORT.md` is not listed (`Files: 461` -> `462`).

### Acceptance criteria

1. `provider_rule_id` never embeds the absolute checkout path for a rule loaded from the SDK-packaged ruleset. Two checkouts at different absolute paths yield an identical `provider_rule_id` (`l9_ci.rulesets.semgrep.<language>.<rule>`).
2. A `check_id` without the packaged-ruleset marker (a registry rule or a bare rule id) is reported unchanged. `canonical_rule_id` and `identity_resolution_status` are unchanged for both packaged and mapped rules.
3. The existing tests pass at the head, with none skipped, weakened or deleted. That covers `tests/providers/semgrep` and the repository's full CI test job.
4. Every check run at the head is green (success, skipped or neutral). At the head named here four are red, all from the stale tracked `MANIFEST.md`.

### UNKNOWN

- Whether a non-packaged rule loaded from another absolute local `--config` path (a consumer ruleset) still carries a path prefix is UNKNOWN. The diff leaves such ids unchanged, and no test at the head exercises that case.
- Whether the uv.lock root version also disagrees with tracked truth is UNKNOWN. The reconcile job names "MANIFEST.md or the uv.lock root version", and only the MANIFEST.md drift was observed in the log.

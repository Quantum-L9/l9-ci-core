# INT-SDK — qualify, release and activate l9-ci 2.1.0 (CI-FR01, FACTORY-RELIABILITY-01)

Lane: SDK integration. Repositories: Quantum-L9/l9-ci-core (this PR), Quantum-L9/l9-ci-sdk
(release source, read here). Read-only: Quantum-L9/l9-ci-debt-lsp, Quantum-L9/l9-ci-debt-intelligence.

## Acceptance (from the CTO brief)

1. l9-ci-sdk 2.1.0 passes every qualification and admission gate before release.
2. The 2.1.0 release is published and activated in a Core pin advance whose required checks are
   green.
3. SDK identity and profile capability names match those consumed by Core, LSP and
   Intelligence, with a test.

## Release candidate

`342f80b547eb228b394cb70464d34ac0897ec2bc`, qualified and pinned for tag `v2.1.0` by SDK-REL-2
(l9-ci-sdk#171, merged `ca78c6d`). See that PR's
`docs/campaigns/ci-constellation-v4/SDK-REL-2/SPEC.md` for CI, version consistency, reproducible
digests, the SBOM and Assurance range evidence. As of 2026-12-09 no `v2.1.0` tag exists and
PyPI lists only `1.0.0`. The SPEC assigns the tag push to the operator.

## Steps

| Step | Where | Change | State |
|---|---|---|---|
| 1 Admission | Core `.l9/sdk-compatibility.yaml` | list 342f80b5 with the default's fields; default unchanged | this PR |
| 2 Identity alignment | Core `resolve-governance/identity-maps/*.yaml` + test | Core maps assign no canonical id that differs from the SDK map | pending CTO answer |
| 3 Release | l9-ci-sdk tag `v2.1.0` at 342f80b5 → `publish.yml` | operator step per SDK-REL-2 | pending CTO answer |
| 4 Activation | Core `org-ci.yml` action pins → step 1 merge revision; default → 342f80b5; `render_sdk_pins.py` | §16 pin advance | after step 1 merges |

Step 1 is inert for consumers. `render_sdk_pins.py --check` makes the scan fallback equal
`default.revision`, and the pinned `provision-sdk` refuses any revision its own manifest does not
list. So the default can move only together with the action pins, once they point at a revision
that lists 342f80b5 (step 4).

## Step 1 evidence (admission)

- `requirements.txt` sha256 at 7de738e9 and at 342f80b5: both
  `96cad34733f60567c110bc9b7a25679ae5d2c76a3107dad8e118868ab59b70e3`. The runtime lock
  `cpython-3.12.14-linux-x86_64.txt` is unchanged.
- `git merge-base --is-ancestor 7de738e9 342f80b5`: exit 0.
- `git diff --stat 7de738e9 342f80b5 -- l9_ci/schemas l9_ci/artifacts`: empty, so the artifact
  protocols are unchanged.
- The integration contract is still `l9.integration-contract/v1`. Its metadata is `2.1.0`, with
  one additive coverage note from #160.
- All 17 `required_cli_paths` answer `l9-ci <path> --help` from a wheel built from
  `git archive 342f80b5` (CPython 3.12).
- Tests: `tests/provisioning/test_sdk_admit_342f80b.py`. The manifest-reading groups under
  `tests/provisioning`, `tests/repo_execution`, `tests/tools/test_advance_core_action_pins.py`
  and `tests/workflows/test_{promotion_canary,release_plane,org_runtime_interface,assurance_shadow_observations,sdk_contract_check_revision}.py`
  pass (396 tests). Full suite NOT RUN locally (CI owns it).

## Name alignment findings (read at SDK `ca78c6d`, Core `e2e6667`, LSP `ca4d7de`, Intelligence `53b55fa`)

- **Semgrep profiles.** The SDK defines `l9-standard` (default) and `l9-baseline`, identical at
  every revision any consumer pins. Every profile a consumer passes is defined: Core's
  `invoke-sdk` `semgrep-profile`, LSP `DEFAULT_RULESET = "l9-baseline"` and Intelligence
  `regression.py` `"ruleset": "l9-baseline"`.
- **Governance `sdk_profile` (`ci_fast`, `ci_deep`).** All four repositories declare them in
  `.github/governance/execution-profiles.yaml`, and Core's `ALLOWED_SDK_PROFILES` validates
  them. They are emitted as `sdk-profile` but never reach SDK `--profile`, so they are
  consistent and are not SDK package names.
- **Capability inventory.** Core `plan-required-instances` reads `l9.capability-inventory/v1`.
  Its state sets match the SDK schema exactly, and its language targets equal the SDK's
  `SUPPORTED_LANGUAGES`.
- **Identity: divergence.** Core's central scan passes Core's own maps with `--identity-map`,
  which replaces the SDK's packaged `identity-map.yaml` (`status: authoritative`).
  - Four provider ids get a different canonical id in Core than in the SDK:
    - `subprocess-shell-true` → `L9-PYTHON-SUBPROCESS-SHELL-TRUE`
    - `dangerous-subprocess-use-tainted-env-args` → `L9-PYTHON-SUBPROCESS-TAINTED-ARGS`
    - django `subprocess-injection` → `L9-PYTHON-SUBPROCESS-TAINTED-ARGS`
    - `jsonwebtoken … hardcoded-jwt-secret` → `L9-TS-JWT-INSECURE`
  - Twelve SDK-mapped provider ids are absent from Core's maps, so they are unresolved in the
    org scan.
  - LSP and Intelligence resolve through the SDK default, so the same finding carries different
    identities in Core and in the debt plane.

## Decisions

- **Admission before default.** This follows the two-step promotion precedent (#404, #408 then
  #395, #488).
- **342f80b5, not SDK `main`.** SDK-REL-2 pins the release SHA by master CTO decision. sdk#170
  (`0f215f0d`) and sdk#171 (`ca78c6d`) post-date it and are not in 2.1.0.
- **Core #491 coordination.** #491 classifies the location-independent key
  `l9_ci.rulesets.semgrep.python.l9.baseline.python.broad-except` beside the checkout-path key.
  342f80b5 carries no SDK-side normalization of `provider_rule_id`: `provider.py` uses Semgrep's
  raw `check_id`. Whether it already emits the location-independent form is UNKNOWN. The
  guaranteed form arrives with sdk#165 (SDK-156) and a later pin advance. #491 classifies both
  forms, so activating 342f80b5 cannot break it.

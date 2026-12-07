# CORE-PINS — integrity-verified gh and gitleaks pins

Campaign `pec-hardening-2026-12`, lane CORE-PINS (builder). Operator decision
of 2026-12-07, relayed by the master CTO: Core is the canonical owner of
shared toolchain pins; Cursor-Governance consumes them (its lane D15-A reads
`locks/<tool>-<version>.json` beside actionlint's and refuses an absent lock).
This lane is independent of CORE-JUDGE: no shared files, separate PR.

## Spec

1. Each lock carries an exact version, the release asset per supported
   platform (`linux-x64` and `linux-arm64`), and the sha256 of each asset.
2. Every sha256 is taken from the upstream release's published checksums file
   and cross-checked by downloading the asset and hashing it locally.
3. The lock validation accepts the new entries; tests run in both directions
   (valid locks pass; a wrong checksum or a missing field is refused).
4. No credentials anywhere. Integrity is verified by checksums only.
5. Independent of CORE-JUDGE.

## Shape

`l9.binary-lock/v1`, exactly as `locks/actionlint-1.7.12.json`: `schema`,
`version`, `release` (the upstream release tag page), `platforms` mapping
`linux-x64` / `linux-arm64` to `{asset, sha256}`. The shape carries no URL
field; an asset's download URL is the `release` URL with `/releases/tag/`
replaced by `/releases/download/`, followed by `/<asset>` (tested by
`asset_url` in `tests/actions/test_consumer_ci_binary_locks.py`).

## Pins

| Tool | Version | Why this version |
|---|---|---|
| gh | 2.106.1 | newest stable `cli/cli` release tag on 2026-12-07 (`git ls-remote --tags`: v2.106.0, v2.106.1; no later tag) |
| gitleaks | 8.24.3 | already `toolchain-lock.json` `gitleaks`; unchanged |

### gh 2.106.1 (`locks/gh-2.106.1.json`)

| Platform | Asset URL | sha256 (upstream `gh_2.106.1_checksums.txt`) | sha256 (downloaded, hashed locally) |
|---|---|---|---|
| linux-x64 | `https://github.com/cli/cli/releases/download/v2.106.1/gh_2.106.1_linux_amd64.tar.gz` | `1bbab1a7006c882dcfb729ea48dd592958b0a681b38da26692018f941955266d` | `1bbab1a7006c882dcfb729ea48dd592958b0a681b38da26692018f941955266d` |
| linux-arm64 | `https://github.com/cli/cli/releases/download/v2.106.1/gh_2.106.1_linux_arm64.tar.gz` | `b661012cb007e5bb27ddc95946c1a4280d266f93af0c99cae7623b7480b72024` | `b661012cb007e5bb27ddc95946c1a4280d266f93af0c99cae7623b7480b72024` |

### gitleaks 8.24.3 (`locks/gitleaks-8.24.3.json`)

| Platform | Asset URL | sha256 (upstream `gitleaks_8.24.3_checksums.txt`) | sha256 (downloaded, hashed locally) |
|---|---|---|---|
| linux-x64 | `https://github.com/gitleaks/gitleaks/releases/download/v8.24.3/gitleaks_8.24.3_linux_x64.tar.gz` | `9991e0b2903da4c8f6122b5c3186448b927a5da4deef1fe45271c3793f4ee29c` | `9991e0b2903da4c8f6122b5c3186448b927a5da4deef1fe45271c3793f4ee29c` |
| linux-arm64 | `https://github.com/gitleaks/gitleaks/releases/download/v8.24.3/gitleaks_8.24.3_linux_arm64.tar.gz` | `5f2edbe1f49f7b920f9e06e90759947d3c5dfc16f752fb93aaafc17e9d14cf07` | `5f2edbe1f49f7b920f9e06e90759947d3c5dfc16f752fb93aaafc17e9d14cf07` |

Method: the checksums files and assets were fetched over HTTPS from the
`releases/download/` URLs above with no credentials, then `sha256sum` over each
asset. All four agree with the upstream checksums file. The checksums files
themselves are not signature-verified here (UNKNOWN: upstream signing not
checked); integrity rests on the two independent observations above.

## Changes

- `.github/actions/install-consumer-ci/locks/gh-2.106.1.json`, `locks/gitleaks-8.24.3.json` — the two locks.
- `.github/actions/install-consumer-ci/toolchain-lock.json` — adds `"gh": "2.106.1"`.
- Lock-key bookkeeping the existing validators require for a new key
  (`tools/l9_repo/tool_ownership.py` `build_manifest`: one ownership entry per
  lock key): `tool_ownership.py` `TOOLS["gh"]`, `core-owned-tools.json`
  `non_dependency_lock_keys.gh` (gh is a release binary, not a
  package-manager dependency), the regenerated `tool-ownership.json`, and the
  exact-key assertions in `tests/actions/test_install_consumer_ci.py` and
  `tests/workflows/test_workflow_toolchain_pins.py`.
- `tests/actions/test_consumer_ci_binary_locks.py` — validates every shipped
  `l9.binary-lock/v1` lock (actionlint's included) against its file name and
  `toolchain-lock.json`, requires both Linux platforms for gh and gitleaks, and
  refuses missing fields, malformed or mismatched checksums, unknown fields and
  platforms, and wrong schema, version or release.

## Decisions (lane-local)

- Platform keys follow actionlint's lock (`linux-x64`) and the biome lock tests
  (`linux-arm64`); upstream asset names keep their own spelling
  (`amd64` / `x64`).
- No `url` field: adding one would change the actionlint shape the consumer
  parses. The URL is derived, as stated above.
- The lock validator lives in the test module: Core installs neither binary,
  so there is no installer to carry it, and the lane adds no production code.

## Open: AGENTS.md §26 versus a gh lock key

AGENTS.md §26 (operator decision, 2026-11-14): "A tool is locked only when
Core runs it in a workflow step or a stamped profile configures and runs it; a
tool nothing runs is not added." `tests/tools/test_tool_ownership.py`
`test_every_owned_tool_is_run_or_stamped` enforces it. No Core workflow runs
gh and no profile stamps it, so the `gh` lock key fails that test. Resolving it
needs a decision outside this lane's write paths (an amendment to §26, or a
Core surface that runs gh); it is raised to the CTO and the test is not
weakened.

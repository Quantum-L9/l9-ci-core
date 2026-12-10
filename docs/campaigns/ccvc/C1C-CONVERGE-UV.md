# C1c — binding-converge provisions uv for library refreshes (CCVC)

Brief-SHA256: 8fa4395cfaa2b2575cb07b5dd866495a2c57e61fbe1cdbbb62e291871c0a6b38

The digest covers the CTO ASSIGN `CCVC-C1-QUALIFY-BUILD` text, from its first
line through its last, with LF line endings and a trailing newline.

## Question

The brief asked, for the qualifying pair Gate_SDK → Constellation.Gate:
does `ubuntu-latest` in binding-converge's Converge job have the uv, curl and
python3 that `constellation-gate/scripts/lock_requirements.sh` needs? It asked
for an answer from a real run, not an assumption.

## Evidence

- **The real run.** Template binding-schedule run 48247568368, job
  148109734609 (the `converge / plan` job of `binding-converge.yml` on
  `ubuntu-latest`, 2026-12-09). Its log header reads:

  ```
  Image: ubuntu-26.04
  Version: 20261129.15.1
  Included Software: https://github.com/actions/runner-images/blob/ubuntu26/20261129.15/images/ubuntu/Ubuntu2604-Readme.md
  ```

- **That image's software list** (`Ubuntu2604-Readme.md` at that tag):
  - `- Python 3.14.4` (line 26)
  - `| curl | 8.18.0-1ubuntu2.8 |` (line 259)
  - no `uv` entry anywhere in the document.

- **What the consumers need.**
  - Constellation.Gate `lock_requirements.sh` says
    `Usage: bash <this script> [package]   (needs uv, curl, python3)`.
  - Cognitive.Engine.Graphs and Enrichment.Inference.Engine declare
    `refresh: "uv lock --upgrade-package {package}"`.

## Verdict

- curl: present.
- python3: present (3.14.4, the image default, not the lock's 3.12.14).
- **uv: absent.** Every Gate SDK library refresh would fail at its first uv
  call, before the engine reads the lock back.

## Fix

`.github/workflows/binding-converge.yml`, converge job, two steps added before
`Converge`. They copy `release-runner.yml`'s pinned selections:

- `actions/setup-python@6d4fd22b…` (v7.1.0), `python-version: "3.12.14"`.
- `astral-sh/setup-uv@1db35dd8…` (v10.4.0), `version: "0.13.8"`,
  `enable-cache: false`.

Both versions are the lock's `toolchain-lock.json` values (`python`, `uv`).
`tests/workflows/test_workflow_toolchain_pins.py` already binds every
workflow's `python-version` and setup-uv `version` to that lock, and it passes
with the new steps. A consumer's stamped `uv.toml` carries
`required-version = "==<lock>"`, so only the lock's uv is accepted.

The engine is unchanged. No new step runs consumer code.

## Regression test

`tests/workflows/test_binding_converge_toolchain.py` is listed in both
`REPO_TEST_FAST_PATHS` and `REPO_TEST_MODULES`. It fails when the converge job
lacks a uv or Python setup before `Converge`, or selects uv without an explicit
version.

- Against `origin/main`'s `binding-converge.yml`:
  `['no uv setup before Converge', 'no python setup before Converge']`.
- After the fix: `OK`.

## Remaining proof

The first binding run after l9-repo-template#89 moves the pin to a Core commit
containing this change shows the real Converge-step environment. That run is
cycle step 2 of the CCVC qualifying cycle.

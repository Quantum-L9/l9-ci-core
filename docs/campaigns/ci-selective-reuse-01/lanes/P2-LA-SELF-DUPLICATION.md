# P2 L-A: Core stops repeating its own checks

Campaign CI-SELECTIVE-REUSE-01, phase P2-REUSE-ACTIVATION. "The required
check" is `.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`
(org-ci.yml job `analyze`).

## What ran twice on one Core head

Read from Organization CI run 51099537313 (2026-12-22, merge commit `7a31de5`)
beside the other runs of the same head.

| Work | First owner, kept | Second copy, removed |
|---|---|---|
| Toolchain check, `ruff check`, `ruff format --check`, `mypy` | `analyze`, `make check` | `self-ci.yml` job `Lint and Type Check`, and `make check` in `Repository contract` |
| `make validate` | `analyze` | `make validate` in `Repository contract` |
| On a pull request or merge group: gitleaks on the event's commits, pip-audit on a changed lock | `scanners` | `self-security.yml` through `security.yml` |

`self-toolchain-audit.yml` now starts on a pull request only when the change
touches a file its own scope step watches. Before, it started on every pull
request and reported "not applicable".

## What did not run twice, and stays

The plan was to remove the `Repository contract` job, once the required check
was proven to run the 104 modules of `REPO_TEST_MODULES` on the same head.
**It does not.** Under TEST-NIGHTLY that run logs "no test phase on
pull_request" and "setup + validate + check". `make test` in
`Repository contract` is the only pull-request run of those modules, and Core
is not a leg of `nightly-full-suite.yml` (its nightly is `nightly-deep.yml`).

So the job stays, with its coverage upload, and keeps the two checks nothing
else runs: Core self-pins are ancestors of `main`, and the SDK revision mirrors
render the manifest (moved here from the removed lint job).

Bandit stays in `self-security.yml`. It is advisory.

**The gitleaks scan of the whole Git history stays, on a push to `main`.**
`scanners` reads only the commits an event adds. The nightly sink reads only the
current files and reports without failing. Neither finds a secret that was
committed and later deleted, which is why the coverage matrix rated removing
`security.yml` "NOT-EQUIVALENT: keep"
(`docs/campaigns/ci-fr01/CI-M2-COVERAGE-MATRIX.md` §5.A, item 1). So
`self-security.yml` still calls `security.yml` on every push to `main`: the
history scan runs there and fails on a finding. What a pull request and a merge
group lose is only the repeat of it. pip-audit repeats `scanners` there only when
the push changes a dependency manifest or lock.

## Effect on merge protection

None today: no live ruleset requires any of the removed names (rules of `main`
read 2026-12-22). The unapplied payload
`docs/release/rulesets/core-main-protection.json` no longer lists them.
Until the operator applies the L-K record, ruff, mypy and `make validate` run
on every Core pull request but block no merge, exactly as before this change.
The payload must not be applied before that: alone, it requires none of them
(`docs/release/rulesets/README.md` § Apply).

## One list of test modules

`tests/pr-modules.mk` names every `tests/**/test_*.py` file once, in
`REPO_TEST_MODULES` (`make test`) or `UNIT_TEST_MODULES` (`make test-unit`).
`tools/render_test_modules.py` generates it and `--check` fails when it is
stale. It replaces four hand-kept copies: the lists in `Repo.mk` and
`self-ci.yml`, and their frozen copies in two test files.

- A new test file joins `UNIT_TEST_MODULES` when the tool is run, and fails
  `tests/tools/test_render_test_modules.py` until it is.
- Both targets keep the guards: a missing file or a collection of zero fails.
- `REPO_TEST_FAST_PATHS` stays in `Repo.mk`: the merge policy reads it there.

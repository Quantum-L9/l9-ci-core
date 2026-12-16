# Core test-scope signal: `L9_CORE_TEST_SCOPE`

Core's repository verification (`.github/actions/run-repository-verification/run.py`)
tells a consumer when a test run is the **whole suite by Core's decision**. It
does so through one environment variable on one run.

## Contract

| | |
|---|---|
| Name | `L9_CORE_TEST_SCOPE` |
| Value | `full` (the only value) |
| Set on | the final test phase's run that Core makes the facade's whole suite (`make test`) in place of the bounded phase, by its own decision |
| Absent on | every other phase and run |
| Owner | Core: `run_v2` removes the name from the environment before the first phase, so a caller's value is never inherited |

`L9_CORE_TEST_SCOPE=full` is set exactly when `full_suite_argv` chose the
facade's whole suite, that is, a make-v2 consumer that Core's
`.l9/pr-test-scope.json` has `on`, on a `pull_request` or `merge_group`, where:

- the scope could not be resolved (`tools/pr_test_scope.py` answered `full`,
  or failed); or
- a scoped run misfired (`scope_misfired`) and Core reruns the whole suite.

That run is Core's fail-safe (CCVC L3): Core asked for every test. A consumer
whose `make test` narrows itself on a pull request (by its own changed-file
selection) would otherwise run a partial selection inside Core's required
check.

**A consumer that does not read the variable is unchanged.** It is absent
from every run except that one, and on that run it only adds a variable. No
phase, argument, budget or exit code changes. A consumer should treat
`L9_CORE_TEST_SCOPE=full` as "run the whole suite; do not narrow it", and must
not treat its absence as anything.

The signal is not a permission and carries no token. It needs no
organization contract change.

## Honouring it: Cursor-Governance

Cursor-Governance is the one consumer Core has `on` whose `make test` narrows
itself on a pull request (`make test` -> `Repo.mk` `repo-test` ->
`ops/make/quality.mk` `pytest-suites` -> `ops/scripts/run_pytest_suites.sh`,
which sources `ops/scripts/lib/ci_pr_scope.sh`). At Cursor-Governance main
`6067eef5`, a `pull_request` run selects the PR's changed files
(`l9_ci_pr_changed_files`), and `L9_CI_FULL_SUITE=1` is refused there
(`POLICY_PR_DEEP_FORBIDDEN`), so Core's fail-safe `make test` ran a partial
selection.

The change that honours the signal is two hunks. It is a separate
Cursor-Governance pull request and is not made by Core:

```diff
--- a/ops/scripts/lib/ci_pr_scope.sh
+++ b/ops/scripts/lib/ci_pr_scope.sh
@@ -55,6 +55,13 @@ _l9_ci_path_unsafe() {
 l9_ci_pr_changed_files() {
   local sha parents diff_file path count=0
   local -a kept=()
+  # Core's whole-suite fail-safe (l9-ci-core docs/core-test-scope.md): Core
+  # asked for every test, so the pull request is not narrowed. Only the value
+  # `full` is honoured; anything else is ignored.
+  if [[ "${L9_CORE_TEST_SCOPE:-}" == "full" ]]; then
+    _l9_ci_scope_full "L9_CORE_TEST_SCOPE=full"
+    return 1
+  fi
   if [[ "${L9_CI_FULL_SUITE:-}" == "1" ]]; then
     if [[ "${GITHUB_EVENT_NAME:-}" == "pull_request" ]]; then
       printf 'POLICY_PR_DEEP_FORBIDDEN: L9_CI_FULL_SUITE=1\n' >&2
--- a/ops/scripts/run_pytest_suites.sh
+++ b/ops/scripts/run_pytest_suites.sh
@@ -87,6 +87,10 @@ profile=local
 if [[ "$scope_rc" -eq 1 && "${GITHUB_ACTIONS:-}" == "true" ]]; then
   case "${GITHUB_EVENT_NAME:-}" in
     schedule | workflow_dispatch | merge_group) profile=ci ;;
   esac
+  # Core's whole-suite fail-safe runs the unscoped suite inside a required
+  # check; the ci profile (declared xdist) keeps it within the suite timeout,
+  # as for merge_group above.
+  [[ "${L9_CORE_TEST_SCOPE:-}" == "full" ]] && profile=ci
 fi
 if [[ -x "$ROOT/.venv/bin/python" ]] && "$ROOT/.venv/bin/python" -c 'import pytest' 2>/dev/null; then
```

Return status 1 is the helper's existing "not narrowed" answer, so
`run_pytest_suites.sh` runs without `--changed-file`. The second hunk selects
the `ci` profile, as that script already does for `merge_group`, where a serial
whole suite reached the 1800 s suite timeout. `L9_CI_FULL_SUITE=1` on a pull
request stays refused: only Core's own signal lifts the narrowing.

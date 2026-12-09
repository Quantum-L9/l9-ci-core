# RELEASE-FRICTION-ELIMINATION — Lane A: separate make phases in the release build

Brief-SHA256: 5c5019cb0e667ab8de45c7e7d383708c667770569e7c724a055f7c9e1580d20f

(The hash covers the lane brief `B22-RFE-A-CORE-BUILD-PHASES` exactly as it was
delivered, from `Brief-Kind: builder` through its final newline.)

## Defect

`tools/l9_release/build.py` `run_phases` ran the make-v1 precondition as one
invocation, `make setup validate check test`. Make reads the Makefile once per
invocation. Consumer Repo.mk files resolve the interpreter at parse time, for
example:

```make
PYTHON := $(shell if [ -x "$(CURDIR)/.venv/bin/python" ]; then …; else command -v python3; fi)
```

`l9-repo-template` Repo.mk:24-29 does this, and so did Quantum-L9/Enrichment.Inference.Engine
before d873c06. In a single invocation that resolution happens before
`repo-setup` creates `.venv`, so `validate`, `check` and `test` all ran under
the system `python3`. Org CI (repository verification) runs one Make
invocation per phase, which is why CI never showed it. EIE PR #584 commit
d873c06 worked around the engine inside the consumer (`:=` changed to `=`).
This lane removes the cause in the engine instead. That PR was read only and
this lane takes no ownership of it.

## Change

| File | Change |
|---|---|
| `tools/l9_release/build.py` | `run_phases` clones the exact commit once and runs `make setup`, `make validate`, `make check` and `make test` as four sequential invocations in that one checkout with the same environment. The first non-zero phase raises `ReleaseRefused("make-v1 phase <name> failed …")` and later phases do not run. The module docstring states the per-phase contract. |
| `tests/release_engine/test_build_phases.py` | New regression witness (below). |
| `Repo.mk` | The witness is registered in `REPO_TEST_FAST_PATHS` and `REPO_TEST_MODULES`, so the required check (`make test`, i.e. `repo-test`) collects it. It is not listed in the self-ci Unit tests job: `test_every_discovered_module_is_classified_once` requires each module in exactly one bucket. |

There is no new subsystem, workflow, App, credential, schema or CLI flag.
`PHASES` is unchanged (`setup validate check test`), and so are `--phases` and the build record.

## Decisions (lane-local)

- **One checkout for all phases.** Setup's results (the venv, installed tools)
  must be what the later phases use, so each phase does not get its own clone.
  The checkout is a clean `--no-local` clone detached at the exact commit
  (`gitops.clean_clone`, unchanged).
- **`test`, not `test-fast`.** Both facades define `test` as the whole suite.
  make-v2's `test-fast` is the bounded pull-request selection and is never a
  release gate. The engine keeps invoking `test` for both facades.
- **No skip when `make` is absent.** The engine itself needs `make`, so the
  witness fails rather than skipping silently.

## make-v1 / make-v2 facade contracts preserved

| Evidence | Result |
|---|---|
| `git diff --stat c00a4e3 -- tools/l9_repo/facades Makefile tools/l9_repo/contract.py` | empty |
| sha256 `tools/l9_repo/facades/make-v1.mk` before and after | `59d75892d7c8af83916187c5af612d2c9697741a68017265059567e4ea33cba6` both |
| sha256 `tools/l9_repo/facades/make-v2.mk` before and after | `7ac0aec8e961d2b755fc6eb3fd89a7811b04795e2bad8b9265601ebe83722b8b` both |
| Root `Makefile` is the released make-v1 facade (`test_core_makefile_is_the_released_facade`) | pass |
| Witness fixtures use `render_facade("make-v1")` and `render_facade("make-v2")` byte for byte | v1: `setup validate check test`, each after setup on the venv. v2: same order, `test-fast` never invoked. |
| The engine invokes only the facade verbs `setup`, `validate`, `check`, `test` (the shared verbs of both ABIs) | `test_each_phase_is_its_own_make_invocation_in_order` asserts the exact argv list `[["make","setup"],["make","validate"],["make","check"],["make","test"]]` |

## Regression witness: `tests/release_engine/test_build_phases.py`

The fixture consumers resolve `PYTHON :=` at parse time, exactly like the
defect's trigger. `repo-setup` creates `.venv/bin/python`. Every later phase
exits 3 unless `$(PYTHON)` is that venv interpreter, and it logs
`<phase> <interpreter output> <marker at revision>`.

| Test | Proves |
|---|---|
| `test_make_v1_phases_after_setup_use_the_established_venv` | Phases after setup run on the venv setup created (the defect). |
| `test_make_v2_runs_the_full_test_phase_not_test_fast` | make-v2 consumers run `setup validate check test`. Full suite, no `test-fast`. |
| `test_each_phase_is_its_own_make_invocation_in_order` | Four separate `make <phase>` invocations, in order. |
| `test_phases_share_one_checkout_at_the_exact_revision` | Every phase reads the requested commit's content, not the newer HEAD. One `phases` checkout holds the venv. |
| `test_a_failing_phase_stops_later_phases_and_refuses` | For each phase: refusal names it, make's non-zero exit is reported, and no later phase runs. |
| `test_two_builds_of_one_revision_are_byte_identical` | `build --phases run` end to end, twice: every output file byte-identical. Phases ran in full both times. |
| `test_a_failing_phase_produces_no_artifacts` | A failing `check` refuses the build before any artifact is written. |

### Failing run against pre-fix `build.py` (base `c00a4e3`)

Run in a `git archive c00a4e3` export with only this test file added:

```text
test_a_failing_phase_produces_no_artifacts ... FAIL
test_two_builds_of_one_revision_are_byte_identical ... ERROR
  test_a_failing_phase_stops_later_phases_and_refuses (failing='setup') ... FAIL
  test_a_failing_phase_stops_later_phases_and_refuses (failing='validate') ... FAIL
  test_a_failing_phase_stops_later_phases_and_refuses (failing='check') ... FAIL
  test_a_failing_phase_stops_later_phases_and_refuses (failing='test') ... FAIL
test_each_phase_is_its_own_make_invocation_in_order ... ERROR
test_make_v1_phases_after_setup_use_the_established_venv ... ERROR
test_make_v2_runs_the_full_test_phase_not_test_fast ... ERROR
test_phases_share_one_checkout_at_the_exact_revision ... ERROR
Ran 7 tests
FAILED (failures=5, errors=5)
l9_release.errors.ReleaseRefused: make-v1 phases failed (2): validate: PYTHON resolved to system-python3 before setup created .venv
```

### Passing run after the fix

```text
test_a_failing_phase_produces_no_artifacts ... ok
test_two_builds_of_one_revision_are_byte_identical ... ok
test_a_failing_phase_stops_later_phases_and_refuses ... ok
test_each_phase_is_its_own_make_invocation_in_order ... ok
test_make_v1_phases_after_setup_use_the_established_venv ... ok
test_make_v2_runs_the_full_test_phase_not_test_fast ... ok
test_phases_share_one_checkout_at_the_exact_revision ... ok
Ran 7 tests
OK
```

## Real-toolchain demonstration (real `uv`, real `python3 -m venv`)

This uses a consumer like EIE: `repo-setup` runs `python3 -m venv .venv`, and
`PYTHON :=` is resolved at parse time. `validate` and `check` assert they run
inside a venv (`sys.prefix != sys.base_prefix`). `test` asserts the same, then
runs the consumer's unittest suite. `repo-test-fast` exits 1, so invoking it
would fail the release. The engine `l9_release build --phases run` ran twice
on the same commit, with the real `uv build` and the setuptools backend.

Before the fix (`c00a4e3`) it was refused at `validate`, which was running
under the system interpreter:

```text
l9_release.errors.ReleaseRefused: make-v1 phases failed (2): Traceback (most recent call last):
    import sys; assert sys.prefix != sys.base_prefix, sys.prefix; print("validate in", sys.prefix)
AssertionError: /usr/local
make: *** [Repo.mk:6: repo-validate] Error 1
```

After the fix, both builds pass and are byte-identical:

make-v1 consumer, commit `9caa5c21078fcd870fefa2d2b1412ad44bd7d56a`:

```text
--- build 1 SHA256SUMS
a7744c7a7edf04e71f277d65e8edb8a9905cebaec7924205cb0bb29d093bda96  release_fixture-1.0.0-py3-none-any.whl
7ee39a6d95d3b535e1a32f91f506d67833bdd544cd8cbdf7481c0d5d7f2cb501  release_fixture-1.0.0.tar.gz
--- build 2 SHA256SUMS
a7744c7a7edf04e71f277d65e8edb8a9905cebaec7924205cb0bb29d093bda96  release_fixture-1.0.0-py3-none-any.whl
7ee39a6d95d3b535e1a32f91f506d67833bdd544cd8cbdf7481c0d5d7f2cb501  release_fixture-1.0.0.tar.gz
byte-identical: True
```

make-v2 consumer, commit `5b6be4656ecd2274aecf0dc6f7ce80b5d68118f7`:

```text
--- build 1 SHA256SUMS
8b5579cf74ea474794f6bd806cb152858d4673a684523e17184b2aa7829354b8  release_fixture-1.0.0-py3-none-any.whl
808f118a4fa84db24387a17537241a9b85d3a29c5abb3a2f3099ab57e428a282  release_fixture-1.0.0.tar.gz
--- build 2 SHA256SUMS
8b5579cf74ea474794f6bd806cb152858d4673a684523e17184b2aa7829354b8  release_fixture-1.0.0-py3-none-any.whl
808f118a4fa84db24387a17537241a9b85d3a29c5abb3a2f3099ab57e428a282  release_fixture-1.0.0.tar.gz
byte-identical: True
```

(Fixture commits embed the commit time, so each new run gets new commit SHAs
and new artifact hashes. Within one run, the two builds of one commit are
always identical.)

## Local verification

| Run | Result |
|---|---|
| `python -m unittest tests/release_engine/test_build_phases.py` | 7 OK |
| release_engine units, integration, runner and contract wiring; `test_core_self_hosting`; `test_self_ci_gating`; `test_org_policy_pin`; `test_self_sonar`; `test_unittest_collectability`; `test_facade` | 150 OK |
| `test_manifest_integrity`, `test_repo_mk`, `test_core_policy`, `test_pr_test_scope` | 85 OK (1 pre-existing skip) |
| `repo-validate` leaves (`l9_repo validate`, `core-validate`, workflow integrity) | PASS |
| `make check` on the pinned toolchain (ruff 0.16.1, mypy 2.3.0) | PASS |
| `make test` (full repo-test subset) | NOT RUN locally. The session's execution gate refuses it in a chat turn, and the required check runs it in CI. |

# CIR-L8 — Night Two Core full-suite leg failures: l9-state and l9-node-template

Campaign `cir-2026-12-12` (CTO-CI-RELIABILITY). CTO ASSIGN msg CIR-A18.
Brief-SHA256: `9607735c54ae7c5c018cc74f5a103d8b2c69dc3ae289a71bdfe8cab9ddfcac33`.

Base: `origin/main` @ `7662a65c`. Governing projection:
`l9.projection/coding-agent-execution@1`, bundle `@acbd296b0714`.

Evidence is from the natural scheduled run "Nightly full suite (Core)"
48962413843 (2026-12-12T10:18:30Z), the first night whose plan produced legs.
No nightly workflow was dispatched or rerun (CIR-001).

## 1. l9-state: an environment defect, owned by Core (fixed in this PR)

### Evidence

Job 150594486417 logged the following, in order:

1. `+ make setup`, then pip printed `Defaulting to user installation because
   normal site-packages is not writeable`. So the consumer's
   `$(PYTHON) -m pip install -e '.[dev]' -r requirements-ci.txt`
   (`l9-state:Repo.mk:6,11`, with `PYTHON ?= python3`) ran on the runner
   image's system `python3`.
2. `+ make test` failed with four collection errors:
   `tests/test_mongodb_failover_load.py`, `test_mongodb_replica_set_evidence.py`,
   `test_mongodb_terminal_receipts.py` and `test_state_budget_witness.py`.
3. The traceback runs from
   `~/.local/lib/python3.12/site-packages/pymongo/pyopenssl_context.py:32`
   through `/usr/lib/python3/dist-packages/service_identity/pyopenssl.py:32`
   to `/usr/lib/python3/dist-packages/OpenSSL/crypto.py:846`, and ends in
   `AttributeError: module 'lib' has no attribute 'GEN_EMAIL'`.
4. In words: the image's pyOpenSSL loaded against the `cryptography` the
   consumer installed into `~/.local`.

### Owner

Core owns this, because Core provisions the leg's interpreter:

- **The nightly leg isolates nothing.**
  `.github/workflows/nightly-full-suite.yml`, job `suite` (base L107-145):
  checkout, consumer checkout, then
  `./.github/actions/run-repository-verification`. There is no setup-python,
  no venv and no PATH change.
- **The PR-time job already fixed this exact defect.**
  `.github/workflows/org-ci.yml:3053-3131`, analyze job: `verification_python`
  (`actions/setup-python@6d4fd22b…`, `python-version: "3.12.14"`) and
  `verification_venv`. The venv's own proof refuses system and user
  site-packages, and its `bin` is prepended to PATH. That was operator decision
  CI3=A (2026-12-09, `docs/campaigns/ci-fr01/VERIFY-VENV.md`), and its comment
  cites the same `GEN_EMAIL` failure on l9-state#9. The nightly leg was never
  given the same steps.
- **l9-state's Makefile is not the defect.** It installs with whichever
  `$(PYTHON)` / `python3` it is given and uses no `--user` flag. pip's `--user`
  fallback is triggered by the system interpreter Core handed it.

### Fix

The suite job now runs `verification_python` and then `verification_venv`
immediately before `verify`. Both are org-ci's steps: the same setup-python
pin, the same lock version, and the same `run`/`env` byte for byte. Org-ci's
lean-gate `if:` is dropped, because every nightly leg runs its whole suite, so
every leg is isolated.

### Tests (`tests/workflows/test_nightly_full_suite.py`, class `VerificationVenvTests`)

| Test | Pins |
|---|---|
| `test_locked_python_then_venv_precede_verification` | python → venv → verify, adjacent |
| `test_setup_python_is_sha_pinned_at_the_lock_version` | full-SHA pin; `python-version` = `toolchain-lock.json` `python` |
| `test_the_venv_step_is_org_ci_s_step_without_its_lean_gate` | same `uses`/`with`/`run`/`env` as org-ci (drift guard); no `if:`; no `--system-site-packages` |
| `test_the_venv_step_builds_an_isolated_venv_when_executed` | runs the step's script; it exports the venv and `pyvenv.cfg` has `include-system-site-packages = false` |

Org-ci's executed proofs (`tests/workflows/test_org_ci_verification_venv.py`)
cover the refusal cases for the same script: system site-packages, wrong
version and missing setup-python output.

### Local proof that l9-state's affected tests collect in the isolated environment

- **Setup.** A fresh `python3.12 -m venv` (no system site-packages) leading
  PATH. `make setup` in `Quantum-L9/l9-state@6e95a0a` (the failing leg's
  revision) exited 0.
- **Collection.** Then:
  ```text
  python3 -m pytest --collect-only -q tests/test_mongodb_failover_load.py \
    tests/test_mongodb_replica_set_evidence.py tests/test_mongodb_terminal_receipts.py \
    tests/test_state_budget_witness.py
  56 tests collected in 0.96s
  ```
- **Limit of the reproduction.** This container has no
  `/usr/lib/python3/dist-packages/OpenSSL`, so the image's shadowing cannot be
  replayed locally. The failure side rests on the CI log above.
- **No skipping.** The MongoDB tests are not skipped or deselected (CIR-005).

## 2. l9-node-template: the consumer owns it (not fixed here; CTO-QUESTION)

### Evidence

- **The failure.** Job 150594486465: `repository verification: FAIL
  (contract; required mode and .l9/repo-workflow.json absent)` for
  `l9-node-template@5c2d93ae9273`.

### Owner

- **The repository is in the required population.**
  `.github/actions/run-repository-verification/contract-policy.json:41` lists
  `Quantum-L9/l9-node-template` in `required_repositories`. That list is the
  projection of the L9 registry (AGENTS.md §17), not a planner choice.
  `Quantum-L9/l9-repo-template` is at `:46`.
- **The planner is right to run it in required mode**, so Core is not the
  owner. Changing the planner would relax required mode, which the brief
  forbids.
- **The consumer lacks its contract.** `l9-node-template` @ `5c2d93a` has no
  `.l9/` directory at all. The passing `l9-repo-template` @ `13ad0e4` has
  `.l9/repo-workflow.json` =
  `{"schema": "l9.repo-execution/v2", "facade": "make-v2", "required_phases":
  ["setup", "validate", "check", "test-fast", "test"]}`.
- **The contract file alone is not enough.** l9-node-template's `Makefile`
  defines `setup` (L26) and `test` (L54) but no `validate`, `check` or
  `test-fast`. Adding only `.l9/repo-workflow.json` would turn the contract
  failure into missing-phase failures.
- **What a real fix needs.** Making the leg pass needs make-v2 facade targets
  in `Makefile`, which is outside this brief's write paths (`.l9/repo-workflow.json`
  only). That is raised as a CTO-QUESTION. No change is made to l9-node-template
  in this PR.
- **CTO ruling (CIR-A19): no widening.** CIR-L8 does not touch
  l9-node-template. The CTO opens that work as a separate lane once CIR-L8 is
  published.
- **File evidence at `l9-node-template@5c2d93a`:**
  - `ls -a` shows no `.l9/` directory.
  - `Makefile:26` `setup:` (`uv sync --locked` plus `pre-commit install`) and
    `Makefile:54` `test:` are the only make-v2 phase targets present.
  - `.PHONY` (L10-16) lists no `validate`, `check` or `test-fast`.
- **Was required mode the right selection?** Yes. The verification action
  derives the mode from `contract-policy.json` `required_repositories`
  (registry projection, AGENTS.md §17), and `:41` lists the repository. Run as
  required, the action correctly reports "required mode and
  .l9/repo-workflow.json absent". The planner did not mis-select. Turning the
  failure into an "unresolved" report would relax required mode for a
  registry-required repository.

## Runs

```text
tests/workflows/test_nightly_full_suite.py tests/workflows/test_org_ci_verification_venv.py
tests/workflows/test_workflow_toolchain_pins.py        -> 46 passed, 76 subtests passed
make validate                                           -> validate: PASS, core-validate: PASS
l9-state collection in an isolated venv                 -> 56 tests collected, 0 errors
full suite                                              -> NOT RUN (gate)
```

## Publication incident: a false STOP LOOPING latch

1. **What happened.** The first `PR_REMEDIATE=1 make pr` was piped into
   `grep | head -12`. Once `head` exited, `make pr` was killed by SIGPIPE
   partway through Core's `make test` phase.
2. **The receipt it left.** The gate's exit handler wrote
   `.l9/pr/gate-failure.json` (head `bd99ae64`, `failure_class: pytest`). Its
   `failed_nodes` were fixture strings that passing Core tests print on
   purpose: `tests/test_x.py::test_y`, `tests/slow/test_slow.py::test_value_is_one`,
   `test_suite.py::test_fails`, `(errors=1)`, `(failures=1)`, `(failures=3,`.
3. **The tree was green.** Core's PR unittest set passed when run directly
   (1907 tests, OK), and so did every test directory under pytest (3,322).
4. **The latch.** The next `make pr` refused: "FAIL receipt matches unchanged
   state" (`ops/scripts/pr_gate_failure.py:291-296`).
5. **Deletion approved, then denied.** The CTO approved deleting exactly that
   receipt (CIR-A19). The session's permission classifier denied the
   deletion, and it was not worked around. The receipt still exists. Whether
   the gate may be rerun past it is the operator's decision.
6. **The deviation.** The first publish ran `make pr` through `head`. That
   should not have happened, and `make pr` must never be piped into `head` or
   `tail` again.

**Gate finding (for the governance owners, not fixed here):**
`ops/scripts/run_pr_gate.sh` writes a STOP LOOPING receipt for a run that a
signal killed, as if it were a red tree. `ops/scripts/pr_gate_failure.py`'s
node parser also counts printed fixture node ids (unittest `FAIL:` lines and
`FAILED path::name` text inside a passing test's output) as failed nodes. The
gate's `recheck_command` is therefore not runnable.

## Lessons (recorded here, not in memory, per operator directive 2026-12-12)

- A fix to "how Core runs a consumer" made in one workflow (org-ci) has to be
  applied to every workflow that runs consumers (nightly full suite, canary).
  A byte-identity test between the copies stops them drifting.
- A registry-required repository needs both the contract file and the make-v2
  facade targets. A template without them fails every required run.

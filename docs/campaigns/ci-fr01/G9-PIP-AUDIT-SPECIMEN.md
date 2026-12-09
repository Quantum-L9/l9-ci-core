# G9 — pip-audit and immutable specimen manifests (CI-FR01, lane B20)

Brief-SHA256: 82008431108008f1bce4c29f99cfc1ebdf6ee7f739b93ee454363010e1a8d922

Source of truth (read-only): Quantum-L9/l9-semantic-compiler-engine
`docs/evidence/realization-fidelity-w4/STATE/STATE-354a177-realization.md`,
row G9. Operator request (master CTO ASSIGN, 2026-12-09): "pip-audit (G9)
l9-ci-core Add it".

## Failing evidence

Quantum-L9/l9-semantic-compiler-engine#98, run 47449925002, job 145448796791
(`pip-audit`, Organization CI (Core), 2026-12-04T23:50Z). The PR's only
manifest change was the immutable specimen
`tests/specimens/l9-state-354a177/pyproject.toml`. The engine root is a Python
project with no lock. The log, verbatim:

```text
EVENT_NAME: pull_request
PR_BASE: e3a7e4a527a749a667b21200c34c6057b8d2a9ba
PR_HEAD: fc38943ce6328a862fb8ae85fc2aeb856cea2edc
##[error]pip-audit: a Python project with no uv.lock, requirements.txt or requirements/*.lock has no locked set to audit; the audit is incomplete
##[error]Process completed with exit code 1.
```

That job ran Core `org-ci.yml` at a52254e4 (2026-12-04T22:04Z). Its pip-audit
step has no `PIP_AUDIT_EVIDENCE_ROOTS` environment variable and no evidence-root
code (the rendered step in the log matches a52254e4). The manifest regex
`(^|/)(pyproject\.toml|…)$` matched the specimen at any depth.

## Root cause and where it is already fixed

The trigger could not tell a dependency manifest from a copied evidence
manifest. Core fixed this the day after the run, in CORE-432
(Quantum-L9/l9-ci-core#433, bf1e962, merged 2026-12-05T03:00Z), which is an
ancestor of `main` (4f31153). The failing run predates that fix. The engine runs
Organization CI only on `pull_request` (it has no merge-group, push or schedule
run of it), and its later PR runs are green.

This lane does not change `org-ci.yml`. A second fix would add a competing
mechanism for the same concept (L9-OWNER-001). What was missing is the brief's
proof. The CORE-432 tests stub `python` to exit 9 at the first install, before
the lock decision. They show only whether the audit *started*, so no collected
test asserted either verdict the brief asks for.

## Chosen approach: a declared specimen contract (CORE-432), not "audit the changed manifest"

Approach: skip a manifest that is a test specimen, by a declared contract.

- **Where it is declared:** the `pip-audit` job's `Python dependency audit`
  step in `.github/workflows/org-ci.yml` (line 779 on main):
  `PIP_AUDIT_EVIDENCE_ROOTS: "Quantum-L9/l9-semantic-compiler-engine=tests/specimens"`.
  The value is a space-separated list of `<owner>/<repository>=<relative directory>`.
- **Who owns it:** Core (Quantum-L9/l9-ci-core). The value is read at the
  workflow's own revision, never from consumer metadata, so a consumer cannot
  add an exemption for itself. An entry changes only through a Core PR.
- **Why not audit the changed manifest:** a specimen is a byte-exact copy of
  another repository's manifest, kept as evidence. It is not installed here and
  it has no lock. Auditing it would either fail "audit incomplete" the same way
  or resolve an unpinned set at audit time, and neither result describes this
  repository's dependencies. Re-targeting the audit would also change what
  pip-audit judges for every repository. The contract changes only whether a
  path under a declared root counts as a trigger, and only for one named
  repository.

## Paths that count as dependency manifests (unchanged by this lane)

A changed path is a trigger when it matches (line 834):

```text
(^|/)(pyproject\.toml|uv\.lock|setup\.py|setup\.cfg|requirements[^/]*\.txt|constraints[^/]*\.txt|Pipfile(\.lock)?|poetry\.lock|pdm\.lock)$
```

Exception: on `pull_request` / `pull_request_target` only (line 796), a path
under `<root>/` for an evidence root declared for the running repository
(case-insensitive) is not a trigger. Today that is only
`Quantum-L9/l9-semantic-compiler-engine` → `tests/specimens/`. The match is by
directory prefix with the slash, so `tests/specimens-x/` is not exempt. Such a
path is logged as `evidence manifest, not a dependency` (line 849). Push, merge
group, dispatch and the nightly run audit exactly as before. The audit target is
always the repository root's lock.

## Proof (new, collected by the required check)

`tests/workflows/test_pip_audit_specimen_verdict.py`, registered in
`REPO_TEST_FAST_PATHS` and `REPO_TEST_MODULES` in `Repo.mk`. It runs the
step's own script on a real two-commit git repository shaped like the engine
(root `pyproject.toml`, no lock). The fakes for `python`, `pip`, `pip-audit` and
`uv` record their calls and succeed, so the step reaches its lock decision.

| Case | Change | Required verdict |
|---|---|---|
| (a) | specimen manifest only, PR, engine | exit 0, `outcome=not_applicable (no dependency manifest or lock changed)`, nothing installed, no "audit is incomplete"; the judge step writes `pass: dependencies unchanged` |
| (b) | root `pyproject.toml`, no lock, PR, engine | exit 1, `outcome=not_executed (no lock file)`, the "audit is incomplete" error, and pip-audit never runs |
| (b) | specimen + root `pyproject.toml` | same as (b): a specimen does not hide the root |
| (b) | `tools/helper/pyproject.toml` (outside the root) | same as (b) |
| (b) | specimen only, `push` | same as (b): the exemption is PR-only |
| (b) | judge step | runs only when the audit step succeeded, so a fail-closed audit is never judged a pass |

Regression check: run against `org-ci.yml` at a52254e4, case (a) fails with the
exact engine#98 error (`AssertionError: 0 != 1 : ::error::pip-audit: a Python
project with no uv.lock … the audit is incomplete`). The (b) cases pass at both
revisions. At `main` all seven pass.

## Nothing weakened

This lane's diff touches no workflow:

```text
docs/campaigns/ci-fr01/G9-PIP-AUDIT-SPECIMEN.md        (new)
tests/workflows/test_pip_audit_specimen_verdict.py     (new)
Repo.mk                                                (+2 registration lines)
```

No pip-audit trigger, exclusion, evidence root or fail policy changes, and
nothing generated needs re-rendering (`tools/promotion_canary.py render` reads
only workflows, which are unchanged). The CORE-432 tests, including the
auditor's `AuditorEvidenceRootEventTests` (push and merge group still audit),
are untouched and still pass. No consumer repository and no lock file is
changed.

Projection: `l9.projection/coding-agent-execution@1`, bundle @acbd296b0714
(authority `Quantum-L9/.github` origin/main 0387349b). Invariants applied:
L9-OWNER-001 (one owner for the specimen contract: Core's declared list, not a
second mechanism) and L9-MONOTONIC-001 (no weakening of the audit policy).

# L2-CORE-SCHED — Core scheduled operations

Campaign `cic-convergence-12-10`, lane L2-CORE-SCHED. Repository
`Quantum-L9/l9-ci-core`, base `main` at `7a5f8e8`.

Brief-SHA256: 73aa09d840d44736bfb21390b46edc1543c6480620174d7e6bfdb283bf16e218
(sha256 of the brief header and OBJECTIVE section as the builder received it.
The CTO's brief file is the authority; if its digest differs, the CTO's digest
governs.)

Governing projection: `l9.projection/coding-agent-execution@1`,
`ADMITTED_AND_CURRENT`, bundle `acbd296b0714` at Quantum-L9/.github
`55eb7aa`. Source class `l9.source/authority-model@1`. Applied: L9-AUTH-001
(no authority expansion; credentials and org rulesets stay operator-reserved),
L9-UNKNOWN-001 (the attestation's UNKNOWN stays UNKNOWN), L9-VALIDATION-001
(no gate weakened).

## Findings, each quoted from its log

### 1. Binding schedule: Core defect, fixed here

l9-repo-template run 48491332954 (schedule, template `88836762`, calls
`binding-converge.yml@4e0f527`), job `converge / plan`:

```
usage: l9-bindings [-h] [--workspace WORKSPACE] [--token TOKEN]
                   {plan,converge,discover,validate} ...
l9-bindings: error: unrecognized arguments: --token ***
```

Classification: **product defect at the Core owner.** `--token` is a
top-level option of the CLI (`tools/l9_bindings/converge.py` `_parser`).
`.github/workflows/binding-converge.yml` step "Resolve the consumer list"
passed it after the `discover` stage, so argparse rejected it. The Converge
step already puts it first (`args=(--workspace … --token … converge)`). The
CLI's own tests call `--token token discover --org …`
(`tests/bindings/test_converge_git.py`), so the CLI was right and the workflow
was wrong. The template caller authors no part of the invocation.

Change (removes acceptance blocker "binding schedule fails at plan"):

- `.github/workflows/binding-converge.yml`: `--token "$TOKEN"` moved before
  `discover`.
- `tests/workflows/test_binding_converge_cli_args.py` (new): every
  `python3 -m tools.l9_bindings` invocation in the workflow, including both
  ends of the Converge step's bash array, is parsed by the real `_parser()`. A
  detector test proves the pre-fix line is caught with the same message as the
  log.

Remaining for end-to-end success: the template's
`.github/workflows/binding-schedule.yml:52-54` pins `uses:`/`core-ref` to
`4e0f527`, which predates this fix. The template has to move that pin to the
merge commit of this change. That edit is in l9-repo-template, so it waits on
CTO decision CIC1.

### 2. Settings apply: already fixed at the Core owner, template pin is stale

l9-repo-template run 48491556984 (schedule, template `88836762`, calls
`settings-runner.yml@c966c2c`):

```
Run python -m pip install … --requirement requirements-ci.txt
  File ".../core/tools/l9_settings/declaration.py", line 15, in <module>
    from jsonschema import Draft202012Validator
ModuleNotFoundError: No module named 'jsonschema'
```

Classification: **product defect, already repaired at the owner.** At
`c966c2c` (#284) the runner installed `requirements-ci.txt`, which lacks
`jsonschema`. Core #293 (`75a521f`) added the hash-locked
`requirements-settings.txt` (PyYAML + jsonschema closure) and switched the
runner to `--require-hashes … --requirement requirements-settings.txt`. That
fix is on `main`. No Core change remains. The only defect left is the
template's pin `c966c2c` in `.github/workflows/settings-apply.yml:52-54`.
The template has no `.l9/bindings.yaml`, so nothing converges that pin. It
waits on CIC1.

### 3. Control-plane attestation: no code defect, operator-reserved

Core runs 48472314577 (schedule, `e7626fc`) and 48545717702 (push, `7a5f8e8`)
report the same four checks:

```
PASS organization required-workflow binding
PASS Core main protection
UNKNOWN immutable releases
  reason: L9_CONTROL_PLANE_TOKEN is not set, and the fallback token cannot hold
  repository Administration:read … (HTTP 403 … check-if-immutable-releases-are-enabled-for-a-repository)
FAIL required status-check freshness
  actual: ruleset 21895545 strict_required_status_checks_policy=False
conclusion: FAIL
```

Classification: **environment / operator configuration, not a code defect.**
The verifier fails closed as declared (an UNKNOWN is not a PASS), and the push
trigger is correct (main only). The brief named one cause, but there are two:

1. Secret `L9_CONTROL_PLANE_TOKEN` is absent from Environment
   `control-plane-attestation` in `Quantum-L9/l9-ci-core`. It needs a token
   with repository Administration: read on `Quantum-L9/l9-ci-core`.
2. Even with that token the run stays FAIL. Organization ruleset `21895545`
   has `strict_required_status_checks_policy=false`, and Core main has no
   active merge-queue rule. `.l9/release-plane.yaml` requires one of the two.
   That is an org admin setting.

Both are operator-reserved and reported as a CTO-BLOCKER. No code changed.

### 4. Core #523 and #524

Converged on their own branches. See the lane transcript for the
ready-to-merge lines.

### 5. Binding schedule converge jobs: latent PyYAML defect, fixed here

After #526 and template #91 (pin 5e0bc0f), dispatched dry run 48630943342 on
template `de82e45` reached past `discover`: job `converge / plan` concluded
success. Every `converge / converge (<consumer>)` job then failed:

```
  File ".../core/tools/l9_bindings/model.py", line 21, in <module>
    import yaml
ModuleNotFoundError: No module named 'yaml'
```

Classification: **product defect at the Core owner, latent until the plan
fix.** Core #518 (C1C) added `actions/setup-python` (3.12.14) to the converge
job. That interpreter has no third-party packages. The plan job still runs the
image's system `python3`, which has PyYAML. No run had reached converge
since #518, because plan failed first.

Change: `binding-converge.yml` now installs Core's existing hash-locked PyYAML
closure (`requirements-settings.txt`, built for CPython 3.12.14 linux x86_64)
into that interpreter from the Core checkout, before Converge. It uses
`--require-hashes --only-binary :all:`, as `settings-runner.yml` does. The
first push used the unhashed `requirements-ci.txt`. Sonar flagged that as
githubactions:S8544 ("dependencies without locking resolved versions") and
failed the gate with Security Rating C, so the install was switched to the
hash-locked file, the documented pip secure-install mode (Context7
`/websites/pip_pypa_io_en_stable`). No new lock was created.
`tests/workflows/test_binding_converge_toolchain.py` gains
`dependency_problems`. Its detectors catch the C1C shape (python without the
install), an install placed before the python setup, an install run outside
the Core checkout, and an install without `--require-hashes`. The workflow
test asserts that the converge job satisfies it.

## Decisions (CTO DIRECTIVE, L9-AUTONOMY-001..003)

Resolved without escalation:

- **Where the binding fix lives.** In Core. The CLI's `_parser()` and its tests
  (`--token token discover`) set the contract, and the workflow broke it
  (L9-OWNER-001: the CLI owns its argument grammar).
- **Settings.** No Core change. #293 is the owner fix. Under CIC1 (A) the
  template pin moved to `75a521f`, the fix commit itself: the minimum delta,
  following precedent #89, which pins to the fix commit
  (l9-repo-template#90).
- **Out-of-footprint `Repo.mk`.** The new test must be classified
  (`test_every_discovered_module_is_classified_once`). The publication gate
  admits `Repo.mk` only as a stacked child (ADR-0052). That child targets this
  PR's branch, so merging it there makes #526 complete and green. I raised this
  as a CTO-QUESTION first and withdrew it: an existing governed mechanism
  settles it.
- **Updating #523/#524 to main.** Not required for their acceptance (green,
  `clean`, ruleset non-strict). Every route I tried was refused, and I did not
  work around any of them.

Escalated:

- Control-plane attestation needs `L9_CONTROL_PLANE_TOKEN` and a strict
  ruleset or a merge queue. Both are reserved authority (credentials, org
  admin), so they went to the CTO as a CTO-BLOCKER.
- CIC1: writing l9-repo-template crosses repositories, so it went to the CTO
  as a CTO-QUESTION. Answered A.

Foundation semantics that removed ambiguity: L9-OWNER-001 (fix at the owner),
L9-UNKNOWN-001 (the attestation's UNKNOWN is correct behavior, not a defect),
L9-VALIDATION-001 (no gate relaxed to get green). Genuine semantic gaps: none
found.

## Validation

- `uv run --frozen pytest -q tests/workflows/test_binding_converge_cli_args.py tests/workflows/test_binding_converge_toolchain.py tests/bindings/test_converge_git.py`
  → 61 passed, 37 subtests passed.
- Full suite: NOT RUN (gate). CI owns it.
- End-to-end template run: NOT RUN. It needs the template pin bump (CIC1).
